"""Permission evaluation helpers."""
from __future__ import annotations

from app.auth.authentication import Principal, permissions_for_roles
from app.auth.role_config import ALL_PERMISSIONS, ROLE_PERMISSIONS, Role

__all__ = [
    "ALL_PERMISSIONS",
    "ROLE_PERMISSIONS",
    "permissions_for_roles",
    "has_permission",
    "has_any_permission",
    "has_all_permissions",
]


def has_permission(user: Principal, permission: str) -> bool:
    return user.has_permission(permission)


def has_any_permission(user: Principal, permissions: list[str] | tuple[str, ...] | set[str] | frozenset[str]) -> bool:
    return user.has_any_permission(permissions)


def has_all_permissions(user: Principal, permissions: list[str] | tuple[str, ...] | set[str] | frozenset[str]) -> bool:
    return user.has_all_permissions(permissions)
