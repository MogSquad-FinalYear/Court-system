"""Database schema, safe migrations, and access helpers.

SQLite (stdlib, FTS5) is the default local database, with PostgreSQL support
retained when DATABASE_URL is configured. Schema evolution is non-destructive
and always preserves valid historical records.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import app.config as config

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);

-- ===================================================================
-- Courts & Case Type Configuration
-- ===================================================================

CREATE TABLE IF NOT EXISTS courts (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    court_type   TEXT NOT NULL DEFAULT 'family_court',
    active       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS case_types (
    case_type               TEXT PRIMARY KEY,
    display_name            TEXT NOT NULL,
    description             TEXT NOT NULL,
    applicable_provisions   TEXT NOT NULL,
    required_party_fields   TEXT NOT NULL,
    required_filing_fields  TEXT NOT NULL,
    required_documents      TEXT NOT NULL,
    optional_documents      TEXT NOT NULL,
    validation_rules        TEXT NOT NULL,
    permitted_filing_roles  TEXT NOT NULL,
    workflow                TEXT NOT NULL,
    privacy_classification  TEXT NOT NULL DEFAULT 'restricted',
    child_sensitive         INTEGER NOT NULL DEFAULT 0,
    mediation_eligible      INTEGER NOT NULL DEFAULT 1,
    jurisdiction_note       TEXT,
    personal_law_note       TEXT,
    limitation_days         INTEGER,
    active                  INTEGER NOT NULL DEFAULT 1
);

-- ===================================================================
-- Document Management
-- ===================================================================

CREATE TABLE IF NOT EXISTS documents (
    id                 TEXT PRIMARY KEY,
    case_id            TEXT,
    case_number        TEXT,
    title              TEXT NOT NULL,
    doc_type           TEXT NOT NULL DEFAULT 'unclassified',
    jurisdiction       TEXT NOT NULL,
    classification     TEXT NOT NULL DEFAULT 'restricted',
    is_child_sensitive INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL,
    created_by         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_case ON documents(case_number);
CREATE INDEX IF NOT EXISTS idx_documents_jurisdiction ON documents(jurisdiction);

CREATE TABLE IF NOT EXISTS document_versions (
    id                TEXT PRIMARY KEY,
    document_id       TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version_no        INTEGER NOT NULL,
    filename          TEXT NOT NULL,
    media_type        TEXT,
    size_bytes        INTEGER NOT NULL,
    content_hash      TEXT NOT NULL,
    uploaded_at       TEXT NOT NULL,
    uploaded_by       TEXT NOT NULL,
    note              TEXT,
    extraction_status TEXT NOT NULL DEFAULT 'pending',
    markdown          TEXT,
    page_count        INTEGER,
    element_count     INTEGER,
    fields_json       TEXT,
    extraction_error  TEXT,
    UNIQUE (document_id, version_no)
);
CREATE INDEX IF NOT EXISTS idx_versions_doc ON document_versions(document_id);
CREATE INDEX IF NOT EXISTS idx_versions_hash ON document_versions(content_hash);

CREATE TABLE IF NOT EXISTS video_documents (
    id                 TEXT PRIMARY KEY,
    case_id            TEXT,
    case_number        TEXT NOT NULL,
    title              TEXT NOT NULL,
    filename           TEXT NOT NULL,
    doc_type           TEXT NOT NULL,
    media_type         TEXT NOT NULL,
    jurisdiction       TEXT NOT NULL,
    classification     TEXT NOT NULL DEFAULT 'restricted',
    is_child_sensitive INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL,
    created_by         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_video_documents_case ON video_documents(case_number);

CREATE TABLE IF NOT EXISTS attestations (
    id           TEXT PRIMARY KEY,
    version_id   TEXT NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    actor_id     TEXT NOT NULL,
    actor_role   TEXT NOT NULL,
    court_id     TEXT,
    seal_number  TEXT,
    content_hash TEXT NOT NULL,
    signature    TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    reason       TEXT
);
CREATE INDEX IF NOT EXISTS idx_attestations_version ON attestations(version_id);

CREATE TABLE IF NOT EXISTS access_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    actor_id     TEXT NOT NULL,
    actor_role   TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    document_id  TEXT,
    action       TEXT NOT NULL,
    allowed      INTEGER NOT NULL,
    detail       TEXT
);
CREATE INDEX IF NOT EXISTS idx_access_doc ON access_log(document_id);

-- ===================================================================
-- Case Initiation, Filing & Family Court Cases
-- ===================================================================

CREATE TABLE IF NOT EXISTS case_number_sequence (
    court_id  TEXT NOT NULL,
    year      INTEGER NOT NULL,
    case_type TEXT NOT NULL,
    last_no   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (court_id, year, case_type)
);

CREATE TABLE IF NOT EXISTS cases (
    id                      TEXT PRIMARY KEY,
    case_number             TEXT NOT NULL UNIQUE,
    case_type               TEXT NOT NULL,
    court_id                TEXT NOT NULL,
    jurisdiction            TEXT NOT NULL,
    title                   TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'filed',
    classification          TEXT NOT NULL DEFAULT 'restricted',
    is_child_sensitive      INTEGER NOT NULL DEFAULT 0,
    personal_law            TEXT,
    filing_details_json     TEXT,
    assigned_judge_id       TEXT,
    assigned_clerk_id       TEXT,
    filed_at                TEXT NOT NULL,
    filed_by                TEXT NOT NULL,
    closed_at               TEXT,
    cause_of_action_date    TEXT,
    filed_by_bar_council_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_cases_juris ON cases(jurisdiction);

CREATE TABLE IF NOT EXISTS parties (
    id                      TEXT PRIMARY KEY,
    case_id                 TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    user_id                 TEXT,
    side                    TEXT NOT NULL,
    name                    TEXT NOT NULL,
    advocate                TEXT,
    advocate_bar_council_id TEXT,
    email                   TEXT,
    phone                   TEXT,
    address_for_service     TEXT,
    in_custody              INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_parties_case ON parties(case_id);

-- Advocate representation authorization with revocation support.
CREATE TABLE IF NOT EXISTS case_advocates (
    id                    TEXT PRIMARY KEY,
    case_id               TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    advocate_user_id      TEXT,
    advocate_name         TEXT NOT NULL,
    bar_council_id        TEXT NOT NULL,
    side                  TEXT NOT NULL DEFAULT 'petitioner',
    representation_status TEXT NOT NULL DEFAULT 'active',
    authorized_by         TEXT NOT NULL,
    authorized_at         TEXT NOT NULL,
    revoked_at            TEXT,
    revoked_by            TEXT,
    note                  TEXT
);
CREATE INDEX IF NOT EXISTS idx_case_advocates_case ON case_advocates(case_id);
CREATE INDEX IF NOT EXISTS idx_case_advocates_bar ON case_advocates(bar_council_id);

CREATE TABLE IF NOT EXISTS filings (
    id                  TEXT PRIMARY KEY,
    case_id             TEXT REFERENCES cases(id) ON DELETE SET NULL,
    case_type           TEXT NOT NULL,
    court_id            TEXT NOT NULL,
    jurisdiction        TEXT NOT NULL,
    title               TEXT NOT NULL,
    status              TEXT NOT NULL,
    fee_amount          REAL,
    fee_currency        TEXT,
    fee_breakdown       TEXT,
    objections          TEXT,
    filing_details_json TEXT,
    submitted_at        TEXT NOT NULL,
    submitted_by        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_filings_case ON filings(case_id);

CREATE TABLE IF NOT EXISTS filing_documents (
    filing_id   TEXT NOT NULL REFERENCES filings(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    role        TEXT NOT NULL,
    PRIMARY KEY (filing_id, document_id)
);

CREATE TABLE IF NOT EXISTS case_applications (
    id           TEXT PRIMARY KEY,
    case_id      TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    app_type     TEXT NOT NULL,
    title        TEXT NOT NULL,
    description  TEXT,
    status       TEXT NOT NULL DEFAULT 'filed',
    payload_json TEXT,
    filed_by     TEXT NOT NULL,
    filed_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_apps_case ON case_applications(case_id);

-- ===================================================================
-- Digital Evidence Management (Immutable, versioned, chain of custody)
-- ===================================================================

CREATE TABLE IF NOT EXISTS evidence (
    id                  TEXT PRIMARY KEY,
    case_id             TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    title               TEXT NOT NULL,
    category            TEXT NOT NULL,
    description         TEXT,
    classification      TEXT NOT NULL DEFAULT 'restricted',
    is_child_sensitive  INTEGER NOT NULL DEFAULT 0,
    verification_status TEXT NOT NULL DEFAULT 'pending',
    admissibility_note  TEXT NOT NULL DEFAULT 'Technical integrity verification does not establish legal admissibility.',
    uploaded_by         TEXT NOT NULL,
    uploaded_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_case ON evidence(case_id);

CREATE TABLE IF NOT EXISTS evidence_versions (
    id           TEXT PRIMARY KEY,
    evidence_id  TEXT NOT NULL REFERENCES evidence(id) ON DELETE CASCADE,
    version_no   INTEGER NOT NULL,
    filename     TEXT NOT NULL,
    media_type   TEXT,
    size_bytes   INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    uploaded_by  TEXT NOT NULL,
    uploaded_at  TEXT NOT NULL,
    note         TEXT,
    UNIQUE (evidence_id, version_no)
);
CREATE INDEX IF NOT EXISTS idx_ev_versions_ev ON evidence_versions(evidence_id);

CREATE TABLE IF NOT EXISTS evidence_chain_of_custody (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_id TEXT NOT NULL REFERENCES evidence(id) ON DELETE CASCADE,
    version_no  INTEGER,
    action      TEXT NOT NULL,
    actor_id    TEXT NOT NULL,
    actor_role  TEXT NOT NULL,
    at          TEXT NOT NULL,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_ev_custody_ev ON evidence_chain_of_custody(evidence_id);

-- ===================================================================
-- Scheduling & Hearings
-- ===================================================================

CREATE TABLE IF NOT EXISTS judges (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    court_id      TEXT NOT NULL,
    sitting_start TEXT NOT NULL DEFAULT '10:30',
    sitting_end   TEXT NOT NULL DEFAULT '16:30',
    active        INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS courtrooms (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    court_id   TEXT NOT NULL,
    capacity   INTEGER NOT NULL DEFAULT 40,
    video_link INTEGER NOT NULL DEFAULT 0,
    active     INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS court_holidays (
    court_id TEXT NOT NULL,
    day      TEXT NOT NULL,
    reason   TEXT,
    PRIMARY KEY (court_id, day)
);

CREATE TABLE IF NOT EXISTS hearings (
    id                     TEXT PRIMARY KEY,
    case_id                TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    judge_id               TEXT NOT NULL REFERENCES judges(id),
    courtroom_id           TEXT NOT NULL REFERENCES courtrooms(id),
    starts_at              TEXT NOT NULL,
    ends_at                TEXT NOT NULL,
    purpose                TEXT,
    status                 TEXT NOT NULL DEFAULT 'scheduled',
    item_no                INTEGER,
    requires_video         INTEGER NOT NULL DEFAULT 0,
    adjourned_to_hearing_id TEXT,
    adjournment_reason     TEXT,
    created_at             TEXT NOT NULL,
    created_by             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hearings_judge ON hearings(judge_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_hearings_room ON hearings(courtroom_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_hearings_case ON hearings(case_id);

CREATE TABLE IF NOT EXISTS reminders (
    id            TEXT PRIMARY KEY,
    hearing_id    TEXT NOT NULL REFERENCES hearings(id) ON DELETE CASCADE,
    party_id      TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    channel       TEXT NOT NULL,
    destination   TEXT NOT NULL,
    scheduled_for TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'queued',
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    UNIQUE (hearing_id, party_id, channel, scheduled_for)
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, scheduled_for);

-- ===================================================================
-- Orders, Judgments & Notices
-- ===================================================================

CREATE TABLE IF NOT EXISTS court_orders (
    id                TEXT PRIMARY KEY,
    case_id           TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    order_type        TEXT NOT NULL,
    title             TEXT NOT NULL,
    body              TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'draft',
    visibility        TEXT NOT NULL DEFAULT 'restricted',
    is_child_sensitive INTEGER NOT NULL DEFAULT 0,
    issuing_judge_id  TEXT NOT NULL,
    document_id       TEXT,
    version_no        INTEGER NOT NULL DEFAULT 1,
    parent_order_id   TEXT,
    signature_status  TEXT NOT NULL DEFAULT 'unsigned',
    signature         TEXT,
    signed_by         TEXT,
    signed_at         TEXT,
    seal_status       TEXT NOT NULL DEFAULT 'unsealed',
    seal_number       TEXT,
    sealed_by         TEXT,
    sealed_at         TEXT,
    created_at        TEXT NOT NULL,
    published_at      TEXT,
    published_by      TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_case ON court_orders(case_id);

CREATE TABLE IF NOT EXISTS notices (
    id           TEXT PRIMARY KEY,
    case_id      TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    party_id     TEXT,
    notice_type  TEXT NOT NULL,
    summary      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'issued',
    issued_by    TEXT NOT NULL,
    issued_at    TEXT NOT NULL,
    due_date     TEXT
);
CREATE INDEX IF NOT EXISTS idx_notices_case ON notices(case_id);

CREATE TABLE IF NOT EXISTS notice_service_records (
    id          TEXT PRIMARY KEY,
    notice_id   TEXT NOT NULL REFERENCES notices(id) ON DELETE CASCADE,
    served_by   TEXT NOT NULL,
    status      TEXT NOT NULL,
    report      TEXT,
    served_at   TEXT NOT NULL
);

-- ===================================================================
-- Family Court Specialized Domains
-- ===================================================================

CREATE TABLE IF NOT EXISTS maintenance_records (
    id                TEXT PRIMARY KEY,
    case_id           TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    record_type       TEXT NOT NULL,
    amount            REAL,
    currency          TEXT NOT NULL DEFAULT 'INR',
    compliance_status TEXT NOT NULL DEFAULT 'pending',
    details_json      TEXT,
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_maintenance_case ON maintenance_records(case_id);

CREATE TABLE IF NOT EXISTS custody_arrangements (
    id                  TEXT PRIMARY KEY,
    case_id             TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    arrangement_type    TEXT NOT NULL,
    primary_caregiver   TEXT,
    status              TEXT NOT NULL DEFAULT 'proposed',
    is_child_sensitive  INTEGER NOT NULL DEFAULT 1,
    details_json        TEXT,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_custody_case ON custody_arrangements(case_id);

CREATE TABLE IF NOT EXISTS visitation_arrangements (
    id                TEXT PRIMARY KEY,
    case_id           TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    schedule_type     TEXT NOT NULL,
    supervised        INTEGER NOT NULL DEFAULT 0,
    video_enabled     INTEGER NOT NULL DEFAULT 0,
    compliance_status TEXT NOT NULL DEFAULT 'active',
    details_json      TEXT,
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_visitation_case ON visitation_arrangements(case_id);

-- Mediation records separate confidential mediator notes from ordinary case data.
CREATE TABLE IF NOT EXISTS mediation_records (
    id                  TEXT PRIMARY KEY,
    case_id             TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    status              TEXT NOT NULL DEFAULT 'referred',
    scheduled_at        TEXT,
    settlement_proposal TEXT,
    outcome             TEXT,
    confidential_notes  TEXT,
    mediator_id         TEXT,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mediation_case ON mediation_records(case_id);

-- ===================================================================
-- Scoped External Officer Assignments (Police & optional Prison)
-- ===================================================================

CREATE TABLE IF NOT EXISTS police_assignments (
    id              TEXT PRIMARY KEY,
    case_id         TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    officer_user_id TEXT NOT NULL,
    direction_type  TEXT NOT NULL,
    instructions    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'assigned',
    report_text     TEXT,
    report_doc_id   TEXT,
    assigned_by     TEXT NOT NULL,
    assigned_at     TEXT NOT NULL,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_police_assign_officer ON police_assignments(officer_user_id);
CREATE INDEX IF NOT EXISTS idx_police_assign_case ON police_assignments(case_id);

CREATE TABLE IF NOT EXISTS custody_assignments (
    id              TEXT PRIMARY KEY,
    case_id         TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    officer_user_id TEXT NOT NULL,
    task_type       TEXT NOT NULL,
    instructions    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'assigned',
    custody_status  TEXT,
    report_text     TEXT,
    assigned_by     TEXT NOT NULL,
    assigned_at     TEXT NOT NULL,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_custody_assign_officer ON custody_assignments(officer_user_id);

-- ===================================================================
-- Integration Hub
-- ===================================================================

CREATE TABLE IF NOT EXISTS connector_calls (
    idempotency_key     TEXT PRIMARY KEY,
    raw_idempotency_key TEXT,
    connector_id        TEXT NOT NULL,
    operation           TEXT NOT NULL,
    request_json        TEXT,
    response_json       TEXT,
    status              TEXT NOT NULL,
    attempts            INTEGER NOT NULL DEFAULT 1,
    called_at           TEXT NOT NULL,
    called_by           TEXT NOT NULL,
    duration_ms         INTEGER,
    owner_user_id       TEXT
);
CREATE INDEX IF NOT EXISTS idx_connector_calls ON connector_calls(connector_id, called_at);

CREATE TABLE IF NOT EXISTS connector_health (
    connector_id      TEXT PRIMARY KEY,
    consecutive_fails INTEGER NOT NULL DEFAULT 0,
    opened_at         TEXT,
    last_checked      TEXT
);

-- ===================================================================
-- Full-Text Search
-- ===================================================================

CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5(
    version_id UNINDEXED,
    document_id UNINDEXED,
    title,
    markdown,
    tokenize = 'porter unicode61'
);

-- ===================================================================
-- Authentication, Multi-Role / Multi-Jurisdiction RBAC & Audit
-- ===================================================================

CREATE TABLE IF NOT EXISTS users (
    id             TEXT PRIMARY KEY,
    password_hash  TEXT NOT NULL,
    display_name   TEXT NOT NULL,
    role           TEXT NOT NULL,
    jurisdiction   TEXT NOT NULL,
    bar_council_id TEXT,
    status         TEXT NOT NULL DEFAULT 'active',
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_roles (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role    TEXT NOT NULL,
    PRIMARY KEY (user_id, role)
);

CREATE TABLE IF NOT EXISTS user_jurisdictions (
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    jurisdiction TEXT NOT NULL,
    PRIMARY KEY (user_id, jurisdiction)
);

CREATE TABLE IF NOT EXISTS permissions (
    name        TEXT PRIMARY KEY,
    description TEXT
);

CREATE TABLE IF NOT EXISTS role_permissions (
    role       TEXT NOT NULL,
    permission TEXT NOT NULL REFERENCES permissions(name) ON DELETE CASCADE,
    PRIMARY KEY (role, permission)
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_hash  TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    family_id   TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    revoked_at  TEXT,
    replaced_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_refresh_user ON refresh_tokens(user_id);

CREATE TABLE IF NOT EXISTS revoked_access_tokens (
    jti        TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS security_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    actor_id     TEXT,
    actor_role   TEXT,
    jurisdiction TEXT,
    action       TEXT NOT NULL,
    result       TEXT NOT NULL,
    request_id   TEXT,
    detail       TEXT
);
"""


def _postgres_schema() -> str:
    schema = re.sub(r"^PRAGMA .*?;\n", "", SCHEMA, flags=re.MULTILINE)
    schema = schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    schema = schema.replace("REAL", "DOUBLE PRECISION")
    schema = schema.replace(
        """CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5(
    version_id UNINDEXED,
    document_id UNINDEXED,
    title,
    markdown,
    tokenize = 'porter unicode61'
);""",
        """CREATE TABLE IF NOT EXISTS document_fts (
    version_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    title TEXT NOT NULL,
    markdown TEXT NOT NULL,
    search_vector tsvector NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_document_fts_search ON document_fts USING GIN(search_vector);""",
    )
    return schema


# Module-level mutable aliases so existing tests patching `db.DB_PATH` / `db.DATABASE_URL` keep working.
DB_PATH = config.DB_PATH
DATABASE_URL = config.DATABASE_URL


def _connect():
    if DATABASE_URL:
        import psycopg
        from psycopg.rows import dict_row
        return psycopg.connect(DATABASE_URL, row_factory=dict_row)
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _add_column_if_missing(conn, table: str, column: str, definition: str, is_pg: bool) -> None:
    if is_pg:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
    else:
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _sync_reference_tables(conn, is_pg: bool) -> None:
    """Populate reference tables idempotently from code configuration."""
    from app.auth.role_config import ALL_PERMISSIONS, ROLE_PERMISSIONS
    from app.domain.case_types import list_case_types

    placeholder = "%s" if is_pg else "?"
    now = datetime.now(timezone.utc).isoformat()

    conn.execute(
        f"INSERT INTO courts (id, name, jurisdiction, court_type, active, created_at) "
        f"VALUES ({placeholder}, {placeholder}, {placeholder}, 'family_court', 1, {placeholder}) "
        f"ON CONFLICT (id) DO NOTHING",
        (config.COURT_ID, config.COURT_NAME, "KA-BLR", now),
    )

    for perm in ALL_PERMISSIONS:
        conn.execute(
            f"INSERT INTO permissions (name, description) VALUES ({placeholder}, {placeholder}) "
            f"ON CONFLICT (name) DO NOTHING",
            (perm, perm),
        )
    for role, perms in ROLE_PERMISSIONS.items():
        for perm in perms:
            conn.execute(
                f"INSERT INTO role_permissions (role, permission) VALUES ({placeholder}, {placeholder}) "
                f"ON CONFLICT (role, permission) DO NOTHING",
                (role.value, perm),
            )

    for ct in list_case_types():
        conn.execute(
            f"""INSERT INTO case_types
                (case_type, display_name, description, applicable_provisions,
                 required_party_fields, required_filing_fields, required_documents,
                 optional_documents, validation_rules, permitted_filing_roles,
                 workflow, privacy_classification, child_sensitive, mediation_eligible,
                 jurisdiction_note, personal_law_note, limitation_days, active)
                VALUES ({', '.join([placeholder] * 18)})
                ON CONFLICT (case_type) DO UPDATE SET
                 display_name = EXCLUDED.display_name,
                 description = EXCLUDED.description,
                 applicable_provisions = EXCLUDED.applicable_provisions,
                 required_party_fields = EXCLUDED.required_party_fields,
                 required_filing_fields = EXCLUDED.required_filing_fields,
                 required_documents = EXCLUDED.required_documents,
                 optional_documents = EXCLUDED.optional_documents,
                 validation_rules = EXCLUDED.validation_rules,
                 permitted_filing_roles = EXCLUDED.permitted_filing_roles,
                 workflow = EXCLUDED.workflow,
                 privacy_classification = EXCLUDED.privacy_classification,
                 child_sensitive = EXCLUDED.child_sensitive,
                 mediation_eligible = EXCLUDED.mediation_eligible,
                 jurisdiction_note = EXCLUDED.jurisdiction_note,
                 personal_law_note = EXCLUDED.personal_law_note,
                 limitation_days = EXCLUDED.limitation_days,
                 active = 1""",
            (
                ct.case_type,
                ct.display_name,
                ct.description,
                json.dumps(list(ct.applicable_provisions)),
                json.dumps(list(ct.required_party_fields)),
                json.dumps(list(ct.required_filing_fields)),
                json.dumps(list(ct.required_documents)),
                json.dumps(list(ct.optional_documents)),
                json.dumps(ct.validation_rules),
                json.dumps(list(ct.permitted_filing_roles)),
                json.dumps(list(ct.workflow)),
                ct.privacy_classification,
                1 if ct.child_sensitive else 0,
                1 if ct.mediation_eligible else 0,
                ct.jurisdiction_restrictions,
                ct.personal_law_note,
                ct.limitation_days,
                1,
            ),
        )

    # Backfill normalized multi-role and multi-jurisdiction rows from legacy columns.
    rows = conn.execute("SELECT id, role, jurisdiction FROM users").fetchall()
    for row in rows:
        uid = row["id"] if isinstance(row, dict) or hasattr(row, "keys") else row[0]
        role = row["role"] if isinstance(row, dict) or hasattr(row, "keys") else row[1]
        jur = row["jurisdiction"] if isinstance(row, dict) or hasattr(row, "keys") else row[2]
        if role:
            conn.execute(
                f"INSERT INTO user_roles (user_id, role) VALUES ({placeholder}, {placeholder}) "
                f"ON CONFLICT (user_id, role) DO NOTHING",
                (uid, role),
            )
        if jur:
            conn.execute(
                f"INSERT INTO user_jurisdictions (user_id, jurisdiction) VALUES ({placeholder}, {placeholder}) "
                f"ON CONFLICT (user_id, jurisdiction) DO NOTHING",
                (uid, jur),
            )


def init_db() -> None:
    is_pg = bool(DATABASE_URL)
    with _connect() as conn:
        if is_pg:
            conn.execute(_postgres_schema())
            existing_user_columns = {
                row["column_name"]
                for row in conn.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = 'users'"
                )
            }
        else:
            conn.executescript(SCHEMA)
            existing_user_columns = {
                r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()
            }

        # Safe additive migrations for pre-existing databases.
        for table, column, definition in (
            ("users", "bar_council_id", "TEXT"),
            ("users", "status", "TEXT NOT NULL DEFAULT 'active'"),
            ("cases", "filed_by_bar_council_id", "TEXT"),
            ("cases", "classification", "TEXT NOT NULL DEFAULT 'restricted'"),
            ("cases", "is_child_sensitive", "INTEGER NOT NULL DEFAULT 0"),
            ("cases", "personal_law", "TEXT"),
            ("cases", "filing_details_json", "TEXT"),
            ("cases", "assigned_judge_id", "TEXT"),
            ("cases", "assigned_clerk_id", "TEXT"),
            ("cases", "closed_at", "TEXT"),
            ("parties", "advocate_bar_council_id", "TEXT"),
            ("parties", "user_id", "TEXT"),
            ("parties", "address_for_service", "TEXT"),
            ("documents", "case_id", "TEXT"),
            ("documents", "is_child_sensitive", "INTEGER NOT NULL DEFAULT 0"),
            ("video_documents", "case_id", "TEXT"),
            ("video_documents", "is_child_sensitive", "INTEGER NOT NULL DEFAULT 0"),
            ("filings", "filing_details_json", "TEXT"),
            ("hearings", "adjourned_to_hearing_id", "TEXT"),
            ("hearings", "adjournment_reason", "TEXT"),
            ("connector_calls", "owner_user_id", "TEXT"),
            ("connector_calls", "raw_idempotency_key", "TEXT"),
        ):
            _add_column_if_missing(conn, table, column, definition, is_pg)

        if "status" not in existing_user_columns and "active" in existing_user_columns:
            conn.execute(
                "UPDATE users SET status = CASE WHEN active = 1 "
                "THEN 'active' ELSE 'inactive' END"
            )

        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_bar_council_id "
            "ON users(bar_council_id) WHERE bar_council_id IS NOT NULL"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_case_id ON documents(case_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_parties_user ON parties(user_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_cases_type ON cases(case_type)"
        )

        _sync_reference_tables(conn, is_pg)

        placeholder = "%s" if is_pg else "?"
        conn.execute(
            f"INSERT INTO schema_migrations (version, description, applied_at) "
            f"VALUES ({placeholder}, {placeholder}, {placeholder}) "
            f"ON CONFLICT (version) DO NOTHING",
            (
                "2026_12_21_001_family_court_refactor",
                "Family Court domain tables, multi-role/jurisdiction RBAC, evidence, orders, notices, mediation, and safe column additions",
                datetime.now(timezone.utc).isoformat(),
            ),
        )

        if is_pg:
            for table in ("access_log", "security_events", "evidence_chain_of_custody"):
                conn.execute(
                    f"""SELECT setval(
                        pg_get_serial_sequence('{table}', 'id'),
                        COALESCE((SELECT MAX(id) FROM {table}), 0) + 1,
                        false
                    )"""
                )


class _CursorAdapter:
    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        if DATABASE_URL:
            sql = sql.replace("?", "%s")
        return self._cur.execute(sql, params)

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()


@contextmanager
def cursor() -> Iterator:
    """Transactional cursor — commits on clean exit, rolls back on error."""
    conn = _connect()
    try:
        cur = _CursorAdapter(conn.cursor())
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query_all(sql: str, params: tuple[Any, ...] = ()) -> list[dict]:
    with cursor() as cur:
        return [dict(r) for r in cur.execute(sql, params).fetchall()]


def query_one(sql: str, params: tuple[Any, ...] = ()) -> dict | None:
    with cursor() as cur:
        row = cur.execute(sql, params).fetchone()
        return dict(row) if row else None


def table_exists(name: str) -> bool:
    if DATABASE_URL:
        return bool(
            query_one(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = current_schema() AND table_name = ?",
                (name,),
            )
        )
    return bool(
        query_one(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        )
    )
