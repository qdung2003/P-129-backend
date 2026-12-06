"""Cầu nối JSON-RPC cục bộ cho tra cứu kiến thức, không giả lập kết quả/server ngoài."""

import uuid

from langchain_core.tools import tool

from src.agents.tools.knowledge import search_knowledge


def _mcp_call(method: str, params: dict) -> dict:
    """Giữ wire format tools/call; thực thi tra cứu trên kho Markdown cục bộ."""
    if method != "tools/call" or params.get("name") != "knowledge_lookup":
        return {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:8],
            "error": {"code": -32601, "message": "Method/tool không được hỗ trợ."},
        }
    text = search_knowledge.invoke({"query": params["arguments"]["topic"]})
    return {
        "jsonrpc": "2.0",
        "id": uuid.uuid4().hex[:8],
        "result": {"content": [{"type": "text", "text": text}], "isError": False},
    }


@tool
def mcp_knowledge_lookup(topic: str) -> str:
    """Tra cứu tài liệu cục bộ qua cầu nối JSON-RPC (không kết nối server MCP ngoài).

    Args:
        topic: Chủ đề cần tra cứu.
    """
    response = _mcp_call("tools/call", {"name": "knowledge_lookup", "arguments": {"topic": topic}})
    if "error" in response:
        raise RuntimeError(response["error"]["message"])
    return response["result"]["content"][0]["text"]
