"""Lớp truy cập CSDL CHỈ-ĐỌC của chatbot. Đây là nơi DUY NHẤT chatbot chạm vào database.

Chatbot chỉ được đọc đúng 2 bảng (ALLOWED_TABLES):
    - sensor_data_second : từng bản tin cảm biến, giữ từ 00:00 hôm qua đến nay  -> "hiện tại"
    - sensor_data_minute : số đo gộp theo phút, chỉ các ngày đã qua, giữ 1-2 tháng -> "lịch sử"

Bảo vệ nhiều lớp (LLM KHÔNG tự viết SQL):
    1. Mọi câu SQL là hằng số trong file này, tham số hoá bằng bind variable.
    2. _chay() từ chối câu không phải SELECT, có nhiều lệnh, từ khoá ghi/DDL, hoặc đọc bảng ngoài danh sách.
    3. Mỗi lần truy cập mở transaction `SET TRANSACTION READ ONLY` + `SET LOCAL statement_timeout`
       (dùng được cả với Supabase pooler vì không phụ thuộc tham số khởi động kết nối).
    4. Khuyến nghị: dùng tài khoản Postgres riêng chỉ có SELECT trên 2 bảng (src/sql/chatbot_readonly.sql),
       khi đó quyền được ép cả ở phía database.

Thời gian: bảng theo giây lưu timestamptz (UTC); bảng theo phút lưu ngày + phút theo giờ Việt Nam.
Mọi thời điểm trả ra đều là giờ Việt Nam (Asia/Ho_Chi_Minh).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Connection, Engine

from src.chatbot.settings import get_chatbot_settings
from src.config import get_settings
from src.services import so_do_gan_nhat

GIO_VN = ZoneInfo("Asia/Ho_Chi_Minh")

TABLE_GIAY = "sensor_data_second"
TABLE_PHUT = "sensor_data_minute"
ALLOWED_TABLES = frozenset({TABLE_GIAY, TABLE_PHUT})

# (khóa trả về cho LLM, tên cột gốc). Khóa tiếng Việt để LLM không lặp lại tên cột thật.
CAM_BIEN: tuple[tuple[str, str], ...] = (
    ("nhiet_do_C", "temp_c"),
    ("khoi_ppm", "smoke_ppm"),
    ("gas_pct_LEL", "gas_lel"),
    ("muc_nuoc_cm", "water_cm"),
)

BUCKET_GIAY = {"summary", "raw", "minute", "hour", "day"}
BUCKET_PHUT = {"summary", "hour", "day"}


# --------------------------------------------------------------------------------------
# Kết nối
# --------------------------------------------------------------------------------------
_engine: Engine | None = None
_engine_lock = threading.Lock()


def _database_url() -> URL:
    base = get_settings()
    chat = get_chatbot_settings()
    if chat.chatbot_db_user:
        user, password = chat.chatbot_db_user, chat.chatbot_db_password
    else:
        user, password = base.db_user, base.db_password
    if not base.db_host:
        raise RuntimeError("Thiếu DB_HOST trong .env")
    sslmode = "prefer" if base.db_host in {"localhost", "127.0.0.1", "::1"} else "require"
    return URL.create(
        "postgresql+psycopg2",
        username=user,
        password=password,
        host=base.db_host,
        port=base.db_port,
        database=base.db_name,
        query={"sslmode": sslmode},
    )


def get_engine() -> Engine:
    global _engine
    with _engine_lock:
        if _engine is None:
            # Pool nhỏ: gói Supabase/Render miễn phí giới hạn số kết nối.
            _engine = create_engine(
                _database_url(), pool_size=2, max_overflow=1, pool_pre_ping=True, pool_recycle=300
            )
        return _engine


def dong_ket_noi() -> None:
    global _engine
    with _engine_lock:
        if _engine is not None:
            _engine.dispose()
            _engine = None


@contextmanager
def _phien_chi_doc() -> Iterator[Connection]:
    timeout_ms = int(get_chatbot_settings().chatbot_statement_timeout_ms)
    with get_engine().connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
            yield conn


# --------------------------------------------------------------------------------------
# Kiểm tra câu SQL trước khi chạy (lớp bảo vệ thứ 2)
# --------------------------------------------------------------------------------------
_TU_KHOA_CAM = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|call|do|merge|"
    r"vacuum|listen|notify|lock|reindex|cluster|refresh|execute|prepare|set|reset|"
    r"pg_[a-z_]+|dblink|lo_[a-z_]+)\b",
    re.IGNORECASE,
)
_THAM_CHIEU_BANG = re.compile(r'\b(?:from|join)\s+("?[\w.]+"?)', re.IGNORECASE)


def kiem_tra_sql(sql: str) -> None:
    """Ném RuntimeError nếu câu SQL không phải SELECT thuần trên đúng 2 bảng được phép."""
    s = sql.strip()
    if s.endswith(";"):
        s = s[:-1]
    if not re.match(r"(?is)^select\b", s) or ";" in s or "--" in s or "/*" in s:
        raise RuntimeError("SQL chatbot bị chặn: chỉ cho phép một câu SELECT.")
    if _TU_KHOA_CAM.search(s):
        raise RuntimeError("SQL chatbot bị chặn: chứa từ khoá không được phép.")
    bang = {t.strip('"').split(".")[-1].lower() for t in _THAM_CHIEU_BANG.findall(s)}
    if not bang or not bang <= ALLOWED_TABLES:
        raise RuntimeError("SQL chatbot bị chặn: chỉ được đọc 2 bảng cảm biến được phép.")


def _chay(conn: Connection, sql: str, **params: Any) -> list[dict[str, Any]]:
    kiem_tra_sql(sql)
    return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


# --------------------------------------------------------------------------------------
# Định dạng đầu ra
# --------------------------------------------------------------------------------------
def _so(value: Any, nd: int = 2) -> float | None:
    return None if value is None else round(float(value), nd)


def _gio_vn(moment: datetime | None) -> str | None:
    """timestamptz -> 'YYYY-MM-DD HH:MM:SS' giờ Việt Nam."""
    if moment is None:
        return None
    if moment.tzinfo is None:  # không nên xảy ra với timestamptz; coi là UTC cho chắc
        moment = moment.replace(tzinfo=ZoneInfo("UTC"))
    return moment.astimezone(GIO_VN).strftime("%Y-%m-%d %H:%M:%S")


def _gio_vn_naive(moment: datetime | None) -> str | None:
    """timestamp (đã ở giờ Việt Nam) -> chuỗi."""
    return None if moment is None else moment.strftime("%Y-%m-%d %H:%M")


def _ten_vi_tri(apartment_id: int) -> str:
    return "hành lang chung" if apartment_id == 0 else f"căn hộ {apartment_id}"


def _khoi_thong_ke(row: dict[str, Any], prefix: str, with_peak: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "min": _so(row.get(f"{prefix}_min")),
        "max": _so(row.get(f"{prefix}_max")),
        "tb": _so(row.get(f"{prefix}_avg")),
    }
    if with_peak:
        out["luc_max"] = row.get(f"{prefix}_max_at")
    return out


# --------------------------------------------------------------------------------------
# Truy vấn: bảng theo giây ("hiện tại")
# --------------------------------------------------------------------------------------
_COT_GIAY = ", ".join(col for _, col in CAM_BIEN)

_SQL_MOI_NHAT = (
    f"SELECT created_at, {_COT_GIAY} FROM {TABLE_GIAY} "
    "WHERE apartment_id = :id ORDER BY created_at DESC LIMIT 1"
)
_SQL_PHAM_VI_GIAY = (
    f"SELECT min(created_at) AS som_nhat, max(created_at) AS moi_nhat FROM {TABLE_GIAY} "
    "WHERE apartment_id = :id"
)
_SQL_PHAM_VI_PHUT = (
    f"SELECT min(date_created) AS som_nhat, max(date_created) AS moi_nhat FROM {TABLE_PHUT} "
    "WHERE apartment_id = :id"
)
_SQL_THO = (
    f"SELECT created_at, {_COT_GIAY} FROM {TABLE_GIAY} "
    "WHERE apartment_id = :id AND created_at >= :s AND created_at < :e "
    "ORDER BY created_at DESC LIMIT :lim"
)

_LOC_GIAY = "apartment_id = :id AND created_at >= :s AND created_at < :e"


def _agg_giay() -> str:
    return ", ".join(
        f"min({c}) AS {c}_min, max({c}) AS {c}_max, avg({c}) AS {c}_avg" for _, c in CAM_BIEN
    )


def _sql_tong_hop_giay() -> str:
    dinh = ", ".join(
        f"(SELECT created_at FROM {TABLE_GIAY} WHERE {_LOC_GIAY} AND {c} IS NOT NULL "
        f"ORDER BY {c} DESC, created_at LIMIT 1) AS {c}_max_at"
        for _, c in CAM_BIEN
    )
    return f"SELECT count(*) AS n, {_agg_giay()}, {dinh} FROM {TABLE_GIAY} WHERE {_LOC_GIAY}"


def _sql_theo_moc_giay(unit: str) -> str:
    if unit not in {"minute", "hour", "day"}:
        raise ValueError(unit)
    return (
        f"SELECT date_trunc('{unit}', created_at AT TIME ZONE 'Asia/Ho_Chi_Minh') AS moc, "
        f"count(*) AS n, {_agg_giay()} FROM {TABLE_GIAY} WHERE {_LOC_GIAY} "
        "GROUP BY 1 ORDER BY 1 DESC LIMIT :lim"
    )


def doc_moi_nhat(ids: list[int]) -> list[dict[str, Any]]:
    """Cùng nguồn trực tiếp với Tổng quan; chỉ vị trí thiếu trong RAM mới đọc bảng theo giây."""
    live = {row["can_ho"]: row for row in so_do_gan_nhat.moi_nhat(None, 5)}
    ket_qua: dict[int, dict[str, Any]] = {}
    for i in ids:
        if row := live.get(str(i)):
            ket_qua[i] = {
                "vi_tri": str(i), "ten_vi_tri": _ten_vi_tri(i), "co_du_lieu": True,
                "ghi_nhan_luc": _gio_vn(datetime.fromisoformat(row["thoi_gian"].replace("Z", "+00:00"))),
                "nhiet_do_C": _so(row["nhiet_do"]), "khoi_ppm": _so(row["khoi"]),
                "gas_pct_LEL": _so(row["gas"]), "muc_nuoc_cm": _so(row["nuoc"]),
            }
    missing = [i for i in ids if i not in ket_qua]
    if missing:
        with _phien_chi_doc() as conn:
            for i in missing:
                rows = _chay(conn, _SQL_MOI_NHAT, id=i)
                item: dict[str, Any] = {"vi_tri": str(i), "ten_vi_tri": _ten_vi_tri(i), "co_du_lieu": bool(rows)}
                if rows:
                    r = rows[0]
                    item["ghi_nhan_luc"] = _gio_vn(r["created_at"])
                    item.update({key: _so(r[col]) for key, col in CAM_BIEN})
                ket_qua[i] = item
    return [ket_qua[i] for i in ids]


def doc_pham_vi(ids: list[int]) -> list[dict[str, Any]]:
    """Khoảng thời gian dữ liệu hiện có của từng vị trí ở cả 2 bảng."""
    ket_qua: list[dict[str, Any]] = []
    with _phien_chi_doc() as conn:
        for i in ids:
            g = _chay(conn, _SQL_PHAM_VI_GIAY, id=i)[0]
            p = _chay(conn, _SQL_PHAM_VI_PHUT, id=i)[0]
            ket_qua.append(
                {
                    "vi_tri": str(i),
                    "ten_vi_tri": _ten_vi_tri(i),
                    "du_lieu_theo_giay": {"tu": _gio_vn(g["som_nhat"]), "den": _gio_vn(g["moi_nhat"])},
                    "du_lieu_tong_hop_theo_phut": {
                        "tu_ngay": p["som_nhat"].isoformat() if p["som_nhat"] else None,
                        "den_ngay": p["moi_nhat"].isoformat() if p["moi_nhat"] else None,
                    },
                }
            )
    return ket_qua


def doc_khoang_giay(
    apartment_id: int, start: datetime, end: datetime, bucket: str, limit: int
) -> dict[str, Any]:
    """Số đo trong [start, end) từ bảng theo giây. bucket: summary | raw | minute | hour | day."""
    if bucket not in BUCKET_GIAY:
        raise ValueError(bucket)
    base: dict[str, Any] = {"vi_tri": str(apartment_id), "ten_vi_tri": _ten_vi_tri(apartment_id)}
    with _phien_chi_doc() as conn:
        if bucket == "summary":
            r = _chay(conn, _sql_tong_hop_giay(), id=apartment_id, s=start, e=end)[0]
            if not r["n"]:
                return {**base, "so_ban_tin": 0, "ghi_chu": "Không có dữ liệu trong khoảng này"}
            out: dict[str, Any] = {**base, "so_ban_tin": int(r["n"])}
            for key, col in CAM_BIEN:
                r[f"{col}_max_at"] = _gio_vn(r[f"{col}_max_at"])
                out[key] = _khoi_thong_ke(r, col, with_peak=True)
            return out

        if bucket == "raw":
            rows = _chay(conn, _SQL_THO, id=apartment_id, s=start, e=end, lim=limit + 1)
            cat = len(rows) > limit
            rows = rows[:limit]
            cac = []
            for r in rows:
                item = {"luc": _gio_vn(r["created_at"])}
                item.update({key: _so(r[col]) for key, col in CAM_BIEN})
                cac.append(item)
            return {**base, "cac_ban_tin": cac, "bi_cat_bot": cat}

        rows = _chay(conn, _sql_theo_moc_giay(bucket), id=apartment_id, s=start, e=end, lim=limit + 1)
        cat = len(rows) > limit
        rows = rows[:limit]
        cac = []
        for r in rows:
            item = {"moc": _gio_vn_naive(r["moc"]), "so_ban_tin": int(r["n"])}
            item.update({key: _khoi_thong_ke(r, col, with_peak=False) for key, col in CAM_BIEN})
            cac.append(item)
        return {**base, "cac_moc": cac, "bi_cat_bot": cat}


# --------------------------------------------------------------------------------------
# Truy vấn: bảng theo phút ("lịch sử")
# --------------------------------------------------------------------------------------
_LOC_PHUT = "apartment_id = :id AND date_created >= :d1 AND date_created <= :d2"


def _agg_phut() -> str:
    # Trung bình có trọng số theo số mẫu (samples) của từng phút; phút không có mẫu bị bỏ qua.
    return ", ".join(
        f"min({c}_min) AS {c}_min, max({c}_max) AS {c}_max, "
        f"(sum({c}_avg::double precision * {c}_samples) / "
        f"NULLIF(sum({c}_samples) FILTER (WHERE {c}_avg IS NOT NULL), 0)) AS {c}_avg"
        for _, c in CAM_BIEN
    )


def _sql_tong_hop_phut() -> str:
    dinh = ", ".join(
        f"(SELECT to_char(date_created, 'YYYY-MM-DD') || ' ' || "
        f"lpad((minute_created / 60)::text, 2, '0') || ':' || lpad((minute_created % 60)::text, 2, '0') "
        f"FROM {TABLE_PHUT} WHERE {_LOC_PHUT} AND {c}_max IS NOT NULL "
        f"ORDER BY {c}_max DESC, date_created, minute_created LIMIT 1) AS {c}_max_at"
        for _, c in CAM_BIEN
    )
    return f"SELECT count(*) AS n, {_agg_phut()}, {dinh} FROM {TABLE_PHUT} WHERE {_LOC_PHUT}"


def _sql_theo_moc_phut(unit: str) -> str:
    if unit == "day":
        nhom, chon = "date_created", "date_created AS ngay, 0 AS gio"
    elif unit == "hour":
        nhom, chon = "date_created, (minute_created / 60)", "date_created AS ngay, (minute_created / 60) AS gio"
    else:
        raise ValueError(unit)
    return (
        f"SELECT {chon}, count(*) AS n, {_agg_phut()} FROM {TABLE_PHUT} WHERE {_LOC_PHUT} "
        f"GROUP BY {nhom} ORDER BY {nhom} DESC LIMIT :lim"
    )


def doc_khoang_phut(
    apartment_id: int, d1: date, d2: date, bucket: str, limit: int
) -> dict[str, Any]:
    """Số đo gộp theo phút từ ngày d1 đến d2 (gồm cả hai đầu). bucket: summary | hour | day."""
    if bucket not in BUCKET_PHUT:
        raise ValueError(bucket)
    base: dict[str, Any] = {"vi_tri": str(apartment_id), "ten_vi_tri": _ten_vi_tri(apartment_id)}
    with _phien_chi_doc() as conn:
        if bucket == "summary":
            r = _chay(conn, _sql_tong_hop_phut(), id=apartment_id, d1=d1, d2=d2)[0]
            if not r["n"]:
                return {**base, "so_phut_co_du_lieu": 0, "ghi_chu": "Không có dữ liệu trong khoảng này"}
            out: dict[str, Any] = {**base, "so_phut_co_du_lieu": int(r["n"])}
            for key, col in CAM_BIEN:
                out[key] = _khoi_thong_ke(r, col, with_peak=True)
            return out

        rows = _chay(conn, _sql_theo_moc_phut(bucket), id=apartment_id, d1=d1, d2=d2, lim=limit + 1)
        cat = len(rows) > limit
        rows = rows[:limit]
        cac = []
        for r in rows:
            moc = r["ngay"].isoformat() if bucket == "day" else f"{r['ngay'].isoformat()} {int(r['gio']):02d}:00"
            item = {"moc": moc, "so_phut_co_du_lieu": int(r["n"])}
            item.update({key: _khoi_thong_ke(r, col, with_peak=False) for key, col in CAM_BIEN})
            cac.append(item)
        return {**base, "cac_moc": cac, "bi_cat_bot": cat}


# --------------------------------------------------------------------------------------
# Kiểm tra quyền của tài khoản DB (chỉ cho script kiểm tra và cảnh báo khởi động; LLM không với tới)
# --------------------------------------------------------------------------------------
def kiem_tra_quyen() -> dict[str, Any]:
    """Tài khoản DB của chatbot có đúng nguyên tắc 'chỉ SELECT trên 2 bảng' không?

    Trả về: user, la_superuser, bypass_rls, doc_duoc (các bảng public đọc được), ghi_duoc (bảng có quyền
    INSERT/UPDATE/DELETE/TRUNCATE), doc_thua (đọc được nhưng ngoài 2 bảng), dat_chuan (bool).
    """
    with _phien_chi_doc() as conn:
        thong_tin = conn.execute(
            text("SELECT current_user AS u, r.rolsuper AS su, r.rolbypassrls AS bp FROM pg_roles r WHERE r.rolname = current_user")
        ).mappings().one()
        bang = conn.execute(
            text(
                "SELECT c.relname AS ten, "
                "has_table_privilege(current_user, c.oid, 'SELECT') AS doc, "
                "(has_table_privilege(current_user, c.oid, 'INSERT') OR has_table_privilege(current_user, c.oid, 'UPDATE') "
                " OR has_table_privilege(current_user, c.oid, 'DELETE') OR has_table_privilege(current_user, c.oid, 'TRUNCATE')) AS ghi "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') ORDER BY c.relname"
            )
        ).mappings().all()
    doc_duoc = [b["ten"] for b in bang if b["doc"]]
    ghi_duoc = [b["ten"] for b in bang if b["ghi"]]
    doc_thua = [t for t in doc_duoc if t not in ALLOWED_TABLES]
    return {
        "user": thong_tin["u"],
        "la_superuser": bool(thong_tin["su"]),
        "bypass_rls": bool(thong_tin["bp"]),
        "doc_duoc": doc_duoc,
        "ghi_duoc": ghi_duoc,
        "doc_thua": doc_thua,
        "thieu_bang": sorted(ALLOWED_TABLES - set(doc_duoc)),
        "dat_chuan": not (thong_tin["su"] or thong_tin["bp"] or ghi_duoc or doc_thua) and not (ALLOWED_TABLES - set(doc_duoc)),
    }
