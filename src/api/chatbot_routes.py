"""POST /api/v1/assistant/chat và /assistant/feedback - chatbot hỏi đáp số liệu cảm biến.

Yêu cầu đăng nhập (cùng token phiên với các API khác). Vai trò và căn hộ lấy từ TOKEN đã kiểm chữ ký,
KHÔNG lấy từ nội dung request. Route /chat cũ (chỉ gọi nội bộ) không bị ảnh hưởng.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from src.api.auth import CurrentUser, require_user
from src.chatbot import audit, service
from src.chatbot.repository import GIO_VN
from src.chatbot.settings import get_chatbot_settings

router = APIRouter()


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2000)


class AssistantChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=40)


class ChatLink(BaseModel):
    path: str
    label: str


class AssistantChatResponse(BaseModel):
    answer: str
    refused: bool = False
    # Bản ghi mới nhất (giờ Việt Nam, 'YYYY-MM-DD HH:MM:SS') mà câu trả lời dựa vào; None nếu không có.
    data_as_of: str | None = None
    # Mã lượt hỏi (16 hex) để gắn phản hồi 👍/👎 và tra audit.
    request_id: str = ""
    # True nếu code đã tự thêm cảnh báo "bản ghi mới nhất đã cũ".
    stale: bool = False
    # Nút mở trang xem tiếp (vd BQL hỏi về sự cố -> "Mở Lịch sử sự cố"); None nếu không có.
    link: ChatLink | None = None


class FeedbackRequest(BaseModel):
    request_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    rating: Literal["up", "down"]


# Giới hạn tần suất theo tài khoản, trong bộ nhớ (đúng cho 1 process, như _session_locks ở routes.py).
_lan_goi: dict[str, deque[float]] = defaultdict(deque)
_dem_ngay: dict[str, tuple[str, int]] = {}


def _kiem_tra_tan_suat(khoa: str, gioi_han: int) -> None:
    now = time.monotonic()
    hang = _lan_goi[khoa]
    while hang and now - hang[0] > 60:
        hang.popleft()
    if len(hang) >= gioi_han:
        cho = int(60 - (now - hang[0])) + 1
        raise HTTPException(429, detail="chatbot_rate_limited", headers={"Retry-After": str(cho)})
    hang.append(now)


def _kiem_tra_gioi_han_ngay(username: str) -> None:
    """Trần số lượt hỏi mỗi ngày (giờ Việt Nam) cho mỗi tài khoản: chống đốt chi phí OpenAI."""
    hom_nay = datetime.now(GIO_VN).date().isoformat()
    ngay, dem = _dem_ngay.get(username, (hom_nay, 0))
    if ngay != hom_nay:
        dem = 0
    if dem >= get_chatbot_settings().chatbot_daily_limit_per_user:
        raise HTTPException(429, detail="chatbot_daily_limit")
    _dem_ngay[username] = (hom_nay, dem + 1)


@router.post("/assistant/chat", response_model=AssistantChatResponse)
async def assistant_chat(
    body: AssistantChatRequest,
    response: Response,
    user: Annotated[CurrentUser, Depends(require_user)],
) -> AssistantChatResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_chatbot_settings()
    message = body.message.strip()
    if not message:
        raise HTTPException(422, detail="message_empty")
    if len(message) > cfg.chatbot_max_message_chars:
        raise HTTPException(422, detail=f"message_too_long_max_{cfg.chatbot_max_message_chars}")
    _kiem_tra_tan_suat(user.username, cfg.chatbot_rate_limit_per_minute)
    _kiem_tra_gioi_han_ngay(user.username)

    try:
        kq = await service.tra_loi(user, message, [service.LuotHoiThoai(t.role, t.content) for t in body.history])
    except service.ChatbotKhongSanSangError as exc:
        raise HTTPException(503, detail="chatbot_unavailable") from exc
    return AssistantChatResponse(
        answer=kq.answer, refused=kq.refused, data_as_of=kq.data_as_of, request_id=kq.request_id, stale=kq.stale,
        link=ChatLink(**kq.link) if kq.link else None,
    )


@router.post("/assistant/feedback", status_code=204)
async def assistant_feedback(
    body: FeedbackRequest, user: Annotated[CurrentUser, Depends(require_user)]
) -> Response:
    """Ghi nhận người dùng đánh giá một câu trả lời (👍/👎). Chỉ ghi vào audit, không lưu nội dung."""
    _kiem_tra_tan_suat("fb:" + user.username, 30)
    audit.ghi("feedback", request_id=body.request_id, rating=body.rating, user=user.username, role=user.role,
              apartment=user.apartment)
    return Response(status_code=204)
