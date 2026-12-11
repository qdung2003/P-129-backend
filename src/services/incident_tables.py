"""Hai bảng con thay hai cột jsonb cùng tên của incident: evidence, analysis; details của audit là 2 cột của audit.

Supabase: backend/src/sql/incident_bang_con.sql (2 cột của audit: incident.sql); SQLite local cùng tên
(local_incidents.py dựng bảng từ các BangCon dưới đây). Cột jsonb cũ incident.evidence / incident.analysis /
audit.details đã xóa trên Supabase (incident_xoa_cot_jsonb_cu.sql); bảng detail cũ gộp vào audit
(incident_gop_detail_vao_audit.sql).

    Bảng       Dòng                                       Nguồn trong code (khóa tiếng Việt)
    evidence   mỗi mẫu bằng chứng một dòng (incident_id,  bang_chung
               position)
    analysis   mỗi sự cố một dòng (incident_id)           phan_tich, kể cả phan_tich.hitl và phan_tich.tu_van
    audit      cột cause, auto_actions (NULL = không có)  details của audit (nguyen_nhan, hanh_dong_tu_dong)

phan_tich.phien_ban, hitl.muc_do, hitl.han_duyet_luc ở cột version, severity, review_deadline của incident;
so_mau, gioi_han, hitl.muc_uu_tien, hitl.qua_han_duyet không lưu, tính lại khi đọc (KHOA_SUY_RA, doc_phan_tich;
gioi_han ở incident_store._row_to_incident). Ba
danh sách lệnh của phan_tich (hanh_dong_de_xuat, hanh_dong_tu_dong, ket_qua_hanh_dong) và details.hanh_dong_tu_dong
là cột jsonb, lưu nguyên danh sách; NULL = không có khóa (sự cố cũ, code suy ra từ incident_advice.de_xuat_cua /
ket_qua_hanh_dong_cua).

Bản ghi thô (row) mang mỗi bảng con của incident ở khóa trùng tên bảng, như PostgREST trả khi
select=...,evidence(*),analysis(*): analysis là một dòng (dict) hoặc None, evidence là danh sách dòng. Khi ghi,
mỗi bảng là danh sách dòng chưa có khóa ngoại (analysis: một dòng). Khóa không có cột (vd do backend khác ghi)
không được lưu; có log cảnh báo.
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
# Danh sách lệnh lưu nguyên (Postgres jsonb).
DANH_SACH_JSON = "danh_sach_json"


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
        "advice_severity": ("tu_van.muc_do", CHU),
        "incident_types": ("tu_van.loai_su_co", DANH_SACH_CHU),
        "explanation": ("tu_van.giai_thich", CHU),
        "resident_guidance": ("tu_van.huong_dan_cu_dan", DANH_SACH_CHU),
        "extra_guidance": ("tu_van.huong_dan_bo_sung", DANH_SACH_CHU),
        "suggested_actions": ("hanh_dong_de_xuat", DANH_SACH_JSON),
        "auto_actions": ("hanh_dong_tu_dong", DANH_SACH_JSON),
        "execution_actions": ("ket_qua_hanh_dong", DANH_SACH_JSON),
    },
)
# details của audit: KHÔNG phải bảng con, là 2 cột của audit (bảng detail cũ đã gộp vào); dùng BangCon để dùng lại
# _dong / doc_mot_dong.
CHI_TIET = BangCon(
    "audit",
    {"cause": ("nguyen_nhan", CHU), "auto_actions": ("hanh_dong_tu_dong", DANH_SACH_JSON)},
    khoa_ngoai="audit_id",
)

# Bảng con của incident.
BANG_SU_CO = (BANG_CHUNG, PHAN_TICH)
TEN_BANG_SU_CO = frozenset(bang.ten for bang in BANG_SU_CO)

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
    if kieu == DANH_SACH_JSON:
        return gia_tri if isinstance(gia_tri, list) else None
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


def luu_phan_tich(phan_tich: dict[str, Any], bang_chung: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """phan_tich đầy đủ (và bằng chứng) -> cột của incident (phien_ban -> version, hitl.muc_do -> severity,
    hitl.han_duyet_luc -> review_deadline; trường không có thì không ghi cột đó) + {"analysis": [một dòng]}
    (+ {"evidence": dòng} khi có bang_chung; None = không đụng bằng chứng). Khóa tính lại khi đọc (KHOA_SUY_RA,
    KHOA_HITL_SUY_RA) bỏ qua, không báo khóa không có cột."""
    con_lai = {khoa: gia_tri for khoa, gia_tri in phan_tich.items() if khoa not in KHOA_SUY_RA}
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
    con = {PHAN_TICH.ten: [_dong(PHAN_TICH, con_lai)]}
    if bang_chung is not None:
        con[BANG_CHUNG.ten] = _danh_sach(BANG_CHUNG, bang_chung, khoa_la, "bang_chung[].")
    _bao_khoa_la(khoa_la)
    return {**cot, **con}


def tach_details(details: dict[str, Any]) -> dict[str, Any] | None:
    """details của audit -> cột cause / auto_actions của audit, hoặc None khi không có nguyên nhân / lệnh."""
    _bao_khoa_la(_khoa_la(CHI_TIET, details, "details."))
    dong = _dong(CHI_TIET, details)
    return dong if any(gia_tri is not None for gia_tri in dong.values()) else None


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
    if kieu in (DANH_SACH_CHU, DANH_SACH_JSON):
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
    """Dòng analysis / cột details của audit -> object khóa tiếng Việt: chỉ cột khác NULL (NULL = không có khóa); object con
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


def doc_phan_tich(row: dict[str, Any]) -> dict[str, Any]:
    """phan_tich đầy đủ của bản ghi thô: dòng analysis cùng cột version, severity, review_deadline, và các khóa
    tính lại (so_mau khi bản ghi có evidence; hitl.muc_uu_tien / hitl.qua_han_duyet khi có severity /
    review_deadline).

    Không có dòng analysis (hoặc bản ghi không chọn bảng analysis) thì chỉ có các cột của incident.
    """
    phan_tich = doc_mot_dong(PHAN_TICH, row.get(PHAN_TICH.ten))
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


def doc_details(dong: dict[str, Any] | list[dict[str, Any]] | None) -> dict[str, Any]:
    """Cột cause / auto_actions của một dòng audit (NULL = không có) -> details của audit."""
    return doc_mot_dong(CHI_TIET, dong)
