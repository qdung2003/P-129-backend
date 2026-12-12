"""SQLite storage for incidents in local development."""

import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.services.incident_tables import (
    BANG_CHUNG,
    BANG_SU_CO,
    CHU,
    COT_INCIDENT,
    DUNG_SAI,
    HUONG_DAN,
    KHOA_DE_XUAT,
    KHOA_KET_QUA,
    LENH,
    LENH_TU_DONG,
    LOAI_SU_CO,
    LY_DO,
    SO_NGUYEN,
    SO_THUC,
    TEN_AUDIT,
    TEN_BANG_GHI_KEM,
    THOI_DIEM,
    THOI_DIEM_MAU,
    BangCon,
    dong_audit,
    dong_bang_chung,
    dong_huong_dan,
    dong_lenh,
    dong_loai,
    dong_ly_do,
    luu_phan_tich,
)

_KIEU_SQLITE = {
    CHU: "text",
    SO_NGUYEN: "integer",
    SO_THUC: "real",
    DUNG_SAI: "integer",
    THOI_DIEM: "text",
    THOI_DIEM_MAU: "text",
}


def _dinh_nghia_cot(bang: BangCon) -> list[str]:
    """Cột của bang (incident_tables) cho create table. Cột thời điểm phải đọc được bằng julianday, như timestamptz
    của Postgres."""
    dong = []
    for cot, (_, kieu) in bang.cot.items():
        rang_buoc = " not null" if cot in bang.bat_buoc else ""
        if kieu in (THOI_DIEM, THOI_DIEM_MAU):
            rang_buoc += f" check ({cot} is null or julianday({cot}) is not null)"
        dong.append(f"{cot} {_KIEU_SQLITE[kieu]}{rang_buoc}")
    return dong


def _tao_bang_con(bang: BangCon) -> str:
    """create table của một bảng con, dựng từ incident_tables (cùng cột với backend/src/sql/create_table.sql)."""
    dong = [f"{bang.khoa_ngoai} integer not null references incident(id) on delete cascade"]
    if bang.nhieu_dong:
        dong.append("position integer not null")
    dong.extend(_dinh_nghia_cot(bang))
    dong.append(f"primary key ({bang.khoa_ngoai}{', position' if bang.nhieu_dong else ''})")
    return f"create table if not exists {bang.ten} (\n    " + ",\n    ".join(dong) + "\n);"


# audit: mỗi lệnh tự chạy một dòng (cột lệnh: incident_tables.LENH_TU_DONG), như create_table.sql. Một câu lệnh (không
# executescript) để dựng lại bảng trong giao dịch chuyển file cũ (_audit_moi_lenh_mot_dong).
_TAO_AUDIT = (
    "create table if not exists audit (\n    "
    + ",\n    ".join(
        [
            "audit_id integer primary key",
            "incident_id integer not null references incident(id)",
            "action text not null",
            "cause text",
            *_dinh_nghia_cot(LENH_TU_DONG),
        ]
    )
    + "\n);"
)

SCHEMA = "\n".join(
    [
        """
create table if not exists incident (
    id integer primary key,
    created_at text not null default current_timestamp,
    apartment_id text not null,
    status text not null,
    version integer not null default 1,
    severity text,
    review_deadline text,
    decided_at text,
    decided_by text,
    decision_reason text,
    execution_result text,
    execution_reason text
);
create index if not exists incident_status_id on incident (status, id desc);
create index if not exists incident_apartment_id_id on incident (apartment_id, id desc);""",
        _TAO_AUDIT,
        *(_tao_bang_con(bang) for bang in BANG_SU_CO),
    ]
)
# Cùng tên bảng / cột tiếng Anh với backend/src/sql/create_table.sql; giá trị vẫn tiếng
# Việt. Bản ghi thô (row) mang mỗi bảng con ở khóa trùng tên bảng như PostgREST trả (incident_tables.py):
# analysis là một dòng hoặc None, các bảng con khác là danh sách dòng theo position, audit là danh sách dòng theo
# audit_id (mỗi lệnh tự chạy một dòng).

# Cột ghi khi tạo sự cố (row của incident_store còn có thể kèm khóa khác, vd trong test).
_COT_TAO = tuple(cot for cot in COT_INCIDENT if cot != "id")
# File SQLite tạo trước khi đổi tên bảng có su_co / su_co_audit (cột tiếng Việt): chép một lần sang
# incident / audit và các bảng con, giữ nguyên bảng cũ. su_co cũ không có created_at: lấy giờ dòng tao_su_co
# của su_co_audit. su_co chưa có cột phien_ban (trước khi tách cột) thì 3 trường còn trong phan_tich.
# Cột cũ -> cột mới (Supabase đã chép cùng cách).
_DOI_TEN_COT_CU = {
    "id": "id",
    "can_ho": "apartment_id",
    "trang_thai": "status",
    "quyet_dinh_luc": "decided_at",
    "quyet_dinh_boi": "decided_by",
    "ly_do_quyet_dinh": "decision_reason",
    "ket_qua_thuc_thi": "execution_result",
    "ly_do_thuc_thi": "execution_reason",
}
# Khóa du_lieu của su_co_audit cũ chép lại dữ liệu đã có trong incident (cột, phan_tich, tên hành động):
# bỏ khi chép sang audit (Supabase đã bỏ cùng danh sách).
KHOA_AUDIT_CU_TRUNG = (
    "trang_thai",
    "quyet_dinh",
    "hanh_dong",
    "ket_qua_hanh_dong",
    "ket_qua_thuc_thi",
    "ly_do_thuc_thi",
    "ly_do_quyet_dinh",
    "can_ho_phat_sinh",
    "hanh_dong_de_xuat",
    "phien_ban_da_duyet",
    "mo_phong",
)


def _cot(db: sqlite3.Connection, bang: str) -> set[str]:
    return {cot["name"] for cot in db.execute(f"pragma table_info({bang})")}


def _bang(db: sqlite3.Connection) -> set[str]:
    return {r["name"] for r in db.execute("select name from sqlite_master where type = 'table'")}


def _chi_bang_con(luu: dict[str, Any]) -> dict[str, Any]:
    return {khoa: gia_tri for khoa, gia_tri in luu.items() if khoa in TEN_BANG_GHI_KEM}


def _chi_cot(luu: dict[str, Any]) -> dict[str, Any]:
    return {khoa: gia_tri for khoa, gia_tri in luu.items() if khoa not in TEN_BANG_GHI_KEM}


def _chen(db: sqlite3.Connection, bang: str, dong: dict[str, Any]) -> int:
    lenh = db.execute(
        f"insert into {bang} ({', '.join(dong)}) values ({', '.join('?' for _ in dong)})", tuple(dong.values())
    )
    return lenh.lastrowid


def _ghi_bang_con(db: sqlite3.Connection, incident_id: int, con: dict[str, list[dict[str, Any]]]) -> None:
    """Thay toàn bộ dòng của các bảng con có trong `con` (incident_replace_children trên Supabase) và thêm các dòng
    audit trong `con` (audit_append)."""
    for bang in BANG_SU_CO:
        if bang.ten not in con:
            continue
        db.execute(f"delete from {bang.ten} where incident_id = ?", (incident_id,))
        for dong in con[bang.ten]:
            _chen(db, bang.ten, {"incident_id": incident_id, **dong})
    for dong in con.get(TEN_AUDIT) or []:
        _chen(db, TEN_AUDIT, {"incident_id": incident_id, **dong})


# ============================================================
# File SQLite cũ
# ============================================================

# Lệnh code từng suy ra cho sự cố tạo trước khi có danh sách lệnh (chuông mô phỏng của căn hộ = lệnh kích chuông khu
# trong action_policy); Supabase đã ghi sẵn cùng giá trị khi tách lệnh (2026-12-11).
HANH_DONG_SU_CO_CU = "kich_chuong_khu"


def _bu_lenh_su_co_cu(phan_tich: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """phan_tich của sự cố lưu trước khi tách bảng command, kèm đủ 2 danh sách lệnh: danh sách thiếu (không phải mảng)
    thì ghi sẵn giá trị code từng suy ra: đề xuất = chuông khu; kết quả = một kết quả chung execution_result /
    execution_reason / decided_at của incident khi đã có kết quả. Kết quả kiểu cũ ghi giờ ở thoi_gian thay vì luc."""
    phan_tich = dict(phan_tich)
    if not isinstance(phan_tich.get(KHOA_DE_XUAT), list):
        phan_tich[KHOA_DE_XUAT] = [{"ten_hanh_dong": HANH_DONG_SU_CO_CU, "ly_do": None}]
    ket_qua = phan_tich.get(KHOA_KET_QUA)
    if isinstance(ket_qua, list):
        phan_tich[KHOA_KET_QUA] = [
            {k: v for k, v in muc.items() if k != "thoi_gian"} | {"luc": muc.get("luc", muc.get("thoi_gian"))}
            for muc in ket_qua
            if isinstance(muc, dict)
        ]
    elif row.get("execution_result"):
        phan_tich[KHOA_KET_QUA] = [
            {
                "ten_hanh_dong": HANH_DONG_SU_CO_CU,
                "ket_qua": row["execution_result"],
                "ly_do": row.get("execution_reason"),
                "luc": row.get("decided_at"),
            }
        ]
    else:
        phan_tich[KHOA_KET_QUA] = []
    return phan_tich


def _chen_audit(db: sqlite3.Connection, incident_id: int, action: str, lenh: list, nguyen_nhan: str | None = None):
    for dong in dong_audit(action, lenh, nguyen_nhan):
        _chen(db, TEN_AUDIT, {"incident_id": incident_id, **dong})


def _lenh_audit_cu(dong: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]]]:
    """Dòng audit kiểu cũ -> (nguyen_nhan, lệnh): cột cause / auto_actions (JSON), hoặc cột details (JSON) cũ hơn."""
    if dong.get("cause") is not None or dong.get("auto_actions") is not None:
        return dong.get("cause"), json.loads(dong["auto_actions"]) if dong.get("auto_actions") else []
    details = json.loads(dong.get("details") or "{}")
    return details.get("nguyen_nhan"), details.get("hanh_dong_tu_dong") or []


def _audit_moi_lenh_mot_dong(db: sqlite3.Connection) -> None:
    """File SQLite tạo trước khi tách lệnh tự chạy (audit còn cột auto_actions, details, hoặc bảng detail riêng): dựng
    lại audit mỗi lệnh một dòng, giữ thứ tự (như Supabase ngày 2026-12-11); dòng không có lệnh (tạo / duyệt /
    từ chối) bỏ."""
    if "action_name" in _cot(db, "audit"):
        return
    bang = _bang(db)
    detail = {r["audit_id"]: dict(r) for r in db.execute("select * from detail")} if "detail" in bang else {}
    cu = [dict(r) for r in db.execute("select * from audit order by audit_id")]
    db.execute("drop table audit")
    if "detail" in bang:
        db.execute("drop table detail")
    db.execute(_TAO_AUDIT)
    for dong in cu:
        nguyen_nhan, lenh = _lenh_audit_cu({**dong, **detail.get(dong["audit_id"], {})})
        _chen_audit(db, dong["incident_id"], dong["action"], lenh, nguyen_nhan)


def _bu_audit_lenh_tu_dong(db: sqlite3.Connection, lenh_theo_su_co: dict[int, list[dict[str, Any]]]) -> None:
    """Sự cố có lệnh tự chạy trong phan_tich cũ mà audit chưa có dòng nào: thêm các lệnh đó với action tao_su_co
    (hanh_dong_tu_dong chỉ còn lưu ở audit)."""
    for incident_id, lenh in lenh_theo_su_co.items():
        if lenh and not db.execute("select 1 from audit where incident_id = ?", (incident_id,)).fetchone():
            _chen_audit(db, incident_id, "tao_su_co", lenh)


def _tach_cot_json_cu(db: sqlite3.Connection) -> None:
    """File SQLite tạo trước khi có bảng con: incident còn cột evidence / analysis (JSON) -> chép sang bảng con rồi
    xóa cột (cột NOT NULL không mặc định sẽ chặn câu insert mới). Lệnh tự chạy chỉ có trong analysis cũ thì bù dòng
    audit; danh sách lệnh thiếu thì ghi sẵn (_bu_lenh_su_co_cu)."""
    lenh_cu: dict[int, list[dict[str, Any]]] = {}
    cot_incident = _cot(db, "incident")
    if "evidence" in cot_incident or "analysis" in cot_incident:
        for row in [dict(r) for r in db.execute("select * from incident")]:
            con: dict[str, Any] = {}
            if "analysis" in row:
                phan_tich = _bu_lenh_su_co_cu(json.loads(row["analysis"] or "{}"), row)
                lenh_cu[row["id"]] = list(phan_tich.get("hanh_dong_tu_dong") or [])
                con.update(_chi_bang_con(luu_phan_tich(phan_tich)))
            if "evidence" in row:
                con[BANG_CHUNG.ten] = dong_bang_chung(json.loads(row["evidence"] or "[]"))
            _ghi_bang_con(db, row["id"], con)
        for cot in ("evidence", "analysis"):
            if cot in cot_incident:
                db.execute(f"alter table incident drop column {cot}")
    _bu_audit_lenh_tu_dong(db, lenh_cu)


# Cột đã bỏ (Supabase bỏ cùng các cột này ngày 2026-12-11): audit.actor = he_thong hoặc incident.decided_by;
# analysis.sample_count / limitation / priority / overdue = incident_tables.KHOA_SUY_RA, KHOA_HITL_SUY_RA;
# analysis.previous_deadline / detection_raised_at không ai đọc.
_COT_SUY_RA_CU = {
    "audit": ("actor",),
    "analysis": ("sample_count", "limitation", "priority", "overdue", "previous_deadline", "detection_raised_at"),
}


def _xoa_cot(db: sqlite3.Connection, cot_cu: dict[str, tuple[str, ...]]) -> None:
    for bang, cac_cot in cot_cu.items():
        co = _cot(db, bang)
        for cot in cac_cot:
            if cot in co:
                db.execute(f"alter table {bang} drop column {cot}")


def _xoa_cot_suy_ra(db: sqlite3.Connection) -> None:
    """File SQLite tạo trước khi bỏ các cột tính lại được."""
    _xoa_cot(db, _COT_SUY_RA_CU)


# Cột bỏ vì trùng dữ liệu (Supabase bỏ cùng các cột này ngày 2026-12-11): analysis.advice_severity = severity,
# analysis.auto_actions = lệnh tự chạy ở audit.
_COT_TRUNG_CU = {"analysis": ("advice_severity", "auto_actions")}


def _bo_cot_trung(db: sqlite3.Connection) -> None:
    """File SQLite tạo trước khi bỏ cột trùng (analysis còn cột auto_actions): bù dòng audit cho lệnh chỉ có ở
    analysis, bỏ base_summary trùng summary (nguồn không phải llm), rồi xóa cột."""
    if "auto_actions" in _cot(db, "analysis"):
        lenh = {
            r["incident_id"]: json.loads(r["auto_actions"])
            for r in db.execute("select incident_id, auto_actions from analysis where auto_actions is not null")
        }
        _bu_audit_lenh_tu_dong(db, lenh)
        if "base_summary" in _cot(db, "analysis"):
            db.execute(
                "update analysis set base_summary = null"
                " where coalesce(source, 'local') <> 'llm' and base_summary is summary"
            )
    _xoa_cot(db, _COT_TRUNG_CU)


# Cột bỏ: câu local không lưu; nhan_dinh_co_ban dựng từ evidence lúc đọc.
_COT_BO_SAU = {"analysis": ("base_summary",)}


def _bo_base_summary(db: sqlite3.Connection) -> None:
    _xoa_cot(db, _COT_BO_SAU)


# Cột jsonb danh sách lệnh đã tách (như Supabase ngày 2026-12-11): analysis.suggested_actions / execution_actions ->
# bảng command; audit.auto_actions -> cột lệnh của audit (SQLite dựng lại bảng audit, _audit_moi_lenh_mot_dong).
_COT_LENH_CU = {"analysis": ("suggested_actions", "execution_actions"), "audit": ("auto_actions",)}


def _tach_lenh_analysis(db: sqlite3.Connection) -> None:
    """File SQLite tạo trước khi có bảng command (analysis còn 2 cột danh sách lệnh JSON): chép sang command, mỗi sự
    cố (kể cả sự cố không có dòng analysis) ghi sẵn danh sách thiếu (_bu_lenh_su_co_cu), rồi xóa 2 cột."""
    cot_analysis = _cot(db, "analysis")
    if not set(_COT_LENH_CU["analysis"]) & cot_analysis:
        return
    analysis = {r["incident_id"]: dict(r) for r in db.execute("select * from analysis")}
    for row in [dict(r) for r in db.execute("select * from incident")]:
        if db.execute(f"select 1 from {LENH.ten} where incident_id = ?", (row["id"],)).fetchone():
            continue
        cu = analysis.get(row["id"], {})
        phan_tich = {
            khoa: json.loads(cu[cot])
            for khoa, cot in ((KHOA_DE_XUAT, "suggested_actions"), (KHOA_KET_QUA, "execution_actions"))
            if cu.get(cot) is not None
        }
        phan_tich = _bu_lenh_su_co_cu(phan_tich, row)
        _ghi_bang_con(db, row["id"], {LENH.ten: dong_lenh(phan_tich[KHOA_DE_XUAT], phan_tich[KHOA_KET_QUA])})
    _xoa_cot(db, {"analysis": _COT_LENH_CU["analysis"]})


# 4 cột danh sách của analysis đã tách (như Supabase ngày 2026-12-11): incident_types / resident_guidance /
# extra_guidance (mảng JSON) -> incident_type / guidance; detection_reason (mã nối bằng ";") -> detection_reason.
_COT_DANH_SACH_CU = {"analysis": ("detection_reason", "incident_types", "resident_guidance", "extra_guidance")}


def _tach_danh_sach_analysis(db: sqlite3.Connection) -> None:
    """File SQLite tạo trước khi tách 4 cột danh sách của analysis: chép sang incident_type / guidance /
    detection_reason (bảng đã có dòng của sự cố thì bỏ qua; mã lý do không tách được không chép, như dong_ly_do), rồi
    xóa 4 cột."""
    cot_cu = [cot for cot in _COT_DANH_SACH_CU["analysis"] if cot in _cot(db, "analysis")]
    if not cot_cu:
        return
    for dong in [dict(r) for r in db.execute("select * from analysis")]:

        def mang(cot: str, dong: dict[str, Any] = dong) -> Any:
            return json.loads(dong[cot]) if dong.get(cot) is not None else None

        con = {
            LOAI_SU_CO.ten: dong_loai(mang("incident_types")),
            HUONG_DAN.ten: dong_huong_dan(mang("resident_guidance"), mang("extra_guidance")),
            LY_DO.ten: dong_ly_do(dong.get("detection_reason")),
        }
        con = {
            bang: dong_moi
            for bang, dong_moi in con.items()
            if not db.execute(f"select 1 from {bang} where incident_id = ?", (dong["incident_id"],)).fetchone()
        }
        _ghi_bang_con(db, dong["incident_id"], con)
    _xoa_cot(db, {"analysis": tuple(cot_cu)})


def _chep_bang_cu(db: sqlite3.Connection) -> None:
    """Chép su_co / su_co_audit của file SQLite cũ sang incident / audit và các bảng con khi incident còn trống (audit:
    chỉ lệnh tự chạy; lệnh chỉ có trong phan_tich cũ thì bù dòng audit; danh sách lệnh thiếu thì ghi sẵn)."""
    bang = _bang(db)
    if "su_co" not in bang or db.execute("select 1 from incident limit 1").fetchone():
        return
    lenh_cu: dict[int, list[dict[str, Any]]] = {}
    for su_co in [dict(r) for r in db.execute("select * from su_co order by id")]:
        ban_ghi = {moi: su_co[cu] for cu, moi in _DOI_TEN_COT_CU.items()}
        phan_tich = _bu_lenh_su_co_cu(json.loads(su_co.get("phan_tich") or "{}"), ban_ghi)
        lenh_cu[su_co["id"]] = list(phan_tich.get("hanh_dong_tu_dong") or [])
        if su_co.get("phien_ban") is not None:  # su_co đã tách cột
            phan_tich["phien_ban"] = su_co["phien_ban"]
            hitl = phan_tich.get("hitl")
            if isinstance(hitl, dict) or su_co["muc_do"] is not None or su_co["han_duyet_luc"] is not None:
                phan_tich["hitl"] = {
                    **(hitl if isinstance(hitl, dict) else {}),
                    "muc_do": su_co["muc_do"],
                    "han_duyet_luc": su_co["han_duyet_luc"],
                }
        luu = luu_phan_tich(phan_tich, json.loads(su_co.get("bang_chung") or "[]"))
        gio_tao = None
        if "su_co_audit" in bang:
            gio_tao = db.execute(
                "select created_at from su_co_audit where su_co_id = ? and hanh_dong = 'tao_su_co' order by id limit 1",
                (su_co["id"],),
            ).fetchone()
        cot = {**ban_ghi, **_chi_cot(luu), **({"created_at": gio_tao[0]} if gio_tao else {})}
        _chen(db, "incident", cot)
        _ghi_bang_con(db, su_co["id"], _chi_bang_con(luu))
    if "su_co_audit" in bang:
        for cu in db.execute("select * from su_co_audit order by id").fetchall():
            details = {k: v for k, v in json.loads(cu["du_lieu"] or "{}").items() if k not in KHOA_AUDIT_CU_TRUNG}
            _chen_audit(
                db, cu["su_co_id"], cu["hanh_dong"], details.get("hanh_dong_tu_dong") or [], details.get("nguyen_nhan")
            )
    _bu_audit_lenh_tu_dong(db, lenh_cu)


@contextmanager
def _connect(path: str) -> Iterator[sqlite3.Connection]:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("pragma foreign_keys = on")
        db.executescript(SCHEMA)
        _audit_moi_lenh_mot_dong(db)
        _tach_cot_json_cu(db)
        _xoa_cot_suy_ra(db)
        _bo_cot_trung(db)
        _tach_lenh_analysis(db)
        _tach_danh_sach_analysis(db)
        _bo_base_summary(db)
        _chep_bang_cu(db)
        db.commit()  # chép bảng cũ (nếu có) xong trước "begin immediate" của các hàm ghi
        yield db


# ============================================================
# Đọc / ghi
# ============================================================


def _serialize(db: sqlite3.Connection, records: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    """Dòng incident -> bản ghi thô kèm các bảng con: analysis một dòng (hoặc None), các bảng con khác danh sách dòng
    theo position, audit danh sách dòng theo audit_id (incident_tables đọc như dòng PostgREST)."""
    rows = [dict(record) for record in records]
    if not rows:
        return rows
    ids = tuple(row["id"] for row in rows)
    for ten, nhieu_dong, thu_tu in [
        *((bang.ten, bang.nhieu_dong, "position" if bang.nhieu_dong else "incident_id") for bang in BANG_SU_CO),
        (TEN_AUDIT, True, "audit_id"),
    ]:
        theo_su_co: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
        for dong in db.execute(
            f"select * from {ten} where incident_id in ({', '.join('?' for _ in ids)}) order by incident_id, {thu_tu}",
            ids,
        ):
            theo_su_co[dong["incident_id"]].append(dict(dong))
        for row in rows:
            dong = theo_su_co[row["id"]]
            row[ten] = dong if nhieu_dong else (dong[0] if dong else None)
    return rows


def _doc_mot(db: sqlite3.Connection, incident_id: int) -> dict | None:
    rows = _serialize(db, db.execute("select * from incident where id = ?", (incident_id,)))
    return rows[0] if rows else None


def create(path: str, row: dict) -> dict:
    """row: cột của incident, dòng các bảng con và dòng audit (khóa = tên bảng, incident_tables.luu_phan_tich /
    dong_audit)."""
    with _connect(path) as db:
        incident_id = _chen(db, "incident", {cot: row[cot] for cot in _COT_TAO if cot in row})
        _ghi_bang_con(db, incident_id, _chi_bang_con(row))
        return _doc_mot(db, incident_id)


def get(path: str, incident_id: int) -> dict | None:
    with _connect(path) as db:
        return _doc_mot(db, incident_id)


def list_incidents(
    path: str,
    *,
    apartment: str | tuple[str, ...] | None = None,
    status: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int,
    reconciliation_ids: tuple[int, ...] | None = None,
) -> list[dict]:
    """`apartment` là một vị trí hoặc vài vị trí (cư dân: căn mình + hành lang chung)."""
    filters = [
        ("apartment_id = ?", apartment if isinstance(apartment, str) else None),
        ("status = ?", status),
        ("decided_at >= ?", start.astimezone(UTC).isoformat(timespec="microseconds") if start else None),
        ("decided_at <= ?", end.astimezone(UTC).isoformat(timespec="microseconds") if end else None),
    ]
    clauses = [clause for clause, value in filters if value is not None]
    params = [value for _, value in filters if value is not None]
    if isinstance(apartment, tuple) and apartment:
        clauses.append(f"apartment_id in ({', '.join('?' for _ in apartment)})")
        params.extend(apartment)
    if reconciliation_ids is not None:
        missing_result = (
            "status = 'da_duyet' and (execution_result is null or execution_result = '')"
        )
        pending = "status = 'cho_phe_duyet'"
        if reconciliation_ids:
            placeholders = ", ".join("?" for _ in reconciliation_ids)
            clauses.append(f"(({missing_result}) or {pending} or id in ({placeholders}))")
            params.extend(reconciliation_ids)
        else:
            clauses.append(f"(({missing_result}) or {pending})")
    where = " and ".join(clauses) or "1=1"
    with _connect(path) as db:
        return _serialize(
            db, db.execute(f"select * from incident where {where} order by id desc limit ?", (*params, limit))
        )


def list_overdue(path: str, deadline: str, limit: int) -> list[dict]:
    """Sự cố chờ duyệt có review_deadline <= deadline (chuỗi ISO cùng dạng), cũ nhất trước."""
    with _connect(path) as db:
        rows = db.execute(
            "select * from incident where status = 'cho_phe_duyet' and review_deadline <= ? order by id limit ?",
            (deadline, limit),
        )
        return _serialize(db, rows)


def update_pending(path: str, incident_id: int, version: int | None, patch: dict) -> dict | None:
    """Cập nhật sự cố đang chờ duyệt nếu cột version vẫn bằng `version` (None: không kiểm tra). patch: cột của
    incident và dòng các bảng con (bảng có mặt thì thay toàn bộ dòng), cùng giao dịch.

    Trả None khi sự cố không còn chờ duyệt hoặc đã bị nơi khác sửa trước (optimistic lock).
    """
    with _connect(path) as db:
        db.execute("begin immediate")
        row = db.execute(
            "select version from incident where id = ? and status = 'cho_phe_duyet'", (incident_id,)
        ).fetchone()
        if row is None or (version is not None and row["version"] != version):
            return None
        _update(db, incident_id, patch)
        return _doc_mot(db, incident_id)


def _update(db: sqlite3.Connection, incident_id: int, patch: dict) -> None:
    values = _chi_cot(patch)
    if values:
        columns = ", ".join(f"{field} = ?" for field in values)
        db.execute(f"update incident set {columns} where id = ?", (*values.values(), incident_id))
    _ghi_bang_con(db, incident_id, _chi_bang_con(patch))


def decide(
    path: str,
    incident_id: int,
    duyet: bool,
    build_patch: Callable[[dict | None, list[dict]], dict],
    recent_limit: int = 20,
) -> dict:
    """Ghi quyết định trong một giao dịch. build_patch nhận bản ghi hiện tại và các sự cố mới nhất
    của cùng căn (chỉ khi duyệt, để biết lệnh nào vừa chạy); ném lỗi thì giao dịch huỷ, không ghi gì. Quyết định
    không ghi audit: mọi thứ đã nằm trong incident."""
    with _connect(path) as db:
        db.execute("begin immediate")
        row = _doc_mot(db, incident_id)
        recent_rows: list[dict] = []
        if row and duyet:
            recent_rows = _serialize(
                db,
                db.execute(
                    "select * from incident where apartment_id = ? order by id desc limit ?",
                    (row["apartment_id"], recent_limit),
                ),
            )
        patch = build_patch(row, recent_rows)
        _update(db, incident_id, patch)
        return _doc_mot(db, incident_id)
