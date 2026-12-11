"""Sign in to Supabase with an application username."""

import base64
import hashlib
import hmac
import ipaddress
import json
import time
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, SecretStr, StringConstraints

from src.config import get_settings
from src.models.schemas import VI_TRI_HANH_LANG

router = APIRouter()

# Vai trò hợp lệ trong public.users.role. Tài khoản có role khác (hoặc chưa liên kết
# hồ sơ) không được cấp phiên. Frontend state/role.tsx mở giao diện BQL cho "admin".
ROLE_BQL = "admin"
ROLE_CU_DAN = "user"


class LoginCredentials(BaseModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    password: SecretStr


class LoginTokens(BaseModel):
    access_token: str
    refresh_token: str


def _signing_key() -> str:
    """Khoá ký token phiên: service role key, chỉ backend có."""
    key = get_settings().supabase_service_role_key.strip()
    if not key:
        raise HTTPException(503, detail="username_auth_missing_config")
    return key


def _encode_session(username: str, role: str, apartment: str, key: str) -> str:
    payload = json.dumps(
        {"sub": username, "role": role, "apartment": apartment, "exp": int(time.time()) + 86400}, separators=(",", ":")
    ).encode()
    body = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(key.encode(), body, hashlib.sha256).digest()
    return body.decode() + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()


def _b64decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def decode_session(token: str, key: str) -> dict | None:
    """Payload của token phiên do /auth/login cấp, hoặc None nếu sai chữ ký / hết hạn / hỏng."""
    body, sep, signature = token.partition(".")
    if not sep or not body or not signature or not key:
        return None
    expected = hmac.new(key.encode(), body.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(_b64decode(signature), expected):
            return None
        payload = json.loads(_b64decode(body))
    except ValueError:  # base64/JSON/UTF-8 hỏng đều là ValueError
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("exp"), int):
        return None
    if payload["exp"] <= time.time() or not str(payload.get("sub") or "").strip():
        return None
    return payload


def _kiem_tra_ho_so(username: str, role: str, apartment: str) -> None:
    """Hồ sơ hợp lệ: có username, role là admin hoặc user; cư dân (user) phải có căn hộ.

    Thiếu căn hộ thì scope_apartment không biết giới hạn cư dân vào đâu, nên chặn luôn.
    """
    if not username or role not in {ROLE_BQL, ROLE_CU_DAN}:
        raise HTTPException(403, detail="account_profile_invalid")
    if role == ROLE_CU_DAN and not apartment:
        raise HTTPException(403, detail="resident_apartment_invalid")


class CurrentUser(BaseModel):
    username: str
    role: str
    apartment: str | None


async def require_user(authorization: Annotated[str | None, Header()] = None) -> CurrentUser:
    """Dependency cho mọi API cần đăng nhập — đọc người dùng từ token đã kiểm chữ ký.

    Vai trò lấy từ token (cấp lúc đăng nhập, hạn 24 giờ), không tra lại Supabase mỗi
    request. 401: thiếu/sai/hết hạn token; 403: token đúng nhưng hồ sơ không hợp lệ.
    """
    key = _signing_key()
    scheme, _, token = (authorization or "").partition(" ")
    payload = decode_session(token.strip(), key) if scheme.lower() == "bearer" else None
    if payload is None:
        raise HTTPException(401, detail="session_invalid", headers={"WWW-Authenticate": "Bearer"})

    username = str(payload.get("sub") or "").strip()
    role = str(payload.get("role") or "").strip().lower()
    apartment = str(payload.get("apartment") or "").strip().upper()
    _kiem_tra_ho_so(username, role, apartment)

    return CurrentUser(
        username=username,
        role=role,
        apartment=apartment if role == ROLE_CU_DAN else None,
    )


async def require_bql(user: Annotated[CurrentUser, Depends(require_user)]) -> str:
    """Dependency cho hành động của BQL — trả username lấy từ token đã kiểm chữ ký.

    Người duyệt ghi vào nhật ký lấy từ token, KHÔNG từ header client tự khai
    (trước đây là X-Nguoi-Duyet — ai cũng giả được). 403: đăng nhập đúng nhưng
    không phải BQL (vd cư dân gọi thẳng API duyệt).
    """
    if user.role != ROLE_BQL:
        raise HTTPException(403, detail="bql_role_required")
    return user.username


def require_internal_call(request: Request) -> None:
    """Dependency cho route chỉ dùng trong project (test, script chạy trên cùng máy backend).

    Chỉ nhận kết nối từ loopback (127.0.0.1, ::1); mọi nơi khác nhận 403. Địa chỉ lấy từ kết nối
    (request.client), không từ header client tự khai: uvicorn chỉ thay nó theo X-Forwarded-For khi
    kết nối tới từ proxy tin cậy (mặc định chỉ 127.0.0.1), nên người ngoài không giả được. Trên
    Render, request đi qua proxy của Render (không phải loopback) nên luôn bị chặn.
    """
    host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address is None or not address.is_loopback:
        raise HTTPException(403, detail="internal_call_only")


def scope_apartment(user: CurrentUser, requested: str | None) -> str | None:
    """Căn hộ được phép đọc: BQL đọc căn yêu cầu (None = mọi căn); cư dân chỉ căn của mình."""
    apartment = requested.strip().upper() if requested is not None else None

    if requested is not None and not apartment:
        raise HTTPException(422, detail="apartment_empty")

    if user.role == ROLE_BQL:
        return apartment

    if apartment is not None and apartment != user.apartment:
        raise HTTPException(403, detail="apartment_access_denied")

    return user.apartment


def scope_incident_positions(user: CurrentUser, requested: str | None) -> str | tuple[str, ...] | None:
    """Vị trí được xem sự cố: như scope_apartment, nhưng cư dân xem thêm sự cố ở hành lang chung.

    Sự cố ở hành lang (vị trí 0) ảnh hưởng lối đi của mọi căn nên cư dân cũng phải nhận cảnh báo (chỉ xem; duyệt
    vẫn cần require_bql). Cư dân không chỉ định vị trí → căn của mình và hành lang. Số đo của hành
    lang (scope_apartment) vẫn chỉ BQL đọc.
    """
    if user.role == ROLE_BQL:
        return scope_apartment(user, requested)
    if requested is not None and requested.strip().upper() == VI_TRI_HANH_LANG:
        return VI_TRI_HANH_LANG
    own = scope_apartment(user, requested)
    return own if requested is not None else (own, VI_TRI_HANH_LANG)


@router.get("/auth/me", response_model=CurrentUser)
async def auth_me(
    response: Response,
    user: Annotated[CurrentUser, Depends(require_user)],
) -> CurrentUser:
    response.headers["Cache-Control"] = "no-store"
    return user


def _auth_client() -> httpx.AsyncClient:
    settings = get_settings()
    key = settings.supabase_service_role_key.strip()
    url = settings.supabase_url.strip().rstrip("/")
    if not key or not url:
        raise HTTPException(503, detail="username_auth_missing_config")

    headers = {"apikey": key}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {key}"
    return httpx.AsyncClient(base_url=url, headers=headers, timeout=10)


async def _lookup_email(client: httpx.AsyncClient, username: str) -> str | None:
    lookup = await client.post(
        "/rest/v1/rpc/sentineliot_email_for_login_name",
        json={"login_name": username.lower()},
    )
    if lookup.status_code in (401, 403):
        raise HTTPException(503, detail="username_auth_permission_denied")
    if lookup.status_code == 404:
        raise HTTPException(503, detail="username_auth_migration_missing")
    lookup.raise_for_status()
    email = lookup.json() if lookup.content else None
    return email if isinstance(email, str) and email else None


@router.get("/auth/username-ready", status_code=204, response_class=Response)
async def username_auth_ready() -> Response:
    try:
        async with _auth_client() as client:
            await _lookup_email(client, "")
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, detail="username_auth_unavailable") from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/auth/login", response_model=LoginTokens)
async def login_by_username(request: Request, response: Response) -> LoginTokens:
    try:
        credentials = LoginCredentials.model_validate(await request.json())
    except ValueError:
        raise HTTPException(400, detail="invalid_credentials") from None

    password = credentials.password.get_secret_value()
    if not password or len(password) > 1024:
        raise HTTPException(400, detail="invalid_credentials")

    # Mật khẩu do Supabase Auth kiểm (băm + giới hạn tần suất phía Supabase) —
    # backend KHÔNG đọc/so sánh mật khẩu từ bảng nào. Luồng (bảng users và hàm tra cứu: backend/src/sql/):
    # username → email (RPC chỉ service_role gọi được) → password grant → hồ sơ.
    login_name = credentials.username.lower()
    try:
        async with _auth_client() as client:
            email = await _lookup_email(client, login_name)
            if email is None:
                # Cùng mã + nội dung với sai mật khẩu → không dò được username nào tồn tại.
                raise HTTPException(401, detail="invalid_credentials")
            grant = await client.post(
                "/auth/v1/token",
                params={"grant_type": "password"},
                json={"email": email, "password": password},
            )
            if grant.status_code in (400, 401):
                try:
                    error = grant.json()
                except ValueError:
                    error = {}

                error_code = error.get("error_code") or error.get("code") if isinstance(error, dict) else None
                print(
                    f"[AUTH] Supabase từ chối đăng nhập: HTTP={grant.status_code}, code={error_code}",
                    flush=True,
                )
                raise HTTPException(401, detail="invalid_credentials")
            if grant.status_code == 429:
                raise HTTPException(429, detail="over_request_rate_limit")
            grant.raise_for_status()
            auth_user_id = str(grant.json()["user"]["id"])
            profile = await _lookup_profile(client, auth_user_id)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(503, detail="username_auth_unavailable") from None

    username = str(profile.get("username") or "").strip()
    role = str(profile.get("role") or "").strip().lower()
    apartment = str(profile.get("apartment") or "").strip().upper()

    # Chỉ cấp phiên cho hồ sơ hợp lệ đã liên kết Supabase Auth (cột users.auth_user_id).
    _kiem_tra_ho_so(username, role, apartment)

    token = _encode_session(username, role, apartment, _signing_key())
    response.headers["Cache-Control"] = "no-store"
    return LoginTokens(access_token=token, refresh_token="")


async def _lookup_profile(client: httpx.AsyncClient, auth_user_id: str) -> dict:
    """Hồ sơ public.users đã được quản trị viên liên kết qua auth_user_id (backend/src/sql/create_table.sql).

    Trả {} khi không có hoặc có nhiều hơn một hồ sơ cho cùng tài khoản.
    """
    result = await client.get(
        "/rest/v1/users",
        params={
            "select": "username,role,apartment",
            "auth_user_id": f"eq.{auth_user_id}",
            "limit": "2",
        },
    )
    result.raise_for_status()
    rows = result.json()
    if not isinstance(rows, list):
        raise ValueError("Invalid profile response.")
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return {}
    return rows[0]
