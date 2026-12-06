"""Số đo gần nhất của từng vị trí, giữ trong RAM để dashboard xem trực tiếp.

Luồng MQTT (mqtt_service) chỉ ghi DB theo khung tròn 20 phút (sensor_data_second), nên
incident_store.latest_telemetry đọc ở đây trước; vị trí chưa có số đo trong RAM (vd. backend
không bật MQTT) mới đọc sensor_data_second trên Supabase (sensor_data_second.doc_so_do_gan_nhat).

Dòng trả về: id, can_ho, thoi_gian, nhiet_do, khoi, gas, nuoc (cùng dạng với bản đọc từ DB).
Mất khi restart — đây chỉ là cửa sổ xem trực tiếp, không phải nơi lưu.
"""

from __future__ import annotations

import itertools
import threading
from collections import deque
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.models.schemas import DuLieuCamBien, KetQuaRule

# Mỗi vị trí: 200 bản tin ≈ 3 phút ở nhịp 1 giây của simulator — đủ cho biểu đồ ngắn hạn.
SO_DONG_TOI_DA = 200

_lock = threading.Lock()  # paho ghi từ thread MQTT, route đọc từ event loop
_theo_vi_tri: dict[str, deque[dict[str, Any]]] = {}
_dem_id = itertools.count(1)


def them(row: DuLieuCamBien, ket_qua_rule: KetQuaRule | None = None) -> None:
    with _lock:
        dong = {
            "id": next(_dem_id),
            "can_ho": row.can_ho,
            "thoi_gian": row.timestamp,
            "nhiet_do": row.nhiet_do_C,
            "khoi": row.khoi_ppm,
            "gas": row.gas_pct_lel,
            "nuoc": row.muc_nuoc_cm,
        }
        if ket_qua_rule is not None:
            dong["ket_qua_rule"] = ket_qua_rule.model_dump()
        _theo_vi_tri.setdefault(row.can_ho, deque(maxlen=SO_DONG_TOI_DA)).append(dong)


def moi_nhat(can_ho: str | None, limit: int, *, prefix: str | None = None) -> list[dict[str, Any]]:
    """Mới nhất trước (như order=id.desc). can_ho có giá trị → `limit` bản tin mới nhất của vị trí
    đó; None → bản tin mới nhất của MỖI vị trí (lọc theo prefix), giống
    sensor_data_second.doc_so_do_gan_nhat. Không gộp chung rồi cắt `limit`: vị trí vừa mất kết
    nối sẽ bị các vị trí khác đẩy ra khỏi danh sách thay vì hiện số đo cũ."""
    with _lock:
        if can_ho:
            dong = list(_theo_vi_tri.get(can_ho, ()))
        else:
            dong = [
                hang[-1] for vi_tri, hang in _theo_vi_tri.items() if hang and (not prefix or vi_tri.startswith(prefix))
            ]
    dong.sort(key=lambda d: d["id"], reverse=True)
    return [dict(d) for d in dong[:limit]]


def xoa_het() -> None:
    with _lock:
        _theo_vi_tri.clear()
