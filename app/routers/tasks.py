"""Scoped officer tasks (police / optional prison), notices, and security audit log."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query

import app.config as config
from app.auth.authorization import (
    Principal,
    Role,
    can_access_case,
    current_principal,
    has_permission,
)
from app.db import cursor, query_all, query_one

router = APIRouter(prefix="/api", tags=["Tasks, Notices & Audit"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------
# Police officer scoped directions & service/compliance reports
# --------------------------------------------------------------------

@router.post("/police/directions", status_code=201)
def assign_police_direction(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "notices:manage") and not principal.has_role(Role.JUDGE):
        raise HTTPException(403, "Only a judge, registrar, or assigned clerk may issue police directions.")
    case = query_one("SELECT * FROM cases WHERE id = ?", (body.get("case_id"),))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")
    officer_user_id = (body.get("officer_user_id") or "").strip()
    instructions = (body.get("instructions") or "").strip()
    if not officer_user_id or not instructions:
        raise HTTPException(400, "officer_user_id and instructions are required.")
    did = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO police_assignments
               (id, case_id, officer_user_id, direction_type, instructions,
                status, assigned_by, assigned_at)
               VALUES (?, ?, ?, ?, ?, 'assigned', ?, ?)""",
            (
                did,
                case["id"],
                officer_user_id,
                body.get("direction_type", "notice_service"),
                instructions,
                principal.user_id,
                _now(),
            ),
        )
    return query_one("SELECT * FROM police_assignments WHERE id = ?", (did,))


@router.get("/police/directions")
def list_police_directions(principal: Principal = Depends(current_principal)) -> dict:
    if has_permission(principal, "audit:read") or has_permission(principal, "notices:manage"):
        rows = query_all(
            """SELECT pa.*, c.case_number, c.jurisdiction
               FROM police_assignments pa JOIN cases c ON c.id = pa.case_id
               ORDER BY pa.assigned_at DESC LIMIT 100"""
        )
        return {
            "directions": [
                r for r in rows if can_access_case(principal, {"id": r["case_id"], "jurisdiction": r["jurisdiction"]})
            ]
        }
    if not has_permission(principal, "police:tasks:read"):
        raise HTTPException(403, "Permission 'police:tasks:read' is required.")
    # Minimum necessary information only — strictly scoped to this police officer.
    rows = query_all(
        """SELECT pa.id, pa.case_id, c.case_number, pa.direction_type, pa.instructions,
                  pa.status, pa.report_text, pa.assigned_at, pa.updated_at
           FROM police_assignments pa
           JOIN cases c ON c.id = pa.case_id
           WHERE pa.officer_user_id = ?
           ORDER BY pa.assigned_at DESC""",
        (principal.user_id,),
    )
    return {"directions": rows}


@router.post("/police/directions/{direction_id}/report")
def submit_police_report(
    direction_id: str,
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "police:reports:submit"):
        raise HTTPException(403, "Permission 'police:reports:submit' is required.")
    row = query_one("SELECT * FROM police_assignments WHERE id = ?", (direction_id,))
    if not row or row["officer_user_id"] != principal.user_id:
        raise HTTPException(404, "Unknown direction id.")
    status = body.get("status", "report_submitted")
    with cursor() as cur:
        cur.execute(
            """UPDATE police_assignments
               SET status = ?, report_text = ?, report_doc_id = ?, updated_at = ?
               WHERE id = ?""",
            (status, body.get("report_text"), body.get("report_doc_id"), _now(), direction_id),
        )
    return query_one("SELECT * FROM police_assignments WHERE id = ?", (direction_id,))


# --------------------------------------------------------------------
# Optional Prison Officer custody tasks (disabled by default)
# --------------------------------------------------------------------

@router.get("/custody-tasks")
def list_custody_tasks(principal: Principal = Depends(current_principal)) -> dict:
    if not config.ENABLE_PRISON_ROLE:
        raise HTTPException(403, "Prison custody integration is disabled on this server.")
    if not has_permission(principal, "custody:read") and not has_permission(principal, "audit:read"):
        raise HTTPException(403, "Permission 'custody:read' is required.")
    if has_permission(principal, "audit:read"):
        return {"tasks": query_all("SELECT * FROM custody_assignments ORDER BY assigned_at DESC LIMIT 100")}
    return {
        "tasks": query_all(
            "SELECT * FROM custody_assignments WHERE officer_user_id = ? ORDER BY assigned_at DESC",
            (principal.user_id,),
        )
    }


# --------------------------------------------------------------------
# Notices & Service Tracking
# --------------------------------------------------------------------

@router.post("/notices", status_code=201)
def create_notice(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "notices:manage"):
        raise HTTPException(403, "Permission 'notices:manage' is required.")
    case = query_one("SELECT * FROM cases WHERE id = ?", (body.get("case_id"),))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")
    summary = (body.get("summary") or "").strip()
    if not summary:
        raise HTTPException(400, "summary is required.")
    nid = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO notices
               (id, case_id, party_id, notice_type, summary, status, issued_by, issued_at, due_date)
               VALUES (?, ?, ?, ?, ?, 'issued', ?, ?, ?)""",
            (
                nid,
                case["id"],
                body.get("party_id"),
                body.get("notice_type", "summons"),
                summary,
                principal.user_id,
                _now(),
                body.get("due_date"),
            ),
        )
    return query_one("SELECT * FROM notices WHERE id = ?", (nid,))


@router.get("/notices")
def list_notices(
    case_id: str | None = Query(default=None),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "notices:read"):
        raise HTTPException(403, "Permission 'notices:read' is required.")
    if case_id:
        case = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
        if not case or not can_access_case(principal, case):
            raise HTTPException(404, "Unknown case id.")
        return {"notices": query_all("SELECT * FROM notices WHERE case_id = ? ORDER BY issued_at DESC", (case_id,))}
    rows = query_all("SELECT * FROM notices ORDER BY issued_at DESC LIMIT 200")
    visible = []
    for r in rows:
        case = query_one("SELECT * FROM cases WHERE id = ?", (r["case_id"],))
        if case and can_access_case(principal, case):
            visible.append(r)
    return {"notices": visible}


# --------------------------------------------------------------------
# Security Audit Events
# --------------------------------------------------------------------

@router.get("/audit/events")
def security_audit_events(
    limit: int = Query(default=100, le=500),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "audit:read"):
        raise HTTPException(403, "Permission 'audit:read' is required.")
    return {
        "events": query_all(
            "SELECT id, at, actor_id, actor_role, jurisdiction, action, result, request_id, detail "
            "FROM security_events ORDER BY id DESC LIMIT ?",
            (limit,),
        )
    }
