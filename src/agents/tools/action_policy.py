"""
src/agents/tools/action_policy.py     (thay auto_action_whitelist.py)
=============================================================
MỘT BẢNG DUY NHẤT quyết định, với mỗi hành động và mỗi loại sự cố:
  - relevant : hành động có liên quan -> được ĐỀ XUẤT (luôn chờ HITL).
  - auto     : hành động được TỰ THỰC THI ở MỌI mức KHAN_CAP, bỏ qua HITL
               (luôn là tập con của relevant).

Thêm loại sự cố mới   : thêm hằng số + dòng trong KEYWORDS + cột trong ACTIONS.
Thêm hành động mới    : thêm 1 dòng _a(...) trong ACTIONS.
Đổi chính sách        : chỉ sửa ACTIONS; tests/test_agents/test_action_policy.py khoá
                        bảng hiện tại để mọi thay đổi phải được xác nhận có chủ ý.

Chính sách hành động mô phỏng cho cảnh báo/HITL.

Khẩn cấp: tự bật chuông khu vực; cháy/gas đóng van gas,
ngập/rò nước đóng van nước. Chưa rõ loại: chỉ chuông khu vực.
Chuông toàn khu và hành động khác phải chờ BQL duyệt.
Timeout không cấp quyền thực thi.

NGUYÊN TẮC CHỌN `auto` (do người thiết kế đặt ra, KHÔNG phải quy định của BTC):
  P1. Chỉ hành động phạm vi KHU (1 căn hộ).
  P2. Tác động trực tiếp lên NGUỒN của sự cố đã phát hiện.
  P3. Không tạo nguy cơ mới (đánh lửa, điện giật) và ít gây hại nếu báo động giả.
  P4. Người có thể khôi phục sau đó.
Hành động nào không đủ P1-P4 thì CHỈ được đề xuất, phải chờ HITL.

CĂN CỨ (tra ngày 03/12/2026):
  - Rò gas: khóa nguồn gas; không thao tác cắt điện vì "turning off power can
    lead to an explosion", việc cắt điện nên làm từ xa qua nhà cung cấp điện;
    thông gió chỉ bằng thông gió tự nhiên hoặc thiết bị an toàn nội tại.
    Phoenix Fire Dept SOP M.P. 204.05 (phoenix.gov).
  - Cháy nhà: khóa gas khi tiếp cận được an toàn (firstresponder.ngridsafety.com).
    Khóa van từ xa không cần người tiếp cận nên phù hợp tự động.
  - Ngập nước: nhiều hướng dẫn khuyến cáo tắt điện, gas, nước khi lũ đe dọa
    (CDC, ESFI, Hydro-Quebec); người không nên đứng trong nước để cắt điện.
    Nước rò/ống vỡ: khóa van nước ngay (WSOC).
  Ngắt điện chưa cho tự động vì ảnh hưởng thiết bị y tế/chiếu sáng thoát hiểm
  (nhận định của người thiết kế, chưa có nguồn xác nhận).
  Quạt thông gió khi cháy: chưa tìm được nguồn, chỉ để đề xuất chờ duyệt.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

# ----------------------------------------------------------------------
# Loại sự cố
# ----------------------------------------------------------------------
FIRE, GAS, FLOOD = "fire", "gas", "flood"
INCIDENTS = (FIRE, GAS, FLOOD)

# Từ khoá (không dấu, chữ thường) tìm trong tên cảm biến / lý do của rule
# để suy ra loại sự cố. Ví dụ "nguong_tinh_mang_nhiet_co" -> FIRE,
# "muc_nuoc_cm_t1_canh_bao_khan" -> FLOOD.
KEYWORDS: dict[str, tuple[str, ...]] = {
    FIRE: ("khoi", "nhiet", "chay", "smoke", "temp", "fire"),
    GAS: ("gas",),
    FLOOD: ("nuoc", "ngap", "water", "flood"),
}


# ----------------------------------------------------------------------
# Bảng hành động
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class Action:
    name: str  # id lưu trong state/test
    desc: str  # mô tả gửi cho LLM
    relevant: frozenset[str]  # loại sự cố mà hành động này giải quyết
    auto: frozenset[str] = frozenset()  # loại sự cố được tự chạy ở mức KHAN_CAP


def _a(name: str, desc: str, relevant: Iterable[str], auto: Iterable[str] = ()) -> Action:
    return Action(name, desc, frozenset(relevant), frozenset(auto))


ACTIONS: dict[str, Action] = {
    a.name: a
    for a in (
        _a(
            "kich_chuong_khu",
            "kích chuông báo động khu vực",
            (FIRE, GAS, FLOOD),
            (FIRE, GAS, FLOOD),
        ),
        _a(
            "kich_chuong_toan_khu_mo_phong",
            "mô phỏng kích chuông toàn khu sau khi BQL duyệt",
            (FIRE, GAS, FLOOD),
        ),
        _a(
            "dong_van_gas_khu",
            "đóng van gas của khu",
            (FIRE, GAS, FLOOD),
            (FIRE, GAS),
        ),
        _a(
            "dong_van_nuoc_khu",
            "đóng van nước của khu",
            (FLOOD,),
            (FLOOD,),
        ),
        _a("ngat_dien_khu", "ngắt điện của khu", (FIRE, FLOOD)),
        _a("kich_quat_thong_gio_khu", "kích quạt thông gió của khu", (FIRE,)),
    )
}

for _act in ACTIONS.values():
    if not _act.auto <= _act.relevant:
        raise RuntimeError(f"{_act.name}: auto phải là tập con của relevant")

# Mọi hành động có thể tự chạy (hợp các cột auto). Test an toàn khoá đúng tập này.
HANH_DONG_TU_DONG_CHO_PHEP: frozenset[str] = frozenset(a.name for a in ACTIONS.values() if a.auto)


# ----------------------------------------------------------------------
# API
# ----------------------------------------------------------------------
def detect_incidents(texts: Iterable[str]) -> list[str]:
    """Suy ra các loại sự cố từ danh sách chuỗi (tên cảm biến, lý do rule,
    tên tổ hợp tương quan). Trả [] nếu không nhận ra loại nào."""
    found: list[str] = []
    for text in texts:
        low = text.lower()
        for incident, words in KEYWORDS.items():
            if incident not in found and any(w in low for w in words):
                found.append(incident)
    return found


def auto_actions(incidents: Iterable[str]) -> frozenset[str]:
    """Chọn hành động tự động theo loại sự cố đã nhận diện.

    Chưa nhận diện được loại: chỉ chuông khu vực, không tự đóng van.
    Hàm can_auto kiểm tra thêm điều kiện mức Khẩn cấp.
    """
    inc = set(incidents) & set(INCIDENTS)
    if not inc:
        return frozenset({"kich_chuong_khu"})
    return frozenset(a.name for a in ACTIONS.values() if a.auto & inc)


def proposable_actions(incidents: Iterable[str]) -> frozenset[str]:
    """Hành động liên quan, được đề xuất (luôn chờ HITL, trừ phần đã auto).
    Không nhận ra loại nào -> mọi hành động."""
    inc = set(incidents)
    if not inc:
        return frozenset(ACTIONS)
    return frozenset(a.name for a in ACTIONS.values() if a.relevant & inc)


def can_auto(name: str, level, incidents: Iterable[str] | None = None) -> bool:
    """Hành động `name` có được tự chạy (bỏ qua HITL) không? Chỉ ở mức KHAN_CAP và chỉ
    khi nằm trong auto_actions(incidents). Import muộn MucNguyHiem để tránh circular import."""
    from src.models.schemas import MucNguyHiem

    if level != MucNguyHiem.KHAN_CAP or name not in ACTIONS:
        return False
    return name in auto_actions(incidents or [])


def is_known(name: str) -> bool:
    return name in ACTIONS
