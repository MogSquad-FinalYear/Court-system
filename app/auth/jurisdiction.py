"""Jurisdiction access checks supporting multiple jurisdictions per user."""
from __future__ import annotations

from app.auth.authentication import Principal
from app.auth.role_config import CROSS_JURISDICTION_ROLES


def check_jurisdiction_access(user: Principal, resource_jurisdiction: str | None) -> bool:
    """True when user holds cross-jurisdiction clearance or owns the jurisdiction."""
    if not resource_jurisdiction:
        return False
    if user.has_any_role(CROSS_JURISDICTION_ROLES):
        return True
    return resource_jurisdiction in user.jurisdictions
