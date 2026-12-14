"""
src/services/mqtt_ingest.py
===========================
Dịch vụ tiếp nhận, giải mã và kiểm tra tính toàn vẹn của dữ liệu cảm biến
từ giao thức MQTT (Broker: Mosquitto, HiveMQ, EMQX...).

Chức năng chính:
1. Tiếp nhận payload MQTT dạng chuỗi JSON, bytes hoặc dict.
2. Tự động trích xuất mã vị trí từ MQTT topic nếu payload không chứa (vd: "building/1/sensors").
   Mã vị trí = sensor.apartment_id trên Supabase: "0" = hành lang chung (lobby),
   "1".."4" = căn hộ (apartment.apartment_id).
3. Chuẩn hóa tên trường (hỗ trợ cả tiếng Anh lẫn tiếng Việt).
4. Phát hiện mất kết nối cảm biến (đầu dò None, heartbeat timeout, cờ offline).
5. Kiểm tra tính hợp lý vật lý (phát hiện hỏng hóc phần cứng/chập mạch) và thời điểm bản tin
   (quá cũ, hoặc sớm hơn đồng hồ backend quá LECH_TUONG_LAI_TOI_DA_GIAY do lệch đồng hồ thiết bị).
   Đầu dò mất, dưới dải hoặc không hữu hạn chỉ bỏ riêng đầu dò đó (= None, không thay bằng 0).
   Số hữu hạn vượt dải trên giữ nguyên để không bỏ sót nguy hiểm, kèm cờ nghi lỗi phần cứng.
   Không còn đầu dò hợp lệ nào, giá trị không phải số, thời điểm sai hoặc vị trí ngoài 0-4 → bỏ cả bản tin.
6. Đóng gói thành `DuLieuCamBien` chuẩn cho Pipeline Bước 2.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from src.config import get_settings
from src.models.schemas import DuLieuCamBien, ten_vi_tri
from src.services.sensor_data_second import VI_TRI_HOP_LE

log = logging.getLogger(__name__)
settings = get_settings()


class TrangThaiKetNoi(StrEnum):
    """Trạng thái kết nối và toàn vẹn của cảm biến IoT."""

    BINH_THUONG = "binh_thuong"
    MAT_KET_NOI = "mat_ket_noi"  # Cảm biến mất tín hiệu / offline / timeout
    LOI_DU_LIEU = "loi_du_lieu"  # Payload hỏng, sai định dạng JSON, thiếu trường
    NGOAI_LE_PHAN_CUNG = "ngoai_le_phan_cung"  # Giá trị vượt ngưỡng vật lý (nghi hỏng cảm biến)


class KetQuaTiepNhanMQTT(BaseModel):
    """Kết quả xử lý 1 bản tin MQTT."""

    thanh_cong: bool = Field(description="True nếu dữ liệu sẵn sàng cho Bước 2")
    trang_thai: TrangThaiKetNoi
    thong_bao: str
    can_ho: str = ""
    sensor_row: dict[str, Any] | None = None
    du_lieu_cam_bien: DuLieuCamBien | None = None
    # Số đo để lưu sensor_data_second (timestamp, can_ho, 4 cột cảm biến). Thành công: = sensor_row.
    # Đầu dò mất / dưới dải / không hữu hạn = None; vượt dải trên hữu hạn vẫn lưu nguyên giá trị.
    so_do_luu: dict[str, Any] | None = None
    chi_tiet_loi: dict[str, Any] = Field(default_factory=dict)


def _chuan_hoa_ten_truong(data: dict[str, Any]) -> dict[str, Any]:
    """Map các alias tiếng Anh hoặc tên biến phổ biến về chuẩn schema tiếng Việt."""
    mapping = {
        # Căn hộ
        "apartment": "can_ho",
        "apartment_id": "can_ho",  # cột của bảng apartment / sensor
        "room": "can_ho",
        "ma_can_ho": "can_ho",
        # Nhiệt độ
        "temp_c": "nhiet_do_C",
        "temp": "nhiet_do_C",
        "temperature": "nhiet_do_C",
        "nhiet_do": "nhiet_do_C",
        # Khói
        "smoke_ppm": "khoi_ppm",
        "smoke": "khoi_ppm",
        "khoi": "khoi_ppm",
        # Gas
        "gas_lel": "gas_pct_lel",
        "gas_pct": "gas_pct_lel",
        "gas": "gas_pct_lel",
        "lpg": "gas_pct_lel",
        # Nước
        "water_cm": "muc_nuoc_cm",
        "water": "muc_nuoc_cm",
        "muc_nuoc": "muc_nuoc_cm",
        "nuoc": "muc_nuoc_cm",  # scripts/simulate_fire_local.py
        # Timestamp
        "send_at": "timestamp",
        "time": "timestamp",
        "thoi_gian": "timestamp",
    }
    ket_qua = {}
    for k, v in data.items():
        ten_moi = mapping.get(k, k)
        ket_qua[ten_moi] = v
    return ket_qua


CAC_COT_CAM_BIEN = ("nhiet_do_C", "khoi_ppm", "gas_pct_lel", "muc_nuoc_cm")

# Bản tin được phép sớm hơn đồng hồ backend tối đa bấy nhiêu giây (lệch đồng hồ thiết bị). Bản tin
# tương lai lọt qua sẽ thành "số đo mới nhất" của vị trí: mọi bản tin đúng giờ sau đó bị coi là
# mẫu cũ (luồng sự cố bỏ qua, nhãn không ghi) cho tới khi đồng hồ đuổi kịp. Đặt bằng
# khoang_cach_mau_toi_da_giay mặc định nên tệ nhất chỉ chặn đúng một khoảng mà T1/T2/T3 vẫn chịu được.
LECH_TUONG_LAI_TOI_DA_GIAY = 5.0


def _gioi_han_vat_ly() -> dict[str, tuple[float, float]]:
    return {
        "nhiet_do_C": settings.gioi_han_nhiet_do,
        "khoi_ppm": settings.gioi_han_khoi,
        "gas_pct_lel": settings.gioi_han_gas,
        "muc_nuoc_cm": settings.gioi_han_muc_nuoc,
    }


def _trich_xuat_can_ho_tu_topic(topic: str) -> str | None:
    """Trích xuất mã căn hộ từ topic dạng:
    - 'building/1/sensors'
    - 'iot/sensors/1'
    - 'apartments/1/telemetry'
    """
    if not topic:
        return None
    patterns = [
        r"(?:building|apartments?|can_ho|sensors?)/([A-Za-z0-9_-]+)(?:/|$)",
        r"^([A-Za-z0-9_-]+)/telemetry",
    ]
    for p in patterns:
        m = re.search(p, topic)
        if m:
            val = m.group(1)
            # Bỏ qua từ khóa generic
            if val.lower() not in {"sensors", "telemetry", "data", "status", "events"}:
                return val
    return None


def _vi_tri_trong_payload(data: dict[str, Any]) -> str:
    """Mã vị trí ghi trong payload, "" nếu không có. Số 0 (hành lang chung, kiểu số như cột apartment_id
    trên Supabase) là một vị trí, không phải "không có": chỉ None và chuỗi rỗng mới tính là thiếu."""
    gia_tri = data.get("can_ho")
    return "" if gia_tri is None else str(gia_tri)


def _kiem_tra_thoi_diem(
    ts_str: str,
    now_dt: datetime | None = None,
    max_delay_seconds: float = 300.0,
) -> tuple[TrangThaiKetNoi | None, str]:
    """Kiểm tra thời điểm bản tin. Trả (None, "") nếu hợp lệ, ngược lại (trạng thái lỗi, thông báo):

    - sai định dạng ISO 8601 → LOI_DU_LIEU: các bước sau (rule T1/T2/T3, lưu sensor_data_second)
      đều cần thời điểm hợp lệ, để lọt qua sẽ ném lỗi giữa luồng xử lý;
    - quá cũ (heartbeat timeout) → MAT_KET_NOI;
    - sớm hơn đồng hồ backend quá LECH_TUONG_LAI_TOI_DA_GIAY → LOI_DU_LIEU (lệch đồng hồ thiết bị).
    """
    dt_msg = _doc_thoi_diem(ts_str)
    if dt_msg is None:
        return TrangThaiKetNoi.LOI_DU_LIEU, f"Thời điểm bản tin sai định dạng ISO 8601: {ts_str[:40]!r}"

    if now_dt is None:
        now_dt = datetime.now(UTC)
    elif now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=UTC)

    chenh_lech = (now_dt - dt_msg).total_seconds()
    if chenh_lech > max_delay_seconds:
        return (
            TrangThaiKetNoi.MAT_KET_NOI,
            f"Bản tin bị trễ {chenh_lech:.1f}s (> {max_delay_seconds}s) - nghi mất kết nối",
        )
    if -chenh_lech > LECH_TUONG_LAI_TOI_DA_GIAY:
        return TrangThaiKetNoi.LOI_DU_LIEU, (
            f"Thời điểm bản tin sớm hơn đồng hồ backend {-chenh_lech:.1f}s "
            f"(> {LECH_TUONG_LAI_TOI_DA_GIAY}s) - nghi lệch đồng hồ thiết bị"
        )
    return None, ""


def _doc_thoi_diem(ts_str: str) -> datetime | None:
    """ISO 8601 → datetime có múi giờ (thiếu múi giờ coi là UTC); sai định dạng → None."""
    try:
        dt_msg = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt_msg if dt_msg.tzinfo else dt_msg.replace(tzinfo=UTC)


def tiep_nhan_tin_nhan_mqtt(
    topic: str,
    payload: str | bytes | dict[str, Any],
    now_dt: datetime | None = None,
    max_delay_seconds: float = 300.0,
) -> KetQuaTiepNhanMQTT:
    """
    Hàm xử lý tiếp nhận thông điệp cảm biến từ MQTT.
    """
    # 1. Kiểm tra payload rỗng
    if payload is None or payload == "" or payload == b"":
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=TrangThaiKetNoi.MAT_KET_NOI,
            thong_bao="Payload MQTT rỗng - mất tín hiệu từ thiết bị",
            chi_tiet_loi={"topic": topic, "reason": "empty_payload"},
        )

    # 2. Parse JSON
    data: dict[str, Any]
    if isinstance(payload, dict):
        data = payload.copy()
    elif isinstance(payload, (str, bytes)):
        try:
            raw_str = payload.decode("utf-8") if isinstance(payload, bytes) else payload
            data = json.loads(raw_str)
            if not isinstance(data, dict):
                return KetQuaTiepNhanMQTT(
                    thanh_cong=False,
                    trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
                    thong_bao="Payload MQTT không phải đối tượng JSON hợp lệ",
                    chi_tiet_loi={"topic": topic, "raw": raw_str},
                )
        except Exception as e:
            return KetQuaTiepNhanMQTT(
                thanh_cong=False,
                trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
                thong_bao=f"Lỗi cú pháp JSON: {e}",
                chi_tiet_loi={"topic": topic, "error": str(e)},
            )
    else:
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
            thong_bao="Kiểu dữ liệu payload không được hỗ trợ",
        )

    # 3. Chuẩn hóa tên trường
    data = _chuan_hoa_ten_truong(data)

    # 4. Kiểm tra cờ trạng thái kết nối trực tiếp (Device status telemetry)
    trang_thai_thiet_bi = str(data.get("status", "")).lower()
    co_ket_noi = data.get("connected", True)
    if trang_thai_thiet_bi in {"disconnected", "offline", "lost", "mat_ket_noi"} or co_ket_noi is False:
        # Không đọc được vị trí thì để trống: mqtt_service không gửi cảnh báo ra topic không có vị trí.
        can_ho_info = _vi_tri_trong_payload(data) or _trich_xuat_can_ho_tu_topic(topic) or ""
        noi_thiet_bi = ten_vi_tri(can_ho_info) if can_ho_info else "vị trí chưa rõ"
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=TrangThaiKetNoi.MAT_KET_NOI,
            can_ho=can_ho_info,
            thong_bao=f"Thiết bị ở {noi_thiet_bi} thông báo mất kết nối mạng",
            chi_tiet_loi={"status": trang_thai_thiet_bi, "topic": topic},
        )

    # 5. Xác định mã vị trí: payload trước, topic sau
    can_ho = _vi_tri_trong_payload(data) or _trich_xuat_can_ho_tu_topic(topic) or ""
    if not can_ho:
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
            thong_bao="Thiếu thông tin căn hộ (can_ho) trong cả payload và topic MQTT",
            chi_tiet_loi={"topic": topic, "payload": data},
        )

    # Vị trí ngoài 0-4 không có trong 6 mảng số đo (sensor_data_second.VI_TRI_HOP_LE) nên T1/T2/T3 luôn
    # ra An toàn: bỏ cả bản tin như lỗi dữ liệu để thiết bị khai sai mã được báo lỗi, không im lặng.
    if can_ho not in VI_TRI_HOP_LE:
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
            can_ho=can_ho,
            thong_bao=f"Vị trí '{can_ho[:32]}' không có trong tòa nhà (0 = hành lang chung, 1-4 = căn hộ)",
            chi_tiet_loi={"can_ho": can_ho[:32], "vi_tri_hop_le": list(VI_TRI_HOP_LE)},
        )

    # Đầu dò mất, dưới dải hoặc không hữu hạn chỉ bỏ riêng (= None, không thay bằng 0).
    # Vượt dải trên hữu hạn vẫn xét nguy hiểm với số thật và cờ nghi lỗi phần cứng.

    # 6. Đầu dò mất kết nối: giá trị None/null hoặc thiếu trường
    dau_do_mat = [cot for cot in CAC_COT_CAM_BIEN if data.get(cot) is None]

    # 7. Kiểu số: giá trị không phải số là lỗi định dạng của cả bản tin (firmware/payload) → bỏ cả bản tin
    for cot in CAC_COT_CAM_BIEN:
        if cot in dau_do_mat:
            continue
        try:
            data[cot] = float(data[cot])
        except (ValueError, TypeError):
            return KetQuaTiepNhanMQTT(
                thanh_cong=False,
                trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
                can_ho=can_ho,
                thong_bao=f"Giá trị cảm biến '{cot}' không phải số hợp lệ: {data[cot]}",
                chi_tiet_loi={"cot": cot, "gia_tri": data[cot]},
            )

    # 8. Vượt dải trên vẫn có thể là nguy hiểm thật: giữ số hữu hạn để phát hiện và lưu bằng chứng.
    # Chỉ bỏ đầu dò dưới dải hoặc NaN/Infinity; mọi vượt dải đều giữ cờ nghi lỗi phần cứng.
    gioi_han = _gioi_han_vat_ly()
    ngoai_le = {
        cot: {"gia_tri": data[cot], "gioi_han": (gt_min, gt_max)}
        for cot, (gt_min, gt_max) in gioi_han.items()
        if cot not in dau_do_mat and not gt_min <= data[cot] <= gt_max
    }
    dau_do_loi = [
        cot for cot in CAC_COT_CAM_BIEN
        if cot in dau_do_mat or (cot in ngoai_le and (not math.isfinite(data[cot]) or data[cot] < gioi_han[cot][0]))
    ]
    thong_bao_loi: list[str] = []
    if dau_do_mat:
        thong_bao_loi.append(f"Phát hiện mất kết nối đầu dò cảm biến: {', '.join(dau_do_mat)}")
    if ngoai_le:
        thong_bao_loi.append(
            f"Giá trị cảm biến vượt giới hạn vật lý, nghi lỗi phần cứng / chập cảm biến: {', '.join(ngoai_le)}"
        )
    if ngoai_le:
        trang_thai = TrangThaiKetNoi.NGOAI_LE_PHAN_CUNG
    elif dau_do_mat:
        trang_thai = TrangThaiKetNoi.MAT_KET_NOI
    else:
        trang_thai = TrangThaiKetNoi.BINH_THUONG
    # dau_do_loi: mọi đầu dò bị bỏ; thêm chi tiết giá trị/giới hạn của từng đầu dò ngoài giới hạn.
    chi_tiet_loi = {"dau_do_loi": dau_do_loi, "can_ho": can_ho, **ngoai_le} if dau_do_loi or ngoai_le else {}

    if len(dau_do_loi) == len(CAC_COT_CAM_BIEN):
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=trang_thai,
            can_ho=can_ho,
            thong_bao="; ".join(thong_bao_loi),
            chi_tiet_loi=chi_tiet_loi,
        )

    # 9. Kiểm tra timestamp & Heartbeat Timeout
    if "timestamp" not in data or not data["timestamp"]:
        data["timestamp"] = datetime.now(UTC).isoformat()
    elif _doc_thoi_diem(str(data["timestamp"])) is None:
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
            can_ho=can_ho,
            thong_bao="Thời điểm bản tin sai định dạng ISO 8601",
            chi_tiet_loi={"timestamp": str(data["timestamp"])[:40]},
        )
    else:
        loi, msg = _kiem_tra_thoi_diem(str(data["timestamp"]), now_dt, max_delay_seconds)
        if loi is not None:
            return KetQuaTiepNhanMQTT(
                thanh_cong=False,
                trang_thai=loi,
                can_ho=can_ho,
                thong_bao=msg,
                chi_tiet_loi={
                    "timestamp": data["timestamp"],
                    ("timeout" if loi == TrangThaiKetNoi.MAT_KET_NOI else "lech_dong_ho"): True,
                },
            )

    # 10. Tạo DuLieuCamBien chuẩn hóa; đầu dò lỗi = None
    try:
        obj = DuLieuCamBien(
            timestamp=str(data["timestamp"]),
            can_ho=can_ho,
            **{cot: None if cot in dau_do_loi else data[cot] for cot in CAC_COT_CAM_BIEN},
        )
        return KetQuaTiepNhanMQTT(
            thanh_cong=True,
            trang_thai=trang_thai,
            thong_bao="; ".join(thong_bao_loi) or "Tiếp nhận và chuẩn hóa dữ liệu MQTT thành công",
            can_ho=can_ho,
            sensor_row=obj.model_dump(),
            du_lieu_cam_bien=obj,
            so_do_luu=obj.model_dump(),
            chi_tiet_loi=chi_tiet_loi,
        )
    except Exception as e:
        return KetQuaTiepNhanMQTT(
            thanh_cong=False,
            trang_thai=TrangThaiKetNoi.LOI_DU_LIEU,
            can_ho=can_ho,
            thong_bao=f"Lỗi chuyển đổi Pydantic DuLieuCamBien: {e}",
            chi_tiet_loi={"error": str(e)},
        )
