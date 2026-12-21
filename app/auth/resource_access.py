"""Resource-level authorization policies for Indian Family Court records.

Centralizes case, document, evidence, hearing, order, jurisdiction, and
advocate-representation access checks so routers never duplicate policy logic.
"""
from __future__ import annotations

from typing import Any

from app.auth.authentication import Principal
from app.auth.jurisdiction import check_jurisdiction_access
from app.auth.role_config import Classification, Role, is_role_enabled
from app.db import query_one, table_exists


def _load_linked_case(resource: dict[str, Any], case: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if case is not None:
        return case
    case_id = resource.get("case_id")
    if case_id:
        found = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
        if found:
            return found
    case_number = resource.get("case_number")
    if case_number:
        found = query_one("SELECT * FROM cases WHERE case_number = ?", (case_number,))
        if found:
            return found
    return None


def _is_assigned_police(user: Principal, case_id: str | None) -> bool:
    if not case_id or not table_exists("police_assignments"):
        return False
    return bool(
        query_one(
            "SELECT 1 FROM police_assignments WHERE case_id = ? AND officer_user_id = ? "
            "AND status != 'cancelled'",
            (case_id, user.user_id),
        )
    )


def _is_assigned_custody_officer(user: Principal, case_id: str | None) -> bool:
    if not case_id or not is_role_enabled(Role.PRISON_OFFICER):
        return False
    if not table_exists("custody_assignments"):
        return False
    return bool(
        query_one(
            "SELECT 1 FROM custody_assignments WHERE case_id = ? AND officer_user_id = ? "
            "AND status != 'cancelled'",
            (case_id, user.user_id),
        )
    )


def check_representation_access(user: Principal, case: dict[str, Any]) -> bool:
    """True when the advocate holds an active (non-revoked) representation on the case."""
    case_id = case.get("id")
    if not case_id:
        return False

    # Check explicit representation table first — a revoked entry always blocks access.
    if table_exists("case_advocates"):
        if user.bar_council_id:
            explicit = query_one(
                "SELECT representation_status FROM case_advocates "
                "WHERE case_id = ? AND (advocate_user_id = ? OR bar_council_id = ?) "
                "ORDER BY CASE WHEN representation_status = 'revoked' THEN 0 ELSE 1 END LIMIT 1",
                (case_id, user.user_id, user.bar_council_id),
            )
        else:
            explicit = query_one(
                "SELECT representation_status FROM case_advocates "
                "WHERE case_id = ? AND advocate_user_id = ? LIMIT 1",
                (case_id, user.user_id),
            )
        if explicit:
            return explicit["representation_status"] == "active"

    # Legacy/filing fallback: match bar_council_id recorded on case or parties.
    if user.bar_council_id:
        if case.get("filed_by_bar_council_id") == user.bar_council_id:
            return True
        if query_one(
            "SELECT 1 FROM parties WHERE case_id = ? AND advocate_bar_council_id = ?",
            (case_id, user.bar_council_id),
        ):
            return True
    return case.get("filed_by") == user.user_id


def _is_party_or_filer(user: Principal, case: dict[str, Any]) -> bool:
    if case.get("filed_by") == user.user_id:
        return True
    case_id = case.get("id")
    if case_id:
        try:
            row = query_one(
                "SELECT 1 FROM parties WHERE case_id = ? AND user_id = ?",
                (case_id, user.user_id),
            )
            if row:
                return True
        except Exception:
            # Older schema without parties.user_id column.
            pass
    return False


def can_access_case(user: Principal, case: dict[str, Any]) -> bool:
    """Authorize read access to a Family Court case across all assigned roles."""
    if not case:
        return False

    classification = case.get("classification") or Classification.RESTRICTED.value
    jurisdiction = case.get("jurisdiction") or ""
    is_child_sensitive = bool(case.get("is_child_sensitive"))
    case_id = case.get("id")

    # Evaluate every role the user holds (never rely solely on the first role).
    if user.has_role(Role.REGISTRAR):
        return True

    if user.has_role(Role.JUDGE) and check_jurisdiction_access(user, jurisdiction):
        return True

    if user.has_role(Role.CLERK) and check_jurisdiction_access(user, jurisdiction):
        if classification == Classification.SEALED.value:
            return case.get("assigned_clerk_id") == user.user_id
        if is_child_sensitive and case.get("assigned_clerk_id") not in (None, user.user_id):
            return False
        return True

    if user.has_role(Role.ADVOCATE) and check_jurisdiction_access(user, jurisdiction):
        if classification == Classification.SEALED.value:
            return check_representation_access(user, case) and not is_child_sensitive
        if check_representation_access(user, case):
            return True

    if user.has_role(Role.LITIGANT) and check_jurisdiction_access(user, jurisdiction):
        if _is_party_or_filer(user, case):
            return True

    if user.has_role(Role.POLICE_OFFICER) and _is_assigned_police(user, case_id):
        return True

    if user.has_role(Role.PRISON_OFFICER) and _is_assigned_custody_officer(user, case_id):
        return True

    if user.has_role(Role.PUBLIC):
        if classification == Classification.PUBLIC.value and not is_child_sensitive:
            return True

    return False


def can_access_document(
    user: Principal,
    document: dict[str, Any],
    case: dict[str, Any] | None = None,
) -> bool:
    """Authorize read access to a document considering classification, jurisdiction,
    case linkage, representation, child-sensitivity, and uploader ownership."""
    if not document:
        return False

    classification = document.get("classification") or Classification.RESTRICTED.value
    try:
        cls = Classification(classification)
    except ValueError:
        return False
    jurisdiction = document.get("jurisdiction") or ""
    is_child_sensitive = bool(document.get("is_child_sensitive"))

    if cls is Classification.PUBLIC and not is_child_sensitive:
        return user.has_any_permission({"documents:read"})

    # Never expose restricted/sealed documents outside cleared roles & jurisdictions.
    if user.has_role(Role.REGISTRAR):
        return True

    if not check_jurisdiction_access(user, jurisdiction):
        return False

    if user.has_role(Role.JUDGE):
        return True

    # Document creator retains access to their own uploaded drafts/filings
    # (unless an advocate's representation on the linked case was explicitly revoked).
    linked_case = _load_linked_case(document, case)
    if linked_case and is_child_sensitive and user.has_role(Role.PUBLIC) and len(user.roles) == 1:
        return False

    if user.has_role(Role.CLERK):
        if cls is Classification.SEALED:
            return bool(linked_case and linked_case.get("assigned_clerk_id") == user.user_id)
        if is_child_sensitive and linked_case and linked_case.get("assigned_clerk_id") not in (None, user.user_id):
            return False
        return True

    if user.has_role(Role.ADVOCATE):
        if cls is Classification.SEALED:
            return False
        if linked_case is not None:
            return check_representation_access(user, linked_case)
        return document.get("created_by") == user.user_id

    if user.has_role(Role.LITIGANT):
        if cls is Classification.SEALED:
            return False
        if linked_case is not None:
            return _is_party_or_filer(user, linked_case)
        return document.get("created_by") == user.user_id

    if user.has_role(Role.POLICE_OFFICER):
        if cls is Classification.SEALED or is_child_sensitive:
            return False
        if linked_case and _is_assigned_police(user, linked_case.get("id")):
            return True
        return document.get("created_by") == user.user_id

    if user.has_role(Role.PRISON_OFFICER) and is_role_enabled(Role.PRISON_OFFICER):
        if cls is Classification.PUBLIC and not is_child_sensitive:
            return True
        return bool(linked_case and _is_assigned_custody_officer(user, linked_case.get("id")))

    return False


def can_access_evidence(
    user: Principal,
    evidence: dict[str, Any],
    case: dict[str, Any] | None = None,
) -> bool:
    """Stricter access policy for digital evidence, especially child-sensitive items."""
    if not evidence:
        return False
    linked_case = _load_linked_case(evidence, case)
    classification = evidence.get("classification") or Classification.RESTRICTED.value
    jurisdiction = evidence.get("jurisdiction") or (linked_case or {}).get("jurisdiction", "")
    is_child_sensitive = bool(evidence.get("is_child_sensitive")) or bool(
        (linked_case or {}).get("is_child_sensitive")
    )

    if user.has_role(Role.PUBLIC) and not user.has_any_role(
        {Role.JUDGE, Role.REGISTRAR, Role.CLERK, Role.ADVOCATE, Role.LITIGANT}
    ):
        return False

    if user.has_role(Role.REGISTRAR):
        return True

    if not check_jurisdiction_access(user, jurisdiction):
        return False

    if user.has_role(Role.JUDGE):
        return True

    if user.has_role(Role.CLERK):
        if classification == Classification.SEALED.value or is_child_sensitive:
            return bool(linked_case and linked_case.get("assigned_clerk_id") == user.user_id)
        return True

    if user.has_role(Role.ADVOCATE):
        if classification == Classification.SEALED.value:
            return False
        return bool(linked_case and check_representation_access(user, linked_case))

    if user.has_role(Role.LITIGANT):
        if classification == Classification.SEALED.value:
            return False
        if evidence.get("uploaded_by") == user.user_id:
            return True
        return bool(linked_case and _is_party_or_filer(user, linked_case))

    if user.has_role(Role.POLICE_OFFICER):
        if is_child_sensitive or classification == Classification.SEALED.value:
            return False
        return bool(linked_case and _is_assigned_police(user, linked_case.get("id")))

    return False


def can_access_hearing(
    user: Principal,
    hearing: dict[str, Any],
    case: dict[str, Any] | None = None,
) -> bool:
    """Authorize read access to a hearing based on the underlying case."""
    if not hearing:
        return False
    linked_case = _load_linked_case(hearing, case)
    if linked_case:
        return can_access_case(user, linked_case)
    return check_jurisdiction_access(user, hearing.get("jurisdiction"))


def can_access_order(
    user: Principal,
    order: dict[str, Any],
    case: dict[str, Any] | None = None,
) -> bool:
    """Authorize read access to judicial orders and judgments."""
    if not order:
        return False
    published = bool(order.get("published_at")) or order.get("status") == "published"
    visibility = order.get("visibility") or Classification.RESTRICTED.value
    if visibility == Classification.PUBLIC.value and published and not order.get("is_child_sensitive"):
        return True
    linked_case = _load_linked_case(order, case)
    if not linked_case:
        return user.is_court_officer and check_jurisdiction_access(user, order.get("jurisdiction"))
    # Draft orders are visible only to judges/registrars in jurisdiction.
    if order.get("status") == "draft":
        return user.has_any_role({Role.JUDGE, Role.REGISTRAR}) and check_jurisdiction_access(
            user, linked_case.get("jurisdiction")
        )
    return can_access_case(user, linked_case)
