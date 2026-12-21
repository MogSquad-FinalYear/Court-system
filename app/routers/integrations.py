"""Integration Hub endpoints with centralized role/permission gates."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query

from app.auth.authorization import (
    CONNECTOR_ALLOWED_ROLES,
    Principal,
    current_principal,
    has_permission,
)
from app.db import query_all
from app.services import connectors

router = APIRouter(prefix="/api/integrations", tags=["Integration Hub"])


@router.get("")
def list_connectors(principal: Principal = Depends(current_principal)) -> dict:
    return {
        "implementation_note": (
            "All adapters are mocks returning 'mock': true. The calling framework "
            "(idempotency, retry, circuit breaker, redaction, call log) is real."
        ),
        "connectors": [
            {
                **c,
                "allowed_roles": sorted(r.value for r in CONNECTOR_ALLOWED_ROLES.get(c["connector_id"], frozenset())),
            }
            for c in connectors.health()
        ],
    }


@router.post("/{connector_id}/invoke")
def invoke(
    connector_id: str,
    body: dict = Body(default={}),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(current_principal),
) -> dict:
    if connector_id not in connectors.CONNECTORS:
        raise HTTPException(404, f"Unknown connector. Known: {sorted(connectors.CONNECTORS)}")
    if not connectors.is_connector_enabled(connector_id):
        raise HTTPException(403, f"Connector '{connector_id}' is disabled by server configuration.")

    allowed = CONNECTOR_ALLOWED_ROLES.get(connector_id, frozenset())
    if not principal.has_any_role(allowed):
        raise HTTPException(
            403,
            f"None of caller roles {[r.value for r in principal.roles]} may use the "
            f"'{connector_id}' connector. Permitted: {sorted(r.value for r in allowed)}",
        )

    operation = body.get("operation")
    if not operation:
        raise HTTPException(
            400,
            f"'operation' is required. Available for '{connector_id}': "
            f"{list(connectors.CONNECTORS[connector_id].operations)}",
        )

    try:
        return connectors.invoke(
            connector_id=connector_id,
            operation=operation,
            payload=body.get("payload") or {},
            caller=principal.user_id,
            owner_user_id=principal.user_id,
            idempotency_key=idempotency_key,
            _fail_injection=bool(body.get("_fail_injection")),
        )
    except connectors.CircuitOpen as exc:
        raise HTTPException(503, str(exc), headers={"Retry-After": "120"})
    except connectors.ConnectorError as exc:
        raise HTTPException(502, str(exc))


@router.get("/calls")
def call_log(
    connector_id: str | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "integrations:calls"):
        raise HTTPException(403, "Permission 'integrations:calls' is required.")
    sql = (
        "SELECT COALESCE(raw_idempotency_key, idempotency_key) AS idempotency_key, "
        "connector_id, operation, status, attempts, called_at, called_by, "
        "duration_ms, request_json FROM connector_calls"
    )
    params: tuple = ()
    if connector_id:
        sql += " WHERE connector_id = ?"
        params = (connector_id,)
    sql += " ORDER BY called_at DESC LIMIT ?"
    params = (*params, limit)
    return {
        "calls": query_all(sql, params),
        "note": "Sensitive fields (identity numbers, Aadhaar, PAN, bank/card data) are redacted before logging.",
    }
