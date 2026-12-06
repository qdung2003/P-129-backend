"""Tools cho agent (C1). Hai tool mẫu:

- `calculate`: arithmetic an toàn (AST, KHÔNG dùng eval) — giữ từ template cũ.
- `search_knowledge`: tìm kiếm tài liệu Markdown đóng gói trong knowledge/,
  trả nội dung thật + citation (không cần vector store hoặc dịch vụ ngoài).

Pattern LangChain `@tool` → agent có thể gọi qua tool-calling (ReAct).
"""

from __future__ import annotations

import ast
import operator
import re
import unicodedata
from pathlib import Path

from langchain_core.tools import tool

_KNOWLEDGE_DIR = Path(__file__).resolve().parents[3] / "knowledge"


def _words(text: str) -> set[str]:
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return set(re.findall(r"[a-z0-9]+", text))


# Safe operator mapping (KHÔNG dùng eval — defense against injection).
_SAFE_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


@tool
def search_knowledge(query: str) -> str:
    """Tìm kiếm trong knowledge base. Trả kết quả kèm citation [cite:chunk_id].

    Args:
        query: Câu hỏi cần tìm.

    Returns:
        Đoạn kiến thức + citation id.
    """
    terms = _words(query)
    if not terms:
        return "Không tìm thấy tài liệu phù hợp trong kho kiến thức cục bộ."
    matches = []
    for path in _KNOWLEDGE_DIR.glob("*.md"):
        for section in path.read_text(encoding="utf-8").split("\n## ")[1:]:
            section_id, _, text = section.partition("\n")
            score = len(terms & _words(section_id + " " + text))
            if score:
                matches.append((score, f"[cite:{path.stem}:{section_id.strip()}] {text.strip()}"))
    matches.sort(key=lambda match: (-match[0], match[1]))
    return "\n\n".join(text for _, text in matches[:3]) or (
        "Không tìm thấy tài liệu phù hợp trong kho kiến thức cục bộ."
    )


@tool
def calculate(expression: str) -> str:
    """Tính biểu thức toán an toàn (không eval). Hỗ trợ + - * / // % ** và ngoặc.

    Args:
        expression: Biểu thức, vd "2 + 3 * 4".

    Returns:
        Kết quả.
    """
    try:
        tree = ast.parse(expression, mode="eval")
        return str(_eval_node(tree.body))
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError) as e:
        return f"Lỗi tính toán: {e}"


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError(f"Unsupported constant: {type(node.value)}")
    if isinstance(node, ast.UnaryOp):
        op = _SAFE_OPERATORS.get(type(node.op))
        if op is None:
            raise ValueError(f"Unsupported op: {type(node.op).__name__}")
        return op(_eval_node(node.operand))
    if isinstance(node, ast.BinOp):
        op = _SAFE_OPERATORS.get(type(node.op))
        if op is None:
            raise ValueError(f"Unsupported op: {type(node.op).__name__}")
        return op(_eval_node(node.left), _eval_node(node.right))
    raise ValueError(f"Unsupported expression: {type(node).__name__}")


TOOLS = [search_knowledge, calculate]
