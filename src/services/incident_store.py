"""Lưu sự cố và quyết định duyệt trong Supabase hoặc SQLite local.

Backend là nơi duy nhất giữ service role key; frontend chỉ dùng publishable key
cho telemetry. RLS bật trên các bảng su_co/su_co_audit và không mở policy cho anon
(xem supabase/migrations/001_su_co.sql).

Dữ liệu luồng duyệt (mức phát hiện, mức ưu tiên, thời hạn duyệt) nằm trong
phan_tich["hitl"] và phan_tich["phien_ban"] dùng cho cập nhật có kiểm tra phiên bản
— không cần thêm cột cho bảng su_co.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.exc import SQLAlchemyError

from src.config import get_settings
from src.services import local_incidents, sensor_data_second, so_do_gan_nhat

logger = logging.getLogger("ai20k.incident_store")

TRANG_THAI_CHO_DUYET = "cho_phe_duyet"
TRANG_THAI_DA_DUYET = "da_duyet"
TRANG_THAI_TU_CHOI = "tu_choi"


class SupabaseStoreError(RuntimeError):
    """Lỗi đã map sang HTTP status để route trả về client."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _local_path() -> str | None:
    settings = get_settings()
    if settings.app_env == "development" and (settings.force_local_incident_db or not settings.supabase_admin_key):
        return settings.local_incident_db or None
    return None


async def _local_call(operation, path: str, *args, **kwargs):
    try:
        return await asyncio.to_thread(operation, path, *args, **kwargs)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Local incident storage error: %s", exc)
        raise SupabaseStoreError(503, "Không truy cập được kho sự cố SQLite local.") from exc


def _headers(prefer: str | None = None) -> dict[str, str]:
    settings = get_settings()
    key = settings.supabase_admin_key
    headers = {
        "apikey": key,
        "Content-Type": "application/json",
    }
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {key}"
    if prefer:
        headers["Prefer"] = prefer
    return headers


# Một AsyncClient dùng chung cho mọi lời gọi Supabase. Tạo client mới mỗi request
# tốn ~0.5 s (OpenSSL 3 nạp lại bộ CA certifi — chặn cả event loop) và mất keep-alive.
_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def _http_client() -> httpx.AsyncClient:
    """Client dùng chung; tạo lại khi đổi event loop (vd mỗi test pytest-asyncio)."""
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client_loop is not loop:
        _client = httpx.AsyncClient(timeout=20.0)
        _client_loop = loop
    return _client


async def aclose_http_client() -> None:
    """Đóng client dùng chung — gọi khi app shutdown."""
    global _client, _client_loop
    client, _client, _client_loop = _client, None, None
    if client is not None:
        await client.aclose()


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200] or f"HTTP {response.status_code}"
    if isinstance(body, dict):
        for field in ("message", "details", "hint"):
            value = body.get(field)
            if isinstance(value, str) and value.strip():
                return value
    return str(body)[:200]


async def _request(
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    json: dict[str, Any] | None = None,
    prefer: str | None = None,
) -> Any:
    settings = get_settings()
    base_url = settings.supabase_url.strip().rstrip("/")
    if not base_url or not settings.supabase_admin_key:
        raise SupabaseStoreError(
            503,
            "Thiếu SUPABASE_URL hoặc SUPABASE_SERVICE_ROLE_KEY cho backend.",
        )

    try:
        response = await _http_client().request(
            method,
            f"{base_url}/rest/v1/{path.lstrip('/')}",
            headers=_headers(prefer),
            params=params,
            json=json,
        )
    except httpx.HTTPError as exc:
        logger.warning("Supabase request failed: %s", exc)
        raise SupabaseStoreError(502, "Không kết nối được Supabase.") from exc

    if response.status_code >= 400:
        detail = _detail(response)
        logger.warning("Supabase %s %s -> %s: %s", method, path, response.status_code, detail)
        if response.status_code in (401, 403):
            raise SupabaseStoreError(
                502,
                "Supabase từ chối quyền ghi. Kiểm tra SUPABASE_SERVICE_ROLE_KEY và RLS.",
            )
        if response.status_code == 404 and path in {"su_co", "su_co_audit"}:
            raise SupabaseStoreError(503, "Bảng Supabase chưa tồn tại. Chạy migration 001_su_co.sql.")
        raise SupabaseStoreError(502, f"Supabase trả HTTP {response.status_code}: {detail}")

    if not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _row_to_incident(row: dict[str, Any]) -> dict[str, Any]:
    stored = row.get("phan_tich")
    analysis = dict(stored) if isinstance(stored, dict) else {}
    analysis.setdefault("nguon", "local")
    analysis["so_mau"] = max(1, int(analysis.get("so_mau") or 1))
    if not analysis.get("nhan_dinh"):
        analysis["nhan_dinh"] = "Cảnh báo từ bộ phát hiện."
    hitl = analysis.get("hitl") if isinstance(analysis.get("hitl"), dict) else {}
    return {
        "su_kien_id": int(row["id"]),
        "can_ho": row["can_ho"],
        "bang_chung": row.get("bang_chung") or [],
        "phan_tich": analysis,
        "de_xuat": row.get("de_xuat") or "kich_chuong_mo_phong",
        "trang_thai": row["trang_thai"],
        "muc_do": hitl.get("muc_do"),
        "muc_uu_tien": hitl.get("muc_uu_tien"),
        "han_duyet_luc": hitl.get("han_duyet_luc"),
        "qua_han_duyet": bool(hitl.get("qua_han_duyet")),
        "thong_bao_bql": hitl.get("thong_bao_bql"),
    }


def _row_to_decision(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "su_kien_id": int(row["id"]),
        "can_ho": row["can_ho"],
        "quyet_dinh": row["quyet_dinh"],
        "ly_do_quyet_dinh": row.get("ly_do_quyet_dinh"),
        "ket_qua_thuc_thi": row.get("ket_qua_thuc_thi"),
        "ly_do_thuc_thi": row.get("ly_do_thuc_thi"),
        "bang_chung": row.get("bang_chung") or [],
    }


def _row_to_history(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **_row_to_incident(row),
        "quyet_dinh": row.get("quyet_dinh"),
        "quyet_dinh_luc": row.get("quyet_dinh_luc"),
        "quyet_dinh_boi": row.get("quyet_dinh_boi"),
        "ly_do_quyet_dinh": row.get("ly_do_quyet_dinh"),
        "ket_qua_thuc_thi": row.get("ket_qua_thuc_thi"),
        "ly_do_thuc_thi": row.get("ly_do_thuc_thi"),
    }


async def _audit(su_co_id: int, hanh_dong: str, actor: str, du_lieu: dict[str, Any]) -> None:
    try:
        await _request(
            "POST",
            "su_co_audit",
            json={
                "su_co_id": su_co_id,
                "hanh_dong": hanh_dong,
                "nguoi_thuc_hien": actor,
                "du_lieu": du_lieu,
            },
        )
    except SupabaseStoreError as exc:
        # Quyết định đã lưu; audit lỗi không được làm client tưởng thất bại.
        logger.warning("Không ghi được audit cho su_co %s: %s", su_co_id, exc.detail)


async def create_from_evidence(
    can_ho: str, bang_chung: list[dict[str, Any]], phan_tich: dict[str, Any], actor: str = "he_thong"
) -> dict[str, Any]:
    """Tạo sự cố chờ duyệt; bằng chứng và phân tích do incident_pipeline dựng sẵn."""
    row = {
        "can_ho": can_ho,
        "trang_thai": TRANG_THAI_CHO_DUYET,
        "bang_chung": bang_chung,
        "phan_tich": phan_tich,
        "de_xuat": "kich_chuong_mo_phong",
    }
    if path := _local_path():
        return _row_to_incident(await _local_call(local_incidents.create, path, row, actor))

    data = await _request("POST", "su_co", json=row, prefer="return=representation")
    if not data:
        raise SupabaseStoreError(502, "Supabase không trả bản ghi sự cố vừa tạo.")

    saved = data[0]
    await _audit(int(saved["id"]), "tao_su_co", actor, {"trang_thai": TRANG_THAI_CHO_DUYET})
    return _row_to_incident(saved)


async def get_incident(su_kien_id: int) -> dict[str, Any] | None:
    if path := _local_path():
        row = await _local_call(local_incidents.get, path, su_kien_id)
        return _row_to_incident(row) if row else None

    data = await _request("GET", "su_co", params={"select": "*", "id": f"eq.{su_kien_id}", "limit": "1"})
    return _row_to_incident(data[0]) if data else None


async def pending_for_apartment(can_ho: str) -> dict[str, Any] | None:
    """Sự cố chờ duyệt mới nhất của căn hộ, hoặc None."""
    if path := _local_path():
        rows = await _local_call(
            local_incidents.list_incidents, path, apartment=can_ho, status=TRANG_THAI_CHO_DUYET, limit=1
        )
        return _row_to_incident(rows[0]) if rows else None

    data = await _request(
        "GET",
        "su_co",
        params={
            "select": "*",
            "can_ho": f"eq.{can_ho}",
            "trang_thai": f"eq.{TRANG_THAI_CHO_DUYET}",
            "order": "id.desc",
            "limit": "1",
        },
    )
    return _row_to_incident(data[0]) if data else None


async def update_pending(
    su_kien_id: int,
    phien_ban: int,
    *,
    phan_tich: dict[str, Any],
    bang_chung: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Ghi phan_tich (và bằng chứng) cho sự cố còn chờ duyệt, nếu chưa ai sửa kể từ `phien_ban`.

    Trả None khi sự cố đã được quyết định hoặc đã bị nơi khác cập nhật trước — người gọi
    đọc lại rồi thử lại nếu cần.
    """
    now = datetime.now(UTC).isoformat(timespec="microseconds")
    patch: dict[str, Any] = {"phan_tich": {**phan_tich, "phien_ban": phien_ban + 1}, "updated_at": now}
    if bang_chung is not None:
        patch["bang_chung"] = bang_chung

    if path := _local_path():
        row = await _local_call(local_incidents.update_pending, path, su_kien_id, phien_ban, patch)
        return _row_to_incident(row) if row else None

    params = {
        "id": f"eq.{su_kien_id}",
        "trang_thai": f"eq.{TRANG_THAI_CHO_DUYET}",
        # Bản ghi tạo trước khi có phien_ban → khoá này chưa tồn tại.
        "phan_tich->>phien_ban": f"eq.{phien_ban}" if phien_ban else "is.null",
    }
    updated = await _request("PATCH", "su_co", params=params, json=patch, prefer="return=representation")
    return _row_to_incident(updated[0]) if updated else None


async def list_pending(limit: int = 50, *, can_ho: str | None = None) -> list[dict[str, Any]]:
    """Sự cố chờ duyệt, mới nhất trước; `can_ho` giới hạn vào một căn (cư dân)."""
    if path := _local_path():
        rows = await _local_call(
            local_incidents.list_incidents, path, apartment=can_ho, status=TRANG_THAI_CHO_DUYET, limit=limit
        )
        return [_row_to_incident(row) for row in rows]

    params = {
        "select": "*",
        "trang_thai": f"eq.{TRANG_THAI_CHO_DUYET}",
        "order": "id.desc",
        "limit": str(limit),
    }
    if can_ho:
        params["can_ho"] = f"eq.{can_ho}"
    data = await _request("GET", "su_co", params=params)
    return [_row_to_incident(row) for row in data or []]


async def list_history(
    *,
    can_ho: str | None = None,
    trang_thai: str | None = None,
    tu: datetime | None = None,
    den: datetime | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if path := _local_path():
        rows = await _local_call(
            local_incidents.list_incidents,
            path,
            apartment=can_ho,
            status=trang_thai,
            start=tu,
            end=den,
            limit=limit,
        )
        return [_row_to_history(row) for row in rows]

    params: dict[str, str] = {
        "select": "*",
        "order": "id.desc",
        "limit": str(limit),
    }
    if can_ho:
        params["can_ho"] = f"eq.{can_ho}"
    if trang_thai:
        params["trang_thai"] = f"eq.{trang_thai}"
    if tu and den:
        params["and"] = (
            f"(quyet_dinh_luc.gte.{tu.astimezone(UTC).isoformat()},"
            f"quyet_dinh_luc.lte.{den.astimezone(UTC).isoformat()})"
        )
    elif tu:
        params["quyet_dinh_luc"] = f"gte.{tu.astimezone(UTC).isoformat()}"
    elif den:
        params["quyet_dinh_luc"] = f"lte.{den.astimezone(UTC).isoformat()}"

    data = await _request("GET", "su_co", params=params)
    return [_row_to_history(row) for row in data or []]


async def latest_telemetry(
    apartment: str | None = "1", limit: int = 1, *, prefix: str | None = None
) -> list[dict[str, Any]]:
    # Số đo MQTT vừa nhận nằm trong RAM; chưa có (vd. backend vừa khởi động hoặc không bật MQTT)
    # thì đọc sensor_data_second trên Supabase — bảng này ghi theo khung 20 phút nên có thể trễ.
    trong_ram = so_do_gan_nhat.moi_nhat(apartment, limit, prefix=prefix)
    if trong_ram:
        return trong_ram
    if not get_settings().db_host:
        raise SupabaseStoreError(503, "Thiếu DB_HOST để đọc sensor_data_second trên Supabase.")
    try:
        return await asyncio.to_thread(sensor_data_second.doc_so_do_gan_nhat, apartment, limit, prefix=prefix)
    except SQLAlchemyError as exc:
        logger.warning("Không đọc được sensor_data_second: %s", type(exc).__name__)
        raise SupabaseStoreError(502, "Không đọc được số đo từ sensor_data_second trên Supabase.") from exc


async def _da_bat_chuong_gan_day(can_ho: str) -> bool:
    since = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    data = await _request(
        "GET",
        "su_co",
        params={
            "select": "id",
            "can_ho": f"eq.{can_ho}",
            "trang_thai": f"eq.{TRANG_THAI_DA_DUYET}",
            "ket_qua_thuc_thi": "eq.da_thuc_thi",
            "quyet_dinh_luc": f"gte.{since}",
            "limit": "1",
        },
    )
    return bool(data)


async def decide(su_kien_id: int, decision: str, actor: str = "bql", *, reason: str | None = None) -> dict[str, Any]:
    if decision not in ("approve", "reject"):
        raise SupabaseStoreError(422, "Quyết định phải là 'approve' hoặc 'reject'.")

    action = "dong_y" if decision == "approve" else "tu_choi"
    if path := _local_path():

        def build_patch(row: dict | None, recently_executed: bool) -> tuple[dict, dict]:
            current = _require_pending(row)
            return _decision_patch(current["can_ho"], decision, actor, reason, recently_executed)

        saved = await _local_call(local_incidents.decide, path, su_kien_id, action, actor, build_patch)
        return _row_to_decision(saved)

    rows = await _request(
        "GET",
        "su_co",
        params={"select": "*", "id": f"eq.{su_kien_id}", "limit": "1"},
    )
    current = _require_pending(rows[0] if rows else None)
    recently_executed = False
    if decision == "approve":
        try:
            recently_executed = await _da_bat_chuong_gan_day(current["can_ho"])
        except SupabaseStoreError as exc:
            # Không chặn duyệt chỉ vì bước kiểm tra phụ lỗi.
            logger.warning("Không kiểm tra được trạng thái chuông %s: %s", current["can_ho"], exc.detail)
    patch, audit = _decision_patch(current["can_ho"], decision, actor, reason, recently_executed)
    updated = await _request(
        "PATCH",
        "su_co",
        params={"id": f"eq.{su_kien_id}", "trang_thai": f"eq.{TRANG_THAI_CHO_DUYET}"},
        json=patch,
        prefer="return=representation",
    )
    if not updated:
        raise SupabaseStoreError(409, "Sự cố đã được người khác xử lý.")

    await _audit(su_kien_id, action, actor, audit)
    return _row_to_decision(updated[0])


def _require_pending(row: dict | None) -> dict:
    if row is None:
        raise SupabaseStoreError(404, "Không tìm thấy sự cố.")
    if row.get("trang_thai") != TRANG_THAI_CHO_DUYET:
        raise SupabaseStoreError(409, "Sự cố không còn chờ BQL duyệt.")
    return row


def _decision_patch(
    apartment: str, decision: str, actor: str, reason: str | None, recently_executed: bool
) -> tuple[dict, dict]:
    if decision == "approve":
        if recently_executed:
            ket_qua = "bo_qua"
            ly_do = f"Chuông mô phỏng của {apartment} đã bật gần đây."
        else:
            ket_qua = "da_thuc_thi"
            ly_do = f"Đã bật chuông mô phỏng của {apartment}."
        trang_thai = TRANG_THAI_DA_DUYET
    else:
        ket_qua = None
        ly_do = None
        trang_thai = TRANG_THAI_TU_CHOI

    now = datetime.now(UTC).isoformat(timespec="microseconds")
    patch = {
        "trang_thai": trang_thai,
        "quyet_dinh": decision,
        "quyet_dinh_luc": now,
        "quyet_dinh_boi": actor,
        "ket_qua_thuc_thi": ket_qua,
        "ly_do_thuc_thi": ly_do,
        "updated_at": now,
    }
    audit = {"quyet_dinh": decision, "ket_qua_thuc_thi": ket_qua, "ly_do_thuc_thi": ly_do}
    # Từ chối: lý do BQL nhập. Đồng ý: chỉ có khi hệ thống tự thực thi lúc hết hạn.
    if reason is not None:
        patch["ly_do_quyet_dinh"] = reason
        audit["ly_do_quyet_dinh"] = reason
    return patch, audit
