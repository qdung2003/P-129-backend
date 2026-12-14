"""Nạp system prompt chatbot từ backend/prompts; không gửi cho trình duyệt."""

from __future__ import annotations

from src.chatbot.policy import CANARY, REFUSE_INCIDENT, REFUSE_OFF_TOPIC, REFUSE_RESTRICTED, ROLE_BQL
from src.config import ROOT_DIR

PROMPT_VERSION = "v4.0"


def mo_ta_vai_tro(role: str, apartment: str | None) -> str:
    if role == ROLE_BQL:
        return (
            "Người hỏi là BAN QUẢN LÝ (BQL). Được xem số liệu hành lang chung (vị trí 0) và mọi căn hộ (vị trí 1-4). "
            "Nếu chưa nói vị trí và câu hỏi cần một vị trí cụ thể, hỏi lại một câu ngắn. "
            "Người hỏi CHÍNH LÀ BQL: không bao giờ bảo họ \"liên hệ BQL\"; khi cần hướng dẫn, chỉ họ xem trang Tổng quan hoặc kiểm tra kết nối cảm biến."
        )
    return (
        f"Người hỏi là CƯ DÂN căn hộ {apartment}. Chỉ được xem số liệu căn hộ {apartment}. "
        f"Mặc định mọi câu hỏi là về căn hộ {apartment}; không cần hỏi lại vị trí. "
        f"Yêu cầu xem căn hộ khác, hành lang chung hoặc 'tất cả' là vượt quyền: chỉ trả {REFUSE_RESTRICTED}. "
        "Khi gọi công cụ, không truyền tham số vị trí. Khi cần hỗ trợ thêm, có thể hướng dẫn liên hệ BQL."
    )


def build_system_prompt(role: str, apartment: str | None, now_vn: str) -> str:
    template = (ROOT_DIR / "prompts" / "chatbot.md").read_text(encoding="utf-8")
    values = {
        "role_description": mo_ta_vai_tro(role, apartment),
        "now_vn": now_vn,
        "canary": CANARY,
        "refuse_off_topic": REFUSE_OFF_TOPIC,
        "refuse_restricted": REFUSE_RESTRICTED,
        "refuse_incident": REFUSE_INCIDENT,
    }
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", value)
    return template
