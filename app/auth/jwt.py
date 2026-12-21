"""RS256 JWT creation and verification helpers."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt

import app.config as config
from app.auth.authentication import permissions_for_roles
from app.auth.role_config import Role


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_access_token(
    *,
    user_id: str,
    roles: tuple[Role, ...] | list[Role],
    jurisdictions: tuple[str, ...] | list[str],
    jti: str | None = None,
) -> tuple[str, str]:
    """Sign a short-lived RS256 access token containing verified claims."""
    if not config.JWT_PRIVATE_KEY:
        raise RuntimeError("JWT_PRIVATE_KEY is not configured.")
    token_jti = jti or str(uuid.uuid4())
    now = _now()
    role_values = [r.value for r in roles]
    jur_values = list(jurisdictions)
    perms = sorted(permissions_for_roles(tuple(roles)))
    payload = {
        "sub": user_id,
        "iss": config.JWT_ISSUER,
        "aud": config.JWT_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=config.JWT_ACCESS_TTL_MINUTES),
        "jti": token_jti,
        "typ": "access",
        # Multi-role / multi-jurisdiction canonical claims
        "roles": role_values,
        "jurisdictions": jur_values,
        # Single-value aliases for compatibility with existing consumers
        "role": role_values[0] if role_values else Role.PUBLIC.value,
        "jurisdiction": jur_values[0] if jur_values else "",
        "permissions": perms,
    }
    token = jwt.encode(payload, config.JWT_PRIVATE_KEY, algorithm="RS256")
    return token, token_jti


def decode_access_token(token: str) -> dict:
    """Verify RS256 signature, issuer, audience, expiry, and required claims."""
    if not config.JWT_PUBLIC_KEY:
        raise RuntimeError("JWT_PUBLIC_KEY is not configured.")
    claims = jwt.decode(
        token,
        config.JWT_PUBLIC_KEY,
        algorithms=["RS256"],
        issuer=config.JWT_ISSUER,
        audience=config.JWT_AUDIENCE,
        options={"require": ["sub", "iss", "aud", "iat", "exp", "jti", "typ"]},
    )
    if claims.get("typ") != "access":
        raise jwt.InvalidTokenError("Invalid token type.")
    return claims
