"""Ba bảng con của incident (evidence, analysis, command) và các cột lệnh của audit; không bảng nào có cột jsonb.

Supabase: backend/src/sql/incident_bang_con.sql (audit: incident.sql); SQLite local cùng tên (local_incidents.py
dựng bảng từ các BangCon dưới đây). Cột jsonb danh sách lệnh cũ (analysis.suggested_actions / execution_actions,
audit.auto_actions) chuyển sang command / cột của audit: incident_tach_lenh.sql.

    Bảng       Dòng                                       Nguồn trong code (khóa tiếng Việt)
    evidence   mỗi mẫu bằng chứng một dòng (incident_id,  bang_chung
               position)
    analysis   mỗi sự cố một dòng (incident_id)           phan_tich, kể cả phan_tich.hitl và phan_tich.tu_van
    command    mỗi lệnh đề xuất một dòng (incident_id,    phan_tich.hanh_dong_de_xuat + phan_tich.ket_qua_hanh_dong
               position); kết quả duyệt là cột của dòng   (dong_lenh / doc_lenh)
    audit      mỗi lệnh tự chạy một dòng (audit_id)       phan_tich.hanh_dong_tu_dong (dong_audit / doc_lenh_tu_dong)

phan_tich.phien_ban, hitl.muc_do, hitl.han_duyet_luc ở cột version, severity, review_deadline của incident;
so_mau, gioi_han, hitl.muc_uu_tien, hitl.qua_han_duyet không lưu, tính lại khi đọc (KHOA_SUY_RA, doc_phan_tich;
gioi_han ở incident_store._row_to_incident). nhan_dinh_co_ban chỉ lưu khi nguon = llm: nguồn khác thì nó trùng
nhan_dinh, đọc lại bằng nhan_dinh. hanh_dong_tu_dong không ở analysis: người gọi ghi lệnh mới thành dòng audit
(dong_audit, khóa TEN_AUDIT, cùng giao dịch với incident), đọc lại từ các dòng audit theo audit_id.
Không có dòng command = cả hai danh sách rỗng (sự cố cũ không có danh sách đã được ghi sẵn lúc chuyển đổi).

Bản ghi thô (row) mang mỗi bảng con của incident ở khóa trùng tên bảng, như PostgREST trả khi
select=...,evidence(*),analysis(*),command(*),audit(*): analysis là một dòng (dict) hoặc None, evidence, command và
audit là danh sách dòng. Khi ghi, mỗi bảng là danh sách dòng chưa có khóa ngoại (analysis: một dòng; audit: dòng
thêm mới). Khóa không có cột (vd do backend khác ghi) không được lưu; có log cảnh báo.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("ai20k.incident_tables")

# Kiểu cột: quyết định cách ghi / đọc (Postgres trả đúng kiểu; SQLite lưu đúng/sai là số, danh sách là JSON).
CHU = "chu"
SO_NGUYEN = "so_nguyen"
SO_THUC = "so_thuc"
DUNG_SAI = "dung_sai"
# Thời điểm code ghi bằng isoformat(timespec="microseconds") giờ UTC (incident_pipeline._iso).
THOI_DIEM = "thoi_diem"
# Thời điểm của mẫu bằng chứng: datetime.isoformat() (sensor_detection._bang_chung).
THOI_DIEM_MAU = "thoi_diem_mau"
# Danh sách chuỗi (Postgres text[]).
DANH_SACH_CHU = "danh_sach_chu"


@dataclass(frozen=True)
class BangCon:
    ten: str
    # cột -> (đường dẫn khóa trong nguồn, "hitl.muc_uu_tien" = nguon["hitl"]["muc_uu_tien"]; kiểu)
    cot: dict[str, tuple[str, str]]
    nhieu_dong: bool = False
    bat_buoc: frozenset[str] = field(default_factory=frozenset)
    khoa_ngoai: str = "incident_id"


BANG_CHUNG = BangCon(
    "evidence",
    {
        "recorded_at": ("thoi_gian", THOI_DIEM_MAU),
        "temp_c": ("nhiet_do", SO_THUC),
        "smoke_ppm": ("khoi", SO_THUC),
        "gas_lel": ("gas", SO_THUC),
        "water_cm": ("nuoc", SO_THUC),
        "temp_threshold": ("nhiet_do_threshold", SO_NGUYEN),
        "temp_speed": ("nhiet_do_speed", SO_NGUYEN),
        "smoke_threshold": ("khoi_threshold", SO_NGUYEN),
        "smoke_speed": ("khoi_speed", SO_NGUYEN),
        "gas_threshold": ("gas_threshold", SO_NGUYEN),
        "gas_speed": ("gas_speed", SO_NGUYEN),
        "water_threshold": ("nuoc_threshold", SO_NGUYEN),
        "water_speed": ("nuoc_speed", SO_NGUYEN),
    },
    nhieu_dong=True,
    bat_buoc=frozenset({"recorded_at"}),
)
PHAN_TICH = BangCon(
    "analysis",
    {
        "source": ("nguon", CHU),
        "summary": ("nhan_dinh", CHU),
        "base_summary": ("nhan_dinh_co_ban", CHU),
        "detection_reason": ("ly_do_phat_hien", CHU),
        "anomaly": ("do_la", CHU),
        "wait_seconds": ("hitl.thoi_gian_cho_giay", SO_NGUYEN),
        "escalated_at": ("hitl.leo_thang_luc", THOI_DIEM),
        "manager_notice": ("hitl.thong_bao_bql", CHU),
        "advice_source": ("tu_van.nguon", CHU),
        "incident_types": ("tu_van.loai_su_co", DANH_SACH_CHU),
        "explanation": ("tu_van.giai_thich", CHU),
        "resident_guidance": ("tu_van.huong_dan_cu_dan", DANH_SACH_CHU),
        "extra_guidance": ("tu_van.huong_dan_bo_sung", DANH_SACH_CHU),
    },
)
# hanh_dong_de_xuat + ket_qua_hanh_dong: mỗi lệnh đề xuất một dòng, kết quả duyệt của lệnh ở cùng dòng (result NULL =
# chưa duyệt). Khóa nguồn là của một lệnh đã ghép (dong_lenh): ly_do = lý do đề xuất, ly_do_ket_qua = ly_do của kết quả.
LENH = BangCon(
    "command",
    {
        "action_name": ("ten_hanh_dong", CHU),
        "reason": ("ly_do", CHU),
        "result": ("ket_qua", CHU),
        "result_reason": ("ly_do_ket_qua", CHU),
        "executed_at": ("luc", THOI_DIEM),
    },
    nhieu_dong=True,
    bat_buoc=frozenset({"action_name"}),
)
# Cột lệnh của audit (sau action, cause): một lệnh tự chạy (phần tử của hanh_dong_tu_dong) một dòng.
LENH_TU_DONG = BangCon(
    "audit",
    {
        "action_name": ("ten_hanh_dong", CHU),
        "result": ("ket_qua", CHU),
        "reason": ("ly_do", CHU),
        "executed_at": ("luc", THOI_DIEM),
    },
    bat_buoc=frozenset({"action_name", "result", "executed_at"}),
    khoa_ngoai="audit_id",
)

# Bảng con của incident thay toàn bộ dòng mỗi lần ghi.
BANG_SU_CO = (BANG_CHUNG, PHAN_TICH, LENH)
TEN_BANG_SU_CO = frozenset(bang.ten for bang in BANG_SU_CO)
# audit: dòng của lệnh tự chạy, chỉ thêm (không thay) cùng giao dịch với incident; bản ghi thô mang các dòng
# audit của sự cố ở khóa này.
TEN_AUDIT = "audit"
# Khóa bảng (không phải cột của incident) trong kết quả luu_phan_tich / patch ghi incident.
TEN_BANG_GHI_KEM = TEN_BANG_SU_CO | {TEN_AUDIT}

# Cột của incident mà code đọc.
COT_INCIDENT = (
    "id",
    "created_at",
    "apartment_id",
    "status",
    "version",
    "severity",
    "review_deadline",
    "decided_at",
    "decided_by",
    "decision_reason",
    "execution_result",
    "execution_reason",
)
# Trường của phan_tich["hitl"] lưu ở cột riêng của incident: khóa hitl -> tên cột (phien_ban ở cột version).
_COT_HITL = {"muc_do": "severity", "han_duyet_luc": "review_deadline"}
# Không lưu, tính lại khi đọc (doc_phan_tich): so_mau = số mẫu bằng chứng; trong hitl: muc_uu_tien = khan_cap khi
# muc_do khan_cap hoặc đã leo thang (leo_thang_luc), còn lại = muc_do; qua_han_duyet = không còn han_duyet_luc
# (incident_pipeline chỉ bỏ han_duyet_luc ở đúng chỗ đặt qua_han_duyet = True). gioi_han = câu cố định
# evidence_analysis.GIOI_HAN, incident_store._row_to_incident gán khi có bằng chứng.
KHOA_SUY_RA = ("so_mau", "gioi_han")
KHOA_HITL_SUY_RA = ("muc_uu_tien", "qua_han_duyet")
# Lệnh tự chạy: lưu ở audit (dong_audit), không ở analysis.
KHOA_O_AUDIT = "hanh_dong_tu_dong"
# Lệnh đề xuất và kết quả duyệt: lưu ở command (dong_lenh), không ở analysis.
KHOA_DE_XUAT = "hanh_dong_de_xuat"
KHOA_KET_QUA = "ket_qua_hanh_dong"
_KHOA_MUC_DE_XUAT = frozenset({"ten_hanh_dong", "ly_do"})
_KHOA_MUC_KET_QUA = frozenset({"ten_hanh_dong", "ket_qua", "ly_do", "luc"})
# Bản local của nhận định; chỉ lưu khi nguon = llm (nguồn khác thì bằng nhan_dinh).
KHOA_NHAN_DINH_CO_BAN = "nhan_dinh_co_ban"


# ============================================================
# Ghi
# ============================================================


def _lay(nguon: dict[str, Any], duong_dan: str) -> Any:
    gia_tri: Any = nguon
    for khoa in duong_dan.split("."):
        if not isinstance(gia_tri, dict):
            return None
        gia_tri = gia_tri.get(khoa)
    return gia_tri


def _ghi(gia_tri: Any, kieu: str) -> Any:
    if gia_tri is None:
        return None
    if kieu == SO_NGUYEN:
        return int(gia_tri)
    if kieu == DUNG_SAI:
        return bool(gia_tri)
    # Không phải danh sách -> NULL, như incident_bang_con_chep.sql.
    if kieu == DANH_SACH_CHU:
        return [str(muc) for muc in gia_tri] if isinstance(gia_tri, list) else None
    return gia_tri


def _dong(bang: BangCon, nguon: dict[str, Any]) -> dict[str, Any]:
    return {cot: _ghi(_lay(nguon, duong_dan), kieu) for cot, (duong_dan, kieu) in bang.cot.items()}


def _khoa_la(bang: BangCon, nguon: dict[str, Any], tien_to: str = "") -> set[str]:
    """Khóa của `nguon` (kể cả khóa trong object con như hitl, tu_van) không có cột."""
    biet = {duong_dan for duong_dan, _ in bang.cot.values()}
    nhom = {duong_dan.split(".")[0] for duong_dan in biet if "." in duong_dan}
    khoa_la: set[str] = set()
    for khoa, gia_tri in nguon.items():
        if khoa in nhom:
            if isinstance(gia_tri, dict):
                khoa_la.update(f"{tien_to}{khoa}.{con}" for con in gia_tri if f"{khoa}.{con}" not in biet)
            elif gia_tri is not None:
                khoa_la.add(f"{tien_to}{khoa}")
        elif khoa not in biet:
            khoa_la.add(f"{tien_to}{khoa}")
    return khoa_la


def _danh_sach(bang: BangCon, phan_tu: list[Any], khoa_la: set[str], tien_to: str) -> list[dict[str, Any]]:
    dong = []
    for vi_tri, muc in enumerate(phan_tu):
        muc = muc if isinstance(muc, dict) else {}
        khoa_la.update(_khoa_la(bang, muc, tien_to))
        dong.append({"position": vi_tri, **_dong(bang, muc)})
    return dong


def _bao_khoa_la(khoa_la: set[str]) -> None:
    if khoa_la:
        logger.warning("Không lưu các khóa không có cột trong bảng con: %s", ", ".join(sorted(khoa_la)))


def dong_bang_chung(bang_chung: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Danh sách mẫu bằng chứng -> dòng evidence (khóa thiếu -> NULL, vd mẫu cũ chưa có nhãn)."""
    khoa_la: set[str] = set()
    dong = _danh_sach(BANG_CHUNG, bang_chung, khoa_la, "bang_chung[].")
    _bao_khoa_la(khoa_la)
    return dong


def dong_lenh(
    de_xuat: list[dict[str, Any]] | None, ket_qua: list[dict[str, Any]] | None, khoa_la: set[str] | None = None
) -> list[dict[str, Any]]:
    """hanh_dong_de_xuat + ket_qua_hanh_dong -> dòng command: mỗi lệnh đề xuất một dòng theo thứ tự; mỗi kết quả gắn
    vào dòng đầu tiên cùng tên chưa có kết quả (incident_advice.ket_qua_duyet tạo một kết quả cho mỗi tên đề xuất);
    kết quả không khớp lệnh đề xuất nào thành dòng cuối (reason NULL). Khóa lạ của từng lệnh thêm vào khoa_la."""
    khoa_la = set() if khoa_la is None else khoa_la
    gop: list[dict[str, Any]] = []
    for muc in de_xuat if isinstance(de_xuat, list) else []:
        muc = muc if isinstance(muc, dict) else {}
        khoa_la.update(f"{KHOA_DE_XUAT}[].{khoa}" for khoa in muc.keys() - _KHOA_MUC_DE_XUAT)
        gop.append({"ten_hanh_dong": muc.get("ten_hanh_dong"), "ly_do": muc.get("ly_do")})
    for muc in ket_qua if isinstance(ket_qua, list) else []:
        muc = muc if isinstance(muc, dict) else {}
        khoa_la.update(f"{KHOA_KET_QUA}[].{khoa}" for khoa in muc.keys() - _KHOA_MUC_KET_QUA)
        ten = muc.get("ten_hanh_dong")
        dich = next((g for g in gop if g["ten_hanh_dong"] == ten and "ket_qua" not in g), None)
        if dich is None:
            dich = {"ten_hanh_dong": ten, "ly_do": None}
            gop.append(dich)
        dich.update(ket_qua=muc.get("ket_qua"), ly_do_ket_qua=muc.get("ly_do"), luc=muc.get("luc"))
    return [{"position": vi_tri, **_dong(LENH, muc)} for vi_tri, muc in enumerate(gop)]


def luu_phan_tich(phan_tich: dict[str, Any], bang_chung: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """phan_tich đầy đủ (và bằng chứng) -> cột của incident (phien_ban -> version, hitl.muc_do -> severity,
    hitl.han_duyet_luc -> review_deadline; trường không có thì không ghi cột đó) + {"analysis": [một dòng],
    "command": dòng của hanh_dong_de_xuat / ket_qua_hanh_dong} (+ {"evidence": dòng} khi có bang_chung; None = không
    đụng bằng chứng). Khóa tính lại khi đọc (KHOA_SUY_RA, KHOA_HITL_SUY_RA), hanh_dong_tu_dong (người gọi ghi lệnh
    mới bằng dong_audit) và nhan_dinh_co_ban khi nguon không phải llm bỏ qua, không báo khóa không có cột."""
    bo = {*KHOA_SUY_RA, KHOA_O_AUDIT, KHOA_DE_XUAT, KHOA_KET_QUA}
    if phan_tich.get("nguon") != "llm":
        bo.add(KHOA_NHAN_DINH_CO_BAN)
    con_lai = {khoa: gia_tri for khoa, gia_tri in phan_tich.items() if khoa not in bo}
    cot: dict[str, Any] = {}
    if "phien_ban" in con_lai:
        cot["version"] = int(con_lai.pop("phien_ban"))
    hitl = con_lai.get("hitl")
    if isinstance(hitl, dict):
        hitl = {khoa: gia_tri for khoa, gia_tri in hitl.items() if khoa not in KHOA_HITL_SUY_RA}
        for khoa, ten_cot in _COT_HITL.items():
            if khoa in hitl:
                cot[ten_cot] = hitl.pop(khoa)
        con_lai["hitl"] = hitl
    khoa_la = _khoa_la(PHAN_TICH, con_lai)
    con = {
        PHAN_TICH.ten: [_dong(PHAN_TICH, con_lai)],
        LENH.ten: dong_lenh(phan_tich.get(KHOA_DE_XUAT), phan_tich.get(KHOA_KET_QUA), khoa_la),
    }
    if bang_chung is not None:
        con[BANG_CHUNG.ten] = _danh_sach(BANG_CHUNG, bang_chung, khoa_la, "bang_chung[].")
    _bao_khoa_la(khoa_la)
    return {**cot, **con}


def dong_audit(action: str, lenh: list[dict[str, Any]], nguyen_nhan: str | None = None) -> list[dict[str, Any]]:
    """Dòng audit (chưa có incident_id) cho các lệnh vừa tự chạy, mỗi lệnh một dòng: tao_su_co = lệnh lúc mở sự cố,
    tu_dong_thuc_thi = lệnh lúc sự cố đang chờ được nâng mức / thêm loại (cause = nguyen_nhan nang_muc |
    them_loai_su_co). Không có lệnh -> không có dòng."""
    khoa_la: set[str] = set()
    dong = []
    for muc in lenh:
        khoa_la.update(_khoa_la(LENH_TU_DONG, muc, f"{KHOA_O_AUDIT}[]."))
        dong.append({"action": action, "cause": nguyen_nhan, **_dong(LENH_TU_DONG, muc)})
    _bao_khoa_la(khoa_la)
    return dong


# ============================================================
# Đọc
# ============================================================


def iso_utc(gia_tri: Any, *, micro_giay: bool = True) -> Any:
    """Thời điểm đọc từ cột timestamptz về đúng dạng code ghi (UTC; micro_giay: đủ 6 chữ số như
    incident_pipeline._iso, không thì như datetime.isoformat()). Postgres bỏ số 0 cuối phần giây, nên chuỗi đọc
    ra có thể khác chuỗi đã ghi dù cùng thời điểm. Chuỗi không có múi giờ (SQLite lưu nguyên chuỗi) giữ nguyên."""
    if not isinstance(gia_tri, str) or not gia_tri:
        return gia_tri
    luc = datetime.fromisoformat(gia_tri.replace("Z", "+00:00"))
    if luc.tzinfo is None:
        return gia_tri
    luc = luc.astimezone(UTC)
    return luc.isoformat(timespec="microseconds") if micro_giay else luc.isoformat()


def _doc(gia_tri: Any, kieu: str) -> Any:
    if gia_tri is None:
        return None
    if kieu == DUNG_SAI:
        return bool(gia_tri)
    if kieu == DANH_SACH_CHU:
        return json.loads(gia_tri) if isinstance(gia_tri, str) else list(gia_tri)
    if kieu in (THOI_DIEM, THOI_DIEM_MAU):
        return iso_utc(gia_tri, micro_giay=kieu == THOI_DIEM)
    return gia_tri


def _dat(dich: dict[str, Any], duong_dan: str, gia_tri: Any) -> None:
    *nhom, khoa = duong_dan.split(".")
    for ten in nhom:
        dich = dich.setdefault(ten, {})
    dich[khoa] = gia_tri


def doc_danh_sach(bang: BangCon, dong: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Dòng bảng nhiều dòng (thứ tự bất kỳ) -> danh sách theo position, mỗi phần tử đủ khóa (cột NULL -> None)."""
    return [
        {duong_dan: _doc(d.get(cot), kieu) for cot, (duong_dan, kieu) in bang.cot.items()}
        for d in sorted(dong or [], key=lambda d: d["position"])
    ]


def doc_mot_dong(bang: BangCon, dong: dict[str, Any] | list[dict[str, Any]] | None) -> dict[str, Any]:
    """Dòng analysis -> object khóa tiếng Việt: chỉ cột khác NULL (NULL = không có khóa); object con
    (hitl, tu_van) chỉ có khi có ít nhất một cột của nó. Cột không có trong dòng (chỉ chọn vài cột) bỏ qua.
    `dong` có thể là danh sách 0-1 dòng (dạng khi ghi)."""
    if isinstance(dong, list):
        dong = dong[0] if dong else None
    ket_qua: dict[str, Any] = {}
    for cot, (duong_dan, kieu) in bang.cot.items():
        gia_tri = _doc((dong or {}).get(cot), kieu)
        if gia_tri is not None:
            _dat(ket_qua, duong_dan, gia_tri)
    return ket_qua


def ghep_bang_chung(row: dict[str, Any]) -> list[dict[str, Any]]:
    return doc_danh_sach(BANG_CHUNG, row.get(BANG_CHUNG.ten))


def doc_lenh_tu_dong(dong_audit: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Các dòng audit của một sự cố (thứ tự bất kỳ) -> hanh_dong_tu_dong: mỗi dòng một lệnh, theo audit_id."""
    return [
        {duong_dan: _doc(dong.get(cot), kieu) for cot, (duong_dan, kieu) in LENH_TU_DONG.cot.items()}
        for dong in sorted(dong_audit or [], key=lambda d: d["audit_id"])
    ]


def doc_lenh(dong: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Dòng command của một sự cố (thứ tự bất kỳ) -> (hanh_dong_de_xuat, ket_qua_hanh_dong) theo position:
    mọi dòng là lệnh đề xuất, dòng có result là thêm một kết quả."""
    de_xuat: list[dict[str, Any]] = []
    ket_qua: list[dict[str, Any]] = []
    for muc in doc_danh_sach(LENH, dong):
        de_xuat.append({"ten_hanh_dong": muc["ten_hanh_dong"], "ly_do": muc["ly_do"]})
        if muc["ket_qua"] is not None:
            ket_qua.append(
                {
                    "ten_hanh_dong": muc["ten_hanh_dong"],
                    "ket_qua": muc["ket_qua"],
                    "ly_do": muc["ly_do_ket_qua"],
                    "luc": muc["luc"],
                }
            )
    return de_xuat, ket_qua


def doc_phan_tich(row: dict[str, Any]) -> dict[str, Any]:
    """phan_tich đầy đủ của bản ghi thô: dòng analysis cùng cột version, severity, review_deadline, lệnh đề xuất /
    kết quả từ command (khi bản ghi có command; ket_qua_hanh_dong chỉ khi có kết quả), lệnh tự chạy từ audit (khi
    bản ghi có audit và có lệnh), và các khóa tính lại (so_mau khi bản ghi có evidence; hitl.muc_uu_tien /
    hitl.qua_han_duyet khi có severity / review_deadline; nhan_dinh_co_ban = nhan_dinh khi nguon không phải llm).

    Không có dòng analysis (hoặc bản ghi không chọn bảng analysis) thì chỉ có các cột của incident và lệnh.
    """
    phan_tich = doc_mot_dong(PHAN_TICH, row.get(PHAN_TICH.ten))
    if KHOA_NHAN_DINH_CO_BAN not in phan_tich and phan_tich.get("nguon") != "llm" and phan_tich.get("nhan_dinh"):
        phan_tich[KHOA_NHAN_DINH_CO_BAN] = phan_tich["nhan_dinh"]
    if LENH.ten in row:
        de_xuat, ket_qua = doc_lenh(row[LENH.ten])
        phan_tich[KHOA_DE_XUAT] = de_xuat
        if ket_qua:
            phan_tich[KHOA_KET_QUA] = ket_qua
    if lenh := doc_lenh_tu_dong(row.get(TEN_AUDIT)):
        phan_tich[KHOA_O_AUDIT] = lenh
    if "version" in row:
        phan_tich["phien_ban"] = row["version"]
    if BANG_CHUNG.ten in row:
        phan_tich["so_mau"] = len(row[BANG_CHUNG.ten] or [])
    co_cot = [cot for cot in _COT_HITL.values() if cot in row]
    hitl = phan_tich.get("hitl")
    if co_cot and (isinstance(hitl, dict) or any(row[cot] is not None for cot in co_cot)):
        hitl = dict(hitl) if isinstance(hitl, dict) else {}
        if "severity" in row:
            hitl["muc_do"] = row["severity"]
            leo_thang = row["severity"] == "khan_cap" or hitl.get("leo_thang_luc")
            hitl["muc_uu_tien"] = "khan_cap" if leo_thang else row["severity"]
        if "review_deadline" in row:
            hitl["han_duyet_luc"] = iso_utc(row["review_deadline"])
            hitl["qua_han_duyet"] = row["review_deadline"] is None
        phan_tich["hitl"] = hitl
    return phan_tich
