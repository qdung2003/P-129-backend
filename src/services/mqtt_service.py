"""
src/services/mqtt_service.py
============================
Dịch vụ ghép nối: Tiếp nhận dữ liệu thời gian thực từ MQTT -> Tiền xử lý
-> Phát hiện bất thường (bảng T1/T2/T3) kèm độ lạ so với chính vị trí (Isolation Forest)
-> Cảnh báo & Tích hợp Quản lý sự cố.

Các tính năng chính:
1. `xu_ly_dong_cam_bien_realtime`: Pipeline trung tâm nhận tin nhắn MQTT
   (topic + payload), kiểm tra tính toàn vẹn, xét bảng T1/T2/T3 (quyết định mức) và tính
   độ lạ bằng hồ sơ của vị trí (chỉ là bằng chứng, docs/detection_architecture.md mục 4.4).
2. `MQTTListenerService`: Background worker kết nối Broker (Mosquitto/EMQX/HiveMQ)
   qua Paho MQTT, subscribe topic dữ liệu cảm biến và tự động publish cảnh báo
   ra topic alert khi phát hiện sự cố.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from src.agents.nodes.detect_anomaly import hop_nhat_buoc2, tinh_do_la
from src.agents.tools.isolation_forest import mo_ta_do_la
from src.agents.tools.rule_threshold import kiem_tra_rule
from src.config import get_settings
from src.models.schemas import (
    DuLieuCamBien,
    KetQuaIsolationForest,
    KetQuaRule,
    MucNguyHiem,
)
from src.services import so_do_gan_nhat
from src.services.mqtt_ingest import (
    KetQuaTiepNhanMQTT,
    TrangThaiKetNoi,
    tiep_nhan_tin_nhan_mqtt,
)
from src.services.sensor_data_second import lay_bo_dem, tach_mang

log = logging.getLogger("mqtt_service")
settings = get_settings()


# Cột cảm biến -> (tên hiển thị, đơn vị).
_CAM_BIEN_HIEN_THI = {
    "nhiet_do_C": ("Nhiệt độ", "°C"),
    "khoi_ppm": ("Khói", "ppm"),
    "gas_pct_lel": ("Khí Gas (LPG)", "% LEL"),
    "muc_nuoc_cm": ("Mực nước tràn", "cm"),
}


def phan_tich_chi_tiet_don_cam_bien(
    row: DuLieuCamBien,
    ket_qua_rule: KetQuaRule,
    ket_qua_if: KetQuaIsolationForest,
) -> dict[str, Any]:
    """
    Phân tích chi tiết trạng thái từng cảm biến đơn lẻ của căn hộ:
    - Nhiệt độ (°C)
    - Khói (ppm)
    - Gas (% LEL)
    - Mực nước (cm)
    Mức từng cảm biến lấy từ bảng T1/T2/T3 (rule_threshold); kèm câu độ lạ (chỉ để tham khảo).
    """
    danh_sach_cam_bien = {}
    for cot, (ten, don_vi) in _CAM_BIEN_HIEN_THI.items():
        muc = MucNguyHiem(ket_qua_rule.muc_tung_cam_bien.get(cot, MucNguyHiem.AN_TOAN))
        value = getattr(row, cot)
        missing = value is None
        danh_sach_cam_bien[cot] = {
            "ten_tieng_viet": ten,
            "gia_tri": value,
            "don_vi": don_vi,
            "toc_do_tang_moi_giay": ket_qua_rule.t2_tung_cam_bien.get(cot),  # T2, None nếu chưa đủ dữ liệu
            "bat_thuong": muc >= MucNguyHiem.THAP,
            "muc_do": muc.name,
            "thieu_du_lieu": missing,
            "trang_thai_du_lieu": "thieu_du_lieu" if missing else "co_so_do",
        }

    cac_cam_bien_vuot_nguong = [
        f"{info['ten_tieng_viet']}: {info['gia_tri']}{info['don_vi']} ({info['muc_do']})"
        for cot, info in danh_sach_cam_bien.items()
        if info["bat_thuong"]
    ]

    ghi_chu_iforest = mo_ta_do_la(ket_qua_if) or ket_qua_if.ghi_chu or "Chưa có hồ sơ độ lạ"

    return {
        "chi_tiet_tung_cam_bien": danh_sach_cam_bien,
        "cac_cam_bien_vuot_nguong": cac_cam_bien_vuot_nguong,
        "ghi_chu_iforest": ghi_chu_iforest,
    }


def _them_vao_bo_dem_sensor(so_do: dict[str, Any]) -> None:
    """Đưa bản tin vào 6 mảng song song chờ ghi sensor_data_second (đầu dò hỏng = None). Lỗi lưu
    không được làm hỏng luồng phát hiện: chỉ log rồi bỏ qua số đo này."""
    try:
        mang = tach_mang(so_do)
    except ValueError as exc:
        log.warning("Bỏ lưu số đo %s: thời điểm sai định dạng (%s)", so_do.get("can_ho"), exc)
        return
    if mang is None:
        log.warning("Bỏ lưu số đo: vị trí %s ngoài 0-4 (apartment_id của sensor_data_second)", so_do.get("can_ho"))
        return
    lay_bo_dem().them(mang)


def xu_ly_dong_cam_bien_realtime(
    topic: str,
    payload: str | bytes | dict[str, Any],
    now_dt: datetime | None = None,
    su_co_callback: Callable[[dict[str, Any]], None] | None = None,
    *,
    chay_hoc_may: bool = False,
) -> dict[str, Any]:
    """
    HÀM CỐT LÕI GHÉP NỐI:
    Nhận tin nhắn MQTT thời gian thực -> Tiếp nhận & Kiểm tra toàn vẹn
    -> Rule cứng; chỉ tính thêm Isolation Forest khi chay_hoc_may=True
    -> Trả về kết quả phát hiện bất thường đơn cảm biến.
    """
    # 1. Tiếp nhận và giải mã bản tin MQTT
    res_tiep_nhan: KetQuaTiepNhanMQTT = tiep_nhan_tin_nhan_mqtt(topic, payload, now_dt=now_dt)

    # Lưu số đo trong bộ nhớ (6 mảng song song, ghi DB theo khung 20 phút) — kể cả bản tin hỏng
    # một vài đầu dò: phần còn lại vẫn lưu, đầu dò hỏng = NULL.
    if res_tiep_nhan.so_do_luu:
        _them_vao_bo_dem_sensor(res_tiep_nhan.so_do_luu)

    if not res_tiep_nhan.thanh_cong:
        log.warning(
            "MQTT Ingest thất bại [topic=%s]: %s (%s)",
            topic,
            res_tiep_nhan.thong_bao,
            res_tiep_nhan.trang_thai.value,
        )
        return {
            "thanh_cong": False,
            "can_ho": res_tiep_nhan.can_ho,
            "trang_thai_ket_noi": res_tiep_nhan.trang_thai.value,
            "thong_bao": res_tiep_nhan.thong_bao,
            "co_bat_thuong": True,  # Lỗi phần cứng/mất kết nối là một dạng bất thường thiết bị
            "muc_nguy_hiem": "CANH_BAO",
            "nguon_quyet_dinh": "loi_ket_noi_iot",
            "chi_tiet_loi": res_tiep_nhan.chi_tiet_loi,
        }

    row: DuLieuCamBien = res_tiep_nhan.du_lieu_cam_bien  # type: ignore[assignment]

    # 2. Nhánh A: Kiểm tra Rule vật lý cứng (O(1))
    ket_qua_rule: KetQuaRule = kiem_tra_rule(row)
    # Lưu số đo và kết quả của đúng mẫu cùng lúc; dashboard không tự đoán mức từ giá trị tức thời.
    so_do_gan_nhat.them(row, ket_qua_rule)

    # 3. Độ lạ so với hồ sơ của vị trí (chỉ là bằng chứng, không đổi mức)
    ket_qua_if: KetQuaIsolationForest = tinh_do_la(row, chay_hoc_may=chay_hoc_may)

    # 4. Mức = mức rule, kèm độ lạ
    ket_qua_buoc2 = hop_nhat_buoc2(row, ket_qua_rule, ket_qua_if)

    # 5. Phân tích chi tiết từng cảm biến đơn lẻ
    chi_tiet = phan_tich_chi_tiet_don_cam_bien(row, ket_qua_rule, ket_qua_if)

    co_nguy_hiem = ket_qua_buoc2.muc_cuoi != MucNguyHiem.AN_TOAN
    # Bản tin thiếu đầu dò vẫn được xét bằng các đầu dò còn lại, nhưng mất đầu dò vẫn là bất thường
    # thiết bị: phải cảnh báo kể cả khi các đầu dò còn lại an toàn (đầu dò chết giữa đám cháy không
    # được hiện là AN_TOAN mà không ai biết).
    co_bat_thuong = co_nguy_hiem or res_tiep_nhan.trang_thai != TrangThaiKetNoi.BINH_THUONG
    muc_nguy_hiem_str = ket_qua_buoc2.muc_cuoi.name

    ket_qua_tong_hop = {
        "thanh_cong": True,
        "trang_thai_ket_noi": res_tiep_nhan.trang_thai.value,
        "thong_bao": res_tiep_nhan.thong_bao,
        "chi_tiet_loi": res_tiep_nhan.chi_tiet_loi,
        "can_ho": row.can_ho,
        "thoi_gian": row.timestamp,
        "co_bat_thuong": co_bat_thuong,
        "muc_nguy_hiem": muc_nguy_hiem_str,
        "muc_nguy_hiem_code": int(ket_qua_buoc2.muc_cuoi),
        "nguon_quyet_dinh": str(ket_qua_buoc2.nguon_quyet_dinh),
        "cac_cam_bien_vuot_nguong": chi_tiet["cac_cam_bien_vuot_nguong"],
        "chi_tiet_tung_cam_bien": chi_tiet["chi_tiet_tung_cam_bien"],
        "ket_qua_rule": ket_qua_rule.model_dump(),
        "ket_qua_isolation_forest": ket_qua_if.model_dump(),
        "ghi_chu_iforest": chi_tiet["ghi_chu_iforest"],
        "du_lieu_goc": row.model_dump(),
    }

    # Nếu rule thấy nguy hiểm và có callback (vd: tạo sự cố cho BQL duyệt HITL). Chỉ mất đầu dò
    # thì không gọi, như bản tin lỗi kết nối trước đây.
    if co_nguy_hiem and su_co_callback:
        try:
            su_co_callback(ket_qua_tong_hop)
        except Exception as e:
            log.error("Lỗi khi kích hoạt sự cố callback: %s", e)

    return ket_qua_tong_hop


class MQTTListenerService:
    """
    Dịch vụ Background Worker lắng nghe dữ liệu từ MQTT Broker qua Paho MQTT.
    """

    def __init__(
        self,
        broker_host: str | None = None,
        broker_port: int | None = None,
        subscribe_topic: str | None = None,
        alert_prefix: str | None = None,
        on_anomaly_detected: Callable[[dict[str, Any]], None] | None = None,
        on_sample: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.broker_host = broker_host or settings.mqtt_broker_host
        self.broker_port = broker_port or settings.mqtt_broker_port
        self.subscribe_topic = subscribe_topic or settings.mqtt_topic_subscribe
        self.alert_prefix = alert_prefix or settings.mqtt_topic_alert_prefix
        self.on_anomaly_detected = on_anomaly_detected
        # Gọi với MỌI số đo hợp lệ (không chỉ số đo bất thường): luồng sự cố cần cả số đo bình thường
        # để dựng cửa sổ tương quan và kết thúc đợt cảnh báo. Chạy trên thread của paho, phải trả ngay.
        self.on_sample = on_sample

        self._client = None
        self._is_running = False
        self._connected = False
        self._lock = threading.Lock()

    def is_connected(self) -> bool:
        return self._connected

    def is_running(self) -> bool:
        return self._is_running

    def start(self) -> bool:
        """Khởi động MQTT Client kết nối tới broker trong background thread."""
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            log.error("Chưa cài đặt thư viện paho-mqtt. Hãy chạy: pip install paho-mqtt")
            return False

        with self._lock:
            if self._is_running:
                log.info("MQTT Listener Service đã đang chạy.")
                return True

            try:
                # Hỗ trợ cả CallbackAPIVersion (paho-mqtt v2)
                try:
                    self._client = mqtt.Client(
                        mqtt.CallbackAPIVersion.VERSION2,
                        client_id=settings.mqtt_client_id,
                    )
                except (AttributeError, TypeError):
                    self._client = mqtt.Client(client_id=settings.mqtt_client_id)

                if settings.mqtt_username:
                    self._client.username_pw_set(settings.mqtt_username, settings.mqtt_password)
                if settings.mqtt_tls:
                    self._client.tls_set()  # xác thực chứng chỉ broker bằng CA hệ thống

                self._client.on_connect = self._on_connect
                self._client.on_disconnect = self._on_disconnect
                self._client.on_message = self._on_message

                log.info("Đang kết nối tới MQTT Broker tại %s:%d ...", self.broker_host, self.broker_port)
                self._client.connect_async(self.broker_host, self.broker_port, keepalive=60)
                self._client.loop_start()
                self._is_running = True
                return True
            except Exception as e:
                log.error("Không thể khởi động MQTT Client: %s", e)
                self._is_running = False
                return False

    def stop(self) -> None:
        """Dừng MQTT Client an toàn."""
        with self._lock:
            if self._client and self._is_running:
                log.info("Đang dừng MQTT Listener Service...")
                try:
                    self._client.loop_stop()
                    self._client.disconnect()
                except Exception as e:
                    log.warning("Lỗi khi ngắt kết nối MQTT: %s", e)
                self._is_running = False
                self._connected = False

    def publish_alert(self, can_ho: str, alert_payload: dict[str, Any]) -> None:
        """Publish thông điệp cảnh báo bất thường ra MQTT topic."""
        if not self._client or not self._connected:
            return
        if not can_ho:
            # Bản tin lỗi không đọc được vị trí: không có topic building/<vị trí>/alerts nào để gửi.
            log.warning("Bỏ gửi cảnh báo MQTT: bản tin không có mã vị trí")
            return
        topic = f"{self.alert_prefix}/{can_ho}/alerts"
        try:
            msg = json.dumps(alert_payload, ensure_ascii=False)
            self._client.publish(topic, msg, qos=1)
            log.info("[MQTT ALERT] Đã gửi cảnh báo tới topic '%s'", topic)
        except Exception as e:
            log.error("Lỗi khi publish MQTT alert tới %s: %s", topic, e)

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if rc == 0:
            self._connected = True
            log.info("Đã kết nối thành công tới MQTT Broker. Đang subscribe '%s'...", self.subscribe_topic)
            client.subscribe(self.subscribe_topic, qos=1)
        else:
            self._connected = False
            log.warning("Kết nối MQTT Broker thất bại với mã lỗi rc=%s", rc)

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code=None, properties=None):
        self._connected = False
        # Paho v2 truyền cả disconnect_flags và reason_code; v1 chỉ truyền rc.
        rc = reason_code if reason_code is not None else disconnect_flags
        log.warning("Đã ngắt kết nối khỏi MQTT Broker (rc=%s)", rc)

    def _on_message(self, client, userdata, msg):
        """Xử lý khi có bản tin cảm biến gửi đến topic subscribe.

        Chạy trên thread mạng của paho: exception lọt ra ngoài (paho mặc định không nuốt lỗi
        callback) sẽ dừng thread đó và backend ngừng nhận mọi số đo. Một bản tin lỗi chỉ được
        làm hỏng chính nó."""
        try:
            self._xu_ly_ban_tin(msg)
        except Exception:
            log.exception("Bỏ bản tin MQTT lỗi từ topic '%s'", getattr(msg, "topic", "?"))

    def _xu_ly_ban_tin(self, msg) -> None:
        topic = msg.topic
        payload_bytes = msg.payload
        try:
            payload_str = payload_bytes.decode("utf-8")
        except Exception:
            payload_str = str(payload_bytes)

        log.info("[MQTT INGEST] Nhận bản tin từ topic '%s' (%d bytes)", topic, len(payload_bytes))

        # Đẩy vào pipeline xử lý bất thường
        ket_qua = xu_ly_dong_cam_bien_realtime(
            topic=topic,
            payload=payload_str,
            su_co_callback=self.on_anomaly_detected,
        )

        if self.on_sample and ket_qua.get("thanh_cong") and ket_qua.get("du_lieu_goc"):
            try:
                self.on_sample(ket_qua["du_lieu_goc"])
            except Exception:
                log.exception("Lỗi khi chuyển số đo sang luồng sự cố")

        if ket_qua.get("co_bat_thuong"):
            log.warning(
                "[BẤT THƯỜNG PHÁT HIỆN] Căn hộ %s - Mức: %s - Lý do: %s",
                ket_qua.get("can_ho"),
                ket_qua.get("muc_nguy_hiem"),
                ket_qua.get("cac_cam_bien_vuot_nguong") or ket_qua.get("thong_bao"),
            )
            # Tự động gửi cảnh báo qua MQTT
            self.publish_alert(ket_qua.get("can_ho") or "", ket_qua)
        else:
            log.debug("[AN TOÀN] Căn hộ %s dữ liệu bình thường", ket_qua.get("can_ho"))


# Singleton global MQTT Listener
_global_mqtt_listener: MQTTListenerService | None = None


def lay_mqtt_listener() -> MQTTListenerService:
    global _global_mqtt_listener
    if _global_mqtt_listener is None:
        _global_mqtt_listener = MQTTListenerService()
    return _global_mqtt_listener
