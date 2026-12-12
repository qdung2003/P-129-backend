"""Lưu sự cố và quyết định duyệt trong Supabase hoặc SQLite local.

Backend là nơi duy nhất giữ service role key; frontend chỉ dùng publishable key
cho telemetry. Sự cố lưu ở bảng incident, audit ở bảng audit; RLS bật trên cả hai và không mở
policy cho anon (xem backend/src/sql/alter_table.sql). Bảng cũ su_co / su_co_audit giữ nguyên trên
Supabase nhưng code không đọc/ghi.

Tên cột của incident / audit và 6 bảng con (evidence, analysis, command, incident_type, guidance, detection_reason)
là tiếng Anh (backend/src/sql/create_table.sql); không bảng nào có cột jsonb hay mảng.
Chỉ bản ghi thô (row) trong module này, local_incidents và incident_tables dùng tên cột; _row_to_incident /
_row_to_decision / _row_to_history đổi sang tên tiếng Việt của API mà luồng sự cố và frontend dùng.

Trong code, bằng chứng là danh sách mẫu và mọi thứ khác của sự cố nằm ở phan_tich: phan_tich["phien_ban"]
(cập nhật có kiểm tra phiên bản), phan_tich["hitl"] (mức phát hiện, mức ưu tiên, thời hạn duyệt...), tư vấn,
lệnh tự động, đề xuất và kết quả từng lệnh (incident_advice.py). Khi lưu, phien_ban / hitl.muc_do /
hitl.han_duyet_luc ở cột version / severity / review_deadline của incident; đề xuất và kết quả từng lệnh ở bảng
command (mỗi lệnh đề xuất một dòng); loại sự cố, câu hướng dẫn và mã lý do phát hiện ở incident_type, guidance,
detection_reason (mỗi phần tử một dòng); phần còn lại ở bảng analysis, mỗi trường một cột, bằng chứng ở bảng evidence
(incident_tables.py: luu_phan_tich khi ghi, doc_phan_tich khi đọc), nên phần còn lại của code không đổi. Bản ghi thô
mang mỗi bảng con ở khóa trùng tên bảng (PostgREST nhúng bảng con theo khóa ngoại).
Ghi incident cùng các bảng con và dòng audit của lệnh tự chạy qua hàm Postgres incident_create /
incident_update_pending (một giao dịch); quyết định của BQL cũng đi qua incident_update_pending.

Bảng không lưu quyet_dinh: approve/reject suy ra từ cột status (da_duyet/tu_choi). audit mỗi lệnh tự chạy một dòng
(tao_su_co: lệnh lúc mở sự cố; tu_dong_thuc_thi: lệnh lúc nâng mức / thêm loại, kèm cause) và là nơi duy nhất
lưu phan_tich.hanh_dong_tu_dong. Tạo / duyệt / từ chối không ghi audit: đã có trong incident (created_at, status,
decided_at, decided_by, decision_reason) và command (kết quả từng lệnh).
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

from src.agents.evidence_analysis import GIOI_HAN, phan_tich_bang_chung
from src.config import get_settings
from src.services import local_incidents, sensor_data_second, so_do_gan_nhat
from src.services.incident_advice import (
    DE_XUAT_DA_THAY_DOI,
    GIAY_BO_QUA_LAP_LAI,
    hanh_dong_da_chay,
    ket_qua_duyet,
)
from src.services.incident_tables import (
    BANG_SU_CO,
    COT_INCIDENT,
    LENH,
    TEN_AUDIT,
    TEN_BANG_GHI_KEM,
    doc_phan_tich,
    dong_audit,
    ghep_bang_chung,
    luu_phan_tich,
)

logger = logging.getLogger("ai20k.incident_store")

TRANG_THAI_CHO_DUYET = "cho_phe_duyet"
TRANG_THAI_DA_DUYET = "da_duyet"
TRANG_THAI_TU_CHOI = "tu_choi"
# Bảng Supabase (PostgREST) của kho sự cố; SQLite local dùng cùng tên (local_incidents.py).
BANG_INCIDENT = "incident"
# Hàm Postgres ghi incident + bảng con + dòng audit trong một giao dịch (backend/src/sql/function_cron.sql).
HAM_TAO = "rpc/incident_create"
HAM_CAP_NHAT_CHO_DUYET = "rpc/incident_update_pending"
# Đọc sự cố kèm mọi bảng con và audit (PostgREST nhúng theo khóa ngoại incident_id).
_CHON_DAY_DU = ",".join([*COT_INCIDENT, *(f"{bang.ten}(*)" for bang in BANG_SU_CO), f"{TEN_AUDIT}(*)"])
# Đủ để biết lệnh nào vừa chạy (incident_advice.hanh_dong_da_chay): tên, kết quả, lúc của lệnh duyệt và lệnh tự chạy.
_COT_LENH_DA_CHAY = "action_name,result,executed_at"
_CHON_LENH_DA_CHAY = f"id,{LENH.ten}(position,{_COT_LENH_DA_CHAY}),{TEN_AUDIT}(audit_id,{_COT_LENH_DA_CHAY})"
# Cột action của audit (CHECK trong backend/src/sql/alter_table.sql): lệnh tự chạy lúc mở sự cố / lúc sự cố đang chờ
# được nâng mức hoặc thêm loại.
AUDIT_TAO_SU_CO = "tao_su_co"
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
        if response.status_code == 404 and path in {BANG_INCIDENT, HAM_TAO, HAM_CAP_NHAT_CHO_DUYET}:
            raise SupabaseStoreError(
                503,
                "Bảng / hàm Supabase chưa tồn tại. Chạy backend/src/sql/create_table.sql → alter_table.sql → function_cron.sql.",
            )
        raise SupabaseStoreError(502, f"Supabase trả HTTP {response.status_code}: {detail}")

    if not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return None


# Nhận định local kiểu cũ (trước 60db591): liệt kê từng số đo "Tại <ISO>: nhiệt ... °C, khói ...".
_NHAN_DINH_LIET_KE = re.compile(r"^Tại \S+: nhiệt ")
_NHAN_DINH_SO_DO = re.compile(r"^\d+ số đo:")


def _cau_local(can_ho: str, bang_chung: list[dict[str, Any]]) -> str:
    return phan_tich_bang_chung({"can_ho": can_ho, "bang_chung": bang_chung})["phan_tich"]["nhan_dinh"]


def _la_nhan_dinh_llm(text: Any, cau_local: str) -> bool:
    """True nếu text là nhận định LLM, không phải câu local (kể cả bản cũ còn trong cột summary)."""
    if not isinstance(text, str) or not text.strip():
        return False
    text = text.strip()
    if text == cau_local or text == "Sự cố chưa có số đo bằng chứng.":
        return False
    if _NHAN_DINH_LIET_KE.match(text) or _NHAN_DINH_SO_DO.match(text):
        return False
    return True


def _gan_nhan_dinh(analysis: dict[str, Any], can_ho: str, bang_chung: list[dict[str, Any]]) -> None:
    """nhan_dinh_co_ban luôn là câu dựng từ evidence; nhan_dinh = summary LLM nếu khác câu local, không thì câu dựng."""
    cau = _cau_local(can_ho, bang_chung)
    analysis["nhan_dinh_co_ban"] = cau
    stored = analysis.get("nhan_dinh")
    if analysis.get("nguon") == "llm" and _la_nhan_dinh_llm(stored, cau):
        analysis["nhan_dinh"] = stored
    else:
        analysis["nhan_dinh"] = cau
        if analysis.get("nguon") == "llm":
            analysis["nguon"] = "local"


def _chia_patch(luu: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Kết quả luu_phan_tich (hoặc patch quyết định) -> (cột của incident, dòng các bảng con và audit)."""
    cot = {khoa: gia_tri for khoa, gia_tri in luu.items() if khoa not in TEN_BANG_GHI_KEM}
    return cot, {khoa: gia_tri for khoa, gia_tri in luu.items() if khoa in TEN_BANG_GHI_KEM}


def _kem_phan_tich(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bản ghi thô kèm phan_tich đã ghép (khóa "phan_tich"), cho incident_advice.hanh_dong_da_chay."""
    return [{**row, "phan_tich": doc_phan_tich(row)} for row in rows]


_NGUON_PHAN_TICH = {"local", "llm", "local_du_phong"}
_NGUON_TU_VAN = {"template", "llm"}
_MUC_SU_CO = {"cao", "khan_cap"}
_LOAI_SU_CO = {"fire", "gas", "flood"}
_KET_QUA_LENH = {"da_thuc_thi", "bo_qua"}
# Sự cố cũ (trước action_policy) ghi da_mo_phong = đã chạy mô phỏng; API chỉ nhận da_thuc_thi | bo_qua.
_BI_DANH_KET_QUA = {"da_mo_phong": "da_thuc_thi"}


def _chuan_hoa_ket_qua(trang_thai: Any) -> str | None:
    if trang_thai in _KET_QUA_LENH:
        return trang_thai
    return _BI_DANH_KET_QUA.get(trang_thai)


def _chuan_hoa_lenh(items: Any, *, co_ket_qua: bool) -> list[dict[str, Any]]:
    ket_qua: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        ten = item.get("ten_hanh_dong")
        if not isinstance(ten, str) or not ten.strip():
            continue
        dong = {"ten_hanh_dong": ten, "ly_do": item.get("ly_do")}
        if co_ket_qua:
            trang_thai = _chuan_hoa_ket_qua(item.get("ket_qua"))
            if trang_thai is None:
                continue
            dong["ket_qua"] = trang_thai
            dong["luc"] = item.get("luc")
        ket_qua.append(dong)
    return ket_qua


def _row_to_incident(row: dict[str, Any]) -> dict[str, Any]:
    analysis = doc_phan_tich(row)
    bang_chung = ghep_bang_chung(row)
    _gan_nhan_dinh(analysis, row["apartment_id"], bang_chung)
    if bang_chung:  # gioi_han không lưu (incident_tables.KHOA_SUY_RA), như phan_tich_bang_chung
        analysis["gioi_han"] = GIOI_HAN
    nguon = analysis.get("nguon")
    analysis["nguon"] = nguon if nguon in _NGUON_PHAN_TICH else "local"
    try:
        analysis["so_mau"] = max(1, int(analysis.get("so_mau") or 1))
    except (TypeError, ValueError):
        analysis["so_mau"] = 1
    if not isinstance(analysis.get("nhan_dinh"), str) or not analysis["nhan_dinh"].strip():
        analysis["nhan_dinh"] = "Cảnh báo từ bộ phát hiện."
    hitl = analysis.get("hitl") if isinstance(analysis.get("hitl"), dict) else {}
    muc_do = hitl.get("muc_do") if hitl.get("muc_do") in _MUC_SU_CO else None
    muc_uu_tien = hitl.get("muc_uu_tien") if hitl.get("muc_uu_tien") in _MUC_SU_CO else muc_do
    tu_van = analysis.get("tu_van") if isinstance(analysis.get("tu_van"), dict) else None
    if tu_van is not None:
        tu_van = {
            **tu_van,
            "nguon": tu_van["nguon"] if tu_van.get("nguon") in _NGUON_TU_VAN else "template",
            "loai_su_co": [loai for loai in tu_van.get("loai_su_co") or [] if loai in _LOAI_SU_CO],
        }
    return {
        "su_kien_id": int(row["id"]),
        "can_ho": row["apartment_id"],
        "bang_chung": bang_chung,
        "phan_tich": analysis,
        "tu_van": tu_van,
        "hanh_dong_tu_dong": _chuan_hoa_lenh(analysis.get("hanh_dong_tu_dong"), co_ket_qua=True),
        "hanh_dong_de_xuat": _chuan_hoa_lenh(analysis.get("hanh_dong_de_xuat"), co_ket_qua=False),
        "trang_thai": row["status"],
        "muc_do": muc_do,
        "muc_uu_tien": muc_uu_tien,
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
        "ket_qua_thuc_thi": _chuan_hoa_ket_qua(row.get("execution_result")),
        "ly_do_thuc_thi": row.get("execution_reason"),
        "ket_qua_hanh_dong": _chuan_hoa_lenh(doc_phan_tich(row).get("ket_qua_hanh_dong"), co_ket_qua=True),
        "bang_chung": ghep_bang_chung(row),
    }


def _row_to_history(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **_row_to_incident(row),
        "quyet_dinh": _QUYET_DINH.get(row["status"]),
        "quyet_dinh_luc": row.get("decided_at"),
        "quyet_dinh_boi": row.get("decided_by"),
        "ly_do_quyet_dinh": row.get("decision_reason"),
        "ket_qua_thuc_thi": _chuan_hoa_ket_qua(row.get("execution_result")),
        "ly_do_thuc_thi": row.get("execution_reason"),
        "ket_qua_hanh_dong": _chuan_hoa_lenh(doc_phan_tich(row).get("ket_qua_hanh_dong"), co_ket_qua=True),
    }


async def create_from_evidence(
    can_ho: str, bang_chung: list[dict[str, Any]], phan_tich: dict[str, Any]
) -> dict[str, Any]:
    """Tạo sự cố chờ duyệt; bằng chứng và phân tích do incident_pipeline dựng sẵn. Sự cố, các bảng con và dòng
    audit tao_su_co của lệnh tự chạy lúc mở (không có lệnh thì không có dòng) ghi trong một giao dịch (hàm
    incident_create)."""
    luu = luu_phan_tich(phan_tich, bang_chung)
    if lenh := phan_tich.get("hanh_dong_tu_dong"):
        luu[TEN_AUDIT] = dong_audit(AUDIT_TAO_SU_CO, lenh)
    cot, con = _chia_patch(luu)
    row = {"apartment_id": can_ho, "status": TRANG_THAI_CHO_DUYET, **cot}
    if path := _local_path():
        saved = await _local_call(local_incidents.create, path, {**row, **con})
        return _row_to_incident(saved)

    saved = await _request("POST", HAM_TAO, json={"p_incident": row, "p_children": con})
    if not saved:
        raise SupabaseStoreError(502, "Supabase không trả bản ghi sự cố vừa tạo.")
    return _row_to_incident(saved)


async def get_incident(su_kien_id: int) -> dict[str, Any] | None:
    if path := _local_path():
        row = await _local_call(local_incidents.get, path, su_kien_id)
        return _row_to_incident(row) if row else None

    data = await _request("GET", BANG_INCIDENT, params={"select": _CHON_DAY_DU, "id": f"eq.{su_kien_id}", "limit": "1"})
    return _row_to_incident(data[0]) if data else None


async def get_history_item(su_kien_id: int) -> dict[str, Any] | None:
    """Một sự cố kèm quyết định duyệt (cùng dạng list_history), hoặc None nếu không có."""
    if path := _local_path():
        row = await _local_call(local_incidents.get, path, su_kien_id)
        return _row_to_history(row) if row else None

    data = await _request("GET", BANG_INCIDENT, params={"select": _CHON_DAY_DU, "id": f"eq.{su_kien_id}", "limit": "1"})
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
            "select": _CHON_DAY_DU,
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
    lenh_tu_dong: list[dict[str, Any]] | None = None,
    nguyen_nhan: str | None = None,
) -> dict[str, Any] | None:
    """Ghi phan_tich (và bằng chứng) cho sự cố còn chờ duyệt, nếu chưa ai sửa kể từ `phien_ban`.
    Các bảng con của phan_tich (và bằng chứng, nếu truyền) thay toàn bộ dòng cũ, cùng giao dịch (hàm
    incident_update_pending); bang_chung None giữ bằng chứng cũ. lenh_tu_dong: lệnh vừa tự chạy (chưa có trong
    sự cố), ghi thêm mỗi lệnh một dòng audit tu_dong_thuc_thi kèm nguyen_nhan ("nang_muc" | "them_loai_su_co") trong
    cùng giao dịch; phan_tich.hanh_dong_tu_dong không được lưu (đọc lại từ audit).

    Trả None khi sự cố đã được quyết định hoặc đã bị nơi khác cập nhật trước — người gọi
    đọc lại rồi thử lại nếu cần.
    """
    luu = luu_phan_tich({**phan_tich, "phien_ban": phien_ban + 1}, bang_chung)
    if lenh_tu_dong:
        luu[TEN_AUDIT] = dong_audit(AUDIT_TU_DONG_THUC_THI, lenh_tu_dong, nguyen_nhan)
    if path := _local_path():
        row = await _local_call(local_incidents.update_pending, path, su_kien_id, phien_ban, luu)
        return _row_to_incident(row) if row else None

    cot, con = _chia_patch(luu)
    updated = await _request(
        "POST",
        HAM_CAP_NHAT_CHO_DUYET,
        json={"p_id": su_kien_id, "p_version": phien_ban, "p_patch": cot, "p_children": con},
    )
    return _row_to_incident(updated) if updated else None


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
        "select": _CHON_DAY_DU,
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
        "select": _CHON_DAY_DU,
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
        "select": _CHON_DAY_DU,
        "order": "id.desc",
        "limit": str(limit),
    }
    if can_ho:
        params["apartment_id"] = _loc_vi_tri(can_ho)
    if trang_thai:
        params["status"] = f"eq.{trang_thai}"
    if reconciliation_ids is not None:
        # Chờ duyệt (tồn đọng), đã duyệt thiếu kết quả thực thi, và id tab này yêu cầu xác nhận lại.
        missing_result = (
            f"and(status.eq.{TRANG_THAI_DA_DUYET},"
            "or(execution_result.is.null,execution_result.eq.))"
        )
        pending = f"status.eq.{TRANG_THAI_CHO_DUYET}"
        ids = ",".join(map(str, reconciliation_ids))
        params["or"] = (
            f"({missing_result},{pending},id.in.({ids}))" if ids else f"({missing_result},{pending})"
        )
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
    if get_settings().telemetry_mqtt_only:
        return so_do_gan_nhat.moi_nhat(apartment, limit, prefix=prefix)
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
            "select": _CHON_LENH_DA_CHAY,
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
        return hanh_dong_da_chay(_kem_phan_tich(await _su_co_gan_day(can_ho)), since)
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

    if path := _local_path():

        def build_patch(row: dict | None, recent_rows: list[dict]) -> dict:
            current = _require_pending(row)
            return _decision_patch(current, decision, actor, reason, hanh_dong, recent_rows)

        saved = await _local_call(
            local_incidents.decide, path, su_kien_id, decision == "approve", build_patch, _SO_SU_CO_GAN_DAY
        )
        return _row_to_decision(saved)

    # Đọc → dựng patch → ghi có kiểm tra phiên bản: đề xuất đổi giữa lúc đọc và lúc ghi thì đọc lại.
    for _ in range(3):
        rows = await _request(
            "GET", BANG_INCIDENT, params={"select": _CHON_DAY_DU, "id": f"eq.{su_kien_id}", "limit": "1"}
        )
        current = _require_pending(rows[0] if rows else None)
        recent_rows: list[dict] = []
        if decision == "approve":
            try:
                recent_rows = await _su_co_gan_day(current["apartment_id"])
            except SupabaseStoreError as exc:
                # Không chặn duyệt chỉ vì bước kiểm tra phụ lỗi.
                logger.warning("Không kiểm tra được lệnh vừa chạy của %s: %s", current["apartment_id"], exc.detail)
        cot, con = _chia_patch(_decision_patch(current, decision, actor, reason, hanh_dong, recent_rows))
        # Duyệt ghi kết quả từng lệnh vào bảng con nên kiểm tra phiên bản; từ chối chỉ ghi cột (p_version null).
        updated = await _request(
            "POST",
            HAM_CAP_NHAT_CHO_DUYET,
            json={
                "p_id": su_kien_id,
                "p_version": current["version"] if con else None,
                "p_patch": cot,
                "p_children": con,
            },
        )
        if updated:
            return _row_to_decision(updated)
    # Cả 3 lần ghi đều không khớp phiên bản → chưa ghi gì.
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
    """Các cột (và bảng con, khi duyệt) ghi vào incident khi BQL quyết định. Quyết định không ghi audit: mọi thứ ở
    đây (người, lúc, lý do ở incident; kết quả từng lệnh ở command) không đổi sau khi quyết định. recent_rows:
    bản ghi thô các sự cố mới nhất của căn."""
    now_dt = datetime.now(UTC)
    now = now_dt.isoformat(timespec="microseconds")
    patch: dict[str, Any] = {"decided_at": now, "decided_by": actor}

    if decision == "approve":
        phan_tich = doc_phan_tich(row)
        de_xuat = phan_tich.get("hanh_dong_de_xuat") or []
        if hanh_dong is not None and set(hanh_dong) != {item["ten_hanh_dong"] for item in de_xuat}:
            raise SupabaseStoreError(409, DE_XUAT_DA_THAY_DOI)
        gan_day = hanh_dong_da_chay(_kem_phan_tich(recent_rows), now_dt - timedelta(seconds=GIAY_BO_QUA_LAP_LAI))
        tung_lenh, ket_qua, ly_do = ket_qua_duyet(row["apartment_id"], de_xuat, gan_day, now_dt)
        patch.update(
            status=TRANG_THAI_DA_DUYET,
            execution_result=ket_qua,
            execution_reason=ly_do,
            **luu_phan_tich(
                {**phan_tich, "ket_qua_hanh_dong": tung_lenh, "phien_ban": int(phan_tich["phien_ban"]) + 1}
            ),
        )
    else:
        patch.update(status=TRANG_THAI_TU_CHOI, execution_result=None, execution_reason=None)

    # Lưu lý do quyết định do BQL cung cấp; timeout không tạo quyết định đồng ý.
    if reason is not None:
        patch["decision_reason"] = reason
    return patch
