"""Judicial Orders & Judgments API for Indian Family Courts.

Only authorized judicial users may create and sign orders/judgments. Signed
orders are immutable to advocates, litigants, and clerks. Signatures use the
existing HMAC-SHA256 seam (`services/seals.py`) and are explicitly NOT claimed
to be legally verifiable PKI e-signatures.
"""
from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException

import app.config as config
from app.auth.authorization import (
    Classification,
    Principal,
    can_access_case,
    can_access_order,
    current_principal,
    has_any_permission,
    has_permission,
)
from app.db import cursor, query_all, query_one
from app.domain.hearings import ORDER_TYPES
from app.services import seals

router = APIRouter(prefix="/api/orders", tags=["Orders & Judgments"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _order_payload(order: dict) -> str:
    return "|".join([
        order["id"],
        order["case_id"],
        order["order_type"],
        order["title"],
        order["body"],
        str(order["version_no"]),
    ])


@router.get("/types")
def order_types(principal: Principal = Depends(current_principal)) -> dict:
    return {"order_types": ORDER_TYPES}


@router.post("", status_code=201)
def create_order(
    body: dict = Body(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    order_type = body.get("order_type", "interim_order")
    if order_type not in ORDER_TYPES:
        raise HTTPException(400, f"Invalid order_type. Allowed: {sorted(ORDER_TYPES)}")
    needed_perm = "judgments:create" if order_type == "final_judgment" else "orders:create"
    if not has_permission(principal, needed_perm):
        raise HTTPException(403, f"Permission '{needed_perm}' is required.")

    case = query_one("SELECT * FROM cases WHERE id = ?", (body.get("case_id"),))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")

    title = (body.get("title") or "").strip()
    text = (body.get("body") or "").strip()
    if not title or not text:
        raise HTTPException(400, "title and body are required.")

    visibility = body.get("visibility", Classification.RESTRICTED.value)
    if visibility not in {c.value for c in Classification}:
        raise HTTPException(400, "Invalid visibility classification.")
    is_child_sensitive = 1 if (body.get("is_child_sensitive") or case.get("is_child_sensitive")) else 0

    order_id = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO court_orders
               (id, case_id, order_type, title, body, status, visibility,
                is_child_sensitive, issuing_judge_id, document_id, version_no,
                parent_order_id, created_at)
               VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, 1, ?, ?)""",
            (
                order_id,
                case["id"],
                order_type,
                title,
                text,
                visibility,
                is_child_sensitive,
                principal.user_id,
                body.get("document_id"),
                body.get("parent_order_id"),
                _now(),
            ),
        )
    return query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,))


@router.get("/{order_id}")
def get_order(order_id: str, principal: Principal = Depends(current_principal)) -> dict:
    order = query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,))
    if not order or not can_access_order(principal, order):
        raise HTTPException(404, "Unknown order id.")
    return {
        **order,
        "signature_scheme_note": "HMAC-SHA256 tamper evidence only (not legally verifiable PKI e-signature).",
    }


@router.post("/{order_id}/sign")
def sign_order(order_id: str, principal: Principal = Depends(current_principal)) -> dict:
    order = query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,))
    if not order or not can_access_order(principal, order):
        raise HTTPException(404, "Unknown order id.")
    needed_perm = "judgments:sign" if order["order_type"] == "final_judgment" else "orders:sign"
    if not has_permission(principal, needed_perm):
        raise HTTPException(403, f"Permission '{needed_perm}' is required.")
    if order["signature_status"] == "signed":
        raise HTTPException(409, "Order is already signed and immutable.")

    sig = seals.sign_payload(_order_payload(order))
    now_iso = _now()
    with cursor() as cur:
        cur.execute(
            """UPDATE court_orders
               SET status = 'signed', signature_status = 'signed',
                   signature = ?, signed_by = ?, signed_at = ?
               WHERE id = ?""",
            (sig, principal.user_id, now_iso, order_id),
        )
    return {
        **query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,)),
        "signature_scheme_note": "HMAC-SHA256 tamper evidence only (not legally verifiable PKI e-signature).",
    }


@router.post("/{order_id}/seal")
def seal_order(order_id: str, principal: Principal = Depends(current_principal)) -> dict:
    order = query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,))
    if not order or not can_access_order(principal, order):
        raise HTTPException(404, "Unknown order id.")
    if not has_permission(principal, "documents:seal"):
        raise HTTPException(403, "Permission 'documents:seal' is required.")
    seal_no = f"{config.COURT_ID}/{datetime.now(timezone.utc):%Y}/{secrets.token_hex(3).upper()}"
    with cursor() as cur:
        cur.execute(
            """UPDATE court_orders
               SET seal_status = 'sealed', seal_number = ?, sealed_by = ?, sealed_at = ?
               WHERE id = ?""",
            (seal_no, principal.user_id, _now(), order_id),
        )
    return query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,))


@router.post("/{order_id}/publish")
def publish_order(order_id: str, principal: Principal = Depends(current_principal)) -> dict:
    order = query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,))
    if not order or not can_access_order(principal, order):
        raise HTTPException(404, "Unknown order id.")
    needed_perm = "judgments:publish" if order["order_type"] == "final_judgment" else "orders:publish"
    if not has_permission(principal, needed_perm):
        raise HTTPException(403, f"Permission '{needed_perm}' is required.")
    if order["signature_status"] != "signed":
        raise HTTPException(409, "Order must be signed before publication.")
    with cursor() as cur:
        cur.execute(
            "UPDATE court_orders SET status = 'published', published_at = ?, published_by = ? WHERE id = ?",
            (_now(), principal.user_id, order_id),
        )
    return query_one("SELECT * FROM court_orders WHERE id = ?", (order_id,))


@router.get("")
def list_orders(
    case_id: str | None = None,
    principal: Principal = Depends(current_principal),
) -> dict:
    if case_id:
        case = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
        if not case or not can_access_case(principal, case):
            raise HTTPException(404, "Unknown case id.")
        rows = query_all("SELECT * FROM court_orders WHERE case_id = ? ORDER BY created_at DESC", (case_id,))
    else:
        rows = query_all("SELECT * FROM court_orders ORDER BY created_at DESC LIMIT 200")
    visible = [r for r in rows if can_access_order(principal, r)]
    return {"orders": visible}
