"""Dedicated Family Court Cases API.

Complements `/api/filing` with case lifecycle management, party & advocate
representation authorization/revocation, case timeline, and applications.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from app.auth.authorization import (
    Principal,
    Role,
    can_access_case,
    can_access_evidence,
    can_access_order,
    current_principal,
    has_permission,
)
from app.db import cursor, query_all, query_one

router = APIRouter(prefix="/api/cases", tags=["Cases"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_authorized_case(case_id: str, principal: Principal) -> dict:
    case = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")
    return case


@router.get("")
def list_cases(
    case_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(current_principal),
) -> dict:
    clauses, params = [], []
    if case_type:
        clauses.append("case_type = ?")
        params.append(case_type)
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = query_all(
        f"SELECT * FROM cases {where} ORDER BY filed_at DESC LIMIT ? OFFSET ?",
        (*params, limit * 4, offset),
    )
    visible = [r for r in rows if can_access_case(principal, r)][:limit]
    return {"cases": visible, "count": len(visible)}


@router.get("/{case_id}")
def get_case(case_id: str, principal: Principal = Depends(current_principal)) -> dict:
    case = _load_authorized_case(case_id, principal)
    return {
        **case,
        "filing_details": json.loads(case.get("filing_details_json") or "null"),
        "parties": query_all(
            "SELECT id, user_id, side, name, advocate, advocate_bar_council_id, "
            "email, phone, address_for_service, in_custody FROM parties WHERE case_id = ?",
            (case_id,),
        ),
        "advocates": query_all(
            "SELECT id, advocate_user_id, advocate_name, bar_council_id, side, "
            "representation_status, authorized_at, revoked_at FROM case_advocates WHERE case_id = ?",
            (case_id,),
        ),
        "hearings": query_all(
            """SELECT h.id, h.starts_at, h.ends_at, h.status, h.purpose,
                      h.adjournment_reason, h.adjourned_to_hearing_id,
                      j.name AS judge_name, r.name AS courtroom_name
               FROM hearings h
               JOIN judges j ON j.id = h.judge_id
               JOIN courtrooms r ON r.id = h.courtroom_id
               WHERE h.case_id = ? ORDER BY h.starts_at""",
            (case_id,),
        ),
    }


@router.get("/{case_id}/parties")
def get_case_parties(case_id: str, principal: Principal = Depends(current_principal)) -> dict:
    _load_authorized_case(case_id, principal)
    return {
        "case_id": case_id,
        "parties": query_all(
            "SELECT id, user_id, side, name, advocate, advocate_bar_council_id, "
            "email, phone, address_for_service, in_custody FROM parties WHERE case_id = ?",
            (case_id,),
        ),
    }


@router.get("/{case_id}/timeline")
def get_case_timeline(case_id: str, principal: Principal = Depends(current_principal)) -> dict:
    case = _load_authorized_case(case_id, principal)
    events: list[dict] = [
        {"at": case["filed_at"], "kind": "case_filed", "summary": f"Case registered as {case['case_number']}"}
    ]
    for h in query_all("SELECT id, starts_at, status, purpose, adjournment_reason FROM hearings WHERE case_id = ?", (case_id,)):
        events.append({
            "at": h["starts_at"],
            "kind": "hearing",
            "id": h["id"],
            "summary": f"Hearing ({h['purpose'] or 'unspecified'}) — {h['status']}",
            "detail": h["adjournment_reason"],
        })
    for a in query_all("SELECT id, app_type, title, status, filed_at FROM case_applications WHERE case_id = ?", (case_id,)):
        events.append({
            "at": a["filed_at"],
            "kind": "application",
            "id": a["id"],
            "summary": f"{a['app_type']}: {a['title']} ({a['status']})",
        })
    for o in query_all("SELECT * FROM court_orders WHERE case_id = ?", (case_id,)):
        if can_access_order(principal, o, case):
            events.append({
                "at": o["published_at"] or o["signed_at"] or o["created_at"],
                "kind": "order",
                "id": o["id"],
                "summary": f"{o['order_type']}: {o['title']} ({o['status']})",
            })
    events.sort(key=lambda e: e["at"] or "")
    return {"case_id": case_id, "events": events}


@router.get("/{case_id}/evidence")
def get_case_evidence(case_id: str, principal: Principal = Depends(current_principal)) -> dict:
    case = _load_authorized_case(case_id, principal)
    rows = query_all("SELECT * FROM evidence WHERE case_id = ? ORDER BY uploaded_at DESC", (case_id,))
    visible = [r for r in rows if can_access_evidence(principal, r, case)]
    return {"case_id": case_id, "evidence": visible}


@router.get("/{case_id}/orders")
def get_case_orders(case_id: str, principal: Principal = Depends(current_principal)) -> dict:
    case = _load_authorized_case(case_id, principal)
    rows = query_all("SELECT * FROM court_orders WHERE case_id = ? ORDER BY created_at DESC", (case_id,))
    visible = [r for r in rows if can_access_order(principal, r, case)]
    return {"case_id": case_id, "orders": visible}


@router.post("/{case_id}/applications", status_code=201)
def create_application(
    case_id: str,
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    _load_authorized_case(case_id, principal)
    if not has_permission(principal, "filing:submit"):
        raise HTTPException(403, "Permission 'filing:submit' is required.")
    title = (body.get("title") or "").strip()
    if not title:
        raise HTTPException(400, "title is required.")
    app_id = str(uuid.uuid4())
    now_iso = _now()
    with cursor() as cur:
        cur.execute(
            """INSERT INTO case_applications
               (id, case_id, app_type, title, description, status, payload_json, filed_by, filed_at)
               VALUES (?, ?, ?, ?, ?, 'filed', ?, ?, ?)""",
            (
                app_id,
                case_id,
                body.get("app_type", "miscellaneous"),
                title,
                body.get("description"),
                json.dumps(body.get("payload") or {}),
                principal.user_id,
                now_iso,
            ),
        )
    return query_one("SELECT * FROM case_applications WHERE id = ?", (app_id,))


@router.get("/{case_id}/applications")
def list_applications(case_id: str, principal: Principal = Depends(current_principal)) -> dict:
    _load_authorized_case(case_id, principal)
    return {
        "case_id": case_id,
        "applications": query_all(
            "SELECT * FROM case_applications WHERE case_id = ? ORDER BY filed_at DESC",
            (case_id,),
        ),
    }


@router.post("/{case_id}/advocates", status_code=201)
def authorize_advocate(
    case_id: str,
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    """Authorize an advocate to represent a party on the case."""
    case = _load_authorized_case(case_id, principal)
    can_manage = has_permission(principal, "filing:assign") or (
        principal.has_role(Role.LITIGANT) and case.get("filed_by") == principal.user_id
    )
    if not can_manage:
        raise HTTPException(403, "Only a registrar or the case's litigant may authorize advocates.")
    bar_council_id = (body.get("bar_council_id") or "").strip()
    advocate_name = (body.get("advocate_name") or "").strip()
    if not bar_council_id or not advocate_name:
        raise HTTPException(400, "advocate_name and bar_council_id are required.")
    adv_user = query_one("SELECT id FROM users WHERE bar_council_id = ?", (bar_council_id,))
    rep_id = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO case_advocates
               (id, case_id, advocate_user_id, advocate_name, bar_council_id,
                side, representation_status, authorized_by, authorized_at, note)
               VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)""",
            (
                rep_id,
                case_id,
                body.get("advocate_user_id") or (adv_user["id"] if adv_user else None),
                advocate_name,
                bar_council_id,
                body.get("side", "petitioner"),
                principal.user_id,
                _now(),
                body.get("note"),
            ),
        )
    return query_one("SELECT * FROM case_advocates WHERE id = ?", (rep_id,))


@router.delete("/{case_id}/advocates/{bar_council_id:path}")
def revoke_advocate(
    case_id: str,
    bar_council_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    """Revoke an advocate's representation; immediately blocks further case access."""
    case = _load_authorized_case(case_id, principal)
    can_manage = has_permission(principal, "filing:assign") or (
        principal.has_role(Role.LITIGANT) and case.get("filed_by") == principal.user_id
    )
    if not can_manage:
        raise HTTPException(403, "Only a registrar or the case's litigant may revoke representation.")
    now_iso = _now()
    existing = query_one(
        "SELECT id FROM case_advocates WHERE case_id = ? AND bar_council_id = ?",
        (case_id, bar_council_id),
    )
    with cursor() as cur:
        if existing:
            cur.execute(
                "UPDATE case_advocates SET representation_status = 'revoked', "
                "revoked_at = ?, revoked_by = ? WHERE case_id = ? AND bar_council_id = ?",
                (now_iso, principal.user_id, case_id, bar_council_id),
            )
        else:
            # Record an explicit revocation even for legacy party-only representation.
            cur.execute(
                """INSERT INTO case_advocates
                   (id, case_id, advocate_user_id, advocate_name, bar_council_id,
                    side, representation_status, authorized_by, authorized_at,
                    revoked_at, revoked_by)
                   VALUES (?, ?, NULL, ?, ?, 'petitioner', 'revoked', ?, ?, ?, ?)""",
                (str(uuid.uuid4()), case_id, bar_council_id, bar_council_id,
                 principal.user_id, now_iso, now_iso, principal.user_id),
            )
    return {"case_id": case_id, "bar_council_id": bar_council_id, "representation_status": "revoked"}


@router.post("/{case_id}/assign")
def assign_case(
    case_id: str,
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "filing:assign"):
        raise HTTPException(403, "Permission 'filing:assign' is required.")
    case = _load_authorized_case(case_id, principal)
    judge_id = body.get("assigned_judge_id", case.get("assigned_judge_id"))
    clerk_id = body.get("assigned_clerk_id", case.get("assigned_clerk_id"))
    with cursor() as cur:
        cur.execute(
            "UPDATE cases SET assigned_judge_id = ?, assigned_clerk_id = ? WHERE id = ?",
            (judge_id, clerk_id, case_id),
        )
    return {"case_id": case_id, "assigned_judge_id": judge_id, "assigned_clerk_id": clerk_id}


@router.post("/{case_id}/status")
def update_case_status(
    case_id: str,
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    case = _load_authorized_case(case_id, principal)
    new_status = (body.get("status") or "").strip()
    if new_status not in {"filed", "scrutiny", "registered", "pending", "closed", "reopened"}:
        raise HTTPException(400, "Invalid case status.")
    if new_status in {"closed", "reopened"} and not principal.has_role(Role.JUDGE):
        raise HTTPException(403, "Only an authorized judge may close or reopen a case.")
    if not has_permission(principal, "cases:update"):
        raise HTTPException(403, "Permission 'cases:update' is required.")
    closed_at = _now() if new_status == "closed" else (None if new_status == "reopened" else case.get("closed_at"))
    with cursor() as cur:
        cur.execute(
            "UPDATE cases SET status = ?, closed_at = ? WHERE id = ?",
            (new_status, closed_at, case_id),
        )
    return {"case_id": case_id, "status": new_status, "closed_at": closed_at}
