"""Số đo MỚI NHẤT của chatbot, ĐỒNG BỘ với trang Tổng quan (Dashboard).

Dashboard (incident_store.latest_telemetry) lấy số đo theo thứ tự:
    1. RAM  (so_do_gan_nhat): bản tin vừa nhận từ cảm biến/simulator, cập nhật theo giây;
    2. DB   (sensor_data_second): chỉ khi vị trí đó chưa có số đo trong RAM (vd backend vừa khởi động).
Bảng sensor_data_second chỉ được ghi ở các mốc tròn :00/:20/:40 nên trễ 20-40 phút, và dừng hẳn khi backend
tắt/ngủ. Chatbot chỉ đọc bảng này nên từng trả số của 22:55 hôm trước trong khi Tổng quan hiện số đang chạy.

Module này dùng CÙNG thứ tự trên cho từng vị trí và tôn trọng cờ `telemetry_mqtt_only` như Dashboard
(bật cờ thì không đọc DB). Phần RAM chỉ-đọc (so_do_gan_nhat.moi_nhat), phần DB vẫn đi qua repository.py
(tài khoản chỉ-đọc, bảng được phép). Kết quả gắn `nguon`:
    "truc_tiep" = số đo trong RAM (giống Tổng quan);  "da_luu" = bản ghi đã lưu trong DB (có thể cũ).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from src.chatbot import repository as repo
from src.chatbot.settings import get_chatbot_settings
from src.config import get_settings
from src.services import so_do_gan_nhat

log = logging.getLogger("ai20k.chatbot")


def _doc_gio(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _so(value: Any) -> float | None:
    return repo._so(value) if value is not None else None


def _tu_ram(i: int, dong: dict[str, Any]) -> dict[str, Any]:
    luc = _doc_gio(dong.get("thoi_gian"))
    return {
        "vi_tri": str(i),
        "ten_vi_tri": repo._ten_vi_tri(i),
        "co_du_lieu": True,
        "nguon": "truc_tiep",
        "ghi_nhan_luc": repo._gio_vn(luc) if luc else None,
        "nhiet_do_C": _so(dong.get("nhiet_do")),
        "khoi_ppm": _so(dong.get("khoi")),
        "gas_pct_LEL": _so(dong.get("gas")),
        "muc_nuoc_cm": _so(dong.get("nuoc")),
    }


def _doc_ram(i: int) -> dict[str, Any] | None:
    dong = so_do_gan_nhat.moi_nhat(str(i), 1)
    if not dong:
        return None
    item = _tu_ram(i, dong[0])
    return item if item["ghi_nhan_luc"] else None  # bản tin RAM có thời điểm hỏng: coi như chưa có


def doc_moi_nhat_dong_bo(ids: list[int]) -> list[dict[str, Any]]:
    """Số đo mới nhất của từng vị trí trong `ids`, cùng nguồn và cùng thứ tự ưu tiên với Tổng quan."""
    if not get_chatbot_settings().chatbot_live_enabled:  # công tắc quay về hành vi cũ (chỉ đọc DB)
        rows = repo.doc_moi_nhat(ids)
        for r in rows:
            r["nguon"] = "da_luu"
        return rows

    ket_qua: dict[int, dict[str, Any]] = {}
    thieu: list[int] = []
    for i in ids:
        item = _doc_ram(i)
        if item:
            ket_qua[i] = item
        else:
            thieu.append(i)

    if thieu:
        if getattr(get_settings(), "telemetry_mqtt_only", False):
            # Giống Dashboard khi bật telemetry_mqtt_only: không đọc DB.
            for i in thieu:
                ket_qua[i] = {"vi_tri": str(i), "ten_vi_tri": repo._ten_vi_tri(i), "co_du_lieu": False,
                              "ghi_chu": "Chưa nhận được số đo trực tiếp nào"}
        else:
            ghi_chu_thieu = "Chưa có số đo trực tiếp và không có bản ghi đã lưu"
            try:
                for r in repo.doc_moi_nhat(thieu):
                    r["nguon"] = "da_luu"
                    ket_qua[int(r["vi_tri"])] = r
            except Exception as exc:
                if not ket_qua:
                    raise  # không có gì để trả: để công cụ báo lỗi chung
                log.warning("chatbot: không đọc được bản ghi đã lưu cho %s: %s", thieu, type(exc).__name__)
                ghi_chu_thieu = "Chưa có số đo trực tiếp và không đọc được bản ghi đã lưu"
            for i in thieu:
                if i not in ket_qua:
                    ket_qua[i] = {
                        "vi_tri": str(i),
                        "ten_vi_tri": repo._ten_vi_tri(i),
                        "co_du_lieu": False,
                        "ghi_chu": ghi_chu_thieu,
                    }
    return [ket_qua[i] for i in ids]


def moi_nhat_truc_tiep(ids: list[int]) -> dict[int, str | None]:
    """Thời điểm số đo trực tiếp (RAM) mới nhất của từng vị trí, giờ VN; None nếu RAM chưa có."""
    out: dict[int, str | None] = {}
    for i in ids:
        item = _doc_ram(i)
        out[i] = item["ghi_nhan_luc"] if item else None
    return out
