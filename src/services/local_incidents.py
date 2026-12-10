"""SQLite storage for incidents in local development."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists incident (
    id integer primary key,
    created_at text not null default current_timestamp,
    apartment_id text not null,
    status text not null,
    evidence text not null,
    analysis text not null,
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
create index if not exists incident_apartment_id_id on incident (apartment_id, id desc);
create table if not exists audit (
    audit_id integer primary key,
    incident_id integer not null references incident(id),
    action text not null,
    actor text not null,
    details text not null
);
"""
# Cùng tên cột tiếng Anh với backend/src/sql/incident.sql; khóa trong jsonb và giá trị vẫn tiếng Việt.
# audit không có cột thời gian: giờ tạo = incident.created_at, giờ quyết định = incident.decided_at, lệnh tự
# chạy = luc trong details.

_JSON_COLUMNS = ("evidence", "analysis")
# Cột ghi khi tạo sự cố (row của incident_store còn có thể kèm khóa khác, vd trong test).
_COT_TAO = ("apartment_id", "status", "evidence", "analysis", "version", "severity", "review_deadline")
# File SQLite tạo trước khi đổi tên bảng có su_co / su_co_audit (cột tiếng Việt): chép một lần sang
# incident / audit, giữ nguyên bảng cũ. su_co cũ không có created_at: lấy giờ dòng tao_su_co của su_co_audit.
# su_co chưa có cột phien_ban (trước khi tách cột) thì lấy 3 trường từ phan_tich.
# Cột cũ -> cột mới (incident_chep_tu_su_co.sql ghép cùng cách).
_DOI_TEN_COT_CU = {
    "id": "id",
    "can_ho": "apartment_id",
    "trang_thai": "status",
    "bang_chung": "evidence",
    "quyet_dinh_luc": "decided_at",
    "quyet_dinh_boi": "decided_by",
    "ly_do_quyet_dinh": "decision_reason",
    "ket_qua_thuc_thi": "execution_result",
    "ly_do_thuc_thi": "execution_reason",
}
_COT_TACH = "analysis, version, severity, review_deadline"
_TACH_DA_CO = "phan_tich, phien_ban, muc_do, han_duyet_luc"
_TACH_TU_JSON = (
    "json_remove(phan_tich, '$.phien_ban', '$.hitl.muc_do', '$.hitl.han_duyet_luc'), "
    "coalesce(json_extract(phan_tich, '$.phien_ban'), 1), json_extract(phan_tich, '$.hitl.muc_do'), "
    "json_extract(phan_tich, '$.hitl.han_duyet_luc')"
)
_GIO_TAO_TU_AUDIT = (
    "coalesce((select a.created_at from su_co_audit a where a.su_co_id = su_co.id and a.hanh_dong = 'tao_su_co'"
    " order by a.id limit 1), current_timestamp)"
)
# Khóa du_lieu của su_co_audit cũ chép lại dữ liệu đã có trong incident (cột, phan_tich, tên hành động):
# bỏ khi chép sang audit.details (cùng danh sách với incident_chep_tu_su_co.sql).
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
_CHEP_AUDIT = (
    "insert into audit (audit_id, incident_id, action, actor, details)"
    " select id, su_co_id, hanh_dong, nguoi_thuc_hien,"
    f" json_remove(du_lieu, {', '.join(repr('$.' + khoa) for khoa in KHOA_AUDIT_CU_TRUNG)}) from su_co_audit"
)


def _chep_bang_cu(db: sqlite3.Connection) -> None:
    """Chép su_co / su_co_audit của file SQLite cũ sang incident / audit khi incident còn trống."""
    bang = {r["name"] for r in db.execute("select name from sqlite_master where type = 'table'")}
    if "su_co" not in bang or db.execute("select 1 from incident limit 1").fetchone():
        return
    cot_su_co = {cot["name"] for cot in db.execute("pragma table_info(su_co)")}
    tach = _TACH_DA_CO if "phien_ban" in cot_su_co else _TACH_TU_JSON
    gio_tao = _GIO_TAO_TU_AUDIT if "su_co_audit" in bang else "current_timestamp"
    db.execute(
        f"insert into incident ({', '.join(_DOI_TEN_COT_CU.values())}, {_COT_TACH}, created_at)"
        f" select {', '.join(_DOI_TEN_COT_CU)}, {tach}, {gio_tao} from su_co"
    )
    if "su_co_audit" in bang:
        db.execute(_CHEP_AUDIT)


@contextmanager
def _connect(path: str) -> Iterator[sqlite3.Connection]:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("pragma foreign_keys = on")
        db.executescript(SCHEMA)
        _chep_bang_cu(db)
        yield db


def _serialize(row: sqlite3.Row) -> dict[str, Any]:
    return {
        **dict(row),
        "evidence": json.loads(row["evidence"]),
        "analysis": json.loads(row["analysis"]),
    }


def _audit(db: sqlite3.Connection, incident_id: int, action: str, actor: str, details: dict) -> None:
    db.execute(
        "insert into audit (incident_id, action, actor, details) values (?, ?, ?, ?)",
        (incident_id, action, actor, json.dumps(details, ensure_ascii=False)),
    )


def ghi_audit(path: str, incident_id: int, action: str, actor: str, details: dict) -> None:
    """Một dòng audit không đi kèm thay đổi incident (vd lệnh tự chạy khi sự cố đang chờ được nâng mức)."""
    with _connect(path) as db:
        _audit(db, incident_id, action, actor, details)


def create(path: str, row: dict, actor: str, audit: dict | None = None) -> dict:
    with _connect(path) as db:
        values = {
            cot: json.dumps(row[cot], ensure_ascii=False) if cot in _JSON_COLUMNS else row[cot]
            for cot in _COT_TAO
            if cot in row
        }
        insert = db.execute(
            f"insert into incident ({', '.join(values)}) values ({', '.join('?' for _ in values)})",
            tuple(values.values()),
        )
        incident_id = insert.lastrowid
        _audit(db, incident_id, "tao_su_co", actor, audit or {})
        return {"id": incident_id, **row}


def get(path: str, incident_id: int) -> dict | None:
    with _connect(path) as db:
        record = db.execute("select * from incident where id = ?", (incident_id,)).fetchone()
        return _serialize(record) if record is not None else None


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
        missing_result = "status = 'da_duyet' and execution_result is null"
        if reconciliation_ids:
            placeholders = ", ".join("?" for _ in reconciliation_ids)
            clauses.append(f"(({missing_result}) or id in ({placeholders}))")
            params.extend(reconciliation_ids)
        else:
            clauses.append(f"({missing_result})")
    where = " and ".join(clauses) or "1=1"
    with _connect(path) as db:
        rows = db.execute(f"select * from incident where {where} order by id desc limit ?", (*params, limit))
        return [_serialize(row) for row in rows]


def list_overdue(path: str, deadline: str, limit: int) -> list[dict]:
    """Sự cố chờ duyệt có review_deadline <= deadline (chuỗi ISO cùng dạng), cũ nhất trước."""
    with _connect(path) as db:
        rows = db.execute(
            "select * from incident where status = 'cho_phe_duyet' and review_deadline <= ? order by id limit ?",
            (deadline, limit),
        )
        return [_serialize(row) for row in rows]


def update_pending(path: str, incident_id: int, version: int, patch: dict) -> dict | None:
    """Cập nhật sự cố đang chờ duyệt nếu cột version vẫn bằng `version`.

    Trả None khi sự cố không còn chờ duyệt hoặc đã bị nơi khác sửa trước (optimistic lock).
    """
    with _connect(path) as db:
        db.execute("begin immediate")
        record = db.execute(
            "select * from incident where id = ? and status = 'cho_phe_duyet'", (incident_id,)
        ).fetchone()
        if record is None:
            return None
        row = _serialize(record)
        if row["version"] != version:
            return None
        _update(db, incident_id, patch)
        return {**row, **patch}


def _update(db: sqlite3.Connection, incident_id: int, patch: dict) -> None:
    values = {
        field: json.dumps(value, ensure_ascii=False) if field in _JSON_COLUMNS else value
        for field, value in patch.items()
    }
    columns = ", ".join(f"{field} = ?" for field in values)
    db.execute(f"update incident set {columns} where id = ?", (*values.values(), incident_id))


def decide(
    path: str,
    incident_id: int,
    action: str,
    actor: str,
    build_patch: Callable[[dict | None, list[dict]], dict],
    recent_limit: int = 20,
) -> dict:
    """Ghi quyết định trong một giao dịch. build_patch nhận bản ghi hiện tại và các sự cố mới nhất
    của cùng căn (để biết lệnh nào vừa chạy); ném lỗi thì giao dịch huỷ, không ghi gì. Audit của quyết
    định có details rỗng: mọi thứ đã nằm trong incident."""
    with _connect(path) as db:
        db.execute("begin immediate")
        record = db.execute("select * from incident where id = ?", (incident_id,)).fetchone()
        row = _serialize(record) if record is not None else None
        recent_rows: list[dict] = []
        if row and action == "dong_y":
            recent_rows = [
                _serialize(item)
                for item in db.execute(
                    "select * from incident where apartment_id = ? order by id desc limit ?",
                    (row["apartment_id"], recent_limit),
                )
            ]
        patch = build_patch(row, recent_rows)
        _update(db, incident_id, patch)
        _audit(db, incident_id, action, actor, {})
        return {**row, **patch}
