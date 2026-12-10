"""Lưu sự cố và quyết định duyệt trong Supabase hoặc SQLite local.

Backend là nơi duy nhất giữ service role key; frontend chỉ dùng publishable key
cho telemetry. Sự cố lưu ở bảng incident, audit ở bảng audit; RLS bật trên cả hai và không mở
policy cho anon (xem backend/src/sql/incident.sql). Bảng cũ su_co / su_co_audit giữ nguyên trên
Supabase nhưng code không đọc/ghi.

Tên cột của incident / audit là tiếng Anh (backend/src/sql/incident.sql). Chỉ bản ghi thô (row) trong
module này, local_incidents và vài hàm của incident_advice dùng tên cột; _row_to_incident / _row_to_decision /
_row_to_history đổi sang tên tiếng Việt của API mà luồng sự cố và frontend dùng. Khóa trong jsonb vẫn tiếng Việt.

Trong code, dữ liệu luồng duyệt nằm ở phan_tich: phan_tich["phien_ban"] (cập nhật có kiểm tra
phiên bản) và phan_tich["hitl"] (mức phát hiện, mức ưu tiên, thời hạn duyệt...). Ba trường được lọc
hoặc khóa bằng SQL lưu ở cột riêng của incident: version, severity, review_deadline; phần còn lại ở cột
analysis. Module này tách chúng khi ghi (_luu_phan_tich) và ghép lại khi đọc (_phan_tich_tho), nên phần
còn lại của code không đổi. Tư vấn, lệnh tự động, đề xuất và kết quả từng lệnh cũng nằm trong phan_tich
(incident_advice.py). Bảng không lưu quyet_dinh: approve/reject suy ra từ cột status
(da_duyet/tu_choi). Audit không chép lại dữ liệu đã có trong incident: dòng dong_y / tu_choi có du_lieu
rỗng (quyết định, lý do, kết quả từng lệnh đọc từ incident); chỉ lệnh tự chạy ghi vào du_lieu.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.exc import SQLAlchemyError

from src.agents.evidence_analysis import phan_tich_bang_chung
from src.config import get_settings
from src.services import local_incidents, sensor_data_second, so_do_gan_nhat
from src.services.incident_advice import (
    DE_XUAT_DA_THAY_DOI,
    GIAY_BO_QUA_LAP_LAI,
    de_xuat_cua,
    hanh_dong_da_chay,
    ket_qua_duyet,
    ket_qua_hanh_dong_cua,
)

logger = logging.getLogger("ai20k.incident_store")

TRANG_THAI_CHO_DUYET = "cho_phe_duyet"
TRANG_THAI_DA_DUYET = "da_duyet"
TRANG_THAI_TU_CHOI = "tu_choi"
# Bảng Supabase (PostgREST) của kho sự cố; SQLite local dùng cùng tên (local_incidents.py).
BANG_INCIDENT = "incident"
BANG_AUDIT = "audit"
# Cột action của audit cho lệnh tự chạy khi sự cố đang chờ được nâng mức / thêm loại
# (CHECK của audit nhận giá trị này: backend/src/sql/incident.sql).
AUDIT_TU_DONG_THUC_THI = "tu_dong_thuc_thi"
# Quyết định của BQL suy ra từ trạng thái; chờ duyệt → None.
_QUYET_DINH = {TRANG_THAI_DA_DUYET: "approve", TRANG_THAI_TU_CHOI: "reject"}
# Mã lỗi 409 khi quyết định không ghi được vì sự cố bị cập nhật liên tục (chưa ghi gì): frontend mở
# khóa quyết định của tab và cho BQL thử lại, khác 409 "không còn chờ duyệt".
SU_CO_DANG_CAP_NHAT = "su_co_dang_cap_nhat"


class SupabaseStoreError(RuntimeError):
    """Lỗi đã map sang HTTP status để route trả về client."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _local_path() -> str | None:
    """Đường dẫn SQLite khi kho sự cố chạy local (chỉ development), None = dùng Supabase.

    Thiếu khóa Supabase cũng rơi vào SQLite, nhưng khi đó không ai đăng nhập được (token phiên ký bằng
    service role key, api/auth.py): giao diện chỉ dùng được kho local khi bật FORCE_LOCAL_INCIDENT_DB và giữ key.
    """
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
        if response.status_code == 404 and path in {BANG_INCIDENT, BANG_AUDIT}:
            raise SupabaseStoreError(503, "Bảng Supabase chưa tồn tại. Chạy backend/src/sql/incident.sql.")
        raise SupabaseStoreError(502, f"Supabase trả HTTP {response.status_code}: {detail}")

    if not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return None


# Nhận định local kiểu cũ (trước 60db591): liệt kê từng số đo "Tại <ISO>: nhiệt ... °C, khói ...".
_NHAN_DINH_LIET_KE = re.compile(r"^Tại \S+: nhiệt ")


def _tom_tat_lai_ban_cu(analysis: dict[str, Any], can_ho: str, bang_chung: list[dict[str, Any]]) -> None:
    """Sự cố lưu nhận định kiểu liệt kê thì dựng lại bản tóm tắt đầu → cuối từ bằng chứng đã lưu.

    Chỉ thay văn bản local (nhan_dinh khi nguồn không phải LLM, nhan_dinh_co_ban); không ghi lại DB.
    """
    cu_chinh = analysis.get("nguon") != "llm" and _NHAN_DINH_LIET_KE.match(str(analysis.get("nhan_dinh") or ""))
    cu_co_ban = _NHAN_DINH_LIET_KE.match(str(analysis.get("nhan_dinh_co_ban") or ""))
    if not (cu_chinh or cu_co_ban):
        return
    moi = phan_tich_bang_chung({"can_ho": can_ho, "bang_chung": bang_chung})["phan_tich"]
    if cu_co_ban:
        analysis["nhan_dinh_co_ban"] = moi["nhan_dinh"]
    if cu_chinh:
        analysis["nhan_dinh"] = moi["nhan_dinh"]
        if "gioi_han" in moi:
            analysis["gioi_han"] = moi["gioi_han"]


# Trường của phan_tich["hitl"] lưu ở cột riêng của incident: khóa hitl -> tên cột (phan_tich["phien_ban"]
# ở cột version).
_COT_HITL = {"muc_do": "severity", "han_duyet_luc": "review_deadline"}


def _iso_utc(gia_tri: str | None) -> str | None:
    """Thời điểm đọc từ cột timestamptz về đúng dạng code ghi (UTC, đủ 6 chữ số micro giây).

    Postgres bỏ số 0 cuối phần giây, nên chuỗi đọc ra có thể khác chuỗi đã ghi dù cùng thời điểm.
    """
    if not gia_tri:
        return None
    luc = datetime.fromisoformat(str(gia_tri).replace("Z", "+00:00"))
    return luc.astimezone(UTC).isoformat(timespec="microseconds")


def _phan_tich_tho(row: dict[str, Any]) -> dict[str, Any]:
    """phan_tich đầy đủ của một dòng incident: jsonb analysis ghép lại các cột version, severity,
    review_deadline.

    Dòng thiếu cột (chỉ chọn vài cột, hoặc bản ghi giả trong test) giữ giá trị đang có trong jsonb.
    """
    stored = row.get("analysis")
    phan_tich = dict(stored) if isinstance(stored, dict) else {}
    if "version" in row:
        phan_tich["phien_ban"] = row["version"]
    co_cot = [cot for cot in _COT_HITL.values() if cot in row]
    hitl = phan_tich.get("hitl")
    if co_cot and (isinstance(hitl, dict) or any(row[cot] is not None for cot in co_cot)):
        hitl = dict(hitl) if isinstance(hitl, dict) else {}
        if "severity" in row:
            hitl["muc_do"] = row["severity"]
        if "review_deadline" in row:
            hitl["han_duyet_luc"] = _iso_utc(row["review_deadline"])
        phan_tich["hitl"] = hitl
    return phan_tich


def _luu_phan_tich(phan_tich: dict[str, Any]) -> dict[str, Any]:
    """Các cột incident của một phan_tich đầy đủ: phien_ban -> version, hitl.muc_do -> severity,
    hitl.han_duyet_luc -> review_deadline, phần còn lại vào analysis. Trường không có thì không ghi cột đó."""
    jsonb = dict(phan_tich)
    cot: dict[str, Any] = {}
    if "phien_ban" in jsonb:
        cot["version"] = int(jsonb.pop("phien_ban"))
    hitl = jsonb.get("hitl")
    if isinstance(hitl, dict):
        hitl = dict(hitl)
        for khoa, ten_cot in _COT_HITL.items():
            if khoa in hitl:
                cot[ten_cot] = hitl.pop(khoa)
        jsonb["hitl"] = hitl
    return {"analysis": jsonb, **cot}


def _row_to_incident(row: dict[str, Any]) -> dict[str, Any]:
    analysis = _phan_tich_tho(row)
    _tom_tat_lai_ban_cu(analysis, row["apartment_id"], row.get("evidence") or [])
    analysis.setdefault("nguon", "local")
    analysis["so_mau"] = max(1, int(analysis.get("so_mau") or 1))
    if not analysis.get("nhan_dinh"):
        analysis["nhan_dinh"] = "Cảnh báo từ bộ phát hiện."
    hitl = analysis.get("hitl") if isinstance(analysis.get("hitl"), dict) else {}
    return {
        "su_kien_id": int(row["id"]),
        "can_ho": row["apartment_id"],
        "bang_chung": row.get("evidence") or [],
        "phan_tich": analysis,
        "tu_van": analysis.get("tu_van") if isinstance(analysis.get("tu_van"), dict) else None,
        "hanh_dong_tu_dong": analysis.get("hanh_dong_tu_dong") or [],
        "hanh_dong_de_xuat": de_xuat_cua(analysis),
        "trang_thai": row["status"],
        "muc_do": hitl.get("muc_do"),
        "muc_uu_tien": hitl.get("muc_uu_tien"),
        "han_duyet_luc": hitl.get("han_duyet_luc"),
        "qua_han_duyet": bool(hitl.get("qua_han_duyet")),
        "thong_bao_bql": hitl.get("thong_bao_bql"),
    }


def _row_to_decision(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "su_kien_id": int(row["id"]),
        "can_ho": row["apartment_id"],
        "quyet_dinh": _QUYET_DINH.get(row["status"]),
        "ly_do_quyet_dinh": row.get("decision_reason"),
        "ket_qua_thuc_thi": row.get("execution_result"),
        "ly_do_thuc_thi": row.get("execution_reason"),
        "ket_qua_hanh_dong": ket_qua_hanh_dong_cua(row, _phan_tich_tho(row)),
        "bang_chung": row.get("evidence") or [],
    }


def _row_to_history(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **_row_to_incident(row),
        "quyet_dinh": _QUYET_DINH.get(row["status"]),
        "quyet_dinh_luc": row.get("decided_at"),
        "quyet_dinh_boi": row.get("decided_by"),
        "ly_do_quyet_dinh": row.get("decision_reason"),
        "ket_qua_thuc_thi": row.get("execution_result"),
        "ly_do_thuc_thi": row.get("execution_reason"),
        "ket_qua_hanh_dong": ket_qua_hanh_dong_cua(row, _phan_tich_tho(row)),
    }


async def _audit(incident_id: int, action: str, actor: str, details: dict[str, Any]) -> None:
    try:
        await _request(
            "POST",
            BANG_AUDIT,
            json={"incident_id": incident_id, "action": action, "actor": actor, "details": details},
        )
    except SupabaseStoreError as exc:
        # Quyết định đã lưu; audit lỗi không được làm client tưởng thất bại.
        logger.warning("Không ghi được audit cho sự cố %s: %s", incident_id, exc.detail)


async def create_from_evidence(
    can_ho: str, bang_chung: list[dict[str, Any]], phan_tich: dict[str, Any], actor: str = "he_thong"
) -> dict[str, Any]:
    """Tạo sự cố chờ duyệt; bằng chứng và phân tích do incident_pipeline dựng sẵn."""
    row = {
        "apartment_id": can_ho,
        "status": TRANG_THAI_CHO_DUYET,
        "evidence": bang_chung,
        **_luu_phan_tich(phan_tich),
    }
    # Lệnh tự chạy ở mức Khẩn cấp lúc mở sự cố ghi luôn vào audit tao_su_co (không có thì du_lieu rỗng);
    # lệnh tự chạy về sau (nâng mức / thêm loại) ghi audit riêng qua ghi_lenh_tu_dong.
    audit: dict[str, Any] = {}
    if phan_tich.get("hanh_dong_tu_dong"):
        audit["hanh_dong_tu_dong"] = phan_tich["hanh_dong_tu_dong"]
    if path := _local_path():
        return _row_to_incident(await _local_call(local_incidents.create, path, row, actor, audit))

    data = await _request("POST", BANG_INCIDENT, json=row, prefer="return=representation")
    if not data:
        raise SupabaseStoreError(502, "Supabase không trả bản ghi sự cố vừa tạo.")

    saved = data[0]
    await _audit(int(saved["id"]), "tao_su_co", actor, audit)
    return _row_to_incident(saved)


async def ghi_lenh_tu_dong(
    incident_id: int, lenh: list[dict[str, Any]], nguyen_nhan: str, actor: str = "he_thong"
) -> None:
    """Audit cho lệnh tự chạy ở mức Khẩn cấp khi sự cố đang chờ được nâng mức hoặc thêm loại.

    Lệnh đã nằm trong phan_tich.hanh_dong_tu_dong (update_pending); dòng audit này giữ dấu vết bất
    biến cho lệnh chạy không qua BQL. nguyen_nhan: "nang_muc" | "them_loai_su_co". Lỗi chỉ log.
    """
    if not lenh:
        return
    details = {"nguyen_nhan": nguyen_nhan, "hanh_dong_tu_dong": lenh}
    if path := _local_path():
        try:
            await _local_call(local_incidents.ghi_audit, path, incident_id, AUDIT_TU_DONG_THUC_THI, actor, details)
        except SupabaseStoreError as exc:
            logger.warning("Không ghi được audit cho sự cố %s: %s", incident_id, exc.detail)
        return
    await _audit(incident_id, AUDIT_TU_DONG_THUC_THI, actor, details)


async def get_incident(su_kien_id: int) -> dict[str, Any] | None:
    if path := _local_path():
        row = await _local_call(local_incidents.get, path, su_kien_id)
        return _row_to_incident(row) if row else None

    data = await _request("GET", BANG_INCIDENT, params={"select": "*", "id": f"eq.{su_kien_id}", "limit": "1"})
    return _row_to_incident(data[0]) if data else None


async def get_history_item(su_kien_id: int) -> dict[str, Any] | None:
    """Một sự cố kèm quyết định duyệt (cùng dạng list_history), hoặc None nếu không có."""
    if path := _local_path():
        row = await _local_call(local_incidents.get, path, su_kien_id)
        return _row_to_history(row) if row else None

    data = await _request("GET", BANG_INCIDENT, params={"select": "*", "id": f"eq.{su_kien_id}", "limit": "1"})
    return _row_to_history(data[0]) if data else None


async def pending_for_apartment(can_ho: str) -> dict[str, Any] | None:
    """Sự cố chờ duyệt mới nhất của căn hộ, hoặc None."""
    if path := _local_path():
        rows = await _local_call(
            local_incidents.list_incidents, path, apartment=can_ho, status=TRANG_THAI_CHO_DUYET, limit=1
        )
        return _row_to_incident(rows[0]) if rows else None

    data = await _request(
        "GET",
        BANG_INCIDENT,
        params={
            "select": "*",
            "apartment_id": f"eq.{can_ho}",
            "status": f"eq.{TRANG_THAI_CHO_DUYET}",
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
    patch = _luu_phan_tich({**phan_tich, "phien_ban": phien_ban + 1})
    if bang_chung is not None:
        patch["evidence"] = bang_chung

    if path := _local_path():
        row = await _local_call(local_incidents.update_pending, path, su_kien_id, phien_ban, patch)
        return _row_to_incident(row) if row else None

    params = {
        "id": f"eq.{su_kien_id}",
        "status": f"eq.{TRANG_THAI_CHO_DUYET}",
        "version": f"eq.{phien_ban}",
    }
    updated = await _request("PATCH", BANG_INCIDENT, params=params, json=patch, prefer="return=representation")
    return _row_to_incident(updated[0]) if updated else None


def _loc_vi_tri(can_ho: str | tuple[str, ...]) -> str:
    """Bộ lọc PostgREST cột apartment_id: một vị trí (eq) hoặc nhiều vị trí (in, mỗi giá trị trong ngoặc kép)."""
    if isinstance(can_ho, str):
        return f"eq.{can_ho}"
    cac_gia_tri = ",".join('"' + vi_tri.replace("\\", "\\\\").replace('"', '\\"') + '"' for vi_tri in can_ho)
    return f"in.({cac_gia_tri})"


async def list_pending(limit: int = 50, *, can_ho: str | tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """Sự cố chờ duyệt, mới nhất trước; `can_ho` giới hạn vào một hoặc vài vị trí (cư dân: căn mình + hành lang)."""
    if path := _local_path():
        rows = await _local_call(
            local_incidents.list_incidents, path, apartment=can_ho, status=TRANG_THAI_CHO_DUYET, limit=limit
        )
        return [_row_to_incident(row) for row in rows]

    params = {
        "select": "*",
        "status": f"eq.{TRANG_THAI_CHO_DUYET}",
        "order": "id.desc",
        "limit": str(limit),
    }
    if can_ho:
        params["apartment_id"] = _loc_vi_tri(can_ho)
    data = await _request("GET", BANG_INCIDENT, params=params)
    return [_row_to_incident(row) for row in data or []]


async def list_overdue(now: datetime, limit: int = 200) -> list[dict[str, Any]]:
    """Sự cố chờ duyệt đã tới hạn duyệt (cột review_deadline <= now), cũ nhất trước.

    Lọc ngay trong truy vấn: sự cố đã xử lý quá hạn mà BQL chưa quyết định vẫn chờ duyệt nhưng
    han_duyet_luc về None (hoặc sang hạn mới) nên không còn khớp, không chiếm chỗ của sự cố khác.
    Supabase so sánh thời gian thật (timestamptz); SQLite so sánh chuỗi, đúng vì mọi han_duyet_luc
    ghi cùng một dạng (UTC, micro giây, incident_pipeline._iso).
    """
    han = now.astimezone(UTC).isoformat(timespec="microseconds")
    if path := _local_path():
        rows = await _local_call(local_incidents.list_overdue, path, han, limit)
        return [_row_to_incident(row) for row in rows]

    params = {
        "select": "*",
        "status": f"eq.{TRANG_THAI_CHO_DUYET}",
        "review_deadline": f"lte.{han}",
        "order": "id.asc",
        "limit": str(limit),
    }
    data = await _request("GET", BANG_INCIDENT, params=params)
    return [_row_to_incident(row) for row in data or []]


async def list_history(
    *,
    can_ho: str | tuple[str, ...] | None = None,
    trang_thai: str | None = None,
    tu: datetime | None = None,
    den: datetime | None = None,
    limit: int = 100,
    reconciliation_ids: tuple[int, ...] | None = None,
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
            reconciliation_ids=reconciliation_ids,
        )
        return [_row_to_history(row) for row in rows]

    params: dict[str, str] = {
        "select": "*",
        "order": "id.desc",
        "limit": str(limit),
    }
    if can_ho:
        params["apartment_id"] = _loc_vi_tri(can_ho)
    if trang_thai:
        params["status"] = f"eq.{trang_thai}"
    if reconciliation_ids is not None:
        missing_result = f"and(status.eq.{TRANG_THAI_DA_DUYET},execution_result.is.null)"
        ids = ",".join(map(str, reconciliation_ids))
        params["or"] = f"({missing_result},id.in.({ids}))" if ids else f"({missing_result})"
    if tu and den:
        params["and"] = (
            f"(decided_at.gte.{tu.astimezone(UTC).isoformat()},decided_at.lte.{den.astimezone(UTC).isoformat()})"
        )
    elif tu:
        params["decided_at"] = f"gte.{tu.astimezone(UTC).isoformat()}"
    elif den:
        params["decided_at"] = f"lte.{den.astimezone(UTC).isoformat()}"

    data = await _request("GET", BANG_INCIDENT, params=params)
    return [_row_to_history(row) for row in data or []]


async def latest_telemetry(
    apartment: str | None = "1", limit: int = 1, *, prefix: str | None = None
) -> list[dict[str, Any]]:
    # Số đo MQTT vừa nhận nằm trong RAM; chưa có (vd. backend vừa khởi động hoặc không bật MQTT)
    # thì đọc sensor_data_second trên Supabase — bảng này ghi theo khung 20 phút nên có thể trễ.
    trong_ram = so_do_gan_nhat.moi_nhat(apartment, limit, prefix=prefix)
    if apartment is not None:
        return trong_ram or await _doc_so_do_db(apartment, limit, prefix)

    # Mỗi vị trí một bản tin: vị trí chưa có trong RAM (vd mất kết nối từ trước khi khởi động lại)
    # lấy bản cuối trong DB, để BQL vẫn thấy số đo cuối và lúc mất kết nối thay vì ô trống.
    co_trong_ram = {dong["can_ho"] for dong in trong_ram}
    thieu = {str(v) for v in sensor_data_second.vi_tri_can_doc(None, prefix)} - co_trong_ram
    if not thieu:
        return trong_ram
    try:
        tu_db = await _doc_so_do_db(None, limit, prefix)
    except SupabaseStoreError as exc:
        if not trong_ram:
            raise
        logger.warning("Không đọc được số đo cuối của %s: %s", sorted(thieu), exc.detail)
        return trong_ram
    # RAM luôn mới hơn: vị trí trong DB nhưng thiếu trong RAM là vị trí đã ngừng gửi trước đó.
    return (trong_ram + [dong for dong in tu_db if dong["can_ho"] in thieu])[:limit]


async def _doc_so_do_db(apartment: str | None, limit: int, prefix: str | None) -> list[dict[str, Any]]:
    if not get_settings().db_host:
        raise SupabaseStoreError(503, "Thiếu DB_HOST để đọc sensor_data_second trên Supabase.")
    try:
        return await asyncio.to_thread(sensor_data_second.doc_so_do_gan_nhat, apartment, limit, prefix=prefix)
    except SQLAlchemyError as exc:
        logger.warning("Không đọc được sensor_data_second: %s", type(exc).__name__)
        raise SupabaseStoreError(502, "Không đọc được số đo từ sensor_data_second trên Supabase.") from exc


_SO_SU_CO_GAN_DAY = 20  # đủ phủ 5 phút gần nhất của một căn


async def _su_co_gan_day(can_ho: str) -> list[dict[str, Any]]:
    """Bản ghi incident thô mới nhất của một căn, để biết lệnh nào vừa chạy (incident_advice)."""
    if path := _local_path():
        return await _local_call(local_incidents.list_incidents, path, apartment=can_ho, limit=_SO_SU_CO_GAN_DAY)
    data = await _request(
        "GET",
        BANG_INCIDENT,
        params={
            "select": "id,analysis,execution_result,decided_at",
            "apartment_id": f"eq.{can_ho}",
            "order": "id.desc",
            "limit": str(_SO_SU_CO_GAN_DAY),
        },
    )
    return data or []


async def hanh_dong_gan_day(can_ho: str) -> set[str]:
    """Lệnh đã thực thi cho căn trong GIAY_BO_QUA_LAP_LAI giây gần nhất (tự động hoặc được duyệt).

    Kho lỗi thì trả tập rỗng: thà chạy lại một lệnh an toàn còn hơn bỏ sót.
    """
    since = datetime.now(UTC) - timedelta(seconds=GIAY_BO_QUA_LAP_LAI)
    try:
        return hanh_dong_da_chay(await _su_co_gan_day(can_ho), since)
    except SupabaseStoreError as exc:
        logger.warning("Không đọc được lệnh vừa chạy của %s: %s", can_ho, exc.detail)
        return set()


async def decide(
    su_kien_id: int,
    decision: str,
    actor: str = "bql",
    *,
    reason: str | None = None,
    hanh_dong: list[str] | None = None,
) -> dict[str, Any]:
    """Ghi quyết định của BQL. Duyệt là duyệt cả danh sách đề xuất.

    hanh_dong: tên các lệnh BQL đã xem khi bấm duyệt. Khác danh sách đang lưu (vd LLM vừa cập
    nhật đề xuất) → 409 DE_XUAT_DA_THAY_DOI, không thực thi gì. None: duyệt danh sách hiện tại
    (chỉ dùng nội bộ / test; API luôn gửi danh sách).
    """
    if decision not in ("approve", "reject"):
        raise SupabaseStoreError(422, "Quyết định phải là 'approve' hoặc 'reject'.")

    action = "dong_y" if decision == "approve" else "tu_choi"
    if path := _local_path():

        def build_patch(row: dict | None, recent_rows: list[dict]) -> dict:
            current = _require_pending(row)
            return _decision_patch(current, decision, actor, reason, hanh_dong, recent_rows)

        saved = await _local_call(
            local_incidents.decide, path, su_kien_id, action, actor, build_patch, _SO_SU_CO_GAN_DAY
        )
        return _row_to_decision(saved)

    # Đọc → dựng patch → ghi có kiểm tra phiên bản: đề xuất đổi giữa lúc đọc và lúc ghi thì đọc lại.
    for _ in range(3):
        rows = await _request("GET", BANG_INCIDENT, params={"select": "*", "id": f"eq.{su_kien_id}", "limit": "1"})
        current = _require_pending(rows[0] if rows else None)
        recent_rows: list[dict] = []
        if decision == "approve":
            try:
                recent_rows = await _su_co_gan_day(current["apartment_id"])
            except SupabaseStoreError as exc:
                # Không chặn duyệt chỉ vì bước kiểm tra phụ lỗi.
                logger.warning("Không kiểm tra được lệnh vừa chạy của %s: %s", current["apartment_id"], exc.detail)
        patch = _decision_patch(current, decision, actor, reason, hanh_dong, recent_rows)
        params = {"id": f"eq.{su_kien_id}", "status": f"eq.{TRANG_THAI_CHO_DUYET}"}
        if "analysis" in patch:
            params["version"] = f"eq.{_phan_tich_tho(current)['phien_ban']}"
        updated = await _request("PATCH", BANG_INCIDENT, params=params, json=patch, prefer="return=representation")
        if updated:
            await _audit(su_kien_id, action, actor, {})
            return _row_to_decision(updated[0])
    # Cả 3 lần PATCH đều không khớp phiên bản → chưa ghi gì.
    raise SupabaseStoreError(409, SU_CO_DANG_CAP_NHAT)


def _require_pending(row: dict | None) -> dict:
    if row is None:
        raise SupabaseStoreError(404, "Không tìm thấy sự cố.")
    if row.get("status") != TRANG_THAI_CHO_DUYET:
        raise SupabaseStoreError(409, "Sự cố không còn chờ BQL duyệt.")
    return row


def _decision_patch(
    row: dict[str, Any],
    decision: str,
    actor: str,
    reason: str | None,
    hanh_dong: list[str] | None,
    recent_rows: list[dict[str, Any]],
) -> dict:
    """Các cột ghi vào incident khi BQL quyết định. Audit của quyết định có details rỗng: mọi thứ ở đây
    (người, lúc, lý do, kết quả từng lệnh) nằm trong incident và không đổi sau khi quyết định."""
    now_dt = datetime.now(UTC)
    now = now_dt.isoformat(timespec="microseconds")
    patch: dict[str, Any] = {"decided_at": now, "decided_by": actor}

    if decision == "approve":
        phan_tich = _phan_tich_tho(row)
        de_xuat = de_xuat_cua(phan_tich)
        if hanh_dong is not None and set(hanh_dong) != {item["ten_hanh_dong"] for item in de_xuat}:
            raise SupabaseStoreError(409, DE_XUAT_DA_THAY_DOI)
        gan_day = hanh_dong_da_chay(recent_rows, now_dt - timedelta(seconds=GIAY_BO_QUA_LAP_LAI))
        tung_lenh, ket_qua, ly_do = ket_qua_duyet(row["apartment_id"], de_xuat, gan_day, now_dt)
        patch.update(
            status=TRANG_THAI_DA_DUYET,
            execution_result=ket_qua,
            execution_reason=ly_do,
            **_luu_phan_tich(
                {**phan_tich, "ket_qua_hanh_dong": tung_lenh, "phien_ban": int(phan_tich["phien_ban"]) + 1}
            ),
        )
    else:
        patch.update(status=TRANG_THAI_TU_CHOI, execution_result=None, execution_reason=None)

    # Lưu lý do quyết định do BQL cung cấp; timeout không tạo quyết định đồng ý.
    if reason is not None:
        patch["decision_reason"] = reason
    return patch
