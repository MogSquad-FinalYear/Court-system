"""Backwards-compatible shim re-exporting centralized authorization symbols.

All new code should import from `app.auth.authorization` or specific modules
under `app.auth/`.
"""
import app.config as config
from app.auth.authorization import (
    Classification,
    Principal,
    PrincipalDep,
    Role,
    can_access_case,
    can_access_document,
    can_access_evidence,
    can_access_hearing,
    can_access_order,
    check_jurisdiction_access,
    check_representation_access,
    current_principal,
    has_all_permissions,
    has_any_permission,
    has_permission,
    permissions_for_roles,
    require_any_permission,
    require_authenticated_user,
    require_permission,
)

# Preserve module-level attribute patchability for existing tests that do
# `security.JWT_PUBLIC_KEY = ...`.
JWT_PUBLIC_KEY = config.JWT_PUBLIC_KEY

__all__ = [
    "Role",
    "Classification",
    "Principal",
    "PrincipalDep",
    "current_principal",
    "require_authenticated_user",
    "require_permission",
    "require_any_permission",
    "has_permission",
    "has_any_permission",
    "has_all_permissions",
    "check_jurisdiction_access",
    "check_representation_access",
    "can_access_case",
    "can_access_document",
    "can_access_evidence",
    "can_access_hearing",
    "can_access_order",
    "permissions_for_roles",
]
