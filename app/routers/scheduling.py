"""Scheduling & Hearings with centralized permissions and resource-level checks."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query

import app.config as config
from app.auth.authorization import (
    Principal,
    can_access_case,
    can_access_hearing,
    check_jurisdiction_access,
    current_principal,
    has_any_permission,
    has_permission,
)
from app.db import cursor, query_all, query_one
from app.domain.hearings import HEARING_PURPOSES
from app.services import calendar as cal

router = APIRouter(prefix="/api/scheduling", tags=["Scheduling & Hearings"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_day(value: str, field: str = "day") -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, f"{field} must be YYYY-MM-DD, got {value!r}")


# --------------------------------------------------------------------
# Resource registry
# --------------------------------------------------------------------

@router.get("/resources")
def resources(principal: Principal = Depends(current_principal)) -> dict:
    return {
        "judges": query_all("SELECT * FROM judges ORDER BY name"),
        "courtrooms": query_all("SELECT * FROM courtrooms ORDER BY name"),
        "holidays": query_all("SELECT * FROM court_holidays ORDER BY day"),
        "hearing_purposes": HEARING_PURPOSES,
    }


@router.post("/resources/judges", status_code=201)
def add_judge(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_any_permission(principal, ("scheduling:resources:manage", "resources:manage")):
        raise HTTPException(403, "Permission 'scheduling:resources:manage' is required.")
    jid = body.get("id") or str(uuid.uuid4())[:8]
    with cursor() as cur:
        cur.execute(
            """INSERT INTO judges (id, name, court_id, sitting_start, sitting_end)
               VALUES (?, ?, ?, ?, ?)""",
            (
                jid,
                body["name"],
                body.get("court_id", config.COURT_ID),
                body.get("sitting_start", "10:30"),
                body.get("sitting_end", "16:30"),
            ),
        )
    return query_one("SELECT * FROM judges WHERE id = ?", (jid,))


@router.post("/resources/courtrooms", status_code=201)
def add_courtroom(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_any_permission(principal, ("scheduling:resources:manage", "resources:manage")):
        raise HTTPException(403, "Permission 'scheduling:resources:manage' is required.")
    rid = body.get("id") or str(uuid.uuid4())[:8]
    with cursor() as cur:
        cur.execute(
            """INSERT INTO courtrooms (id, name, court_id, capacity, video_link)
               VALUES (?, ?, ?, ?, ?)""",
            (
                rid,
                body["name"],
                body.get("court_id", config.COURT_ID),
                int(body.get("capacity", 40)),
                1 if body.get("video_link") else 0,
            ),
        )
    return query_one("SELECT * FROM courtrooms WHERE id = ?", (rid,))


@router.post("/resources/holidays", status_code=201)
def add_holiday(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_any_permission(principal, ("scheduling:resources:manage", "resources:manage")):
        raise HTTPException(403, "Permission 'scheduling:resources:manage' is required.")
    day = _parse_day(body["day"])
    court_id = body.get("court_id", config.COURT_ID)
    with cursor() as cur:
        cur.execute(
            "INSERT INTO court_holidays (court_id, day, reason) "
            "VALUES (?, ?, ?) ON CONFLICT (court_id, day) DO UPDATE SET reason = EXCLUDED.reason",
            (court_id, day.isoformat(), body.get("reason")),
        )
    return {"court_id": court_id, "day": day.isoformat(), "reason": body.get("reason")}


# --------------------------------------------------------------------
# Availability and scheduling
# --------------------------------------------------------------------

@router.get("/availability")
def check_availability(
    case_id: str = Query(...),
    judge_id: str = Query(...),
    courtroom_id: str = Query(...),
    day: str = Query(...),
    duration_minutes: int = Query(default=30, ge=5, le=480),
    requires_video: bool = Query(default=False),
    principal: Principal = Depends(current_principal),
) -> dict:
    case = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")
    slots = cal.availability(
        case_id=case_id,
        judge_id=judge_id,
        courtroom_id=courtroom_id,
        day=_parse_day(day),
        duration_minutes=duration_minutes,
        requires_video=requires_video,
    )
    free = [s for s in slots if s["free"]]
    return {
        "day": day,
        "judge_id": judge_id,
        "courtroom_id": courtroom_id,
        "duration_minutes": duration_minutes,
        "free_count": len(free),
        "total_slots": len(slots),
        "slots": slots,
    }


@router.post("/hearings", status_code=201)
def schedule_hearing(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "scheduling:write"):
        raise HTTPException(403, "Permission 'scheduling:write' is required.")

    case = query_one("SELECT * FROM cases WHERE id = ?", (body.get("case_id"),))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")

    starts_at = body.get("starts_at")
    ends_at = body.get("ends_at")
    if not starts_at or not ends_at:
        raise HTTPException(400, "starts_at and ends_at (ISO8601) are required.")

    in_custody = (
        query_one(
            "SELECT COUNT(*) AS n FROM parties WHERE case_id = ? AND in_custody = 1",
            (case["id"],),
        )["n"]
        > 0
    )
    requires_video = bool(body.get("requires_video", in_custody))

    conflicts = cal.check_conflicts(
        case_id=case["id"],
        judge_id=body.get("judge_id", ""),
        courtroom_id=body.get("courtroom_id", ""),
        starts_at=starts_at,
        ends_at=ends_at,
        requires_video=requires_video,
    )
    if conflicts:
        raise HTTPException(409, {"message": "Slot unavailable.", "conflicts": conflicts})

    hid = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO hearings
               (id, case_id, judge_id, courtroom_id, starts_at, ends_at,
                purpose, status, requires_video, created_at, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?)""",
            (
                hid,
                case["id"],
                body["judge_id"],
                body["courtroom_id"],
                starts_at,
                ends_at,
                body.get("purpose"),
                1 if requires_video else 0,
                _now(),
                principal.user_id,
            ),
        )

    return {
        "hearing_id": hid,
        "case_number": case["case_number"],
        "starts_at": starts_at,
        "ends_at": ends_at,
        "requires_video": requires_video,
        "reminders": queue_reminders_for(hid),
    }


@router.get("/hearings/{hearing_id}")
def get_hearing(
    hearing_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    h = query_one(
        """SELECT h.*, c.case_number, c.title, c.jurisdiction,
                  j.name AS judge_name, r.name AS courtroom_name, r.capacity
           FROM hearings h
           JOIN cases c ON c.id = h.case_id
           JOIN judges j ON j.id = h.judge_id
           JOIN courtrooms r ON r.id = h.courtroom_id
           WHERE h.id = ?""",
        (hearing_id,),
    )
    if not h or not can_access_hearing(principal, h):
        raise HTTPException(404, "Unknown hearing id.")
    h["reminders"] = query_all(
        "SELECT channel, destination, scheduled_for, status FROM reminders WHERE hearing_id = ?",
        (hearing_id,),
    )
    return h


@router.post("/hearings/{hearing_id}/adjourn")
def adjourn(
    hearing_id: str,
    body: dict = Body(default={}),
    principal: Principal = Depends(current_principal),
) -> dict:
    """Adjourn a hearing while preserving history; optionally schedule the next hearing."""
    if not has_permission(principal, "scheduling:write"):
        raise HTTPException(403, "Permission 'scheduling:write' is required.")
    hearing = query_one("SELECT * FROM hearings WHERE id = ?", (hearing_id,))
    if not hearing or not can_access_hearing(principal, hearing):
        raise HTTPException(404, "Unknown hearing id.")

    new_hearing_id: str | None = None
    new_starts_at = body.get("new_starts_at")
    new_ends_at = body.get("new_ends_at")
    if new_starts_at and new_ends_at:
        next_judge_id = body.get("judge_id", hearing["judge_id"])
        next_room_id = body.get("courtroom_id", hearing["courtroom_id"])
        requires_video = bool(body.get("requires_video", hearing["requires_video"]))
        conflicts = cal.check_conflicts(
            case_id=hearing["case_id"],
            judge_id=next_judge_id,
            courtroom_id=next_room_id,
            starts_at=new_starts_at,
            ends_at=new_ends_at,
            requires_video=requires_video,
            exclude_hearing_id=hearing_id,
        )
        if conflicts:
            raise HTTPException(409, {"message": "Next slot unavailable.", "conflicts": conflicts})
        new_hearing_id = str(uuid.uuid4())
        with cursor() as cur:
            cur.execute(
                """INSERT INTO hearings
                   (id, case_id, judge_id, courtroom_id, starts_at, ends_at,
                    purpose, status, requires_video, created_at, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?)""",
                (
                    new_hearing_id,
                    hearing["case_id"],
                    next_judge_id,
                    next_room_id,
                    new_starts_at,
                    new_ends_at,
                    body.get("purpose", hearing["purpose"]),
                    1 if requires_video else 0,
                    _now(),
                    principal.user_id,
                ),
            )

    with cursor() as cur:
        cur.execute(
            "UPDATE hearings SET status = 'adjourned', adjournment_reason = ?, "
            "adjourned_to_hearing_id = ? WHERE id = ?",
            (body.get("reason"), new_hearing_id, hearing_id),
        )
        cur.execute(
            "UPDATE reminders SET status = 'skipped', last_error = 'hearing adjourned' "
            "WHERE hearing_id = ? AND status = 'queued'",
            (hearing_id,),
        )
    if new_hearing_id:
        queue_reminders_for(new_hearing_id)
    return {
        "hearing_id": hearing_id,
        "status": "adjourned",
        "reason": body.get("reason"),
        "new_hearing_id": new_hearing_id,
    }


# --------------------------------------------------------------------
# Cause list
# --------------------------------------------------------------------

@router.get("/cause-list")
def cause_list(
    day: str = Query(...),
    court_id: str | None = Query(default=None),
    principal: Principal = Depends(current_principal),
) -> dict:
    d = _parse_day(day)
    target_court = court_id or config.COURT_ID
    items = cal.cause_list(target_court, d)
    hol = cal.is_holiday(target_court, d)
    visible = [
        i
        for i in items
        if can_access_case(
            principal,
            {
                "id": i["case_id"],
                "jurisdiction": i["jurisdiction"],
                "classification": i.get("classification", "restricted"),
                "is_child_sensitive": i.get("is_child_sensitive", 0),
                "filed_by": i.get("filed_by"),
                "assigned_clerk_id": i.get("assigned_clerk_id"),
                "filed_by_bar_council_id": i.get("filed_by_bar_council_id"),
            },
        )
    ]
    return {
        "court_id": target_court,
        "day": day,
        "holiday": hol["reason"] if hol else None,
        "item_count": len(visible),
        "items": [
            {
                "item_no": i["item_no"],
                "case_number": i["case_number"],
                "title": i["title"],
                "status": i["status"],
                "starts_at": i["starts_at"],
                "judge": i["judge_name"],
                "courtroom": i["courtroom_name"],
                "purpose": i["purpose"],
                "advocates": i["advocates"],
            }
            for i in visible
        ],
    }


# --------------------------------------------------------------------
# Reminders (queued, not delivered)
# --------------------------------------------------------------------

def queue_reminders_for(hearing_id: str, days_before: int = 3) -> list[dict]:
    h = query_one("SELECT * FROM hearings WHERE id = ?", (hearing_id,))
    if not h:
        return []
    when = (datetime.fromisoformat(h["starts_at"]) - timedelta(days=days_before)).isoformat()
    queued: list[dict] = []
    for p in query_all("SELECT * FROM parties WHERE case_id = ?", (h["case_id"],)):
        targets = []
        if p["email"]:
            targets.append(("email", p["email"]))
        if p["phone"]:
            targets.append(("sms", p["phone"]))
        if not targets:
            queued.append({
                "party": p["name"],
                "status": "served_through_prison" if p["in_custody"] else "no_contact_on_record",
            })
            continue
        for channel, dest in targets:
            with cursor() as cur:
                cur.execute(
                    """INSERT INTO reminders
                       (id, hearing_id, party_id, channel, destination, scheduled_for, status)
                       VALUES (?, ?, ?, ?, ?, ?, 'queued')
                       ON CONFLICT (hearing_id, party_id, channel, scheduled_for) DO NOTHING""",
                    (str(uuid.uuid4()), hearing_id, p["id"], channel, dest, when),
                )
            queued.append({
                "party": p["name"],
                "channel": channel,
                "destination": dest,
                "scheduled_for": when,
                "status": "queued",
            })
    return queued


@router.post("/reminders")
def queue_reminders(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "scheduling:write"):
        raise HTTPException(403, "Permission 'scheduling:write' is required.")
    hearing_id = body.get("hearing_id")
    hearing = query_one("SELECT * FROM hearings WHERE id = ?", (hearing_id,))
    if not hearing or not can_access_hearing(principal, hearing):
        raise HTTPException(404, "Unknown hearing id.")
    return {
        "hearing_id": hearing_id,
        "queued": queue_reminders_for(hearing_id, int(body.get("days_before", 3))),
        "note": "Queued only. No live SMS/email transport is configured.",
    }


@router.get("/reminders/due")
def due_reminders(
    before: str | None = Query(default=None, description="ISO8601; default now"),
    principal: Principal = Depends(current_principal),
) -> dict:
    """Authorized dispatch queue view (scoped to caller jurisdiction)."""
    if not has_permission(principal, "scheduling:write"):
        raise HTTPException(403, "Permission 'scheduling:write' is required.")
    cutoff = before or _now()
    rows = query_all(
        """SELECT r.*, c.case_number, c.jurisdiction, h.starts_at AS hearing_at
           FROM reminders r
           JOIN hearings h ON h.id = r.hearing_id
           JOIN cases c ON c.id = h.case_id
           WHERE r.status = 'queued' AND r.scheduled_for <= ?
           ORDER BY r.scheduled_for""",
        (cutoff,),
    )
    visible = [r for r in rows if check_jurisdiction_access(principal, r["jurisdiction"])]
    return {
        "cutoff": cutoff,
        "count": len(visible),
        "reminders": visible,
        "note": "Queued reminders only; not delivered.",
    }
