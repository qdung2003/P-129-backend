"""
src/agents/tools/notification_stub.py
========================================
STUB kênh thông báo - CHƯA có kênh thật (email/SMS/push/Slack...).
Theo yêu cầu BTC: ghi vào file (giả lập gửi thông báo) để nhóm có thể
mở file kiểm tra nội dung cảnh báo đúng/sai khi test, thay vì chỉ in
console (dễ mất khi chạy nhiều lần, khó kiểm tra lại).

Định dạng: JSON Lines (.jsonl) - mỗi dòng 1 object JSON hoàn chỉnh,
dễ đọc lại bằng pandas/json.loads() từng dòng, không cần parse cả file.

KHI NHÓM CÓ KÊNH THẬT: thay thế nội dung hàm gui_thong_bao() bằng gọi
API thật (SendGrid, Twilio, FCM, Slack webhook...), giữ nguyên chữ ký
hàm (nhan_gui, noi_dung, muc_do) để không phải sửa nơi gọi.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

DUONG_DAN_FILE_LOG = Path("logs/thong_bao_da_gui.jsonl")


def gui_thong_bao(nhan_gui: str, noi_dung: str, muc_do: str, can_ho: str) -> dict:
    """
    Ghi 1 bản ghi thông báo vào file JSON Lines.

    Tham số
    -------
    nhan_gui : vd "ky_thuat_bql", "cu_dan_can_ho", "bql_toan_toa_nha"
    noi_dung : nội dung thông báo (văn bản)
    muc_do : tên mức nguy hiểm (vd "TRUNG_BINH", "KHAN_CAP")
    can_ho : căn hộ liên quan

    Trả về
    ------
    dict - chính bản ghi đã ghi, để node gọi hàm này có thể log/kiểm
    tra ngay nếu cần, không phải đọc lại file.
    """
    DUONG_DAN_FILE_LOG.parent.mkdir(parents=True, exist_ok=True)

    ban_ghi = {
        "thoi_diem": datetime.now(UTC).isoformat(),
        "nhan_gui": nhan_gui,
        "can_ho": can_ho,
        "muc_do": muc_do,
        "noi_dung": noi_dung,
        "kenh": "STUB_FILE_LOG",  # đổi thành "email"/"sms"/"slack" khi có kênh thật
    }

    with open(DUONG_DAN_FILE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(ban_ghi, ensure_ascii=False) + "\n")

    log.info("[STUB THÔNG BÁO] -> %s | %s | %s", nhan_gui, muc_do, noi_dung)
    return ban_ghi


def doc_lai_thong_bao_da_gui() -> list[dict]:
    """Đọc lại toàn bộ thông báo đã ghi - dùng trong test để kiểm
    chứng nội dung, hoặc để nhóm xem lại lịch sử cảnh báo thủ công."""
    if not DUONG_DAN_FILE_LOG.exists():
        return []
    with open(DUONG_DAN_FILE_LOG, encoding="utf-8") as f:
        return [json.loads(dong) for dong in f if dong.strip()]


def xoa_het_thong_bao() -> None:
    """Dùng trong test để reset file log giữa các test case."""
    if DUONG_DAN_FILE_LOG.exists():
        DUONG_DAN_FILE_LOG.unlink()
