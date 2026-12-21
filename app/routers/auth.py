"""Authentication endpoints using RS256 JWTs and rotating HttpOnly refresh cookies."""
from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from werkzeug.security import check_password_hash, generate_password_hash

import app.config as config
from app.auth.authorization import (
    Principal,
    Role,
    current_principal,
    is_role_enabled,
    permissions_for_roles,
)
from app.auth.jwt import create_access_token, decode_access_token
from app.db import cursor, query_all, query_one

router = APIRouter(prefix="/api/auth", tags=["Authentication"])
_attempts: dict[str, list[datetime]] = {}
_attempts_lock = threading.Lock()

# Module-level mutable aliases so existing tests patching `auth.*` keep working.
JWT_PRIVATE_KEY = config.JWT_PRIVATE_KEY
AUTH_COOKIE_SECURE = config.AUTH_COOKIE_SECURE
AUTH_PROVISIONING_KEY = config.AUTH_PROVISIONING_KEY
AUTH_ALLOW_REGISTRATION = config.AUTH_ALLOW_REGISTRATION
AUTH_REGISTRATION_JURISDICTION = config.AUTH_REGISTRATION_JURISDICTION


class LoginIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class RegisterIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=12, max_length=256)
    display_name: str = Field(min_length=1, max_length=200)


class ProvisionUserIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=12, max_length=256)
    display_name: str = Field(min_length=1, max_length=200)
    role: Role
    roles: list[Role] | None = None
    jurisdiction: str = Field(min_length=1, max_length=128)
    jurisdictions: list[str] | None = None
    bar_council_id: str | None = Field(default=None, max_length=128)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _user_roles(user: dict) -> tuple[Role, ...]:
    rows = query_all(
        "SELECT role FROM user_roles WHERE user_id = ? ORDER BY role",
        (user["id"],),
    )
    if rows:
        return tuple(Role(r["role"]) for r in rows)
    return (Role(user["role"]),)


def _user_jurisdictions(user: dict) -> tuple[str, ...]:
    rows = query_all(
        "SELECT jurisdiction FROM user_jurisdictions WHERE user_id = ? ORDER BY jurisdiction",
        (user["id"],),
    )
    if rows:
        return tuple(r["jurisdiction"] for r in rows)
    return (user["jurisdiction"],)


def _event(
    request: Request,
    action: str,
    result: str,
    actor: Principal | None = None,
    detail: str | None = None,
) -> None:
    with cursor() as cur:
        cur.execute(
            """INSERT INTO security_events
               (at, actor_id, actor_role, jurisdiction, action, result, request_id, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _now().isoformat(),
                actor.user_id if actor else None,
                ",".join(r.value for r in actor.roles) if actor else None,
                ",".join(actor.jurisdictions) if actor else None,
                action,
                result,
                request.headers.get("X-Request-ID"),
                detail,
            ),
        )


def _sync_config_aliases() -> None:
    config.JWT_PRIVATE_KEY = JWT_PRIVATE_KEY
    config.AUTH_COOKIE_SECURE = AUTH_COOKIE_SECURE
    config.AUTH_PROVISIONING_KEY = AUTH_PROVISIONING_KEY


def _configured() -> None:
    _sync_config_aliases()
    if not JWT_PRIVATE_KEY:
        raise HTTPException(503, "Authentication is not configured.")


def _user_view(user: dict) -> dict:
    roles = _user_roles(user)
    jurisdictions = _user_jurisdictions(user)
    perms = sorted(permissions_for_roles(roles))
    return {
        "id": user["id"],
        "display_name": user["display_name"],
        "roles": [r.value for r in roles],
        "bar_council_id": user.get("bar_council_id"),
        "permissions": perms,
        "jurisdictions": list(jurisdictions),
        "status": user["status"],
        "active": user["status"] == "active",
    }


def _tokens(user: dict, family_id: str | None = None) -> tuple[str, str, str]:
    _configured()
    roles = _user_roles(user)
    jurisdictions = _user_jurisdictions(user)
    access, jti = create_access_token(
        user_id=user["id"],
        roles=roles,
        jurisdictions=jurisdictions,
    )
    now = _now()
    raw_refresh = uuid.uuid4().hex + uuid.uuid4().hex
    token_hash = hashlib.sha256(raw_refresh.encode()).hexdigest()
    expires = now + timedelta(days=config.JWT_REFRESH_TTL_DAYS)
    with cursor() as cur:
        cur.execute(
            """INSERT INTO refresh_tokens
               (token_hash, user_id, family_id, expires_at, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (token_hash, user["id"], family_id or str(uuid.uuid4()), expires.isoformat(), now.isoformat()),
        )
    return access, raw_refresh, jti


def _too_many_attempts(client: str) -> bool:
    now = _now()
    with _attempts_lock:
        recent = [t for t in _attempts.get(client, []) if now - t < timedelta(minutes=1)]
        _attempts[client] = recent
        return len(recent) >= 10


def _record_attempt(client: str) -> None:
    with _attempts_lock:
        _attempts.setdefault(client, []).append(_now())


def _check_cookie_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin and origin not in config.CORS_ORIGINS:
        raise HTTPException(403, "Origin is not allowed.")


@router.post("/register", status_code=201)
def register(body: RegisterIn, request: Request) -> dict:
    if not AUTH_ALLOW_REGISTRATION:
        raise HTTPException(403, "Self-registration is disabled.")
    if not AUTH_REGISTRATION_JURISDICTION:
        raise HTTPException(503, "Self-registration is not configured.")
    if query_one("SELECT 1 FROM users WHERE id = ?", (body.user_id,)):
        raise HTTPException(409, "Unable to create account.")
    now_iso = _now().isoformat()
    with cursor() as cur:
        cur.execute(
            """INSERT INTO users (id, password_hash, display_name, role, jurisdiction, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'active', ?)""",
            (
                body.user_id,
                generate_password_hash(body.password),
                body.display_name,
                Role.LITIGANT.value,
                AUTH_REGISTRATION_JURISDICTION,
                now_iso,
            ),
        )
        cur.execute(
            "INSERT INTO user_roles (user_id, role) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (body.user_id, Role.LITIGANT.value),
        )
        cur.execute(
            "INSERT INTO user_jurisdictions (user_id, jurisdiction) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (body.user_id, AUTH_REGISTRATION_JURISDICTION),
        )
    user = query_one("SELECT * FROM users WHERE id = ?", (body.user_id,))
    _event(request, "register", "success", detail="litigant account created")
    return {"user": _user_view(user)}


@router.post("/provision", status_code=201)
def provision_user(
    body: ProvisionUserIn,
    request: Request,
    provisioning_key: str | None = Header(default=None, alias="X-Provisioning-Key"),
) -> dict:
    if not AUTH_PROVISIONING_KEY:
        raise HTTPException(503, "User provisioning is not configured.")
    if not provisioning_key or not secrets.compare_digest(
        provisioning_key.encode("utf-8"), AUTH_PROVISIONING_KEY.encode("utf-8")
    ):
        raise HTTPException(401, "Invalid provisioning key.")

    roles: list[Role] = []
    for r in [body.role, *(body.roles or [])]:
        if r not in roles:
            roles.append(r)
    for r in roles:
        if not is_role_enabled(r):
            raise HTTPException(403, f"Role '{r.value}' is disabled by server configuration.")

    jurisdictions: list[str] = []
    for j in [body.jurisdiction, *(body.jurisdictions or [])]:
        cleaned = (j or "").strip()
        if cleaned and cleaned not in jurisdictions:
            jurisdictions.append(cleaned)
    if not jurisdictions:
        raise HTTPException(422, "At least one jurisdiction is required.")

    bar_council_id = (body.bar_council_id or "").strip() or None
    has_advocate = Role.ADVOCATE in roles
    if has_advocate and not bar_council_id:
        raise HTTPException(422, "Advocate accounts require a Bar Council ID.")
    if not has_advocate and bar_council_id:
        raise HTTPException(422, "Bar Council IDs are only for advocate accounts.")
    if query_one("SELECT 1 FROM users WHERE id = ?", (body.user_id,)):
        raise HTTPException(409, "User already exists.")
    if bar_council_id and query_one("SELECT 1 FROM users WHERE bar_council_id = ?", (bar_council_id,)):
        raise HTTPException(409, "Bar Council ID is already registered.")

    now_iso = _now().isoformat()
    with cursor() as cur:
        cur.execute(
            """INSERT INTO users
               (id, password_hash, display_name, role, jurisdiction, bar_council_id, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'active', ?)""",
            (
                body.user_id,
                generate_password_hash(body.password),
                body.display_name,
                roles[0].value,
                jurisdictions[0],
                bar_council_id,
                now_iso,
            ),
        )
        for r in roles:
            cur.execute(
                "INSERT INTO user_roles (user_id, role) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (body.user_id, r.value),
            )
        for j in jurisdictions:
            cur.execute(
                "INSERT INTO user_jurisdictions (user_id, jurisdiction) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (body.user_id, j),
            )
    user = query_one("SELECT * FROM users WHERE id = ?", (body.user_id,))
    _event(request, "provision_user", "success", detail=f"created account: {body.user_id}")
    return {"user": _user_view(user)}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict:
    client = request.client.host if request.client else "unknown"
    if _too_many_attempts(client):
        raise HTTPException(429, "Too many login attempts. Try again later.")
    user = query_one("SELECT * FROM users WHERE id = ?", (body.user_id,))
    if not user or user["status"] != "active" or not check_password_hash(user["password_hash"], body.password):
        _record_attempt(client)
        _event(request, "login", "failure", detail="invalid credentials")
        raise HTTPException(401, "Invalid credentials.")
    roles = _user_roles(user)
    if not all(is_role_enabled(r) for r in roles):
        _event(request, "login", "denied", detail="disabled role")
        raise HTTPException(403, "Account role is currently disabled.")
    jurisdictions = _user_jurisdictions(user)
    access, refresh, _ = _tokens(user)
    response.set_cookie(
        config.AUTH_REFRESH_COOKIE,
        refresh,
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite=config.AUTH_COOKIE_SAMESITE,
        max_age=config.JWT_REFRESH_TTL_DAYS * 86400,
        path="/api/auth",
    )
    principal = Principal(
        user_id=user["id"],
        roles=roles,
        jurisdictions=jurisdictions,
        permissions=permissions_for_roles(roles),
        bar_council_id=user.get("bar_council_id"),
    )
    _event(request, "login", "success", principal)
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": config.JWT_ACCESS_TTL_MINUTES * 60,
        "user": _user_view(user),
    }


@router.post("/refresh")
def refresh(
    request: Request,
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=config.AUTH_REFRESH_COOKIE),
) -> dict:
    _check_cookie_origin(request)
    if not refresh_token:
        raise HTTPException(401, "Authentication required.")
    token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
    row = query_one("SELECT * FROM refresh_tokens WHERE token_hash = ?", (token_hash,))
    if not row:
        raise HTTPException(401, "Authentication required.")
    if row["revoked_at"]:
        with cursor() as cur:
            cur.execute(
                "UPDATE refresh_tokens SET revoked_at = ? WHERE family_id = ? AND revoked_at IS NULL",
                (_now().isoformat(), row["family_id"]),
            )
        _event(request, "token_reuse", "denied", detail="refresh token replay")
        raise HTTPException(401, "Authentication required.")
    if datetime.fromisoformat(row["expires_at"]) <= _now():
        raise HTTPException(401, "Authentication required.")
    user = query_one("SELECT * FROM users WHERE id = ?", (row["user_id"],))
    if not user or user["status"] != "active":
        raise HTTPException(401, "Authentication required.")
    with cursor() as cur:
        cur.execute(
            "UPDATE refresh_tokens SET revoked_at = ? WHERE token_hash = ?",
            (_now().isoformat(), token_hash),
        )
    access, new_refresh, _ = _tokens(user, row["family_id"])
    response.set_cookie(
        config.AUTH_REFRESH_COOKIE,
        new_refresh,
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite=config.AUTH_COOKIE_SAMESITE,
        max_age=config.JWT_REFRESH_TTL_DAYS * 86400,
        path="/api/auth",
    )
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": config.JWT_ACCESS_TTL_MINUTES * 60,
        "user": _user_view(user),
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=config.AUTH_REFRESH_COOKIE),
    authorization: str | None = Header(default=None),
) -> dict:
    _check_cookie_origin(request)
    now_iso = _now().isoformat()
    if refresh_token:
        token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
        row = query_one("SELECT family_id FROM refresh_tokens WHERE token_hash = ?", (token_hash,))
        if row:
            with cursor() as cur:
                cur.execute(
                    "UPDATE refresh_tokens SET revoked_at = ? WHERE family_id = ?",
                    (now_iso, row["family_id"]),
                )
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
        try:
            claims = decode_access_token(raw_token)
            exp = datetime.fromtimestamp(claims["exp"], tz=timezone.utc).isoformat()
            with cursor() as cur:
                cur.execute(
                    "INSERT INTO revoked_access_tokens (jti, user_id, expires_at, revoked_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT (jti) DO NOTHING",
                    (claims["jti"], claims["sub"], exp, now_iso),
                )
        except (jwt.PyJWTError, RuntimeError, KeyError, ValueError):
            pass
    response.delete_cookie(config.AUTH_REFRESH_COOKIE, path="/api/auth")
    _event(request, "logout", "success")
    return {"status": "logged_out"}


@router.get("/me")
def me(request: Request, principal: Principal = Depends(current_principal)) -> dict:
    user = query_one("SELECT * FROM users WHERE id = ?", (principal.user_id,))
    return {"user": _user_view(user)}


@router.post("/change-password")
def change_password(
    body: ChangePasswordIn,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> dict:
    user = query_one("SELECT * FROM users WHERE id = ?", (principal.user_id,))
    if not user or not check_password_hash(user["password_hash"], body.current_password):
        _event(request, "change_password", "failure", principal, "invalid current password")
        raise HTTPException(400, "Current password is incorrect.")
    if body.current_password == body.new_password:
        raise HTTPException(400, "New password must be different.")
    with cursor() as cur:
        cur.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(body.new_password), principal.user_id),
        )
        cur.execute(
            "UPDATE refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
            (_now().isoformat(), principal.user_id),
        )
    _event(request, "change_password", "success", principal)
    return {"status": "password_changed"}
