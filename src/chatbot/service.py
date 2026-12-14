"""Điều phối hội thoại: LLM + công cụ chỉ-đọc + bộ lọc bảo mật + đối chiếu số liệu + audit."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from src.api.auth import CurrentUser
from src.chatbot import audit, grounding, policy, repository
from src.chatbot.policy import LoiDauVaoError, SaiQuyenError
from src.chatbot.prompts import PROMPT_VERSION, build_system_prompt
from src.chatbot.repository import GIO_VN
from src.chatbot.settings import get_chatbot_settings
from src.chatbot.tools import TOOL_SPECS, ToolRunner, bay_gio, repo_mo_ta_loi
from src.config import get_settings

log = logging.getLogger("ai20k.chatbot")

_semaphore: asyncio.Semaphore | None = None
_da_kiem_tra_quyen = False


class ChatbotKhongSanSangError(Exception):
    """Chưa cấu hình (thiếu OPENAI_API_KEY / DB) hoặc đang tắt."""


@dataclass(frozen=True)
class LuotHoiThoai:
    role: str  # "user" | "assistant"
    content: str


@dataclass(frozen=True)
class KetQuaChat:
    answer: str
    refused: bool
    data_as_of: str | None
    request_id: str = ""
    stale: bool = False
    verdict: str = "ok"
    link: dict[str, str] | None = None  # {"path", "label"}: nút mở trang xem tiếp (vd Lịch sử sự cố)


@dataclass(frozen=True)
class _Ket:
    answer: str
    refused: bool
    verdict: str
    retried: bool = False
    huong_dan: policy.HuongDan | None = None


def _tao_llm():
    """Tách ra để test thay bằng LLM giả. Dùng cùng bộ định tuyến model của dự án (src/services/llm.py)."""
    from src.services.llm import get_llm

    return get_llm("generate").bind_tools(TOOL_SPECS)


def _noi_dung_text(msg: AIMessage) -> str:
    c = msg.content
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)
    return str(c)


def _dung_tin_nhan(
    user: CurrentUser, message: str, history: list[LuotHoiThoai], now_str: str
) -> tuple[list[BaseMessage], int]:
    """Trả (danh sách tin nhắn, số lượt lịch sử bị loại).

    Lịch sử do trình duyệt gửi nên KHÔNG đáng tin (kể cả lượt 'assistant' có thể bị giả): chỉ nhận user/assistant,
    chuẩn hoá ký tự, cắt ngắn, giới hạn số lượt, và loại mọi lượt chạm bộ lọc đầu vào hoặc đầu ra.
    """
    cfg = get_chatbot_settings()
    msgs: list[BaseMessage] = [SystemMessage(content=build_system_prompt(user.role, user.apartment, now_str))]
    gan_day = [h for h in history if h.role in ("user", "assistant") and h.content.strip()]
    gan_day = [] if cfg.chatbot_max_history_turns == 0 else gan_day[-cfg.chatbot_max_history_turns * 2 :]
    loai = 0
    for h in gan_day:
        text = policy.chuan_hoa_van_ban(h.content)[:1000]
        if not text or policy.kiem_tra_dau_vao(text) or policy.loc_dau_ra(text).ma != "ok":
            loai += 1
            continue
        msgs.append(HumanMessage(content=text) if h.role == "user" else AIMessage(content=text))
    msgs.append(HumanMessage(content=message))
    return msgs, loai


async def _canh_bao_quyen_db_mot_lan(user: CurrentUser) -> None:
    """Một lần mỗi process: cảnh báo nếu tài khoản DB của chatbot có quyền dư (không chặn câu trả lời)."""
    global _da_kiem_tra_quyen
    if _da_kiem_tra_quyen or not get_chatbot_settings().chatbot_check_db_privileges:
        return
    _da_kiem_tra_quyen = True
    try:
        kq = await asyncio.to_thread(repository.kiem_tra_quyen)
    except Exception as exc:
        log.warning("không kiểm tra được quyền tài khoản DB của chatbot: %s", repo_mo_ta_loi(exc))
        return
    if not kq["dat_chuan"]:
        log.warning(
            "TÀI KHOẢN DB CỦA CHATBOT CÓ QUYỀN DƯ (user=%s superuser=%s bypass_rls=%s ghi_duoc=%d bang, doc_thua=%d bang). "
            "Chạy src/sql/chatbot_readonly.sql và đặt CHATBOT_DB_USER/CHATBOT_DB_PASSWORD.",
            kq["user"], kq["la_superuser"], kq["bypass_rls"], len(kq["ghi_duoc"]), len(kq["doc_thua"]),
        )
        audit.ghi("db_privilege_warning", db_user=kq["user"], superuser=kq["la_superuser"], bypass_rls=kq["bypass_rls"],
                  writable_tables=len(kq["ghi_duoc"]), extra_readable_tables=len(kq["doc_thua"]))


def _ghi_audit(request_id: str, user: CurrentUser, message: str, n_history: int, dropped: int, runner: ToolRunner | None,
               verdict: str, refused: bool, stale: bool, retried: bool, data_as_of: str | None, t0: float,
               khan_cap: bool = False) -> None:
    audit.ghi(
        "chat", request_id=request_id, user=user.username, role=user.role, apartment=user.apartment,
        q_hash=audit.bam_cau_hoi(message), q_len=len(message), history_turns=n_history, history_dropped=dropped,
        tools=runner.tool_calls_audit if runner else [], verdict=verdict, refused=refused, stale=stale,
        retried=retried, data_as_of=data_as_of, latest_source=(runner.latest_nguon if runner and runner.latest_as_of else None),
        emergency=khan_cap, model=get_settings().model_generate,
        prompt_version=PROMPT_VERSION, guardrail_version=audit.GUARDRAIL_VERSION,
        ms=int((time.monotonic() - t0) * 1000),
    )


async def tra_loi(user: CurrentUser, message: str, history: list[LuotHoiThoai]) -> KetQuaChat:
    """Trả lời một tin nhắn. Không bao giờ ném SaiQuyenError / lỗi nội bộ ra ngoài (trừ ChatbotKhongSanSangError)."""
    cfg = get_chatbot_settings()
    t0 = time.monotonic()
    request_id = secrets.token_hex(8)
    message = policy.chuan_hoa_van_ban(message)

    if not cfg.chatbot_enabled:
        _ghi_audit(request_id, user, message, len(history), 0, None, "unavailable", False, False, False, None, t0)
        raise ChatbotKhongSanSangError("chatbot_disabled")

    # Lớp 1: chặn yêu cầu cấm trước khi tốn token LLM
    chan = policy.kiem_tra_dau_vao(message)
    if chan:
        _ghi_audit(request_id, user, message, len(history), 0, None, "prefilter", True, False, False, None, t0)
        return KetQuaChat(chan, True, None, request_id, False, "prefilter")

    # Câu hỏi THUẦN về sự cố: không phải "ngoài phạm vi", chỉ sang trang xem (tuỳ vai trò). Không tốn token LLM.
    if policy.chi_hoi_ve_su_co(message):
        hd = policy.mau_su_co(user.role)
        _ghi_audit(request_id, user, message, len(history), 0, None, "incident_redirect", False, False, False, None, t0)
        return KetQuaChat(hd.text, False, None, request_id, False, "incident_redirect", {"path": hd.path, "label": hd.label})

    if not get_settings().openai_api_key.strip() or not get_settings().db_host.strip():
        _ghi_audit(request_id, user, message, len(history), 0, None, "unavailable", False, False, False, None, t0)
        raise ChatbotKhongSanSangError("chatbot_not_configured")

    await _canh_bao_quyen_db_mot_lan(user)

    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(cfg.chatbot_max_concurrency)

    runner = ToolRunner(user.role, user.apartment)
    now_str = bay_gio().strftime("%Y-%m-%d %H:%M (%A)")
    dropped_box = [0]

    khan_cap = policy.phat_hien_khan_cap(message)

    def ket_thuc(answer: str, refused: bool, verdict: str, retried: bool = False, stale: bool = False,
                 data_as_of: str | None = None, link: dict[str, str] | None = None) -> KetQuaChat:
        _ghi_audit(request_id, user, message, len(history), dropped_box[0], runner, verdict, refused, stale, retried,
                   data_as_of, t0, khan_cap)
        return KetQuaChat(answer, refused, data_as_of, request_id, stale, verdict, link)

    try:
        async with _semaphore:
            ket = await asyncio.wait_for(
                _vong_lap(runner, user, message, history, now_str, dropped_box), timeout=cfg.chatbot_overall_timeout_s
            )
    except SaiQuyenError:
        log.warning("chatbot user=%s role=%s vượt quyền xem dữ liệu", user.username, user.role)
        return ket_thuc(policy.TEMPLATE_SAI_QUYEN, True, "sai_quyen")
    except TimeoutError:
        log.error("chatbot user=%s quá thời gian", user.username)
        return ket_thuc(policy.TEMPLATE_LOI_HE_THONG, False, "timeout")
    except LoiDauVaoError as exc:  # cấu hình tài khoản sai (vd cư dân chưa có căn hộ hợp lệ)
        return ket_thuc(f"Xin lỗi, {exc}. Vui lòng liên hệ BQL.", False, "account_config")
    except Exception as exc:
        log.error("chatbot user=%s lỗi: %s: %s", user.username, type(exc).__name__, str(exc)[:200])
        return ket_thuc(policy.TEMPLATE_LOI_HE_THONG, False, "error")

    answer, stale, link = ket.answer, False, None
    # Cảnh báo số đo cũ do CODE thêm (không phụ thuộc LLM), đặt ĐẦU câu trả lời để không bị bỏ sót.
    if ket.verdict == "ok" and runner.latest_as_of:
        try:
            tuoi = bay_gio() - datetime.strptime(runner.latest_as_of, "%Y-%m-%d %H:%M:%S").replace(tzinfo=GIO_VN)
            phut = int(tuoi.total_seconds() // 60)
            if phut > cfg.chatbot_stale_minutes:
                note = policy.ghi_chu_du_lieu_cu(phut, user.role, runner.latest_nguon)
                answer, stale = f"{note}\n\n{answer}", True
        except ValueError:
            pass
    # Câu hỏi sự cố: LLM báo [[REFUSE:INCIDENT]] (ket.huong_dan) hoặc hỏi lẫn số liệu + sự cố -> luôn kèm chỉ dẫn xem trang.
    huong_dan = ket.huong_dan
    if huong_dan is None and ket.verdict == "ok" and policy.hoi_ve_su_co(message):
        huong_dan = policy.mau_su_co(user.role)
        answer = f"{answer}\n\n{huong_dan.text}"
    if huong_dan is not None:
        link = {"path": huong_dan.path, "label": huong_dan.label}
    # Tình huống khẩn cấp: nhắc an toàn bằng code, bất kể LLM nói gì.
    if khan_cap:
        answer = f"{policy.dong_an_toan(user.role)}\n\n{answer}"
    data_as_of = runner.data_as_of if ket.verdict in ("ok", "incident") else None
    return ket_thuc(answer, ket.refused, ket.verdict, ket.retried, stale, data_as_of, link)


async def _vong_lap(
    runner: ToolRunner, user: CurrentUser, message: str, history: list[LuotHoiThoai], now_str: str, dropped_box: list[int]
) -> _Ket:
    cfg = get_chatbot_settings()
    llm = _tao_llm()
    msgs, dropped_box[0] = _dung_tin_nhan(user, message, history, now_str)
    retried = False

    for _ in range(cfg.chatbot_max_tool_rounds + 2):  # +1 lượt trả lời cuối, +1 lượt viết lại khi đối chiếu số lỗi
        ai: AIMessage = await llm.ainvoke(msgs)
        calls: list[dict[str, Any]] = list(getattr(ai, "tool_calls", None) or [])
        if not calls:
            loc = policy.loc_dau_ra(_noi_dung_text(ai), user.role)
            if loc.ma != "ok":
                return _Ket(loc.text, loc.refused, loc.ma, retried, loc.link)
            if cfg.chatbot_grounding_enabled:
                bad = grounding.so_khong_co_can_cu(loc.text, runner.tool_outputs, message, now_str)
                if bad:
                    if not retried:
                        retried = True
                        msgs.append(ai)
                        msgs.append(HumanMessage(content=(
                            "[Kiểm tra hệ thống] Các số sau không có trong kết quả công cụ của lượt này: "
                            f"{', '.join(bad)}. Hãy gọi công cụ nếu cần và chỉ dùng số có trong kết quả "
                            "(không tự tính toán). Viết lại câu trả lời."
                        )))
                        continue
                    return _Ket(policy.TEMPLATE_KHONG_XAC_THUC, False, "grounding_fail", retried)
            return _Ket(loc.text, False, "ok", retried)

        msgs.append(ai)
        for call in calls:
            noi_dung = await runner.run(str(call.get("name", "")), call.get("args") or {})
            msgs.append(ToolMessage(content=noi_dung, tool_call_id=str(call.get("id", ""))))

    return _Ket(policy.TEMPLATE_KHONG_TONG_HOP, False, "no_final", retried)
