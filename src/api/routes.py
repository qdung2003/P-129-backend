"""API routes v2 — truyền thread_id cho checkpointer để HITL resume hoạt động.

Vì sao đổi: graph v2 compile với MemorySaver — invoke bắt buộc có
`config={"configurable": {"thread_id": ...}}`. Client giữ session_id,
gửi lại kèm Command(resume=...) khi user duyệt/từ chối hành động rủi ro.
"""

import asyncio
import logging
import weakref
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.concurrency import run_in_threadpool
from langgraph.types import Command
from pydantic import BaseModel, Field, ValidationError

from src.agents.graph import agent
from src.api.auth import (
    ROLE_BQL,
    CurrentUser,
    require_bql,
    require_internal_call,
    require_user,
    scope_apartment,
    scope_incident_positions,
)
from src.config import get_settings
from src.models.incidents import (
    DecisionResponse,
    DongYRequest,
    IncidentHistoryItem,
    IncidentHistoryResponse,
    IncidentListResponse,
    IncidentResponse,
    RejectRequest,
)
from src.models.schemas import ChatRequest, ChatResponse
from src.services import incident_pipeline, incident_store, lich_su_so_do
from src.services.incident_store import SupabaseStoreError
from src.services.sensor_data_second import VI_TRI_HOP_LE

logger = logging.getLogger("ai20k.api")

router = APIRouter()


def _config(session_id: str) -> dict:
    return {"configurable": {"thread_id": session_id}}


def _to_chat_response(result: dict, session_id: str) -> ChatResponse:
    # Cả /chat lẫn /chat/resume đều có thể dừng ở interrupt (vd agent muốn gửi email thứ 2)
    if "__interrupt__" in result:
        interrupts = result["__interrupt__"]
        payload = getattr(interrupts[0], "value", interrupts[0])
        return ChatResponse(
            response=f"[CẦN PHÊ DUYỆT] {payload}. POST /chat/resume với resume='approve' hoặc 'reject'.",
            analysis="HITL interrupt",
            session_id=session_id,
        )
    trace = result.get("tool_trace", [])
    analysis = "; ".join(f"{t['tool']}({t['args']}) -> {str(t['output'])[:60]}" for t in trace)
    return ChatResponse(response=result.get("response", ""), analysis=analysis, session_id=session_id)


_INTERNAL_ERROR = "Agent gặp lỗi nội bộ — xem log server."


async def _pending_interrupt(config: dict) -> object | None:
    """Payload của hành động đang chờ duyệt trong session, hoặc None nếu không có."""
    snapshot = await agent.aget_state(config)
    if not snapshot.interrupts:
        return None
    return getattr(snapshot.interrupts[0], "value", snapshot.interrupts[0])


# Một lock mỗi session: "kiểm tra pending" + "chạy graph" phải nguyên tử. Không có
# lock, N request duyệt đồng thời đều thấy pending → tool rủi ro chạy N lần (đã
# tái hiện: 5 approve song song → send_email chạy 5 lần; PRD = 5 lệnh đóng van).
# WeakValueDictionary: lock tự giải phóng khi không request nào giữ → không phình RAM.
# Giới hạn: chỉ đúng trong 1 process. Chạy nhiều worker cần lock ở DB (cùng lúc với
# việc thay MemorySaver bằng checkpointer bền vững).
_session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def _session_lock(session_id: str) -> asyncio.Lock:
    lock = _session_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_locks[session_id] = lock
    return lock


# Chat agent và duyệt hành động của chat không có tài khoản/vai trò, mỗi lượt gọi tốn tới 8 lần gọi
# LLM, frontend cũng không dùng → chỉ nhận lượt gọi trong project (cùng máy backend), xem
# require_internal_call.
@router.post("/chat", response_model=ChatResponse, dependencies=[Depends(require_internal_call)])
async def chat(request: ChatRequest) -> ChatResponse:
    """Chat với AI agent. Nếu agent đang chờ human review, response chứa hướng dẫn resume."""
    config = _config(request.session_id)
    async with _session_lock(request.session_id):
        # Tin nhắn mới khi đang chờ duyệt sẽ khiến graph bỏ âm thầm hành động rủi ro
        # (không ai duyệt/từ chối, không log) → bắt client xử lý pending trước.
        pending = await _pending_interrupt(config)
        if pending is not None:
            logger.warning("REJECTED /chat session=%s — còn hành động chờ duyệt", request.session_id)
            raise HTTPException(
                status_code=409,
                detail=f"Session đang chờ phê duyệt: {pending}. Gọi POST /chat/resume trước.",
            )
        try:
            result = await agent.ainvoke({"query": request.message}, config=config)
            return _to_chat_response(result, request.session_id)
        except Exception as exc:
            # Log đầy đủ phía server; client chỉ nhận thông báo chung (không lộ prompt/lỗi nội bộ).
            logger.exception("FAILED /chat session=%s", request.session_id)
            raise HTTPException(status_code=500, detail=_INTERNAL_ERROR) from exc


class ResumeRequest(BaseModel):
    session_id: str  # bắt buộc — lấy từ ChatResponse.session_id của /chat
    resume: Literal["approve", "reject"]  # sai giá trị → 422, không vào tới graph


@router.post("/chat/resume", response_model=ChatResponse, dependencies=[Depends(require_internal_call)])
async def chat_resume(request: ResumeRequest) -> ChatResponse:
    """Resume sau HITL interrupt — phê duyệt hoặc từ chối hành động rủi ro."""
    config = _config(request.session_id)
    async with _session_lock(request.session_id):
        # Không có interrupt mà vẫn resume → LangGraph chạy lại graph từ đầu với query
        # rỗng (gọi LLM vô nghĩa). Session lạ / đã duyệt rồi / request song song tới
        # sau → 409.
        if await _pending_interrupt(config) is None:
            raise HTTPException(status_code=409, detail="Không có hành động nào đang chờ phê duyệt cho session này.")
        try:
            result = await agent.ainvoke(Command(resume=request.resume), config=config)
            return _to_chat_response(result, request.session_id)
        except Exception as exc:
            logger.exception("FAILED /chat/resume session=%s", request.session_id)
            raise HTTPException(status_code=500, detail=_INTERNAL_ERROR) from exc


@router.get("/status")
async def agent_status():
    """Kiểm tra trạng thái agent."""
    settings = get_settings()
    has_key = bool(settings.openai_api_key.strip())
    return {
        "status": "ready",
        "agent": "LangGraph Agent v2.0",
        "llm_mode": "configured" if has_key else "offline",
        "incident_analysis_llm": settings.incident_analysis_llm and has_key,
    }


def _store_error(exc: SupabaseStoreError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


# ============================================================
# TELEMETRY SUPABASE — cần đăng nhập; cư dân chỉ đọc căn của mình
# ============================================================


@router.get("/telemetry/moi_nhat")
async def lay_telemetry_moi_nhat(
    user: Annotated[CurrentUser, Depends(require_user)],
    can_ho: str | None = Query(default=None, min_length=1, max_length=32),
    limit: int = Query(default=1, ge=1, le=200),
):
    """Đọc số đo gần nhất của vị trí đã chọn (BQL không chọn → căn hộ 1)."""
    apartment = scope_apartment(user, can_ho) or "1"
    try:
        rows = await incident_store.latest_telemetry(apartment, limit)
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    return {"thoi_gian_cap_nhat": datetime.now(UTC), "du_lieu": rows}


@router.get("/telemetry/lich_su")
async def doc_lich_su_so_do(
    _nguoi_xem: Annotated[str, Depends(require_bql)],
    can_ho: str = Query(min_length=1, max_length=32),
    khoang: Literal["1h", "24h", "7d"] = "1h",
):
    """Lịch sử số đo của một vị trí (chỉ BQL): 1h từng số đo, 24h mỗi phút, 7d mỗi 10 phút.

    Dòng gộp là giá trị cao nhất trong mốc (services/lich_su_so_do.py). DB lỗi → chỉ phần còn
    trong bộ nhớ backend, kèm chi_trong_bo_nho = true.
    """
    vi_tri = can_ho.strip()
    if vi_tri not in VI_TRI_HOP_LE:
        raise HTTPException(status_code=422, detail="Vị trí phải là 0 (hành lang) hoặc 1-4.")
    return await run_in_threadpool(lich_su_so_do.doc_lich_su, vi_tri, khoang)


@router.get("/telemetry/can_ho")
async def lay_danh_sach_can_ho(
    user: Annotated[CurrentUser, Depends(require_user)],
    toa: str | None = Query(default=None, pattern=r"^[A-Z0-9]{1,32}$"),
):
    """Một số đo mới nhất cho mỗi căn: BQL thấy mọi căn (tối đa 400), cư dân chỉ căn mình."""
    own = scope_apartment(user, None)
    try:
        if own is None:
            rows = await incident_store.latest_telemetry(apartment=None, limit=400, prefix=toa)
        elif toa and not own.startswith(toa):
            rows = []
        else:
            rows = await incident_store.latest_telemetry(own, 1)
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    rooms = {}
    for row in rows:
        if row.get("can_ho"):
            rooms.setdefault(row["can_ho"], row)
    return {"du_lieu": list(rooms.values())}


# ============================================================
# INCIDENT MANAGEMENT - HITL (lưu Supabase, BQL duyệt qua token phiên)
# ============================================================


# Sự cố chỉ do pipeline (incident_pipeline.xu_ly_so_do) mở theo đợt cảnh báo; không có API tạo tay
# vì sự cố tạo ngoài đợt làm một căn có hai sự cố chờ, hoặc bị cảnh báo sau đó ghi đè.
@router.get("/su_co", response_model=IncidentListResponse)
async def lay_su_co(
    user: Annotated[CurrentUser, Depends(require_user)],
    trang_thai: Literal["cho_phe_duyet"] = "cho_phe_duyet",
    limit: int = Query(default=50, ge=1, le=200),
) -> IncidentListResponse:
    """Sự cố đang chờ BQL duyệt. Cư dân thấy của căn mình và hành lang chung (để nhận cảnh báo),
    không thấy nội dung LLM."""
    try:
        incidents = await incident_store.list_pending(limit=limit, can_ho=scope_incident_positions(user, None))
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    if user.role != ROLE_BQL:
        incidents = [incident_pipeline.ban_xem_cho_cu_dan(item) for item in incidents]
    return IncidentListResponse(du_lieu=[IncidentResponse(**item) for item in incidents])


@router.get("/su_co/lich_su", response_model=IncidentHistoryResponse)
async def lich_su_su_co(
    user: Annotated[CurrentUser, Depends(require_user)],
    can_ho: str | None = None,
    trang_thai: Literal["cho_phe_duyet", "da_duyet", "tu_choi"] | None = None,
    tu: datetime | None = None,
    den: datetime | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> IncidentHistoryResponse:
    """Lịch sử sự cố kèm quyết định duyệt. Cư dân xem căn mình và hành lang chung, không thấy nội dung LLM."""
    try:
        items = await incident_store.list_history(
            can_ho=scope_incident_positions(user, can_ho),
            trang_thai=trang_thai,
            tu=tu,
            den=den,
            limit=limit,
        )
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    if user.role != ROLE_BQL:
        items = [incident_pipeline.ban_xem_cho_cu_dan(item) for item in items]
    return IncidentHistoryResponse(du_lieu=_lich_su_hop_le(items))


@router.get("/su_co/can_doi_soat", response_model=IncidentHistoryResponse)
async def su_co_can_doi_soat(
    _nguoi_xem: Annotated[str, Depends(require_bql)],
    su_kien_id: Annotated[
        list[Annotated[int, Field(gt=0, le=9_007_199_254_740_991)]] | None,
        Query(max_length=100),
    ] = None,
) -> IncidentHistoryResponse:
    """Sự cố đã duyệt thiếu kết quả thực thi và các sự cố BQL muốn xác nhận lại."""
    try:
        items = await incident_store.list_history(reconciliation_ids=tuple(su_kien_id or ()))
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    return IncidentHistoryResponse(du_lieu=_lich_su_hop_le(items))


def _lich_su_hop_le(items: list[dict[str, Any]]) -> list[IncidentHistoryItem]:
    """Bỏ bản ghi lệch schema (sự cố cũ) để một dòng hỏng không làm cả trang lịch sử/đối soát 500."""
    hop_le: list[IncidentHistoryItem] = []
    for item in items:
        try:
            hop_le.append(IncidentHistoryItem(**item))
        except ValidationError:
            logger.warning("Bỏ sự cố lịch sử không đọc được: %s", item.get("su_kien_id"))
    return hop_le


# Đặt sau /su_co/lich_su và /su_co/can_doi_soat: route khai báo trước được khớp trước.
@router.get("/su_co/{su_kien_id}", response_model=IncidentHistoryItem)
async def chi_tiet_su_co(
    su_kien_id: Annotated[int, Path(gt=0, le=9_007_199_254_740_991)],
    user: Annotated[CurrentUser, Depends(require_user)],
) -> IncidentHistoryItem:
    """Một sự cố kèm quyết định duyệt, cho trang chi tiết mở theo mã (kể cả sự cố cũ ngoài lịch sử gần đây).

    Cư dân xem được sự cố của căn mình và hành lang chung, không thấy nội dung LLM. Sự cố ở vị trí khác trả
    404 như không tồn tại, để không dò được sự cố của căn khác theo mã.
    """
    try:
        item = await incident_store.get_history_item(su_kien_id)
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    duoc_xem = scope_incident_positions(user, None)
    if item is None or (duoc_xem is not None and item["can_ho"] not in duoc_xem):
        raise HTTPException(status_code=404, detail="Không tìm thấy sự cố.")
    if user.role != ROLE_BQL:
        item = incident_pipeline.ban_xem_cho_cu_dan(item)
    return IncidentHistoryItem(**item)


@router.post("/su_co/{su_kien_id}/dong_y", response_model=DecisionResponse)
async def dong_y_su_co(
    su_kien_id: int,
    nguoi_duyet: Annotated[str, Depends(require_bql)],
    payload: DongYRequest,
) -> DecisionResponse:
    """BQL duyệt cả danh sách lệnh đề xuất; trả kết quả thực thi mô phỏng của từng lệnh.

    Bắt buộc token phiên BQL (Authorization: Bearer) — đây là lệnh điều khiển thiết bị.
    payload.hanh_dong là danh sách BQL đã xem; đề xuất vừa đổi (LLM chạy nền cập nhật) → 409
    "de_xuat_da_thay_doi", không thực thi gì.
    """
    try:
        result = await incident_store.decide(su_kien_id, "approve", actor=nguoi_duyet, hanh_dong=payload.hanh_dong)
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    return DecisionResponse(**result)


@router.post("/su_co/{su_kien_id}/tu_choi", response_model=DecisionResponse)
async def tu_choi_su_co(
    su_kien_id: int,
    nguoi_duyet: Annotated[str, Depends(require_bql)],
    payload: RejectRequest | None = None,
) -> DecisionResponse:
    """BQL từ chối: ghi quyết định vào Supabase, không thực thi hành động."""
    try:
        options = {"reason": payload.ly_do} if payload else {}
        result = await incident_store.decide(su_kien_id, "reject", actor=nguoi_duyet, **options)
    except SupabaseStoreError as exc:
        raise _store_error(exc) from exc
    return DecisionResponse(**result)


# ============================================================
# REALTIME MQTT TELEMETRY & ANOMALY DETECTION
# ============================================================


class MqttPayloadRequest(BaseModel):
    topic: str = "building/1/sensors"
    payload: dict[str, Any]
    tu_dong_tao_su_co: bool = True
    chay_hoc_may: bool = False


class MoPhongRequest(BaseModel):
    chay: bool
    can_ho: list[str] = Field(default_factory=lambda: ["1"])
    muc: Literal["thap", "trung_binh", "cao", "khan_cap"] = "thap"


@router.get("/telemetry/mo_phong")
async def lay_mo_phong(_nguoi_xem: Annotated[str, Depends(require_user)]):
    from src.services import sensor_simulator

    return sensor_simulator.trang_thai()


@router.post("/telemetry/mo_phong")
async def dat_mo_phong_cam_bien(
    request: MoPhongRequest,
    _nguoi_gui: Annotated[str, Depends(require_bql)],
):
    from src.services import sensor_simulator

    sai = [v for v in request.can_ho if v not in VI_TRI_HOP_LE]
    if sai:
        raise HTTPException(status_code=422, detail=f"Vị trí không hợp lệ: {sai}")
    return sensor_simulator.dat_mo_phong(chay=request.chay, can_ho=request.can_ho, muc=request.muc)


@router.post("/telemetry/mqtt")
async def xu_ly_telemetry_mqtt(
    request: MqttPayloadRequest,
    _nguoi_gui: Annotated[str, Depends(require_bql)],
):
    """
    Tiếp nhận bản tin cảm biến IoT thời gian thực (giả lập hoặc truyền qua HTTP/MQTT),
    phát hiện bất thường bằng Rule-Threshold. Chỉ tính thêm Isolation Forest khi
    chay_hoc_may=true, áp dụng riêng cho yêu cầu này, không bật tự động cho MQTT.

    Nếu bật tu_dong_tao_su_co, số đo còn đi qua incident_pipeline: tương quan theo cửa sổ,
    chỉ mở sự cố ở mức Cao/Khẩn cấp, gộp các bản tin cùng đợt cảnh báo vào một sự cố.

    Bắt buộc token BQL: số đo gửi vào đây mở được sự cố Khẩn cấp (hành động vẫn chờ BQL duyệt)
    và được lưu sensor_data_second. Thiết bị thật gửi qua MQTT, không qua endpoint này.
    """
    from src.services.mqtt_service import xu_ly_dong_cam_bien_realtime

    # Phát hiện là việc CPU (Isolation Forest) → chạy trong thread pool, không chặn event loop.
    ket_qua = await run_in_threadpool(
        xu_ly_dong_cam_bien_realtime,
        topic=request.topic,
        payload=request.payload,
        chay_hoc_may=request.chay_hoc_may,
    )

    if request.tu_dong_tao_su_co and ket_qua.get("thanh_cong") and ket_qua.get("du_lieu_goc"):
        try:
            su_co = await incident_pipeline.xu_ly_so_do(ket_qua["du_lieu_goc"])
        except (SupabaseStoreError, ValueError) as exc:
            # Lỗi lưu sự cố không làm mất kết quả phát hiện trả về cho client.
            logger.warning("Không thể xử lý sự cố tự động: %s", exc)
        else:
            ket_qua["trang_thai_tuong_quan"] = su_co["trang_thai"]
            ket_qua["muc_do_tuong_quan"] = su_co.get("muc_do")
            for key in ("su_kien_id", "hitl_status", "tao_moi", "nang_muc"):
                if key in su_co:
                    ket_qua[key] = su_co[key]

    return ket_qua


@router.get("/telemetry/models")
def lay_danh_sach_models(_nguoi_xem: Annotated[str, Depends(require_bql)]):
    """Liệt kê model đã nạp (chỉ BQL, như nạp lại model); xem danh sách không tự nạp model từ ổ đĩa."""
    from src.agents.nodes.detect_anomaly import lay_quan_ly_model

    qm = lay_quan_ly_model()
    danh_sach = []
    for can_ho, goi in qm._models.items():
        danh_sach.append(
            {
                "can_ho": can_ho,
                "cac_cot": goi.get("cac_cot", []),
                "dung_duoc": qm.lay_goi(can_ho) is not None,  # False: định dạng cũ, cần train lại
                "so_phut_huan_luyen": goi.get("so_phut_huan_luyen", 0),
                "so_ngay_ho_so": goi.get("so_ngay_ho_so"),
                "tu": goi.get("tu"),
                "den": goi.get("den"),
            }
        )

    return {
        "che_do_hoc_may": "thu_cong",
        "so_luong_model": len(danh_sach),
        "danh_sach": danh_sach,
    }


@router.post("/telemetry/models/reload")
def reload_models(_nguoi_goi: Annotated[str, Depends(require_bql)]):
    """Chủ động nạp model vào RAM (chỉ BQL); không bật dự đoán tự động."""
    from src.agents.nodes.detect_anomaly import lay_quan_ly_model

    qm = lay_quan_ly_model()
    qm.nap_lai_tat_ca()
    return {
        "thanh_cong": True,
        "thong_bao": f"Đã nạp lại thành công {len(qm._models)} models",
        "cac_can_ho": list(qm._models.keys()),
    }


@router.get("/telemetry/suc_khoe")
async def suc_khoe_cam_bien(
    _nguoi_xem: Annotated[str, Depends(require_bql)],
    gio: float = Query(default=6.0, gt=0, le=48),
):
    """Thông báo bảo trì cảm biến cho BQL (docs/detection_architecture.md mục 4.4):
    đứng số, mất số đo, nhiễu tăng, nền trôi. Không ảnh hưởng mức sự cố."""
    from src.ml.suc_khoe_cam_bien import kiem_tra_suc_khoe

    try:
        thong_bao = await run_in_threadpool(kiem_tra_suc_khoe, gio)
    except Exception as exc:
        logger.warning("Không kiểm tra được sức khỏe cảm biến: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Không đọc được dữ liệu cảm biến.") from exc
    return {"so_gio": gio, "thong_bao": [tb.model_dump() for tb in thong_bao]}


@router.get("/telemetry/mqtt/status", dependencies=[Depends(require_internal_call)])
def lay_trang_thai_mqtt():
    """Xem trạng thái kết nối của MQTT Listener nền (chỉ trong project: trả cả địa chỉ broker).

    Trạng thái bật/kết nối không kèm địa chỉ đã có ở /health cho mọi người."""
    from src.config import get_settings
    from src.services.mqtt_service import lay_mqtt_listener

    settings = get_settings()
    listener = lay_mqtt_listener()
    return {
        "mqtt_enabled": settings.mqtt_enabled,
        "broker_host": settings.mqtt_broker_host,
        "broker_port": settings.mqtt_broker_port,
        "subscribe_topic": settings.mqtt_topic_subscribe,
        "is_running": listener.is_running(),
        "is_connected": listener.is_connected(),
    }
