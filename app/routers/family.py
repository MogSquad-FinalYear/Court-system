"""Indian Family Court specialized modules: maintenance, custody, visitation, and mediation.

Confidentiality notes:
- Child custody and visitation records apply strict child-data access checks.
- Mediation `confidential_notes` are withheld from parties, advocates, and general
  court staff unless the caller holds `mediation:confidential`.
- No invented maintenance calculation formulas are used as legal determinations.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from app.auth.authorization import (
    Principal,
    can_access_case,
    current_principal,
    has_permission,
)
from app.db import cursor, query_all, query_one

router = APIRouter(prefix="/api", tags=["Family Court Modules"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _authorized_case(case_id: str, principal: Principal) -> dict:
    case = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")
    return case


# --------------------------------------------------------------------
# Maintenance
# --------------------------------------------------------------------

@router.get("/maintenance")
def list_maintenance(
    case_id: str | None = Query(default=None),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "family:read"):
        raise HTTPException(403, "Permission 'family:read' is required.")
    if case_id:
        _authorized_case(case_id, principal)
        rows = query_all("SELECT * FROM maintenance_records WHERE case_id = ? ORDER BY created_at DESC", (case_id,))
    else:
        rows = query_all("SELECT * FROM maintenance_records ORDER BY created_at DESC LIMIT 200")
    visible = []
    for r in rows:
        case = query_one("SELECT * FROM cases WHERE id = ?", (r["case_id"],))
        if case and can_access_case(principal, case):
            visible.append({**r, "details": json.loads(r["details_json"] or "{}")})
    return {"records": visible}


@router.post("/maintenance", status_code=201)
def create_maintenance_record(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "family:write"):
        raise HTTPException(403, "Permission 'family:write' is required.")
    case = _authorized_case(body.get("case_id", ""), principal)
    rid = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO maintenance_records
               (id, case_id, record_type, amount, currency, compliance_status,
                details_json, created_by, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rid,
                case["id"],
                body.get("record_type", "application"),
                body.get("amount"),
                body.get("currency", "INR"),
                body.get("compliance_status", "pending"),
                json.dumps(body.get("details") or {}),
                principal.user_id,
                _now(),
            ),
        )
    row = query_one("SELECT * FROM maintenance_records WHERE id = ?", (rid,))
    return {**row, "details": json.loads(row["details_json"] or "{}")}


# --------------------------------------------------------------------
# Child Custody
# --------------------------------------------------------------------

@router.get("/custody")
def list_custody(
    case_id: str | None = Query(default=None),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "family:read"):
        raise HTTPException(403, "Permission 'family:read' is required.")
    if case_id:
        _authorized_case(case_id, principal)
        rows = query_all("SELECT * FROM custody_arrangements WHERE case_id = ? ORDER BY created_at DESC", (case_id,))
    else:
        rows = query_all("SELECT * FROM custody_arrangements ORDER BY created_at DESC LIMIT 200")
    visible = []
    for r in rows:
        case = query_one("SELECT * FROM cases WHERE id = ?", (r["case_id"],))
        if case and can_access_case(principal, case):
            visible.append({**r, "details": json.loads(r["details_json"] or "{}")})
    return {"arrangements": visible}


@router.post("/custody", status_code=201)
def create_custody_arrangement(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "family:write"):
        raise HTTPException(403, "Permission 'family:write' is required.")
    case = _authorized_case(body.get("case_id", ""), principal)
    rid = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO custody_arrangements
               (id, case_id, arrangement_type, primary_caregiver, status,
                is_child_sensitive, details_json, created_by, created_at)
               VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)""",
            (
                rid,
                case["id"],
                body.get("arrangement_type", "interim"),
                body.get("primary_caregiver"),
                body.get("status", "proposed"),
                json.dumps(body.get("details") or {}),
                principal.user_id,
                _now(),
            ),
        )
        cur.execute("UPDATE cases SET is_child_sensitive = 1 WHERE id = ?", (case["id"],))
    row = query_one("SELECT * FROM custody_arrangements WHERE id = ?", (rid,))
    return {**row, "details": json.loads(row["details_json"] or "{}")}


# --------------------------------------------------------------------
# Visitation
# --------------------------------------------------------------------

@router.get("/visitation")
def list_visitation(
    case_id: str | None = Query(default=None),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "family:read"):
        raise HTTPException(403, "Permission 'family:read' is required.")
    if case_id:
        _authorized_case(case_id, principal)
        rows = query_all("SELECT * FROM visitation_arrangements WHERE case_id = ? ORDER BY created_at DESC", (case_id,))
    else:
        rows = query_all("SELECT * FROM visitation_arrangements ORDER BY created_at DESC LIMIT 200")
    visible = []
    for r in rows:
        case = query_one("SELECT * FROM cases WHERE id = ?", (r["case_id"],))
        if case and can_access_case(principal, case):
            visible.append({**r, "details": json.loads(r["details_json"] or "{}")})
    return {"arrangements": visible}


@router.post("/visitation", status_code=201)
def create_visitation_arrangement(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "family:write"):
        raise HTTPException(403, "Permission 'family:write' is required.")
    case = _authorized_case(body.get("case_id", ""), principal)
    rid = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO visitation_arrangements
               (id, case_id, schedule_type, supervised, video_enabled,
                compliance_status, details_json, created_by, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rid,
                case["id"],
                body.get("schedule_type", "weekly"),
                1 if body.get("supervised") else 0,
                1 if body.get("video_enabled") else 0,
                body.get("compliance_status", "active"),
                json.dumps(body.get("details") or {}),
                principal.user_id,
                _now(),
            ),
        )
        cur.execute("UPDATE cases SET is_child_sensitive = 1 WHERE id = ?", (case["id"],))
    row = query_one("SELECT * FROM visitation_arrangements WHERE id = ?", (rid,))
    return {**row, "details": json.loads(row["details_json"] or "{}")}


# --------------------------------------------------------------------
# Mediation & Counselling (strict confidential notes separation)
# --------------------------------------------------------------------

@router.get("/mediation")
def list_mediation(
    case_id: str | None = Query(default=None),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "mediation:read"):
        raise HTTPException(403, "Permission 'mediation:read' is required.")
    if case_id:
        _authorized_case(case_id, principal)
        rows = query_all("SELECT * FROM mediation_records WHERE case_id = ? ORDER BY created_at DESC", (case_id,))
    else:
        rows = query_all("SELECT * FROM mediation_records ORDER BY created_at DESC LIMIT 200")
    can_view_confidential = has_permission(principal, "mediation:confidential")
    visible = []
    for r in rows:
        case = query_one("SELECT * FROM cases WHERE id = ?", (r["case_id"],))
        if case and can_access_case(principal, case):
            item = dict(r)
            if not can_view_confidential:
                item.pop("confidential_notes", None)
            visible.append(item)
    return {"sessions": visible}


@router.post("/mediation", status_code=201)
def create_mediation(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "mediation:write") and not has_permission(principal, "mediation:confidential"):
        raise HTTPException(403, "Permission 'mediation:write' is required.")
    case = _authorized_case(body.get("case_id", ""), principal)
    rid = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO mediation_records
               (id, case_id, status, scheduled_at, settlement_proposal,
                outcome, confidential_notes, mediator_id, created_by, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rid,
                case["id"],
                body.get("status", "referred"),
                body.get("scheduled_at"),
                body.get("settlement_proposal"),
                body.get("outcome"),
                body.get("confidential_notes"),
                body.get("mediator_id"),
                principal.user_id,
                _now(),
            ),
        )
    row = query_one("SELECT * FROM mediation_records WHERE id = ?", (rid,))
    if not has_permission(principal, "mediation:confidential"):
        row.pop("confidential_notes", None)
    return row
