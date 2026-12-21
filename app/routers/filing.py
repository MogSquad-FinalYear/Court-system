"""Case Initiation & Filing for Indian Family Courts.

Order is deliberate: VALIDATE -> CALCULATE FEES -> ALLOCATE CASE NUMBER -> REGISTER.
Rejected filings are persisted with all objections and never consume a case number.
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query

import app.config as config
from app.auth.authorization import (
    Principal,
    Role,
    can_access_case,
    can_access_document,
    check_jurisdiction_access,
    current_principal,
    has_permission,
)
from app.db import cursor, query_all, query_one
from app.domain.case_types import get_case_type, list_case_types
from app.services import casenumbers, fees, validation

router = APIRouter(prefix="/api/filing", tags=["Case Initiation & Filing"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_date(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, f"{field} must be YYYY-MM-DD, got {value!r}")


@router.get("/case-types")
def case_types(principal: Principal = Depends(current_principal)) -> dict:
    """Configured Indian Family Court case types, requirements, and next case number."""
    return {
        "case_types": [
            {
                **ct.to_dict(),
                "next_number": casenumbers.peek(config.COURT_ID, ct.case_type),
            }
            for ct in list_case_types()
        ],
        "exemptions": fees.EXEMPTIONS,
        "legal_note": (
            "Matrimonial remedies depend on applicable personal law. "
            "Domestic violence matters are not automatically classified as Family Court proceedings."
        ),
    }


@router.post("/fees/calculate")
def calculate_fees(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    try:
        return fees.calculate(
            case_type=body.get("case_type", ""),
            claim_value=body.get("claim_value"),
            filing_date=_parse_date(body.get("filing_date"), "filing_date"),
            exemptions=body.get("exemptions") or [],
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/validate")
def validate_filing(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    objections = validation.validate(
        case_type=body.get("case_type", ""),
        parties=body.get("parties") or [],
        attached_roles=[d.get("role", "") for d in (body.get("documents") or [])],
        cause_of_action_date=_parse_date(body.get("cause_of_action_date"), "cause_of_action_date"),
        filing_date=_parse_date(body.get("filing_date"), "filing_date"),
        filed_by_role=principal.role.value,
        filing_details=body.get("filing_details") or {},
        enforce_details=bool(body.get("enforce_details", False)),
    )
    return {"clean": not objections, "objections": objections}


@router.post("", status_code=201)
def submit_filing(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "filing:submit"):
        raise HTTPException(403, "Permission 'filing:submit' is required to submit filings.")

    case_type = body.get("case_type", "")
    title = (body.get("title") or "").strip()
    parties = body.get("parties") or []
    documents = body.get("documents") or []
    filing_details = body.get("filing_details") or {}
    personal_law = body.get("personal_law")
    jurisdiction = principal.jurisdiction
    coa = _parse_date(body.get("cause_of_action_date"), "cause_of_action_date")
    filing_date = _parse_date(body.get("filing_date"), "filing_date") or date.today()

    if not title:
        raise HTTPException(400, "title is required.")
    if principal.has_role(Role.ADVOCATE) and not principal.bar_council_id:
        raise HTTPException(403, "Register a Bar Council ID before submitting as an advocate.")
    if not isinstance(parties, list) or any(not isinstance(p, dict) for p in parties):
        raise HTTPException(400, "parties must be a list of party objects.")

    for party in parties:
        advocate_value = party.get("advocate")
        bar_council_id_value = party.get("advocate_bar_council_id")
        if (advocate_value is not None and not isinstance(advocate_value, str)) or (
            bar_council_id_value is not None and not isinstance(bar_council_id_value, str)
        ):
            raise HTTPException(400, "Advocate name and Bar Council ID must be text.")
        advocate = (advocate_value or "").strip()
        bar_council_id = (bar_council_id_value or "").strip()
        if bool(advocate) != bool(bar_council_id):
            raise HTTPException(
                400, "Each listed advocate must include both a name and a Bar Council ID."
            )
        party["advocate"] = advocate or None
        party["advocate_bar_council_id"] = bar_council_id or None

    # Every attached document must exist, belong to caller's jurisdiction, and be readable by caller.
    for d in documents:
        doc = query_one("SELECT * FROM documents WHERE id = ?", (d.get("document_id"),))
        if not doc or not can_access_document(principal, doc):
            raise HTTPException(400, f"Unknown or inaccessible document_id {d.get('document_id')!r}.")
        if doc["jurisdiction"] != jurisdiction and not principal.has_cross_jurisdiction:
            raise HTTPException(
                400, f"Document {doc['id']} belongs to {doc['jurisdiction']}, not {jurisdiction}."
            )

    objections = validation.validate(
        case_type=case_type,
        parties=parties,
        attached_roles=[d.get("role", "") for d in documents],
        cause_of_action_date=coa,
        filing_date=filing_date,
        filed_by_role=principal.role.value,
        filing_details=filing_details,
        enforce_details=bool(body.get("enforce_details", False)),
    )

    try:
        fee = fees.calculate(
            case_type=case_type,
            claim_value=body.get("claim_value"),
            filing_date=filing_date,
            exemptions=body.get("exemptions") or [],
        )
    except ValueError as exc:
        fee = None
        objections.append({
            "code": "fee_not_calculable",
            "message": str(exc),
            "remedy": "Correct the case type or claim value.",
        })

    cfg = get_case_type(case_type)
    filing_id = str(uuid.uuid4())
    accepted = not objections
    case_id: str | None = None
    case_number: str | None = None
    now_iso = _now()

    with cursor() as cur:
        if accepted:
            case_id = str(uuid.uuid4())
            case_number = casenumbers.allocate(
                cur, court_id=config.COURT_ID, case_type=case_type, on=filing_date
            )
            cur.execute(
                """INSERT INTO cases
                   (id, case_number, case_type, court_id, jurisdiction, title,
                    status, classification, is_child_sensitive, personal_law,
                    filing_details_json, filed_at, filed_by, cause_of_action_date,
                    filed_by_bar_council_id)
                   VALUES (?, ?, ?, ?, ?, ?, 'filed', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    case_id,
                    case_number,
                    case_type,
                    config.COURT_ID,
                    jurisdiction,
                    title,
                    cfg.privacy_classification if cfg else "restricted",
                    1 if (cfg and cfg.child_sensitive) else 0,
                    personal_law,
                    json.dumps(filing_details) if filing_details else None,
                    now_iso,
                    principal.user_id,
                    coa.isoformat() if coa else None,
                    principal.bar_council_id if principal.has_role(Role.ADVOCATE) else None,
                ),
            )
            seen_advocates: set[tuple[str, str]] = set()
            for p in parties:
                party_user_id = p.get("user_id")
                if not party_user_id and principal.has_role(Role.LITIGANT) and p.get("side") == "petitioner":
                    party_user_id = principal.user_id
                cur.execute(
                    """INSERT INTO parties
                       (id, case_id, user_id, side, name, advocate, advocate_bar_council_id,
                        email, phone, address_for_service, in_custody)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(uuid.uuid4()),
                        case_id,
                        party_user_id,
                        p.get("side"),
                        p.get("name"),
                        p.get("advocate"),
                        p.get("advocate_bar_council_id"),
                        p.get("email"),
                        p.get("phone"),
                        p.get("address_for_service"),
                        1 if p.get("in_custody") else 0,
                    ),
                )
                if p.get("advocate_bar_council_id"):
                    key = (p["advocate_bar_council_id"], p.get("side") or "petitioner")
                    if key not in seen_advocates:
                        seen_advocates.add(key)
                        adv_user = query_one(
                            "SELECT id FROM users WHERE bar_council_id = ?",
                            (p["advocate_bar_council_id"],),
                        )
                        cur.execute(
                            """INSERT INTO case_advocates
                               (id, case_id, advocate_user_id, advocate_name, bar_council_id,
                                side, representation_status, authorized_by, authorized_at)
                               VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)""",
                            (
                                str(uuid.uuid4()),
                                case_id,
                                adv_user["id"] if adv_user else None,
                                p["advocate"],
                                p["advocate_bar_council_id"],
                                p.get("side") or "petitioner",
                                principal.user_id,
                                now_iso,
                            ),
                        )

            if principal.has_role(Role.ADVOCATE) and principal.bar_council_id:
                existing_rep = [k for k in seen_advocates if k[0] == principal.bar_council_id]
                if not existing_rep:
                    cur.execute(
                        """INSERT INTO case_advocates
                           (id, case_id, advocate_user_id, advocate_name, bar_council_id,
                            side, representation_status, authorized_by, authorized_at)
                           VALUES (?, ?, ?, ?, ?, 'petitioner', 'active', ?, ?)""",
                        (
                            str(uuid.uuid4()),
                            case_id,
                            principal.user_id,
                            principal.display_name or principal.user_id,
                            principal.bar_council_id,
                            principal.user_id,
                            now_iso,
                        ),
                    )

        cur.execute(
            """INSERT INTO filings
               (id, case_id, case_type, court_id, jurisdiction, title, status,
                fee_amount, fee_currency, fee_breakdown, objections,
                filing_details_json, submitted_at, submitted_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                filing_id,
                case_id,
                case_type,
                config.COURT_ID,
                jurisdiction,
                title,
                "accepted" if accepted else "rejected",
                fee["total"] if fee else None,
                fee["currency"] if fee else None,
                json.dumps(fee) if fee else None,
                json.dumps(objections),
                json.dumps(filing_details) if filing_details else None,
                now_iso,
                principal.user_id,
            ),
        )

        if accepted:
            for d in documents:
                cur.execute(
                    "INSERT INTO filing_documents (filing_id, document_id, role) "
                    "VALUES (?, ?, ?) ON CONFLICT (filing_id, document_id) DO NOTHING",
                    (filing_id, d["document_id"], d.get("role", "")),
                )
                cur.execute(
                    "UPDATE documents SET case_id = ?, case_number = COALESCE(case_number, ?), "
                    "is_child_sensitive = CASE WHEN ? = 1 THEN 1 ELSE is_child_sensitive END "
                    "WHERE id = ?",
                    (case_id, case_number, 1 if (cfg and cfg.child_sensitive) else 0, d["document_id"]),
                )

    confirmations = []
    if accepted:
        for p in parties:
            dest = p.get("email") or p.get("phone") or p.get("address_for_service")
            confirmations.append({
                "party": p.get("name"),
                "destination": dest,
                "channel": "email" if p.get("email") else (
                    "sms" if p.get("phone") else ("post" if p.get("address_for_service") else None)
                ),
                "status": "queued" if dest else (
                    "served_through_prison" if p.get("in_custody") else "no_contact_on_record"
                ),
            })

    return {
        "filing_id": filing_id,
        "status": "accepted" if accepted else "rejected",
        "case_id": case_id,
        "case_number": case_number,
        "objections": objections,
        "fee": fee,
        "confirmations": confirmations,
        "note": None if accepted else (
            "No case number was allocated; rejected filings do not consume one. "
            "Correct the objections and resubmit."
        ),
    }


@router.get("/{filing_id}")
def get_filing(
    filing_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    f = query_one("SELECT * FROM filings WHERE id = ?", (filing_id,))
    if not f:
        raise HTTPException(404, "Unknown filing id.")
    if not check_jurisdiction_access(principal, f["jurisdiction"]):
        raise HTTPException(404, "Unknown filing id.")
    if f["case_id"]:
        case = query_one("SELECT * FROM cases WHERE id = ?", (f["case_id"],))
        if case and not can_access_case(principal, case):
            raise HTTPException(404, "Unknown filing id.")
    elif f["submitted_by"] != principal.user_id and not principal.has_any_role({Role.JUDGE, Role.REGISTRAR, Role.CLERK}):
        raise HTTPException(404, "Unknown filing id.")
    return {
        **f,
        "objections": json.loads(f["objections"] or "[]"),
        "fee_breakdown": json.loads(f["fee_breakdown"] or "null"),
        "filing_details": json.loads(f["filing_details_json"] or "null"),
        "documents": query_all(
            """SELECT fd.role, d.id AS document_id, d.title, d.doc_type
               FROM filing_documents fd JOIN documents d ON d.id = fd.document_id
               WHERE fd.filing_id = ?""",
            (filing_id,),
        ),
    }


@router.get("/cases/{case_id}")
def get_case(
    case_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    c = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
    if not c or not can_access_case(principal, c):
        raise HTTPException(404, "Unknown case id.")
    return {
        **c,
        "filing_details": json.loads(c.get("filing_details_json") or "null"),
        "parties": query_all(
            "SELECT side, name, advocate, advocate_bar_council_id, email, phone, "
            "address_for_service, in_custody FROM parties WHERE case_id = ?",
            (case_id,),
        ),
        "hearings": query_all(
            """SELECT h.id, h.starts_at, h.ends_at, h.status, h.purpose,
                      j.name AS judge_name, r.name AS courtroom_name
               FROM hearings h
               JOIN judges j ON j.id = h.judge_id
               JOIN courtrooms r ON r.id = h.courtroom_id
               WHERE h.case_id = ? ORDER BY h.starts_at""",
            (case_id,),
        ),
    }


@router.get("")
def list_cases(
    limit: int = Query(default=50, le=200),
    principal: Principal = Depends(current_principal),
) -> dict:
    rows = query_all("SELECT * FROM cases ORDER BY filed_at DESC LIMIT ?", (limit * 4,))
    visible = [r for r in rows if can_access_case(principal, r)][:limit]
    return {"cases": visible}
