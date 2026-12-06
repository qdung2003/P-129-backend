"""Graph v2 — harness ReAct đúng: loop có hạn, router thật, HITL, checkpointer.

Vì sao tồn tại: graph v1 (đúng lỗi trong e1-current-docs) có 2 node format
chuỗi, should_continue() là no-op (error không bao giờ được set), tools
không bao giờ được gọi. Bản v2 sửa cả bốn lỗi harness:

  (a) ReAct loop có max_iterations (default 8) + node assess (self-
      assessment) + node finalize_with_partial (escape hatch — luôn có
      đường tới END, good practice #5 của team 011).
  (b) Conditional edges THẬT: 4 router, mỗi router trả giá trị khác nhau
      theo state (route_after_guardrail / route_after_reason /
      route_after_act / route_after_assess).
  (c) Checkpointer MemorySaver (langgraph 1.x import path) — bắt buộc để
      interrupt()/resume hoạt động.
  (d) HITL: tool rủi ro (RISKY_TOOL_NAMES, vd send_email) đi qua node
      human_review dùng interrupt() + Command(resume=...).

build_graph() nhận reason_fn / generate_fn injectable để test không cần
API key — mock LLM, không mock graph.
"""

from __future__ import annotations

import logging

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, StateGraph
from langgraph.types import Command

from src.agents.guardrails import GuardrailViolation, guardrails
from src.agents.nodes.act_node import act_node
from src.agents.nodes.alert_hitl import (
    node_alert_hitl as sc04_node_alert_hitl,
    node_hitl_cho_duyet as sc04_node_hitl_cho_duyet,
)
from src.agents.nodes.assess_node import assess_node
from src.agents.nodes.correlate_sensors import node_correlate_sensors as sc04_node_correlate

# --- [SC-04] import 2 node Bước 2 (rule-threshold + Isolation Forest) ---
from src.agents.nodes.detect_anomaly import (
    node_fusion as sc04_node_fusion,
    node_isolation_forest as sc04_node_isolation_forest,
    node_rule_threshold as sc04_node_rule_threshold,
)
from src.agents.nodes.finalize_node import GenerateFn, _make_finalize, llm_generate
from src.agents.nodes.human_review_node import human_review_node
from src.agents.nodes.reason_node import ReasonFn, llm_reason, make_reason_node
from src.agents.state import AgentState
from src.config import get_settings
from src.models.schemas import MucNguyHiem

logger = logging.getLogger("ai20k.graph")

__all__ = ["Command", "build_graph", "agent"]


def _tao_checkpointer_mac_dinh() -> MemorySaver:
    """[SC-04] MemorySaver mặc định, đăng ký tường minh MucNguyHiem
    (IntEnum dùng trong KetQuaBuoc2/KetQuaBuoc3) vào allowed_msgpack_modules
    của serializer.

    Vì sao cần: LangGraph lưu AgentState (bao gồm ket_qua_buoc2,
    ket_qua_buoc3 chứa MucNguyHiem) vào checkpoint. Mặc định
    JsonPlusSerializer cho phép deserialize MỌI kiểu Python kèm cảnh
    báo "Deserializing unregistered type ... This will be blocked in a
    future version" (đã quan sát thực nghiệm khi chạy demo Bước 3).
    Đây không chỉ là warning cho vui - LangGraph đã công bố lỗ hổng
    bảo mật GHSA-G48C-2WQR-H844 về msgpack deserialization không an
    toàn, và khuyến nghị chính thức là khai báo rõ allowed_msgpack_modules
    thay vì dựa vào chế độ "warn-and-allow" ngầm định, để khi LangGraph
    chuyển sang strict mode ở phiên bản sau, checkpoint không bị lỗi/
    chặn đột ngột."""
    return MemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=[MucNguyHiem]))


async def guardrail_check_node(state: AgentState) -> dict:
    """Lớp guardrail 1 — chặn prompt injection TRƯỚC khi query chạm LLM."""
    try:
        guardrails.check_input(state.get("query", ""))
    except GuardrailViolation as exc:
        # Từ chối tường minh — KHÔNG phải silent fallback: state ghi rõ lý do.
        return {"refusal_reason": exc.detail, "stage": "refusal"}
    return {"stage": "guardrail"}


def make_entry_node(max_iterations: int):
    """Seed state loop-limit MỘT lần ở entry — router sau chỉ đọc state.

    Checkpointer giữ state theo thread_id, nên mỗi lượt chat mới phải reset các
    field per-turn — nếu không refusal/tool_trace/iteration_count của lượt trước
    dính sang lượt sau. Resume HITL đi qua Command, không qua entry, nên an toàn.
    """

    async def entry_node(state: AgentState) -> dict:
        return {
            "max_iterations": state.get("max_iterations", max_iterations),
            "iteration_count": 0,
            "refusal_reason": "",
            "tool_trace": [],
            "last_decision": {},
            "pending_action": None,
            "human_decisions": [],
            "response": "",
        }

    return entry_node


# ---------------------------------------------------------------------------
# Conditional edges THẬT — mỗi router trả về đích KHÁC NHAU theo state.
# (should_continue() cũ trả về 1 trong 2 giá trị mà nhánh error không bao
# giờ xảy ra — tức no-op. Bốn router dưới đây đều được test phủ.)
# ---------------------------------------------------------------------------


def route_after_entry(state: AgentState) -> list[str]:
    """[SC-04] Rẽ nhánh ngay sau entry: request có sensor_row (luồng
    cảm biến IoT) -> fan-out song song sang 2 node SC-04 (rule +
    isolation forest); request chỉ có query (luồng hỏi đáp thường của
    agent) -> bỏ qua SC-04, vào thẳng guardrail_check như graph gốc
    trước khi tích hợp SC-04.

    Trả về LIST (không phải 1 chuỗi) vì add_conditional_edges hỗ trợ
    router trả Sequence[Hashable] để fan-out sang nhiều node cùng lúc
    (xem chữ ký StateGraph.add_conditional_edges: path trả về
    Hashable | Sequence[Hashable]) - đây chính là cách giữ "2 nhánh
    chạy song song, hội tụ tại fusion" khi có sensor_row.

    Lý do sửa: trước bản này, "entry" nối CỨNG sang
    "sc04_rule_threshold"/"sc04_isolation_forest" bằng add_edge
    thường, nên MỌI request (kể cả câu hỏi text không liên quan cảm
    biến) đều bị ép chạy qua 2 node đó và crash KeyError vì thiếu
    state["sensor_row"]. Lỗi phát hiện khi chạy lại make_test_graph()
    của bộ test BTC gốc (test không truyền sensor_row)."""
    if state.get("sensor_row") is not None:
        return ["sc04_rule_threshold", "sc04_isolation_forest"]
    return ["guardrail_check"]


def route_after_sc04_fusion(state: AgentState) -> str:
    # """Hiện tại luôn đi "guardrail_check" - xem ghi chú ở trên."""
    # return "guardrail_check"
    """[SC-04] Bước 2 xong -> luôn sang Bước 3 (tương quan đa cảm biến)."""
    return "sc04_correlate"


def route_after_sc04_correlate(state: AgentState) -> str:
    """[SC-04] Bước 3 xong -> sang Bước 4 (cảnh báo/HITL)."""
    return "sc04_alert_hitl"


def route_after_sc04_alert_hitl(state: AgentState) -> str:
    """[SC-04] Bước 4 xong: còn yêu cầu HITL chưa xử lý (CAO, hoặc KHAN_CAP có hành động
    chờ duyệt) -> sc04_hitl_cho_duyet (nơi duy nhất gọi interrupt()); còn lại -> END.
    Luồng cảm biến IoT không đi tiếp vào guardrail_check/reason (đó là luồng hỏi đáp
    text thường, không liên quan)."""
    yeu_cau = (state.get("ket_qua_buoc4") or {}).get("yeu_cau_hitl_moi")
    if yeu_cau and not yeu_cau.get("da_xu_ly"):
        return "sc04_hitl_cho_duyet"
    return END


def route_after_guardrail(state: AgentState) -> str:
    """Input bị chặn -> finalize (nhắn từ chối); hợp lệ -> reason."""
    return "finalize" if state.get("refusal_reason") else "reason"


def route_after_reason(state: AgentState) -> str:
    """Quyết định vòng này: gọi tool -> act; đã đủ -> finalize."""
    decision = state.get("last_decision", {})
    return "act" if decision.get("action") == "tool" else "finalize"


def route_after_act(state: AgentState) -> str:
    """Tool rủi ro -> human_review (HITL); tool thường -> assess."""
    return "human_review" if state.get("pending_action") else "assess"


def route_after_assess(state: AgentState) -> str:
    """Self-assessment: đủ dữ kiện -> finalize; hết vòng -> partial; còn lại -> reason."""
    if state.get("last_decision", {}).get("enough_data", False):
        return "finalize"
    if state.get("iteration_count", 0) >= state.get("max_iterations", 8):
        logger.warning(
            "assess — hết %d vòng, escape hatch -> finalize_with_partial",
            state.get("max_iterations", 8),
        )
        return "finalize_with_partial"
    return "reason"


def build_graph(
    *,
    reason_fn: ReasonFn | None = None,
    generate_fn: GenerateFn | None = None,
    max_iterations: int | None = None,
    checkpointer=None,
) -> StateGraph:
    """Compile graph. Tham số injectable để test mock LLM, không gọi API thật."""
    settings = get_settings()
    max_iter = max_iterations if max_iterations is not None else settings.agent_max_iterations

    graph = StateGraph(AgentState)

    graph.add_node("entry", make_entry_node(max_iter))
    # --- [SC-04] 3 node Bước 2 (rule-threshold + Isolation Forest) ---
    graph.add_node("sc04_rule_threshold", sc04_node_rule_threshold)
    graph.add_node("sc04_isolation_forest", sc04_node_isolation_forest)
    graph.add_node("sc04_fusion", sc04_node_fusion)
    graph.add_node("sc04_correlate", sc04_node_correlate)
    graph.add_node("sc04_alert_hitl", sc04_node_alert_hitl)
    graph.add_node("sc04_hitl_cho_duyet", sc04_node_hitl_cho_duyet)
    graph.add_node("guardrail_check", guardrail_check_node)
    graph.add_node("reason", make_reason_node(reason_fn or llm_reason))
    graph.add_node("act", act_node)
    graph.add_node("human_review", human_review_node)
    graph.add_node("assess", assess_node)
    graph.add_node("finalize", _make_finalize(generate_fn or llm_generate, partial=False))
    graph.add_node("finalize_with_partial", _make_finalize(generate_fn or llm_generate, partial=True))

    graph.set_entry_point("entry")
    # graph.add_edge("entry", "guardrail_check")
    # --- [SC-04] entry -> 2 nhánh song song -> fusion -> guardrail_check ---
    # graph.add_edge("entry", "sc04_rule_threshold")
    # graph.add_edge("entry", "sc04_isolation_forest")

    # [SC-04] Thay 2 add_edge cứng bằng 1 conditional_edges fan-out:
    # có sensor_row -> cả 2 node SC-04 (song song); không có -> thẳng
    # guardrail_check. path_map liệt kê đủ MỌI đích router có thể trả
    # về (bắt buộc với LangGraph để compile-time biết các cạnh khả dĩ).
    graph.add_conditional_edges(
        "entry",
        route_after_entry,
        ["sc04_rule_threshold", "sc04_isolation_forest", "guardrail_check"],
    )
    graph.add_edge("sc04_rule_threshold", "sc04_fusion")
    graph.add_edge("sc04_isolation_forest", "sc04_fusion")
    # graph.add_conditional_edges("sc04_fusion", route_after_sc04_fusion, ["guardrail_check"])
    graph.add_conditional_edges("sc04_fusion", route_after_sc04_fusion, ["sc04_correlate"])
    graph.add_conditional_edges("sc04_correlate", route_after_sc04_correlate, ["sc04_alert_hitl"])
    graph.add_conditional_edges("sc04_alert_hitl", route_after_sc04_alert_hitl, ["sc04_hitl_cho_duyet", END])
    graph.add_edge("sc04_hitl_cho_duyet", END)
    graph.add_conditional_edges("guardrail_check", route_after_guardrail, ["reason", "finalize"])
    graph.add_conditional_edges("reason", route_after_reason, ["act", "finalize"])
    graph.add_conditional_edges("act", route_after_act, ["human_review", "assess"])
    graph.add_edge("human_review", "assess")
    graph.add_conditional_edges(
        "assess",
        route_after_assess,
        ["reason", "finalize", "finalize_with_partial"],
    )
    graph.add_edge("finalize", END)
    graph.add_edge("finalize_with_partial", END)

    # (c) Checkpointer — MemorySaver (in-process). Prod đổi sang SqliteSaver/
    # PostgresSaver giữ nguyên phần còn lại (team 011 dùng SqliteSaver).
    return graph.compile(checkpointer=checkpointer if checkpointer is not None else _tao_checkpointer_mac_dinh())


agent = build_graph()
