"""Centralized role definitions and role-permission matrix for Indian Family Courts.

All permission grants live here. Routers and services must check permissions
and resource-level policies rather than scattering hardcoded role-name checks.
"""
from __future__ import annotations

from enum import StrEnum

import app.config as config


class Role(StrEnum):
    JUDGE = "judge"
    REGISTRAR = "registrar"
    CLERK = "clerk"
    ADVOCATE = "advocate"
    LITIGANT = "litigant"
    POLICE_OFFICER = "police_officer"
    PRISON_OFFICER = "prison_officer"
    PUBLIC = "public"


class Classification(StrEnum):
    PUBLIC = "public"
    RESTRICTED = "restricted"
    SEALED = "sealed"


# Explicit permission catalogue — least privilege by default.
ALL_PERMISSIONS: tuple[str, ...] = (
    # Filing
    "filing:read",
    "filing:submit",
    "filing:scrutinize",
    "filing:register",
    "filing:assign",
    # Cases
    "cases:read",
    "cases:read_assigned",
    "cases:create",
    "cases:update",
    # Documents
    "documents:read",
    "documents:upload",
    "documents:sign",
    "documents:seal",
    "documents:audit",
    "documents:download",
    # Evidence
    "evidence:read",
    "evidence:upload",
    "evidence:review",
    # Scheduling & Hearings
    "scheduling:read",
    "scheduling:write",
    "scheduling:resources:manage",
    "resources:manage",  # legacy alias preserved for frontend compatibility
    "hearings:read",
    "hearings:write",
    # Orders & Judgments
    "orders:read",
    "orders:create",
    "orders:sign",
    "orders:publish",
    "judgments:read",
    "judgments:create",
    "judgments:sign",
    "judgments:publish",
    # Users
    "users:read",
    "users:provision",
    # Family Court specialized modules
    "family:read",
    "family:write",
    "mediation:read",
    "mediation:write",
    "mediation:confidential",
    # Notices
    "notices:read",
    "notices:manage",
    # Police officer scoped operations
    "police:tasks:read",
    "police:reports:submit",
    # Optional prison officer scoped operations
    "custody:read",
    "custody:reports:submit",
    # Integrations & Audit
    "integrations:calls",
    "audit:read",
)

# Role -> explicit permissions. Every omission is an intentional denial.
ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.JUDGE: frozenset({
        "filing:read",
        "cases:read",
        "cases:read_assigned",
        "cases:update",
        "documents:read",
        "documents:upload",
        "documents:sign",
        "documents:seal",
        "documents:audit",
        "documents:download",
        "evidence:read",
        "evidence:review",
        "scheduling:read",
        "scheduling:write",
        "hearings:read",
        "hearings:write",
        "orders:read",
        "orders:create",
        "orders:sign",
        "orders:publish",
        "judgments:read",
        "judgments:create",
        "judgments:sign",
        "judgments:publish",
        "users:read",
        "family:read",
        "family:write",
        "mediation:read",
        "mediation:confidential",
        "notices:read",
        "integrations:calls",
        "audit:read",
    }),
    Role.REGISTRAR: frozenset({
        "filing:read",
        "filing:submit",
        "filing:scrutinize",
        "filing:register",
        "filing:assign",
        "cases:read",
        "cases:create",
        "cases:update",
        "documents:read",
        "documents:upload",
        "documents:sign",
        "documents:seal",
        "documents:audit",
        "documents:download",
        "evidence:read",
        "evidence:review",
        "scheduling:read",
        "scheduling:write",
        "scheduling:resources:manage",
        "resources:manage",
        "hearings:read",
        "hearings:write",
        "orders:read",
        "orders:publish",
        "judgments:read",
        "judgments:publish",
        "users:read",
        "family:read",
        "family:write",
        "mediation:read",
        "mediation:write",
        "notices:read",
        "notices:manage",
        "integrations:calls",
        "audit:read",
    }),
    Role.CLERK: frozenset({
        "filing:read",
        "filing:submit",
        "filing:scrutinize",
        "cases:read_assigned",
        "cases:update",
        "documents:read",
        "documents:upload",
        "documents:download",
        "evidence:read",
        "scheduling:read",
        "scheduling:write",
        "hearings:read",
        "hearings:write",
        "orders:read",
        "judgments:read",
        "users:read",
        "family:read",
        "mediation:read",
        "mediation:write",
        "notices:read",
        "notices:manage",
    }),
    Role.ADVOCATE: frozenset({
        "filing:read",
        "filing:submit",
        "cases:read_assigned",
        "cases:create",
        "documents:read",
        "documents:upload",
        "documents:sign",
        "documents:download",
        "evidence:read",
        "evidence:upload",
        "scheduling:read",
        "hearings:read",
        "orders:read",
        "judgments:read",
        "users:read",
        "family:read",
        "family:write",
        "mediation:read",
        "notices:read",
    }),
    Role.LITIGANT: frozenset({
        "filing:read",
        "filing:submit",
        "cases:read_assigned",
        "cases:create",
        "documents:read",
        "documents:upload",
        "documents:download",
        "evidence:read",
        "evidence:upload",
        "scheduling:read",
        "hearings:read",
        "orders:read",
        "judgments:read",
        "users:read",
        "family:read",
        "family:write",
        "mediation:read",
        "notices:read",
    }),
    Role.POLICE_OFFICER: frozenset({
        "police:tasks:read",
        "police:reports:submit",
        "notices:read",
        "documents:read",
        "documents:download",
    }),
    Role.PRISON_OFFICER: frozenset({
        "custody:read",
        "custody:reports:submit",
        "hearings:read",
        "documents:read",
    }),
    Role.PUBLIC: frozenset({
        "documents:read",
        "documents:download",
        "orders:read",
        "judgments:read",
        "scheduling:read",
        "cases:read",
    }),
}

# Classification clearance per role (further narrowed by jurisdiction & resource access).
CLASSIFICATION_CLEARANCE: dict[Role, frozenset[Classification]] = {
    Role.JUDGE: frozenset({Classification.PUBLIC, Classification.RESTRICTED, Classification.SEALED}),
    Role.REGISTRAR: frozenset({Classification.PUBLIC, Classification.RESTRICTED, Classification.SEALED}),
    Role.CLERK: frozenset({Classification.PUBLIC, Classification.RESTRICTED}),
    Role.ADVOCATE: frozenset({Classification.PUBLIC, Classification.RESTRICTED}),
    Role.LITIGANT: frozenset({Classification.PUBLIC, Classification.RESTRICTED}),
    Role.POLICE_OFFICER: frozenset({Classification.PUBLIC, Classification.RESTRICTED}),
    Role.PRISON_OFFICER: frozenset({Classification.PUBLIC}),
    Role.PUBLIC: frozenset({Classification.PUBLIC}),
}

CROSS_JURISDICTION_ROLES: frozenset[Role] = frozenset({Role.REGISTRAR})

# Connector access gates (permission/role centralized here rather than in router).
CONNECTOR_ALLOWED_ROLES: dict[str, frozenset[Role]] = {
    "payments": frozenset({Role.REGISTRAR, Role.CLERK, Role.ADVOCATE, Role.LITIGANT}),
    "identity": frozenset({Role.REGISTRAR, Role.CLERK}),
    "legal_aid": frozenset({Role.REGISTRAR, Role.CLERK, Role.ADVOCATE, Role.LITIGANT}),
    "bar_directory": frozenset({Role.REGISTRAR, Role.CLERK}),
    "police": frozenset({Role.JUDGE, Role.REGISTRAR, Role.CLERK, Role.POLICE_OFFICER}),
    "prison": frozenset({Role.JUDGE, Role.REGISTRAR, Role.CLERK, Role.PRISON_OFFICER}),
}

# Roles that may submit court filings (case types can further narrow this).
FILING_ALLOWED_ROLES: frozenset[Role] = frozenset({
    Role.REGISTRAR, Role.CLERK, Role.ADVOCATE, Role.LITIGANT,
})

# Roles that are strictly scoped to specific assigned records (never broad search).
TASK_SCOPED_ROLES: frozenset[Role] = frozenset({
    Role.POLICE_OFFICER, Role.PRISON_OFFICER,
})

OPTIONAL_ROLES: frozenset[Role] = frozenset({Role.PRISON_OFFICER})

ROLE_DESCRIPTIONS: dict[Role, str] = {
    Role.JUDGE: "Presiding Family Court Judge",
    Role.REGISTRAR: "Family Court Registrar / Administrative Head",
    Role.CLERK: "Assigned Court Clerk",
    Role.ADVOCATE: "Enrolled Advocate with valid Bar Council ID and representation authorization",
    Role.LITIGANT: "Party / Litigant in person",
    Role.POLICE_OFFICER: "Police Officer responding to assigned Family Court directions and notices",
    Role.PRISON_OFFICER: "Optional Prison Officer for custody/video-production coordination (disabled by default)",
    Role.PUBLIC: "Unprivileged public user (public cause lists, published judgments, public status)",
}


def is_role_enabled(role: Role) -> bool:
    if role is Role.PRISON_OFFICER:
        return bool(config.ENABLE_PRISON_ROLE)
    return True
