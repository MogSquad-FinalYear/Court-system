"""Principal representation and identity helpers."""
from __future__ import annotations

from dataclasses import dataclass

from app.auth.role_config import (
    CLASSIFICATION_CLEARANCE,
    CROSS_JURISDICTION_ROLES,
    ROLE_PERMISSIONS,
    Classification,
    Role,
)


def permissions_for_roles(roles: tuple[Role, ...] | list[Role] | set[Role]) -> frozenset[str]:
    """Union of explicit permissions across every role assigned to a user."""
    perms: set[str] = set()
    for role in roles:
        perms.update(ROLE_PERMISSIONS.get(role, frozenset()))
    return frozenset(perms)


@dataclass(frozen=True)
class Principal:
    """Verified caller identity supporting multiple roles and jurisdictions."""

    user_id: str
    roles: tuple[Role, ...]
    jurisdictions: tuple[str, ...]
    permissions: frozenset[str]
    bar_council_id: str | None = None
    display_name: str | None = None
    status: str = "active"

    # Backwards-compatible convenience properties for callers expecting singular fields.
    @property
    def role(self) -> Role:
        return self.roles[0] if self.roles else Role.PUBLIC

    @property
    def jurisdiction(self) -> str:
        return self.jurisdictions[0] if self.jurisdictions else ""

    def has_role(self, role: Role | str) -> bool:
        target = role if isinstance(role, Role) else Role(role)
        return target in self.roles

    def has_any_role(self, roles: set[Role] | frozenset[Role] | tuple[Role, ...]) -> bool:
        return any(r in self.roles for r in roles)

    def has_permission(self, permission: str) -> bool:
        return permission in self.permissions

    def has_any_permission(self, permissions: set[str] | frozenset[str] | tuple[str, ...] | list[str]) -> bool:
        return any(p in self.permissions for p in permissions)

    def has_all_permissions(self, permissions: set[str] | frozenset[str] | tuple[str, ...] | list[str]) -> bool:
        return all(p in self.permissions for p in permissions)

    @property
    def has_cross_jurisdiction(self) -> bool:
        return any(r in CROSS_JURISDICTION_ROLES for r in self.roles)

    def in_jurisdiction(self, jurisdiction: str) -> bool:
        return self.has_cross_jurisdiction or jurisdiction in self.jurisdictions

    def cleared_classifications(self) -> frozenset[Classification]:
        cleared: set[Classification] = set()
        for r in self.roles:
            cleared.update(CLASSIFICATION_CLEARANCE.get(r, frozenset()))
        return frozenset(cleared)

    def may_read(self, classification: str, jurisdiction: str) -> bool:
        """Role/classification + jurisdiction clearance check (non-resource level)."""
        try:
            cls = Classification(classification)
        except ValueError:
            return False
        if cls not in self.cleared_classifications():
            return False
        if cls is Classification.PUBLIC:
            return True
        return self.in_jurisdiction(jurisdiction)

    @property
    def may_upload(self) -> bool:
        return self.has_permission("documents:upload")

    @property
    def may_sign(self) -> bool:
        return self.has_permission("documents:sign")

    @property
    def may_seal(self) -> bool:
        return self.has_permission("documents:seal")

    @property
    def is_court_officer(self) -> bool:
        return self.has_any_role({Role.JUDGE, Role.REGISTRAR})

    @property
    def is_only_public(self) -> bool:
        return set(self.roles) <= {Role.PUBLIC}

    @property
    def is_only_police(self) -> bool:
        return bool(self.roles) and set(self.roles) <= {Role.POLICE_OFFICER}

    @property
    def is_only_prison(self) -> bool:
        return bool(self.roles) and set(self.roles) <= {Role.PRISON_OFFICER}
