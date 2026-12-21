"""Immutable Digital Evidence Management API for Indian Family Courts.

Original evidence bytes are immutable and content-addressed by SHA-256.
Corrections always create a new version. Technical integrity verification
never asserts legal admissibility or evidentiary weight.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

import app.config as config
from app.auth.authorization import (
    Classification,
    Principal,
    can_access_case,
    can_access_evidence,
    current_principal,
    has_permission,
)
from app.db import cursor, query_all, query_one
from app.domain.hearings import EVIDENCE_CATEGORIES
from app.services import storage

router = APIRouter(prefix="/api/evidence", tags=["Evidence Management"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log_custody(
    evidence_id: str,
    version_no: int | None,
    action: str,
    principal: Principal,
    detail: str | None = None,
) -> None:
    with cursor() as cur:
        cur.execute(
            """INSERT INTO evidence_chain_of_custody
               (evidence_id, version_no, action, actor_id, actor_role, at, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (evidence_id, version_no, action, principal.user_id, principal.role.value, _now(), detail),
        )


def _load_evidence(evidence_id: str, principal: Principal, action: str) -> dict:
    ev = query_one("SELECT * FROM evidence WHERE id = ?", (evidence_id,))
    if not ev:
        raise HTTPException(404, "Unknown evidence id.")
    case = query_one("SELECT * FROM cases WHERE id = ?", (ev["case_id"],))
    if not can_access_evidence(principal, ev, case):
        _log_custody(evidence_id, None, f"{action}:denied", principal, "access denied")
        raise HTTPException(404, "Unknown evidence id.")
    return ev


@router.post("", status_code=201)
def upload_evidence(
    case_id: str = Form(...),
    title: str = Form(...),
    category: str = Form(default="document"),
    description: str | None = Form(default=None),
    classification: str = Form(default=Classification.RESTRICTED.value),
    is_child_sensitive: bool = Form(default=False),
    file: UploadFile = File(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "evidence:upload"):
        raise HTTPException(403, "Permission 'evidence:upload' is required.")
    if category not in EVIDENCE_CATEGORIES:
        raise HTTPException(400, f"Invalid category. Allowed: {list(EVIDENCE_CATEGORIES)}")
    try:
        cls = Classification(classification)
    except ValueError:
        raise HTTPException(400, f"classification must be one of {[c.value for c in Classification]}")
    if cls is Classification.SEALED and not has_permission(principal, "documents:seal"):
        raise HTTPException(403, "Only a judge or registrar may classify evidence as sealed.")

    case = query_one("SELECT * FROM cases WHERE id = ?", (case_id,))
    if not case or not can_access_case(principal, case):
        raise HTTPException(404, "Unknown case id.")

    suffix = Path(file.filename or "").suffix.lower()
    allowed = {*config.ALLOWED_SUFFIXES, ".mp3", ".wav", ".m4a", ".ogg", ".txt", ".json", ".csv"}
    if suffix not in allowed:
        raise HTTPException(400, f"Unsupported evidence file type '{suffix}'.")
    try:
        content_hash, size = storage.store_stream(file.file)
    except storage.FileTooLargeError as exc:
        raise HTTPException(413, str(exc))
    if size == 0:
        raise HTTPException(400, "Evidence file is empty.")

    effective_child = 1 if (is_child_sensitive or case.get("is_child_sensitive")) else 0
    evidence_id = str(uuid.uuid4())
    version_id = str(uuid.uuid4())
    now_iso = _now()
    with cursor() as cur:
        cur.execute(
            """INSERT INTO evidence
               (id, case_id, title, category, description, classification,
                is_child_sensitive, verification_status, uploaded_by, uploaded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (evidence_id, case_id, title, category, description, cls.value,
             effective_child, principal.user_id, now_iso),
        )
        cur.execute(
            """INSERT INTO evidence_versions
               (id, evidence_id, version_no, filename, media_type, size_bytes,
                content_hash, uploaded_by, uploaded_at, note)
               VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, 'initial upload')""",
            (version_id, evidence_id, file.filename, file.content_type, size,
             content_hash, principal.user_id, now_iso),
        )
    _log_custody(evidence_id, 1, "uploaded", principal, f"sha256={content_hash[:12]}")
    return get_evidence(evidence_id, principal=principal)


@router.get("/{evidence_id}")
def get_evidence(
    evidence_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    ev = _load_evidence(evidence_id, principal, "read")
    _log_custody(evidence_id, None, "read", principal)
    return {
        **ev,
        "versions": query_all(
            "SELECT * FROM evidence_versions WHERE evidence_id = ? ORDER BY version_no",
            (evidence_id,),
        ),
    }


@router.post("/{evidence_id}/versions")
def add_evidence_version(
    evidence_id: str,
    note: str | None = Form(default=None),
    file: UploadFile = File(...),
    principal: Principal = Depends(current_principal),
) -> dict:
    """Create a new immutable version; original evidence version is never overwritten."""
    ev = _load_evidence(evidence_id, principal, "add_version")
    if not has_permission(principal, "evidence:upload"):
        raise HTTPException(403, "Permission 'evidence:upload' is required.")
    try:
        content_hash, size = storage.store_stream(file.file)
    except storage.FileTooLargeError as exc:
        raise HTTPException(413, str(exc))
    if size == 0:
        raise HTTPException(400, "Evidence file is empty.")
    latest = query_one(
        "SELECT * FROM evidence_versions WHERE evidence_id = ? ORDER BY version_no DESC LIMIT 1",
        (evidence_id,),
    )
    if latest and latest["content_hash"] == content_hash:
        raise HTTPException(409, "Identical content hash to latest version.")
    next_no = (latest["version_no"] + 1) if latest else 1
    with cursor() as cur:
        cur.execute(
            """INSERT INTO evidence_versions
               (id, evidence_id, version_no, filename, media_type, size_bytes,
                content_hash, uploaded_by, uploaded_at, note)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (str(uuid.uuid4()), evidence_id, next_no, file.filename, file.content_type,
             size, content_hash, principal.user_id, _now(), note),
        )
    _log_custody(evidence_id, next_no, "version_added", principal, f"sha256={content_hash[:12]}")
    return get_evidence(evidence_id, principal=principal)


@router.get("/{evidence_id}/content")
def download_evidence(
    evidence_id: str,
    version: int | None = Query(default=None),
    principal: Principal = Depends(current_principal),
):
    _load_evidence(evidence_id, principal, "download")
    row = (
        query_one(
            "SELECT * FROM evidence_versions WHERE evidence_id = ? AND version_no = ?",
            (evidence_id, version),
        )
        if version is not None
        else query_one(
            "SELECT * FROM evidence_versions WHERE evidence_id = ? ORDER BY version_no DESC LIMIT 1",
            (evidence_id,),
        )
    )
    if not row:
        raise HTTPException(404, "Unknown evidence version.")
    path = storage.ensure_local(row["content_hash"])
    if not path.exists():
        raise HTTPException(410, "Stored evidence bytes are missing.")
    _log_custody(evidence_id, row["version_no"], "downloaded", principal)
    return FileResponse(path, media_type=row["media_type"] or "application/octet-stream", filename=row["filename"])


@router.get("/{evidence_id}/integrity")
def verify_evidence_integrity(
    evidence_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    ev = _load_evidence(evidence_id, principal, "verify_integrity")
    versions = query_all(
        "SELECT version_no, content_hash FROM evidence_versions WHERE evidence_id = ? ORDER BY version_no",
        (evidence_id,),
    )
    checks = [
        {"version_no": v["version_no"], "content_hash": v["content_hash"], "bytes_match_hash": storage.verify(v["content_hash"])}
        for v in versions
    ]
    intact = all(c["bytes_match_hash"] for c in checks)
    _log_custody(evidence_id, None, "integrity_verified", principal, f"intact={intact}")
    return {
        "evidence_id": evidence_id,
        "intact": intact,
        "versions": checks,
        "admissibility_note": ev["admissibility_note"],
    }


@router.get("/{evidence_id}/custody")
def custody_history(
    evidence_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    _load_evidence(evidence_id, principal, "custody_read")
    if not has_permission(principal, "evidence:review") and not has_permission(principal, "audit:read"):
        raise HTTPException(403, "Permission 'evidence:review' is required.")
    return {
        "evidence_id": evidence_id,
        "history": query_all(
            "SELECT version_no, action, actor_id, actor_role, at, detail "
            "FROM evidence_chain_of_custody WHERE evidence_id = ? ORDER BY id DESC",
            (evidence_id,),
        ),
    }
