"""Unified authorization facade re-exporting all auth/RBAC/policy helpers."""
from app.auth.authentication import Principal, permissions_for_roles
from app.auth.dependencies import (
    PrincipalDep,
    current_principal,
    require_any_permission,
    require_authenticated_user,
    require_permission,
)
from app.auth.jurisdiction import check_jurisdiction_access
from app.auth.permissions import has_all_permissions, has_any_permission, has_permission
from app.auth.resource_access import (
    can_access_case,
    can_access_document,
    can_access_evidence,
    can_access_hearing,
    can_access_order,
    check_representation_access,
)
from app.auth.role_config import (
    ALL_PERMISSIONS,
    CLASSIFICATION_CLEARANCE,
    CONNECTOR_ALLOWED_ROLES,
    CROSS_JURISDICTION_ROLES,
    FILING_ALLOWED_ROLES,
    OPTIONAL_ROLES,
    ROLE_DESCRIPTIONS,
    ROLE_PERMISSIONS,
    TASK_SCOPED_ROLES,
    Classification,
    Role,
    is_role_enabled,
)

__all__ = [
    "Principal",
    "PrincipalDep",
    "Role",
    "Classification",
    "ALL_PERMISSIONS",
    "ROLE_PERMISSIONS",
    "ROLE_DESCRIPTIONS",
    "CLASSIFICATION_CLEARANCE",
    "CROSS_JURISDICTION_ROLES",
    "CONNECTOR_ALLOWED_ROLES",
    "FILING_ALLOWED_ROLES",
    "OPTIONAL_ROLES",
    "TASK_SCOPED_ROLES",
    "is_role_enabled",
    "permissions_for_roles",
    "has_permission",
    "has_any_permission",
    "has_all_permissions",
    "current_principal",
    "require_authenticated_user",
    "require_permission",
    "require_any_permission",
    "check_jurisdiction_access",
    "check_representation_access",
    "can_access_case",
    "can_access_document",
    "can_access_evidence",
    "can_access_hearing",
    "can_access_order",
]
