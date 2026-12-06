"""Chat cục bộ khi thiếu API key; không giả làm LLM và không chạy tool rủi ro."""

import re

from src.agents.state import AgentState
from src.models.schemas import AgentDecision, FinalAnswer


async def offline_reason(state: AgentState) -> AgentDecision:
    if state.get("tool_trace"):
        return AgentDecision(
            thought="Offline: đã có kết quả tool.",
            action="final",
            enough_data=True,
            final_answer="\n\n".join(str(item["output"]) for item in state["tool_trace"]),
        )
    query = state.get("query", "")
    expression = re.search(r"(?<!\w)\d[\d\s+*/().-]*[+*/-][\d\s+*/().-]*\d", query)
    if expression:
        return AgentDecision(
            thought="Offline: tính toán cục bộ.",
            action="tool",
            tool_name="calculate",
            tool_args={"expression": expression.group().strip()},
        )
    return AgentDecision(
        thought="Offline: tra cứu tài liệu cục bộ.",
        action="tool",
        tool_name="search_knowledge",
        tool_args={"query": query},
    )


async def offline_generate(state: AgentState, partial: bool = False) -> FinalAnswer:
    trace = state.get("tool_trace", [])
    content = "\n\n".join(str(item["output"]) for item in trace)
    return FinalAnswer(
        answer="[Offline — không gọi LLM] " + (content or "Chưa có dữ kiện để trả lời."),
        confidence=0.5,
        used_tools=[item["tool"] for item in trace],
    )
