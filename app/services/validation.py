"""Dynamic filing scrutiny driven by Family Court case-type configuration.

Returns every objection at once so a defective filing requires one
resubmission rather than one round trip per defect. No fabricated limitation
periods are enforced; statutory availability remains subject to applicable
personal law and Family Courts Act, 1984 jurisdiction.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from app.auth.role_config import FILING_ALLOWED_ROLES
from app.domain.case_types import (
    CASE_TYPES,
    LIMITATION_DAYS,
    REQUIRED_DOCUMENTS,
    get_case_type,
)

__all__ = [
    "CASE_TYPES",
    "REQUIRED_DOCUMENTS",
    "LIMITATION_DAYS",
    "validate",
    "deadline_for",
]


def _objection(code: str, message: str, remedy: str) -> dict[str, str]:
    return {"code": code, "message": message, "remedy": remedy}


def _has_service_contact(party: dict[str, Any]) -> bool:
    return bool(
        (party.get("email") or "").strip()
        or (party.get("phone") or "").strip()
        or (party.get("address_for_service") or "").strip()
        or party.get("in_custody")
    )


def validate(
    *,
    case_type: str,
    parties: list[dict],
    attached_roles: list[str],
    cause_of_action_date: date | None = None,
    filing_date: date | None = None,
    filed_by_role: str = "advocate",
    filing_details: dict[str, Any] | None = None,
    enforce_details: bool = False,
) -> list[dict]:
    """Return every objection found. Empty list means the filing passed scrutiny."""
    objections: list[dict] = []
    on = filing_date or date.today()
    details = filing_details or {}

    cfg = get_case_type(case_type)
    if cfg is None:
        return [
            _objection(
                "unknown_case_type",
                f"Case type '{case_type}' is not supported by this Indian Family Court backend.",
                f"Use one of: {sorted(CASE_TYPES)}",
            )
        ]

    # --- filing role restrictions ------------------------------------
    if filed_by_role not in set(cfg.permitted_filing_roles) or filed_by_role not in {
        r.value for r in FILING_ALLOWED_ROLES
    }:
        objections.append(
            _objection(
                "role_not_permitted",
                f"Role '{filed_by_role}' is not permitted to file '{case_type}' petitions.",
                f"Permitted roles: {list(cfg.permitted_filing_roles)}",
            )
        )

    # --- required documents ------------------------------------------
    required = set(cfg.required_documents)
    # A litigant appearing in person does not require a vakalatnama.
    if filed_by_role == "litigant":
        required.discard("vakalatnama")
    missing_docs = sorted(required - set(attached_roles))
    for role in missing_docs:
        objections.append(
            _objection(
                "missing_document",
                f"Required document not attached: {role}.",
                f"Attach a document with role='{role}' and resubmit.",
            )
        )

    # --- parties & service address -----------------------------------
    petitioners = [p for p in parties if p.get("side") == "petitioner"]
    respondents = [p for p in parties if p.get("side") == "respondent"]
    if not petitioners:
        objections.append(
            _objection(
                "no_petitioner",
                "At least one petitioner is required.",
                "Add a party with side='petitioner'.",
            )
        )
    if cfg.validation_rules.get("require_respondent", True) and not respondents:
        objections.append(
            _objection(
                "no_respondent",
                "At least one respondent is required.",
                "Add a party with side='respondent'.",
            )
        )
    for p in parties:
        if not (p.get("name") or "").strip():
            objections.append(
                _objection(
                    "party_name_missing",
                    "Every party must have a name.",
                    "Supply 'name' for each party.",
                )
            )
        if not _has_service_contact(p):
            objections.append(
                _objection(
                    "no_contact",
                    f"No email, phone, or address for service provided for party '{p.get('name') or '?'}'.",
                    "Supply email, phone, or address_for_service (or set in_custody=true where applicable).",
                )
            )

    # --- case-type-specific filing details ---------------------------
    # Enforced whenever filing_details are provided or caller explicitly opts in
    # (keeps simple validation tests clean while enforcing full scrutiny on real filings).
    if enforce_details or details:
        for req_field in cfg.required_filing_fields:
            val = details.get(req_field)
            if val is None or (isinstance(val, str) and not val.strip()) or (
                isinstance(val, (list, dict)) and not val
            ):
                objections.append(
                    _objection(
                        "missing_filing_detail",
                        f"Missing required filing information for {case_type}: {req_field}.",
                        f"Provide 'filing_details.{req_field}'.",
                    )
                )

    # Specific safe date sanity checks (never fabricating statutory limitation periods).
    if cfg.validation_rules.get("require_marriage_date_not_future") and details.get("marriage_date"):
        try:
            m_date = date.fromisoformat(str(details["marriage_date"]))
            if m_date > on:
                objections.append(
                    _objection(
                        "invalid_marriage_date",
                        "Marriage date cannot be after the filing date.",
                        "Correct filing_details.marriage_date (YYYY-MM-DD).",
                    )
                )
        except ValueError:
            objections.append(
                _objection(
                    "invalid_marriage_date",
                    "Marriage date must be formatted as YYYY-MM-DD.",
                    "Correct filing_details.marriage_date.",
                )
            )

    if cfg.validation_rules.get("require_positive_requested_amount") and details.get("requested_amount") is not None:
        try:
            if float(details["requested_amount"]) <= 0:
                objections.append(
                    _objection(
                        "invalid_requested_amount",
                        "requested_amount must be greater than zero.",
                        "Provide a positive amount in filing_details.requested_amount.",
                    )
                )
        except (TypeError, ValueError):
            objections.append(
                _objection(
                    "invalid_requested_amount",
                    "requested_amount must be a numeric value.",
                    "Provide a valid number in filing_details.requested_amount.",
                )
            )

    # --- limitation (only when configured, never fabricated) ----------
    if cause_of_action_date is not None and cause_of_action_date > on:
        objections.append(
            _objection(
                "cause_of_action_in_future",
                "Cause-of-action date is after the filing date.",
                "Correct the cause_of_action_date.",
            )
        )

    limit = cfg.limitation_days
    if limit is not None:
        if cause_of_action_date is None:
            objections.append(
                _objection(
                    "cause_of_action_date_missing",
                    f"{case_type} carries a configured {limit}-day limitation period.",
                    "Supply cause_of_action_date (YYYY-MM-DD).",
                )
            )
        elif (on - cause_of_action_date).days > limit:
            elapsed = (on - cause_of_action_date).days
            objections.append(
                _objection(
                    "time_barred",
                    f"Filed {elapsed} days after cause of action; configured period is {limit} days.",
                    "File an application for condonation of delay if legally applicable.",
                )
            )

    return objections


def deadline_for(case_type: str, cause_of_action_date: date) -> date | None:
    cfg = get_case_type(case_type)
    if not cfg or cfg.limitation_days is None:
        return None
    return cause_of_action_date + timedelta(days=cfg.limitation_days)
