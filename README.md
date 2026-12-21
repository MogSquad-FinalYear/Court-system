# Indian Family Court Management System (Backend)

FastAPI backend refactored specifically for **Indian Family Court** proceedings.
It is the single source of truth for RS256 authentication, centralized RBAC,
resource-level authorization, jurisdiction scoping, case-type validation,
document/evidence management, hearing scheduling, judicial orders, and
Family Court-specific workflows (maintenance, custody, visitation, mediation).

It remains compatible with the NYAYA React/Vite frontend and preserves the
independent Legal RAG, VideoRAG, and CernPix integrations.

## Honest Limitations (Read First)

| Area | Status |
|---|---|
| Authentication (RS256 JWT + rotating HttpOnly refresh cookies) | **Implemented** |
| Centralized RBAC + multi-role/multi-jurisdiction + resource access | **Implemented** |
| Family Court case types (12 configurable types) | **Implemented** (historical legacy rows preserved) |
| Document Management (Landing AI ADE + SHA-256 + FTS5 + versions) | **Implemented** (degrades cleanly when API key unset) |
| Evidence Management (immutable, versioned, chain of custody) | **Implemented** (technical integrity != legal admissibility) |
| Scheduling & Hearings (6 conflict checks + linked adjournment) | **Implemented** |
| Notifications / Reminders | **Queued only, NOT delivered** (no SMTP/SMS transport wired) |
| Court Fee Schedule | **Placeholder sample figures** (engine real; rates NOT statutory) |
| Digital Signatures & Seals | **HMAC-SHA256 tamper evidence ONLY** (NOT legally verifiable PKI) |
| Integration Hub (`payments`, `bar_directory`, `legal_aid`, `identity`, `police`, optional `prison`) | **Mock adapters** (`"mock": true`); calling framework is real |
| Optional `prison_officer` role & `prison` connector | **Disabled by default** (`ENABLE_PRISON_ROLE=false`) |
| Local Database | **SQLite** (default, single-writer); PostgreSQL supported via `DATABASE_URL` |
| Static UI at `/ui` | **Legacy API test console**, not a production workstation |

## Architecture

```
app/
  main.py                  # FastAPI entrypoint, strict CORS_ORIGINS, lifespan, /health
  config.py                # Environment configuration (.env supported)
  db.py                    # SQLite (FTS5) + PostgreSQL schema, safe additive migrations
  security.py              # Backwards-compatible shim re-exporting app.auth.authorization
  models.py                # Pydantic response/request models for documents & videos
  auth/
    role_config.py         # Role enum, Classification enum, explicit ROLE_PERMISSIONS matrix
    permissions.py         # has_permission, has_any_permission, has_all_permissions
    authentication.py      # Multi-role / multi-jurisdiction Principal
    jwt.py                 # RS256 access token issue/verify helpers
    jurisdiction.py        # check_jurisdiction_access
    resource_access.py     # Case, document, evidence, hearing, order & representation checks
    dependencies.py        # require_authenticated_user, require_permission, current_principal
    authorization.py       # Unified authorization facade
  domain/
    case_types.py          # 12 configurable Indian Family Court case types
    hearings.py            # Hearing purposes, order types, evidence categories
  migrations/
    runner.py              # Backup-first SQLite migration runner & integrity verifier
  routers/
    auth.py                # /api/auth/*
    users.py               # /api/users
    cases.py               # /api/cases/* (lifecycle, representation revocation, timeline)
    filing.py              # /api/filing/* (compatible case-types, fees, validate, submit)
    documents.py           # /api/documents/* (ADE extraction, versions, videos, audit)
    evidence.py            # /api/evidence/* (immutable evidence, chain of custody)
    scheduling.py          # /api/scheduling/* (conflicts, adjournments, cause list, reminders)
    orders.py              # /api/orders/* (orders & judgments, sign, seal, publish)
    family.py              # /api/maintenance, /api/custody, /api/visitation, /api/mediation
    tasks.py               # /api/police/directions, /api/custody-tasks, /api/notices, /api/audit/events
    integrations.py        # /api/integrations/*
  services/
    validation.py          # Dynamic scrutiny driven by app.domain.case_types
    fees.py                # Date-versioned placeholder fee schedule engine
    casenumbers.py         # Gap-free transactional case-number allocator
    extraction.py          # Landing AI ADE (Family Court field schema)
    storage.py             # Content-addressed SHA-256 blob store (streaming size limit)
    search.py              # FTS5 / Postgres full-text search with centralized access filter
    seals.py               # HMAC-SHA256 signing & sealing seam (replaceable with PKI/HSM)
    calendar.py            # 6-check conflict detector, cross-court advocate check, cause list
    connectors.py          # Idempotency (user-scoped), retry, circuit breaker, PII redaction
```

## Supported Indian Family Court Case Types

Configured centrally in [app/domain/case_types.py](app/domain/case_types.py) and synced into the `case_types` table:

1. `DIVORCE` — Divorce Petition
2. `MUTUAL_DIVORCE` — Mutual Consent Divorce
3. `JUDICIAL_SEPARATION` — Judicial Separation
4. `RCR` — Restitution of Conjugal Rights
5. `NULLITY` — Annulment / Nullity of Marriage
6. `MAINTENANCE` — Maintenance Petition
7. `CUSTODY` — Child Custody Petition (child-sensitive)
8. `VISITATION` — Child Visitation and Access Rights (child-sensitive)
9. `GUARDIANSHIP` — Guardianship Petition (child-sensitive)
10. `MARITAL_PROPERTY` — Marital Property Dispute
11. `MARITAL_INJUNCTION` — Marital Relationship Injunction
12. `LEGITIMACY` — Legitimacy Declaration (child-sensitive)

Obsolete general-court case types (`CRL.A`, `CRL.P`, `W.P`, `O.S`, `M.A`, `EXEC`) are rejected at scrutiny with `unknown_case_type` and consume **no** case number. Existing historical rows in the database are **never deleted**.

**Important legal distinctions:**
- Availability of specific matrimonial remedies depends on the personal law applicable to the parties.
- Standalone domestic violence proceedings are **not** automatically classified as Family Court proceedings.
- No fabricated limitation periods are enforced (`limitation_days=None`).

## Roles & Centralized Permissions

Supported roles (`app/auth/role_config.py`):
`judge`, `registrar`, `clerk`, `advocate`, `litigant`, `police_officer`, `prison_officer` (disabled by default via `ENABLE_PRISON_ROLE=false`), `public`.

Users may hold **multiple roles** and **multiple jurisdictions** stored in `user_roles` and `user_jurisdictions`. Authorization always evaluates the union of all verified roles and never relies solely on the first role.

Key protections:
- **Never trusts** `X-User-Id`, `X-Role`, `X-Jurisdiction` or other client identity headers.
- Returns **404 (not 403)** when concealing the existence of restricted, sealed, child-sensitive, or cross-jurisdiction records.
- **Advocate representation revocation** (`DELETE /api/cases/{case_id}/advocates/{bar_council_id}`) immediately revokes access to the case and linked documents/evidence.
- **Police officers** can only view directions explicitly assigned to them (`police_assignments`) and submit service/compliance reports; they cannot search all Family Court cases.
- **Mediation confidentiality**: `confidential_notes` are stripped unless the caller holds `mediation:confidential` (e.g., presiding judge).
- **Child-sensitive records** (`CUSTODY`, `VISITATION`, `GUARDIANSHIP`, `LEGITIMACY`, or flagged items) enforce stricter access checks.

## Authentication

- `POST /api/auth/login` — verifies password hash, issues short-lived RS256 Bearer access token, sets `HttpOnly` refresh cookie (`veritas_refresh`).
- `POST /api/auth/refresh` — origin-checked refresh-token rotation with replay/family revocation.
- `POST /api/auth/logout` — revokes refresh token family and presented access token `jti`.
- `GET /api/auth/me` — returns verified `id`, `display_name`, `roles`, `jurisdictions`, `permissions`, `bar_council_id`, `status`, `active`.
- `POST /api/auth/register` — disabled by default (`AUTH_ALLOW_REGISTRATION=false`); when enabled, creates `litigant` accounts only with minimum 12-character password and server-configured jurisdiction.
- `POST /api/auth/provision` — requires server secret in `X-Provisioning-Key`; supports multi-role (`roles`) and multi-jurisdiction (`jurisdictions`); requires unique `bar_council_id` for advocates.
- `POST /api/auth/change-password` — rotates password and revokes active refresh sessions.

## Key API Endpoints

### Existing Compatible Endpoints
- **Documents**: `POST/GET /api/documents`, `POST/GET /api/documents/videos`, `GET /api/documents/search`, `GET /api/documents/{id}`, `POST /api/documents/{id}/versions`, `GET /api/documents/{id}/content`, `GET /api/documents/{id}/text`, `POST /api/documents/{id}/versions/{n}/reextract`, `POST /api/documents/{id}/versions/{n}/sign`, `POST /api/documents/{id}/versions/{n}/seal`, `GET /api/documents/{id}/integrity`, `GET /api/documents/{id}/audit`
- **Filing**: `GET /api/filing/case-types`, `POST /api/filing/fees/calculate`, `POST /api/filing/validate`, `POST /api/filing`, `GET /api/filing/{filing_id}`, `GET /api/filing/cases/{case_id}`, `GET /api/filing`
- **Scheduling**: `GET /api/scheduling/resources`, `POST /api/scheduling/resources/{judges|courtrooms|holidays}`, `GET /api/scheduling/availability`, `POST /api/scheduling/hearings`, `GET /api/scheduling/hearings/{id}`, `POST /api/scheduling/hearings/{id}/adjourn`, `GET /api/scheduling/cause-list`, `POST /api/scheduling/reminders`, `GET /api/scheduling/reminders/due` (now requires `scheduling:write` + jurisdiction scope)
- **Integrations**: `GET /api/integrations`, `POST /api/integrations/{connector}/invoke`, `GET /api/integrations/calls`
- **Users**: `GET /api/users`

### New Family Court Endpoints
- **Cases**: `GET /api/cases`, `GET /api/cases/{case_id}`, `GET /api/cases/{case_id}/parties`, `GET /api/cases/{case_id}/timeline`, `GET /api/cases/{case_id}/evidence`, `GET /api/cases/{case_id}/orders`, `POST/GET /api/cases/{case_id}/applications`, `POST /api/cases/{case_id}/advocates`, `DELETE /api/cases/{case_id}/advocates/{bar_council_id}`, `POST /api/cases/{case_id}/assign`, `POST /api/cases/{case_id}/status`
- **Evidence**: `POST /api/evidence`, `GET /api/evidence/{id}`, `POST /api/evidence/{id}/versions`, `GET /api/evidence/{id}/content`, `GET /api/evidence/{id}/integrity`, `GET /api/evidence/{id}/custody`
- **Orders & Judgments**: `GET /api/orders/types`, `POST/GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/sign`, `POST /api/orders/{id}/seal`, `POST /api/orders/{id}/publish`
- **Family Court Modules**: `GET/POST /api/maintenance`, `GET/POST /api/custody`, `GET/POST /api/visitation`, `GET/POST /api/mediation`
- **Tasks, Notices & Audit**: `GET/POST /api/police/directions`, `POST /api/police/directions/{id}/report`, `GET /api/custody-tasks`, `GET/POST /api/notices`, `GET /api/audit/events`

## Safe Database Migrations

Run a backup-first migration on local SQLite (never resets data):

```bash
DATABASE_URL="" ./.venv/bin/python -m app.migrations.runner
```

This creates a timestamped SQLite online backup in `data/backups/`, applies
non-destructive schema additions, backfills `user_roles` / `user_jurisdictions`,
syncs `permissions` / `role_permissions` / `case_types`, and reports
`PRAGMA integrity_check` and `PRAGMA foreign_key_check`.

## Running & Testing

```bash
./.venv/bin/python seed.py
./.venv/bin/python -m uvicorn app.main:app --reload --port 8020
./.venv/bin/python -m pytest tests/ -q
```

Key environment variables:
- `DATABASE_URL` (optional PostgreSQL; omit for local SQLite)
- `JWT_PRIVATE_KEY`, `JWT_PUBLIC_KEY`, `JWT_ISSUER`, `JWT_AUDIENCE`
- `CORS_ORIGINS` (explicit comma-separated origins; wildcards rejected)
- `AUTH_COOKIE_SECURE`, `AUTH_COOKIE_SAMESITE`
- `AUTH_ALLOW_REGISTRATION`, `AUTH_REGISTRATION_JURISDICTION`
- `AUTH_PROVISIONING_KEY`
- `ENABLE_PRISON_ROLE` (`false` by default)
- `VISION_AGENT_API_KEY` (Landing AI ADE; optional)
- `SEAL_SIGNING_KEY` (HMAC key; replace with PKI/HSM in production)
- `COURT_ID` (default `FAMILY-COURT-01`)
- `VIDEO_DIR`, `MAX_UPLOAD_MB`
