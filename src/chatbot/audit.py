"""Nhật ký kiểm toán của chatbot: mỗi lượt hỏi và mỗi phản hồi của người dùng là MỘT dòng JSON.

Quyền riêng tư: KHÔNG ghi nội dung câu hỏi/câu trả lời. Chỉ ghi băm HMAC của câu hỏi (để đối chiếu khi
điều tra, không để đọc lại), độ dài, công cụ đã gọi (kèm tham số đã rút gọn), mã kết luận của từng lớp
guardrail, phiên bản prompt/model. Ghi ra stdout (Render giữ log theo gói của bạn) và, nếu đặt
CHATBOT_AUDIT_FILE, ra file .jsonl. Chưa chống sửa (chưa băm chuỗi): xem README mục hạn chế.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from src.chatbot.repository import GIO_VN
from src.chatbot.settings import get_chatbot_settings
from src.config import get_settings

GUARDRAIL_VERSION = "v3.0"

_log = logging.getLogger("ai20k.chatbot.audit")
if not _log.handlers:  # main.py của dự án không cấu hình logging; không có handler thì INFO bị nuốt
    _h = logging.StreamHandler(sys.stdout)
    _h.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.INFO)
    _log.propagate = False

_file_lock = threading.Lock()


def bam_cau_hoi(text: str) -> str:
    """HMAC-SHA256 rút gọn 16 hex: để đối chiếu cùng một câu hỏi, không dùng để khôi phục nội dung."""
    khoa = (getattr(get_settings(), "supabase_service_role_key", "") or "chatbot-audit").encode()
    return hmac.new(khoa, ("chatbot-audit:" + text).encode(), hashlib.sha256).hexdigest()[:16]


def rut_gon_tham_so(args: dict[str, Any]) -> dict[str, str]:
    """Chỉ giữ tham số không nhạy cảm của công cụ, cắt ngắn."""
    cho_phep = ("location", "bucket", "start", "end", "start_date", "end_date")
    return {k: str(args[k])[:32] for k in cho_phep if k in args}


def ghi(loai: str, **truong: Any) -> None:
    ban_ghi = {"ts": datetime.now(GIO_VN).isoformat(timespec="seconds"), "type": loai, **truong}
    dong = json.dumps(ban_ghi, ensure_ascii=False, separators=(",", ":"), default=str)
    _log.info(dong)
    duong_dan = get_chatbot_settings().chatbot_audit_file.strip()
    if duong_dan:
        try:
            with _file_lock:
                p = Path(duong_dan)
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("a", encoding="utf-8") as f:
                    f.write(dong + "\n")
        except OSError as exc:  # audit lỗi không được làm hỏng câu trả lời, nhưng phải để lại dấu vết
            logging.getLogger("ai20k.chatbot").error("không ghi được audit file: %s", exc)
