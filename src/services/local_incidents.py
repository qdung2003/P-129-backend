"""SQLite storage for incidents in local development."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists su_co (
    id integer primary key,
    can_ho text not null,
    trang_thai text not null,
    bang_chung text not null,
    phan_tich text not null,
    phien_ban integer not null default 1,
    muc_do text,
    han_duyet_luc text,
    quyet_dinh_luc text,
    quyet_dinh_boi text,
    ly_do_quyet_dinh text,
    ket_qua_thuc_thi text,
    ly_do_thuc_thi text
);
create index if not exists su_co_trang_thai_id on su_co (trang_thai, id desc);
create index if not exists su_co_can_ho_id on su_co (can_ho, id desc);
create table if not exists su_co_audit (
    id integer primary key,
    su_co_id integer not null references su_co(id),
    hanh_dong text not null,
    nguoi_thuc_hien text not null,
    du_lieu text not null,
    created_at text not null default current_timestamp
);
"""

_JSON_COLUMNS = ("bang_chung", "phan_tich")
# Cột ghi khi tạo sự cố (row của incident_store còn có thể kèm khóa khác, vd trong test).
_COT_TAO = ("can_ho", "trang_thai", "bang_chung", "phan_tich", "phien_ban", "muc_do", "han_duyet_luc")
# Cột đã bỏ khỏi su_co (như backend/src/sql/su_co_rut_gon.sql); file SQLite tạo trước đó vẫn còn.
_COT_DA_BO = ("de_xuat", "quyet_dinh", "updated_at")
# File SQLite tạo trước khi tách cột (như backend/src/sql/su_co_tach_cot.sql): thêm cột, chép giá trị
# từ phan_tich rồi xóa khỏi phan_tich.
_TACH_COT = """
alter table su_co add column phien_ban integer not null default 1;
alter table su_co add column muc_do text;
alter table su_co add column han_duyet_luc text;
update su_co set
    phien_ban = coalesce(json_extract(phan_tich, '$.phien_ban'), 1),
    muc_do = json_extract(phan_tich, '$.hitl.muc_do'),
    han_duyet_luc = json_extract(phan_tich, '$.hitl.han_duyet_luc'),
    phan_tich = json_remove(phan_tich, '$.phien_ban', '$.hitl.muc_do', '$.hitl.han_duyet_luc');
"""


def _nang_cap(db: sqlite3.Connection) -> None:
    """Đưa file SQLite tạo bằng schema cũ về schema hiện tại."""
    co_san = {cot["name"] for cot in db.execute("pragma table_info(su_co)")}
    for cot in _COT_DA_BO:
        if cot in co_san:
            db.execute(f"alter table su_co drop column {cot}")
    if "phien_ban" not in co_san:
        db.executescript(_TACH_COT)


@contextmanager
def _connect(path: str) -> Iterator[sqlite3.Connection]:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("pragma foreign_keys = on")
        db.executescript(SCHEMA)
        _nang_cap(db)
        yield db


def _serialize(row: sqlite3.Row) -> dict[str, Any]:
    return {
        **dict(row),
        "bang_chung": json.loads(row["bang_chung"]),
        "phan_tich": json.loads(row["phan_tich"]),
    }


def _audit(db: sqlite3.Connection, incident_id: int, action: str, actor: str, payload: dict) -> None:
    db.execute(
        "insert into su_co_audit (su_co_id, hanh_dong, nguoi_thuc_hien, du_lieu) values (?, ?, ?, ?)",
        (incident_id, action, actor, json.dumps(payload, ensure_ascii=False)),
    )


def ghi_audit(path: str, incident_id: int, action: str, actor: str, payload: dict) -> None:
    """Một dòng audit không đi kèm thay đổi su_co (vd lệnh tự chạy khi sự cố đang chờ được nâng mức)."""
    with _connect(path) as db:
        _audit(db, incident_id, action, actor, payload)


def create(path: str, row: dict, actor: str, audit: dict | None = None) -> dict:
    with _connect(path) as db:
        values = {
            cot: json.dumps(row[cot], ensure_ascii=False) if cot in _JSON_COLUMNS else row[cot]
            for cot in _COT_TAO
            if cot in row
        }
        insert = db.execute(
            f"insert into su_co ({', '.join(values)}) values ({', '.join('?' for _ in values)})",
            tuple(values.values()),
        )
        incident_id = insert.lastrowid
        _audit(db, incident_id, "tao_su_co", actor, audit or {})
        return {"id": incident_id, **row}


def get(path: str, incident_id: int) -> dict | None:
    with _connect(path) as db:
        record = db.execute("select * from su_co where id = ?", (incident_id,)).fetchone()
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
        ("can_ho = ?", apartment if isinstance(apartment, str) else None),
        ("trang_thai = ?", status),
        ("quyet_dinh_luc >= ?", start.astimezone(UTC).isoformat(timespec="microseconds") if start else None),
        ("quyet_dinh_luc <= ?", end.astimezone(UTC).isoformat(timespec="microseconds") if end else None),
    ]
    clauses = [clause for clause, value in filters if value is not None]
    params = [value for _, value in filters if value is not None]
    if isinstance(apartment, tuple) and apartment:
        clauses.append(f"can_ho in ({', '.join('?' for _ in apartment)})")
        params.extend(apartment)
    if reconciliation_ids is not None:
        missing_result = "trang_thai = 'da_duyet' and ket_qua_thuc_thi is null"
        if reconciliation_ids:
            placeholders = ", ".join("?" for _ in reconciliation_ids)
            clauses.append(f"(({missing_result}) or id in ({placeholders}))")
            params.extend(reconciliation_ids)
        else:
            clauses.append(f"({missing_result})")
    where = " and ".join(clauses) or "1=1"
    with _connect(path) as db:
        rows = db.execute(f"select * from su_co where {where} order by id desc limit ?", (*params, limit))
        return [_serialize(row) for row in rows]


def list_overdue(path: str, deadline: str, limit: int) -> list[dict]:
    """Sự cố chờ duyệt có han_duyet_luc <= deadline (chuỗi ISO cùng dạng), cũ nhất trước."""
    with _connect(path) as db:
        rows = db.execute(
            "select * from su_co where trang_thai = 'cho_phe_duyet' and han_duyet_luc <= ? order by id limit ?",
            (deadline, limit),
        )
        return [_serialize(row) for row in rows]


def update_pending(path: str, incident_id: int, version: int, patch: dict) -> dict | None:
    """Cập nhật sự cố đang chờ duyệt nếu cột phien_ban vẫn bằng `version`.

    Trả None khi sự cố không còn chờ duyệt hoặc đã bị nơi khác sửa trước (optimistic lock).
    """
    with _connect(path) as db:
        db.execute("begin immediate")
        record = db.execute(
            "select * from su_co where id = ? and trang_thai = 'cho_phe_duyet'", (incident_id,)
        ).fetchone()
        if record is None:
            return None
        row = _serialize(record)
        if row["phien_ban"] != version:
            return None
        _update(db, incident_id, patch)
        return {**row, **patch}


def _update(db: sqlite3.Connection, incident_id: int, patch: dict) -> None:
    values = {
        field: json.dumps(value, ensure_ascii=False) if field in _JSON_COLUMNS else value
        for field, value in patch.items()
    }
    columns = ", ".join(f"{field} = ?" for field in values)
    db.execute(f"update su_co set {columns} where id = ?", (*values.values(), incident_id))


def decide(
    path: str,
    incident_id: int,
    action: str,
    actor: str,
    build_patch: Callable[[dict | None, list[dict]], tuple[dict, dict]],
    recent_limit: int = 20,
) -> dict:
    """Ghi quyết định trong một giao dịch. build_patch nhận bản ghi hiện tại và các sự cố mới nhất
    của cùng căn (để biết lệnh nào vừa chạy); ném lỗi thì giao dịch huỷ, không ghi gì."""
    with _connect(path) as db:
        db.execute("begin immediate")
        record = db.execute("select * from su_co where id = ?", (incident_id,)).fetchone()
        row = _serialize(record) if record is not None else None
        recent_rows: list[dict] = []
        if row and action == "dong_y":
            recent_rows = [
                _serialize(item)
                for item in db.execute(
                    "select * from su_co where can_ho = ? order by id desc limit ?", (row["can_ho"], recent_limit)
                )
            ]
        patch, audit = build_patch(row, recent_rows)
        _update(db, incident_id, patch)
        _audit(db, incident_id, action, actor, audit)
        return {**row, **patch}
