"""Tư vấn và lệnh của sự cố trong luồng tự động (incident_pipeline, incident_store).

Mỗi sự cố mang các khóa sau trong phan_tich (khi lưu: bảng analysis, incident_tables.py):

- tu_van: loại sự cố (chỉ từ cảm biến ở mức cao nhất, llm_advisor.incidents_of), giải thích cho
  BQL, hướng dẫn cư dân soạn sẵn theo loại sự cố và hướng dẫn bổ sung do LLM viết.
- hanh_dong_tu_dong: lệnh code tự chạy ở mức Khẩn cấp theo action_policy, không chờ BQL.
- hanh_dong_de_xuat: lệnh chờ BQL duyệt cả danh sách. Cao: đề xuất soạn sẵn theo loại sự cố, LLM
  có thể thay. Khẩn cấp: lệnh LLM đề xuất thêm ngoài các lệnh đã tự chạy.
- ket_qua_hanh_dong: kết quả từng lệnh khi BQL duyệt.

Sự cố mở ngay với tư vấn soạn sẵn; LLM chạy nền rồi cập nhật (incident_pipeline.tu_van_nen). Đợt có thêm
loại sự cố ở đúng mức của sự cố thì cập nhật loại, lệnh, đề xuất (them_loai_su_co) rồi gọi LLM lại.
BQL duyệt kèm danh sách lệnh đã xem; đề xuất đã đổi thì backend trả 409 (incident_store.decide).

Lệnh chỉ là mô phỏng: "thực thi" là ghi nhận và log, không điều khiển thiết bị thật. Lệnh đã chạy
cho cùng căn hộ trong GIAY_BO_QUA_LAP_LAI giây gần nhất (tự động hoặc được duyệt) thì bỏ qua.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from src.agents.tools.action_policy import ACTIONS, auto_actions, can_auto, proposable_actions
from src.agents.tools.llm_advisor import Advice, incidents_of, mo_ta_ly_do, template_for
from src.models.schemas import KetQuaBuoc3, MucNguyHiem, ten_vi_tri

GIAY_BO_QUA_LAP_LAI = 300
# Sự cố tạo trước khi có danh sách đề xuất (phan_tich không có hanh_dong_de_xuat) chỉ đề xuất chuông
# mô phỏng của căn hộ, tương ứng lệnh kích chuông khu trong action_policy.
HANH_DONG_SU_CO_CU = "kich_chuong_khu"
DE_XUAT_DA_THAY_DOI = "de_xuat_da_thay_doi"

MUC = {"cao": MucNguyHiem.CAO, "khan_cap": MucNguyHiem.KHAN_CAP}
_TEN_LOAI = {"fire": "cháy", "gas": "rò gas", "flood": "ngập nước"}


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _doc_thoi_gian(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def mo_ta(ten: str) -> str:
    action = ACTIONS.get(ten)
    return action.desc if action else ten


def ten_de_xuat(phan_tich: dict[str, Any]) -> list[str]:
    return [item["ten_hanh_dong"] for item in phan_tich.get("hanh_dong_de_xuat") or []]


# ============================================================
# Mở sự cố / nâng mức: tư vấn soạn sẵn + lệnh tự động
# ============================================================


def _lenh_tu_dong(loai_su_co: list[str], muc_do: str, da_chay_gan_day: set[str], now: datetime) -> list[dict]:
    """Lệnh `auto` của loại sự cố ở mức Khẩn cấp; mức Cao trả []. can_auto kiểm tra lại tại điểm
    chạy (phòng vệ 2 lớp như alert_hitl)."""
    muc = MUC[muc_do]
    loai = ", ".join(_TEN_LOAI.get(i, i) for i in loai_su_co) or "chưa xác định"
    ket_qua = []
    for ten in sorted(auto_actions(loai_su_co)):
        if not can_auto(ten, muc, loai_su_co):
            continue
        if ten in da_chay_gan_day:
            ly_do, trang_thai = "Đã chạy cho vị trí này trong 5 phút gần nhất.", "bo_qua"
        else:
            ly_do = f"Mức Khẩn cấp, loại sự cố {loai}: action_policy cho phép tự chạy, không chờ BQL."
            trang_thai = "da_thuc_thi"
        ket_qua.append({"ten_hanh_dong": ten, "ket_qua": trang_thai, "ly_do": ly_do, "luc": _iso(now)})
    return ket_qua


def tu_van_ban_dau(
    kq3: KetQuaBuoc3 | None,
    muc_do: str,
    *,
    da_chay_gan_day: set[str],
    now: datetime,
    truoc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Các khóa tư vấn / lệnh của phan_tich khi mở sự cố, hoặc khi nâng mức (`truoc` = phan_tich cũ).

    Không gọi LLM. kq3 None (kết quả phát hiện thiếu ket_qua_agent hợp lệ): chưa biết loại sự cố →
    hướng dẫn chung, đề xuất kích chuông khu.
    """
    muc = MUC[muc_do]
    loai_su_co = incidents_of(kq3) if kq3 is not None else []
    reasons = mo_ta_ly_do(kq3.ket_qua_buoc2.ket_qua_rule) if kq3 is not None else []
    adv = template_for(loai_su_co, reasons, muc)
    de_xuat = [{"ten_hanh_dong": ten, "ly_do": ly_do_lenh} for ten, ly_do_lenh in adv.actions]
    tu_dong = _lenh_tu_dong(loai_su_co, muc_do, da_chay_gan_day, now)

    if truoc is not None:
        # Nâng mức Cao → Khẩn cấp: giữ đề xuất BQL đã thấy nếu vẫn phải chờ duyệt ở mức mới.
        cho_duyet = proposable_actions(loai_su_co) - auto_actions(loai_su_co)
        de_xuat = [item for item in truoc.get("hanh_dong_de_xuat") or [] if item["ten_hanh_dong"] in cho_duyet]
        tu_dong = [*(truoc.get("hanh_dong_tu_dong") or []), *tu_dong]

    return {
        "tu_van": {
            "nguon": "template",
            "muc_do": muc_do,
            "loai_su_co": loai_su_co,
            "giai_thich": adv.explanation,
            "huong_dan_cu_dan": adv.guide,
            "huong_dan_bo_sung": [],
        },
        "hanh_dong_tu_dong": tu_dong,
        "hanh_dong_de_xuat": de_xuat,
    }


def them_loai_su_co(
    phan_tich: dict[str, Any],
    kq3: KetQuaBuoc3,
    muc_do: str,
    *,
    da_chay_gan_day: set[str],
    now: datetime,
) -> dict[str, Any] | None:
    """Các khóa tư vấn / lệnh khi đợt có thêm loại sự cố ở đúng mức của sự cố, vd nhiệt lên Cao trong lúc
    sự cố rò gas Cao đang chờ. None nếu không có loại mới hoặc sự cố không còn ở mức `muc_do`.

    - Loại sự cố = loại đã ghi + loại mới (mọi loại đã ghi đều đạt mức của sự cố).
    - Khẩn cấp: tự chạy thêm lệnh `auto` của loại mới; lệnh đã xử lý trong sự cố này không chạy lại.
    - Đề xuất: giữ đề xuất hiện có (kể cả của LLM) nếu vẫn phải chờ duyệt, thêm đề xuất soạn sẵn của loại mới.
    - Giải thích và hướng dẫn trở về bản soạn sẵn cho đủ các loại; LLM chạy lại sau đó.
    """
    hitl = phan_tich.get("hitl") or {}
    if hitl.get("muc_do") != muc_do or muc_do not in MUC:
        return None
    tu_van = phan_tich.get("tu_van") if isinstance(phan_tich.get("tu_van"), dict) else {}
    cu = list(tu_van.get("loai_su_co") or [])
    moi = [loai for loai in incidents_of(kq3) if loai not in cu]
    if not moi:
        return None

    muc = MUC[muc_do]
    loai_su_co = cu + moi
    adv = template_for(loai_su_co, mo_ta_ly_do(kq3.ket_qua_buoc2.ket_qua_rule), muc)

    tu_dong_cu = list(phan_tich.get("hanh_dong_tu_dong") or [])
    da_xu_ly = {item["ten_hanh_dong"] for item in tu_dong_cu}
    tu_dong_moi = [
        item
        for item in _lenh_tu_dong(loai_su_co, muc_do, da_chay_gan_day, now)
        if item["ten_hanh_dong"] not in da_xu_ly
    ]

    cho_duyet = proposable_actions(loai_su_co)
    if muc == MucNguyHiem.KHAN_CAP:
        cho_duyet -= auto_actions(loai_su_co)
    de_xuat = [item for item in de_xuat_cua(phan_tich) if item["ten_hanh_dong"] in cho_duyet]
    co_san = {item["ten_hanh_dong"] for item in de_xuat}
    for ten, ly_do_lenh in template_for(moi, [], muc).actions:
        if ten in cho_duyet and ten not in co_san:
            de_xuat.append({"ten_hanh_dong": ten, "ly_do": ly_do_lenh})
            co_san.add(ten)

    return {
        "tu_van": {
            "nguon": "template",
            "muc_do": muc_do,
            "loai_su_co": loai_su_co,
            "giai_thich": adv.explanation,
            "huong_dan_cu_dan": adv.guide,
            "huong_dan_bo_sung": [],
        },
        "hanh_dong_tu_dong": [*tu_dong_cu, *tu_dong_moi],
        "hanh_dong_de_xuat": de_xuat,
    }


def da_tu_dong(phan_tich: dict[str, Any]) -> list[str]:
    """Tên lệnh code đã tự xử lý (chạy hoặc bỏ qua vì vừa chạy) — để LLM không đề xuất lại."""
    return [item["ten_hanh_dong"] for item in phan_tich.get("hanh_dong_tu_dong") or []]


# ============================================================
# LLM chạy nền
# ============================================================


def ap_dung_tu_van_llm(
    phan_tich: dict[str, Any], adv: Advice, muc_do: str, loai_su_co: Iterable[str]
) -> dict[str, Any] | None:
    """phan_tich mới với tư vấn LLM; None nếu sự cố đã đổi mức hoặc loại sự cố kể từ lúc gọi LLM
    (kết quả đã cũ, vd them_loai_su_co vừa thêm loại: đề xuất của LLM thiếu lệnh của loại mới).

    loai_su_co: loại sự cố của sự cố lúc lên lịch gọi LLM.
    LLM không đề xuất lệnh hợp lệ nào thì giữ đề xuất hiện có (yêu cầu duyệt ở mức Cao không rỗng).
    """
    tu_van = phan_tich.get("tu_van")
    hitl = phan_tich.get("hitl") or {}
    if not isinstance(tu_van, dict) or tu_van.get("muc_do") != muc_do or hitl.get("muc_do") != muc_do:
        return None
    if set(tu_van.get("loai_su_co") or []) != set(loai_su_co):
        return None
    de_xuat = [{"ten_hanh_dong": ten, "ly_do": ly_do} for ten, ly_do in adv.actions]
    return {
        **phan_tich,
        "tu_van": {**tu_van, "nguon": "llm", "giai_thich": adv.explanation, "huong_dan_bo_sung": adv.guide},
        "hanh_dong_de_xuat": de_xuat or phan_tich.get("hanh_dong_de_xuat") or [],
    }


# ============================================================
# BQL duyệt
# ============================================================


def hanh_dong_da_chay(rows: Iterable[dict[str, Any]], since: datetime) -> set[str]:
    """Lệnh đã thực thi (tự động hoặc được duyệt) từ `since`, đọc từ bản ghi incident thô của một căn
    (tên cột tiếng Anh: execution_result, decided_at) kèm phan_tich đã ghép ở khóa "phan_tich"
    (incident_store._kem_phan_tich)."""
    da_chay: set[str] = set()
    for row in rows:
        phan_tich = row.get("phan_tich") if isinstance(row.get("phan_tich"), dict) else {}
        for item in [*(phan_tich.get("hanh_dong_tu_dong") or []), *(phan_tich.get("ket_qua_hanh_dong") or [])]:
            luc = _doc_thoi_gian(item.get("luc"))
            if item.get("ket_qua") == "da_thuc_thi" and luc is not None and luc >= since:
                da_chay.add(item["ten_hanh_dong"])
        if "ket_qua_hanh_dong" not in phan_tich and row.get("execution_result") == "da_thuc_thi":
            luc = _doc_thoi_gian(row.get("decided_at"))
            if luc is not None and luc >= since:
                da_chay.add(HANH_DONG_SU_CO_CU)
    return da_chay


def ket_qua_duyet(
    can_ho: str, de_xuat: list[dict[str, Any]], da_chay_gan_day: set[str], now: datetime
) -> tuple[list[dict[str, Any]], str, str]:
    """(kết quả từng lệnh, ket_qua_thuc_thi, ly_do_thuc_thi) khi BQL duyệt cả danh sách."""
    ket_qua: list[dict[str, Any]] = []
    nhom: dict[str, list[str]] = {"da_thuc_thi": [], "gan_day": [], "ngoai_bang": []}
    for ten in dict.fromkeys(item["ten_hanh_dong"] for item in de_xuat):
        if ten not in ACTIONS:  # phòng vệ lớp cuối, như alert_hitl.node_hitl_cho_duyet
            ly_do, trang_thai, khoa = "Ngoài bảng chính sách hành động.", "bo_qua", "ngoai_bang"
        elif ten in da_chay_gan_day:
            ly_do, trang_thai, khoa = "Đã chạy cho vị trí này trong 5 phút gần nhất.", "bo_qua", "gan_day"
        else:
            ly_do, trang_thai, khoa = "BQL duyệt.", "da_thuc_thi", "da_thuc_thi"
        nhom[khoa].append(mo_ta(ten))
        ket_qua.append({"ten_hanh_dong": ten, "ket_qua": trang_thai, "ly_do": ly_do, "luc": _iso(now)})

    if not ket_qua:
        return [], "bo_qua", "Không còn lệnh chờ duyệt; các lệnh an toàn đã tự chạy ở mức Khẩn cấp."
    cau = []
    if nhom["da_thuc_thi"]:
        cau.append(f"Đã thực thi (mô phỏng) cho {ten_vi_tri(can_ho)}: {', '.join(nhom['da_thuc_thi'])}.")
    if nhom["gan_day"]:
        cau.append(f"Bỏ qua vì đã chạy cho {ten_vi_tri(can_ho)} trong 5 phút gần nhất: {', '.join(nhom['gan_day'])}.")
    if nhom["ngoai_bang"]:
        cau.append(f"Bỏ qua lệnh ngoài bảng chính sách: {', '.join(nhom['ngoai_bang'])}.")
    return ket_qua, "da_thuc_thi" if nhom["da_thuc_thi"] else "bo_qua", " ".join(cau)


# ============================================================
# Đọc bản ghi
# ============================================================


def de_xuat_cua(phan_tich: dict[str, Any]) -> list[dict[str, Any]]:
    de_xuat = phan_tich.get("hanh_dong_de_xuat")
    if isinstance(de_xuat, list):
        return de_xuat
    return [{"ten_hanh_dong": HANH_DONG_SU_CO_CU, "ly_do": None}]


def ket_qua_hanh_dong_cua(row: dict[str, Any], phan_tich: dict[str, Any]) -> list[dict[str, Any]]:
    """Kết quả từng lệnh; `row` là bản ghi incident thô (tên cột tiếng Anh)."""
    ket_qua = phan_tich.get("ket_qua_hanh_dong")
    if isinstance(ket_qua, list):
        return ket_qua
    if row.get("execution_result"):  # sự cố cũ: một kết quả chung cho chuông mô phỏng
        return [
            {
                "ten_hanh_dong": HANH_DONG_SU_CO_CU,
                "ket_qua": row["execution_result"],
                "ly_do": row.get("execution_reason"),
                "luc": row.get("decided_at"),
            }
        ]
    return []


def ban_cho_cu_dan(su_co: dict[str, Any]) -> dict[str, Any]:
    """Cư dân thấy hướng dẫn soạn sẵn; hướng dẫn LLM chỉ ở mức Khẩn cấp; không thấy giải thích cho
    BQL hay lý do đề xuất (docs/detection_architecture.md mục 4.3)."""
    ket_qua = dict(su_co)
    tu_van = su_co.get("tu_van")
    if isinstance(tu_van, dict):
        bo_sung = list(tu_van.get("huong_dan_bo_sung") or []) if su_co.get("muc_do") == "khan_cap" else []
        ket_qua["tu_van"] = {
            "nguon": tu_van.get("nguon", "template") if bo_sung else "template",
            "loai_su_co": tu_van.get("loai_su_co") or [],
            "giai_thich": None,
            "huong_dan_cu_dan": tu_van.get("huong_dan_cu_dan") or [],
            "huong_dan_bo_sung": bo_sung,
        }
    if "hanh_dong_de_xuat" in su_co:
        ket_qua["hanh_dong_de_xuat"] = [
            {"ten_hanh_dong": item["ten_hanh_dong"], "ly_do": None} for item in su_co.get("hanh_dong_de_xuat") or []
        ]
    return ket_qua
