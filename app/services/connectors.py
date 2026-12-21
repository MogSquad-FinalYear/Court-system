"""Integration Hub framework and mock adapters for Indian Family Courts.

Real framework:
- User-scoped idempotency (prevents cross-user replay & duplicate charges/actions)
- Retry with exponential backoff
- Per-connector circuit breaker
- Sensitive-data redaction before logging
- Separate outbound call log (`connector_calls`)

Mock adapters ONLY:
Every adapter returns `"mock": true` so synthetic data is never mistaken for
a live external integration. The optional `prison` adapter is disabled unless
`ENABLE_PRISON_ROLE=true`.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import app.config as config
from app.db import cursor, query_one

FAIL_THRESHOLD = 3
COOLDOWN = timedelta(minutes=2)
MAX_ATTEMPTS = 3

_SENSITIVE_KEYS = frozenset({
    "identity_number",
    "aadhaar",
    "aadhaar_number",
    "pan",
    "pan_number",
    "card_number",
    "cvv",
    "password",
    "otp",
    "account_number",
    "bank_account",
    "ifsc",
    "token",
    "secret",
    "authorization",
})


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ConnectorError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class CircuitOpen(RuntimeError):
    pass


# --------------------------------------------------------------------
# Mock adapters — always return {"mock": True}
# --------------------------------------------------------------------

def _mock_payments(operation: str, payload: dict) -> dict:
    if operation == "collect":
        amount = float(payload.get("amount", 0))
        if amount <= 0:
            raise ConnectorError("payments: amount must be positive", retryable=False)
        return {
            "mock": True,
            "status": "captured",
            "amount": amount,
            "currency": payload.get("currency", "INR"),
            "receipt_no": f"RCPT-{uuid.uuid4().hex[:10].upper()}",
            "head_of_account": "0070-Other Administrative Services",
        }
    if operation == "refund":
        return {
            "mock": True,
            "status": "refunded",
            "amount": payload.get("amount"),
            "refund_no": f"RFND-{uuid.uuid4().hex[:10].upper()}",
        }
    raise ConnectorError(f"payments: unknown operation '{operation}'", retryable=False)


def _mock_identity(operation: str, payload: dict) -> dict:
    if operation != "verify":
        raise ConnectorError(f"identity: unknown operation '{operation}'", retryable=False)
    number = str(payload.get("identity_number", ""))
    if len(number) < 8:
        raise ConnectorError("identity: malformed identity number", retryable=False)
    digest = hashlib.sha256(number.encode()).hexdigest()
    return {
        "mock": True,
        "verified": int(digest, 16) % 10 != 0,
        "name_match": payload.get("name") is not None,
        "identity_hash": digest[:16],
        "note": "identity number is hashed on receipt and never stored",
    }


def _mock_legal_aid(operation: str, payload: dict) -> dict:
    if operation == "check_eligibility":
        income = float(payload.get("annual_income", 0))
        eligible = income <= 300_000
        return {
            "mock": True,
            "eligible": eligible,
            "ground": "synthetic mock threshold only (not statutory verification)" if eligible else None,
            "reference": f"LSA-{uuid.uuid4().hex[:8].upper()}" if eligible else None,
        }
    if operation == "assign_counsel":
        return {
            "mock": True,
            "assigned": True,
            "counsel_name": "Panel Advocate (Mock)",
            "assignment_id": f"LA-{uuid.uuid4().hex[:8].upper()}",
        }
    raise ConnectorError(f"legal_aid: unknown operation '{operation}'", retryable=False)


def _mock_bar_directory(operation: str, payload: dict) -> dict:
    if operation != "verify_enrolment":
        raise ConnectorError(f"bar_directory: unknown operation '{operation}'", retryable=False)
    enrolment = str(payload.get("enrolment_number", ""))
    if not enrolment:
        raise ConnectorError("bar_directory: enrolment_number required", retryable=False)
    return {
        "mock": True,
        "enrolled": True,
        "name": payload.get("name"),
        "enrolment_number": enrolment,
        "state_bar_council": payload.get("state_bar_council", "Karnataka"),
        "standing": "active",
    }


def _mock_police(operation: str, payload: dict) -> dict:
    if operation == "dispatch_direction":
        return {
            "mock": True,
            "acknowledged": True,
            "reference_no": f"POL-{uuid.uuid4().hex[:8].upper()}",
            "direction_type": payload.get("direction_type", "notice_service"),
        }
    if operation == "service_status":
        return {
            "mock": True,
            "reference_no": payload.get("reference_no"),
            "status": "pending_service",
        }
    raise ConnectorError(f"police: unknown operation '{operation}'", retryable=False)


def _mock_prison(operation: str, payload: dict) -> dict:
    if not config.ENABLE_PRISON_ROLE:
        raise ConnectorError("prison connector is disabled by configuration", retryable=False)
    if operation == "custody_status":
        pid = str(payload.get("party_id", ""))
        in_custody = int(hashlib.sha256(pid.encode()).hexdigest(), 16) % 2 == 0
        return {
            "mock": True,
            "party_id": pid,
            "in_custody": in_custody,
            "facility": "Mock Correctional Facility" if in_custody else None,
            "video_link_available": in_custody,
        }
    if operation == "produce_warrant":
        return {
            "mock": True,
            "acknowledged": True,
            "warrant_id": f"PW-{uuid.uuid4().hex[:8].upper()}",
            "produce_on": payload.get("produce_on"),
        }
    raise ConnectorError(f"prison: unknown operation '{operation}'", retryable=False)


@dataclass(frozen=True)
class Connector:
    id: str
    name: str
    purpose: str
    operations: tuple[str, ...]
    adapter: Callable[[str, dict], dict]
    optional: bool = False


CONNECTORS: dict[str, Connector] = {
    c.id: c
    for c in [
        Connector(
            "payments",
            "Court fee payment gateway (Mock)",
            "Court fee collection and refunds for Family Court filings.",
            ("collect", "refund"),
            _mock_payments,
        ),
        Connector(
            "bar_directory",
            "Bar Council directory (Mock)",
            "Enrolment verification for advocates appearing before the Family Court.",
            ("verify_enrolment",),
            _mock_bar_directory,
        ),
        Connector(
            "legal_aid",
            "Legal aid authority (Mock)",
            "Legal aid coordination and panel counsel assignment.",
            ("check_eligibility", "assign_counsel"),
            _mock_legal_aid,
        ),
        Connector(
            "identity",
            "Identity verification register (Mock)",
            "Authorized party identity verification. Verify-only: hashes number on receipt.",
            ("verify",),
            _mock_identity,
        ),
        Connector(
            "police",
            "Police coordination adapter (Mock)",
            "Dispatch of Family Court notice-service/protection-related directions.",
            ("dispatch_direction", "service_status"),
            _mock_police,
        ),
        Connector(
            "prison",
            "Prison coordination adapter (Mock, optional)",
            "Optional custody status and video-link production coordination.",
            ("custody_status", "produce_warrant"),
            _mock_prison,
            optional=True,
        ),
    ]
}


def is_connector_enabled(connector_id: str) -> bool:
    if connector_id == "prison":
        return bool(config.ENABLE_PRISON_ROLE)
    return connector_id in CONNECTORS


# --------------------------------------------------------------------
# Circuit breaker
# --------------------------------------------------------------------

def _breaker_state(connector_id: str) -> dict:
    row = query_one("SELECT * FROM connector_health WHERE connector_id = ?", (connector_id,))
    if row:
        return row
    now_iso = _now().isoformat()
    with cursor() as cur:
        cur.execute(
            "INSERT INTO connector_health (connector_id, last_checked) "
            "VALUES (?, ?) ON CONFLICT (connector_id) DO NOTHING",
            (connector_id, now_iso),
        )
    return {
        "connector_id": connector_id,
        "consecutive_fails": 0,
        "opened_at": None,
        "last_checked": now_iso,
    }


def _record_result(connector_id: str, ok: bool) -> None:
    state = _breaker_state(connector_id)
    fails = 0 if ok else state["consecutive_fails"] + 1
    opened_at = _now().isoformat() if (not ok and fails >= FAIL_THRESHOLD) else None
    with cursor() as cur:
        cur.execute(
            """UPDATE connector_health
               SET consecutive_fails = ?, opened_at = ?, last_checked = ?
               WHERE connector_id = ?""",
            (fails, opened_at, _now().isoformat(), connector_id),
        )


def breaker_open(connector_id: str) -> bool:
    state = _breaker_state(connector_id)
    if not state["opened_at"]:
        return False
    if _now() - datetime.fromisoformat(state["opened_at"]) > COOLDOWN:
        with cursor() as cur:
            cur.execute(
                "UPDATE connector_health SET opened_at = NULL, "
                "consecutive_fails = 0 WHERE connector_id = ?",
                (connector_id,),
            )
        return False
    return True


def health() -> list[dict]:
    out = []
    for cid, c in CONNECTORS.items():
        enabled = is_connector_enabled(cid)
        st = _breaker_state(cid)
        out.append({
            "connector_id": cid,
            "name": c.name,
            "purpose": c.purpose,
            "operations": list(c.operations),
            "implementation": "mock",
            "optional": c.optional,
            "enabled": enabled,
            "circuit": "open" if breaker_open(cid) else "closed",
            "consecutive_fails": st["consecutive_fails"],
        })
    return out


# --------------------------------------------------------------------
# Redaction & invocation
# --------------------------------------------------------------------

def _redact(payload: dict) -> dict:
    """Recursively redact secrets and sensitive Indian PII before logging."""
    def _clean(value):
        if isinstance(value, dict):
            return {
                k: ("***redacted***" if str(k).lower() in _SENSITIVE_KEYS else _clean(v))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [_clean(item) for item in value]
        return value

    return _clean(payload) if isinstance(payload, dict) else {}


def _scoped_storage_key(owner_user_id: str | None, raw_key: str) -> str:
    """Prevent cross-user PK collision or overwrite on identical idempotency keys."""
    owner = owner_user_id or "system"
    return hashlib.sha256(f"{owner}::{raw_key}".encode("utf-8")).hexdigest()


def invoke(
    *,
    connector_id: str,
    operation: str,
    payload: dict,
    caller: str,
    owner_user_id: str | None = None,
    idempotency_key: str | None = None,
    _fail_injection: bool = False,
) -> dict:
    connector = CONNECTORS.get(connector_id)
    if connector is None:
        raise ConnectorError(f"Unknown connector '{connector_id}'", retryable=False)
    if not is_connector_enabled(connector_id):
        raise ConnectorError(f"Connector '{connector_id}' is disabled.", retryable=False)
    if operation not in connector.operations:
        raise ConnectorError(
            f"{connector_id}: unknown operation '{operation}'. Known: {list(connector.operations)}",
            retryable=False,
        )

    raw_key = idempotency_key or str(uuid.uuid4())
    storage_key = _scoped_storage_key(owner_user_id, raw_key)
    prior = query_one(
        "SELECT * FROM connector_calls WHERE idempotency_key = ? AND owner_user_id = ?",
        (storage_key, owner_user_id),
    )
    if prior and prior["status"] == "ok":
        return {
            "connector_id": connector_id,
            "operation": operation,
            "idempotency_key": raw_key,
            "replayed": True,
            "result": json.loads(prior["response_json"] or "{}"),
        }

    if breaker_open(connector_id):
        raise CircuitOpen(
            f"Circuit breaker open for '{connector_id}' after {FAIL_THRESHOLD} "
            "consecutive failures; not calling upstream."
        )

    started = time.time()
    last_error: Exception | None = None
    attempts = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        attempts = attempt
        try:
            if _fail_injection:
                raise ConnectorError("injected failure (test hook)")
            result = connector.adapter(operation, payload)
            duration = int((time.time() - started) * 1000)
            with cursor() as cur:
                cur.execute(
                    """INSERT INTO connector_calls
                       (idempotency_key, raw_idempotency_key, connector_id, operation,
                        request_json, response_json, status, attempts, called_at,
                        called_by, duration_ms, owner_user_id)
                       VALUES (?, ?, ?, ?, ?, ?, 'ok', ?, ?, ?, ?, ?)
                       ON CONFLICT (idempotency_key) DO UPDATE SET
                       raw_idempotency_key=EXCLUDED.raw_idempotency_key,
                       connector_id=EXCLUDED.connector_id,
                       operation=EXCLUDED.operation,
                       request_json=EXCLUDED.request_json,
                       response_json=EXCLUDED.response_json,
                       status=EXCLUDED.status,
                       attempts=EXCLUDED.attempts,
                       called_at=EXCLUDED.called_at,
                       called_by=EXCLUDED.called_by,
                       duration_ms=EXCLUDED.duration_ms,
                       owner_user_id=EXCLUDED.owner_user_id""",
                    (
                        storage_key,
                        raw_key,
                        connector_id,
                        operation,
                        json.dumps(_redact(payload)),
                        json.dumps(result),
                        attempts,
                        _now().isoformat(),
                        caller,
                        duration,
                        owner_user_id,
                    ),
                )
            _record_result(connector_id, ok=True)
            return {
                "connector_id": connector_id,
                "operation": operation,
                "idempotency_key": raw_key,
                "replayed": False,
                "attempts": attempts,
                "duration_ms": duration,
                "result": result,
            }
        except ConnectorError as exc:
            last_error = exc
            if not exc.retryable:
                break
            if attempt < MAX_ATTEMPTS:
                time.sleep(min(0.05 * (2 ** (attempt - 1)), 0.4))

    duration = int((time.time() - started) * 1000)
    with cursor() as cur:
        cur.execute(
            """INSERT INTO connector_calls
               (idempotency_key, raw_idempotency_key, connector_id, operation,
                request_json, response_json, status, attempts, called_at,
                called_by, duration_ms, owner_user_id)
               VALUES (?, ?, ?, ?, ?, ?, 'failed', ?, ?, ?, ?, ?)
               ON CONFLICT (idempotency_key) DO UPDATE SET
               raw_idempotency_key=EXCLUDED.raw_idempotency_key,
               connector_id=EXCLUDED.connector_id,
               operation=EXCLUDED.operation,
               request_json=EXCLUDED.request_json,
               response_json=EXCLUDED.response_json,
               status=EXCLUDED.status,
               attempts=EXCLUDED.attempts,
               called_at=EXCLUDED.called_at,
               called_by=EXCLUDED.called_by,
               duration_ms=EXCLUDED.duration_ms,
               owner_user_id=EXCLUDED.owner_user_id""",
            (
                storage_key,
                raw_key,
                connector_id,
                operation,
                json.dumps(_redact(payload)),
                json.dumps({"error": str(last_error)}),
                attempts,
                _now().isoformat(),
                caller,
                duration,
                owner_user_id,
            ),
        )
    _record_result(connector_id, ok=False)
    raise ConnectorError(str(last_error), retryable=False)
