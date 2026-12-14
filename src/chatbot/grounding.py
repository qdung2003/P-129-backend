"""Đối chiếu số liệu: mọi con số trong câu trả lời phải có căn cứ trong kết quả công cụ của CHÍNH lượt này.

Mục tiêu: giảm rủi ro LLM nói sai số đo (nhiệt, khói, gas, mực nước) trong hệ thống an toàn.
Một số được coi là có căn cứ nếu thuộc một trong các trường hợp:
    1. xuất hiện trong kết quả công cụ (so khớp có làm tròn: sai lệch <= 0.5 đơn vị của chữ số cuối),
    2. xuất hiện trong câu hỏi của người dùng, hoặc trong chuỗi thời gian hiện tại đưa vào prompt,
    3. là hằng số hệ thống (20, 40, 60... phút; 114),
    4. là số nguyên nhỏ (<= 5) đứng cạnh từ chỉ đếm/đơn vị thời gian (vd "căn hộ 3", "2 ngày").
Số trong LỊCH SỬ hội thoại KHÔNG được tính (lịch sử do trình duyệt gửi, có thể bị giả).

Giới hạn đã biết: không phát hiện được nhãn gắn sai (vd nói khói là 27.5 khi 27.5 là nhiệt độ, vì cả hai
đều "có trong dữ liệu"), và số nguyên nhỏ cạnh từ chỉ đếm không bị kiểm. Đây là lưới an toàn, không phải bằng chứng đúng tuyệt đối.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_SO = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)*)")
_HANG_SO = {20.0, 24.0, 40.0, 48.0, 60.0, 62.0, 72.0, 114.0}
_TU_DEM = (
    "căn", "vị trí", "ngày", "giờ", "phút", "giây", "lượt", "mốc", "bản tin", "tuần", "hôm", "tháng",
    "lần", "nơi", "hành lang", "khu",
)


def _chuyen(token: str) -> tuple[float, int] | None:
    """'27,5' -> (27.5, 1); '1,000' -> (1000.0, 0); '09' -> (9.0, 0). Không hiểu được -> None."""
    t = token
    if re.fullmatch(r"\d{1,3}(,\d{3})+", t):  # 1,000 = nghìn
        t = t.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t) and t.count(".") > 1:  # 1.000.000
        t = t.replace(".", "")
    else:
        t = t.replace(",", ".")
    try:
        value = float(t)
    except ValueError:
        return None
    decimals = len(t.split(".")[1]) if "." in t else 0
    return value, decimals


def _tat_ca_so(text: str) -> list[tuple[float, int, re.Match[str]]]:
    out = []
    for m in _SO.finditer(text or ""):
        conv = _chuyen(m.group(1))
        if conv is not None:
            out.append((conv[0], conv[1], m))
    return out


def _tap_so(texts: Iterable[str]) -> list[float]:
    values: list[float] = []
    for t in texts:
        values.extend(v for v, _, _ in _tat_ca_so(t))
    return values


def so_khong_co_can_cu(answer: str, nguon_cong_cu: Iterable[str], cau_hoi: str, bay_gio: str) -> list[str]:
    """Trả danh sách các số trong `answer` không có căn cứ (rỗng = hợp lệ)."""
    hop_le = _tap_so(list(nguon_cong_cu) + [cau_hoi, bay_gio]) + list(_HANG_SO)
    ket_qua: list[str] = []
    for value, decimals, m in _tat_ca_so(answer):
        so = abs(value)
        tolerance = 0.5 * (10 ** -decimals) + 1e-9
        if any(abs(so - abs(h)) <= tolerance for h in hop_le):
            continue
        if so <= 5 and decimals == 0:
            ctx = answer[max(0, m.start() - 14) : m.end() + 12].lower()
            if any(w in ctx for w in _TU_DEM):
                continue
        if m.group(1) not in ket_qua:
            ket_qua.append(m.group(1))
    return ket_qua[:6]
