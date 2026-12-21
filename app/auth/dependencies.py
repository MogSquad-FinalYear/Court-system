"""FastAPI authentication and authorization dependencies."""
from __future__ import annotations

from typing import Annotated, Callable

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import app.config as config
from app.auth.authentication import Principal, permissions_for_roles
from app.auth.jwt import decode_access_token
from app.auth.role_config import Role, is_role_enabled
from app.db import query_all, query_one, table_exists

_bearer = HTTPBearer(auto_error=False)


def _auth_error() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Authentication required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _load_user_roles_and_jurisdictions(user_row: dict, claims: dict) -> tuple[tuple[Role, ...], tuple[str, ...]]:
    """Resolve roles and jurisdictions from trusted backend tables, with JWT fallback."""
    roles_raw: list[str] = []
    if table_exists("user_roles"):
        roles_raw = [
            r["role"]
            for r in query_all("SELECT role FROM user_roles WHERE user_id = ? ORDER BY role", (user_row["id"],))
        ]
    if not roles_raw:
        if user_row.get("role"):
            roles_raw = [user_row["role"]]
        elif isinstance(claims.get("roles"), list):
            roles_raw = [str(r) for r in claims["roles"]]
        elif claims.get("role"):
            roles_raw = [str(claims["role"])]

    roles: list[Role] = []
    for raw in roles_raw:
        try:
            parsed = Role(raw)
        except ValueError:
            raise _auth_error()
        if not is_role_enabled(parsed):
            raise _auth_error()
        if parsed not in roles:
            roles.append(parsed)
    if not roles:
        raise _auth_error()

    jurisdictions: list[str] = []
    if table_exists("user_jurisdictions"):
        jurisdictions = [
            r["jurisdiction"]
            for r in query_all(
                "SELECT jurisdiction FROM user_jurisdictions WHERE user_id = ? ORDER BY jurisdiction",
                (user_row["id"],),
            )
        ]
    if not jurisdictions:
        if user_row.get("jurisdiction"):
            jurisdictions = [user_row["jurisdiction"]]
        elif isinstance(claims.get("jurisdictions"), list):
            jurisdictions = [str(j) for j in claims["jurisdictions"] if j]
        elif isinstance(claims.get("jurisdiction"), str) and claims["jurisdiction"]:
            jurisdictions = [claims["jurisdiction"]]
    if not jurisdictions:
        raise _auth_error()

    return tuple(roles), tuple(jurisdictions)


def current_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    """Verify an RS256 bearer access token and load authoritative user state."""
    if not credentials or credentials.scheme.lower() != "bearer":
        raise _auth_error()
    if not config.JWT_PUBLIC_KEY:
        raise HTTPException(503, "Authentication is not configured.")
    try:
        claims = decode_access_token(credentials.credentials)
    except (jwt.PyJWTError, RuntimeError):
        raise _auth_error()

    user = query_one(
        "SELECT id, display_name, role, jurisdiction, status, bar_council_id "
        "FROM users WHERE id = ?",
        (claims["sub"],),
    )
    if not user or user["status"] != "active":
        raise _auth_error()
    if query_one("SELECT 1 FROM revoked_access_tokens WHERE jti = ?", (claims["jti"],)):
        raise _auth_error()

    roles, jurisdictions = _load_user_roles_and_jurisdictions(user, claims)
    permissions = permissions_for_roles(roles)

    principal = Principal(
        user_id=user["id"],
        roles=roles,
        jurisdictions=jurisdictions,
        permissions=permissions,
        bar_council_id=user.get("bar_council_id"),
        display_name=user.get("display_name"),
        status=user["status"],
    )
    request.state.principal = principal
    return principal


def require_authenticated_user() -> Callable[..., Principal]:
    return current_principal


def require_permission(permission: str) -> Callable[..., Principal]:
    def _dep(principal: Principal = Depends(current_principal)) -> Principal:
        if not principal.has_permission(permission):
            raise HTTPException(
                403, f"Permission '{permission}' is required for this action."
            )
        return principal

    return _dep


def require_any_permission(*permissions: str) -> Callable[..., Principal]:
    def _dep(principal: Principal = Depends(current_principal)) -> Principal:
        if not principal.has_any_permission(permissions):
            raise HTTPException(
                403,
                f"One of permissions {list(permissions)} is required for this action.",
            )
        return principal

    return _dep


PrincipalDep = Depends(current_principal)
