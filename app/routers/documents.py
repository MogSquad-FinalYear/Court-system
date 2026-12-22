"""Document Management API with centralized access control and Landing AI ADE."""
from __future__ import annotations

import json
import logging
import mimetypes
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from fastapi import (
    APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile,
)
from fastapi.responses import FileResponse

import app.config as config
from app.auth.authorization import (
    Classification,
    Principal,
    Role,
    can_access_document,
    check_jurisdiction_access,
    current_principal,
    has_permission,
)
from app.db import cursor, query_all, query_one
from app.models import (
    AttestationOut,
    DocumentDetail,
    DocumentSummary,
    SearchHit,
    VersionOut,
    VideoDocumentCreate,
    VideoDocumentOut,
)
from app.services import extraction, search, seals, storage

router = APIRouter(prefix="/api/documents", tags=["Document Management"])
log = logging.getLogger(__name__)

# What the Legal RAG pipeline can read (rag/pipeline/ocr_extractor.py):
# PDFs and scanned images. Other uploads are stored but not indexed.
RAG_FORMATS = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}

# Module-level alias preserved so existing tests monkeypatching `documents.VIDEO_DIR` work.
VIDEO_DIR = config.VIDEO_DIR


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _audit(
    principal: Principal,
    document_id: str | None,
    action: str,
    allowed: bool,
    detail: str | None = None,
) -> None:
    with cursor() as cur:
        cur.execute(
            """INSERT INTO access_log
               (at, actor_id, actor_role, jurisdiction, document_id, action, allowed, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _now(),
                principal.user_id,
                ",".join(r.value for r in principal.roles),
                ",".join(principal.jurisdictions),
                document_id,
                action,
                1 if allowed else 0,
                detail,
            ),
        )


def _deny(
    principal: Principal,
    document_id: str | None,
    action: str,
    message: str,
) -> None:
    _audit(principal, document_id, action, False, message)
    raise HTTPException(403, message)


def _load_document(document_id: str) -> dict:
    doc = query_one("SELECT * FROM documents WHERE id = ?", (document_id,))
    if not doc:
        raise HTTPException(404, "Unknown document id.")
    return doc


def _require_read(principal: Principal, doc: dict, action: str) -> None:
    allowed = can_access_document(principal, doc)
    _audit(
        principal,
        doc["id"],
        action,
        allowed,
        None if allowed else f"roles={[r.value for r in principal.roles]}",
    )
    if not allowed:
        # 404, not 403: concealing existence of restricted/sealed records.
        raise HTTPException(404, "Unknown document id.")


def _latest_version(document_id: str) -> dict | None:
    return query_one(
        "SELECT * FROM document_versions WHERE document_id = ? ORDER BY version_no DESC LIMIT 1",
        (document_id,),
    )


def _version_out(v: dict) -> VersionOut:
    return VersionOut(
        version_id=v["id"],
        version_no=v["version_no"],
        filename=v["filename"],
        media_type=v["media_type"],
        size_bytes=v["size_bytes"],
        content_hash=v["content_hash"],
        uploaded_at=v["uploaded_at"],
        uploaded_by=v["uploaded_by"],
        note=v["note"],
        extraction_status=v["extraction_status"],
        page_count=v["page_count"],
        element_count=v["element_count"],
        fields=json.loads(v["fields_json"]) if v["fields_json"] else None,
        extraction_error=v["extraction_error"],
        attestations=[
            AttestationOut(**a) for a in seals.for_version(v["id"], v["content_hash"])
        ],
    )


def _ingest(upload: UploadFile) -> tuple[str, int]:
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in config.ALLOWED_SUFFIXES:
        raise HTTPException(
            400, f"Unsupported file type '{suffix}'. Allowed: {sorted(config.ALLOWED_SUFFIXES)}"
        )
    try:
        # Formats the Legal RAG pipeline reads are kept on the RAG machine
        # (and indexed if they carry a case number); the rest go to Cloudinary.
        content_hash, size = storage.store_stream(upload.file, to_rag=suffix in RAG_FORMATS)
    except storage.FileTooLargeError as exc:
        raise HTTPException(413, str(exc))
    except storage.StorageError as e:
        raise HTTPException(503, f"The file could not be saved: {e}")
    if size == 0:
        raise HTTPException(400, "Uploaded file is empty.")
    return content_hash, size


def _run_extraction(
    version_id: str,
    document_id: str,
    title: str,
    content_hash: str,
    filename: str,
) -> extraction.ExtractionOutcome:
    if Path(filename).suffix.lower() in config.VIDEO_SUFFIXES:
        outcome = extraction.ExtractionOutcome(
            status="skipped", error="Video files are stored without text extraction."
        )
    else:
        outcome = extraction.extract_document(storage.ensure_local(content_hash))
    with cursor() as cur:
        cur.execute(
            """UPDATE document_versions
               SET extraction_status = ?, markdown = ?, page_count = ?,
                   element_count = ?, fields_json = ?, extraction_error = ?
               WHERE id = ?""",
            (
                outcome.status,
                outcome.markdown,
                outcome.page_count,
                outcome.element_count,
                outcome.fields_json,
                outcome.error,
                version_id,
            ),
        )
    if outcome.markdown:
        search.index_version(version_id, document_id, title, outcome.markdown)
    return outcome


def _request_rag_index(document_id: str, version_id: str) -> None:
    """Ask the Legal RAG backend to index this version, straight from the copy
    of the file stored on its machine (see services/storage.py). Runs after
    the upload response is sent. Only for documents whose case number belongs
    to an existing case and whose file the pipeline can read. Never raises:
    the upload itself has already succeeded."""
    if not config.RAG_BACKEND_URL:
        return
    try:
        doc = query_one("SELECT * FROM documents WHERE id = ?", (document_id,))
        ver = query_one("SELECT * FROM document_versions WHERE id = ?", (version_id,))
        if not doc or not ver or not (doc["case_number"] or "").strip():
            return
        if Path(ver["filename"] or "").suffix.lower() not in RAG_FORMATS:
            return
        case = query_one("SELECT id, case_number, title FROM cases WHERE case_number = ?",
                         (doc["case_number"],))
        if not case:
            return
        body = json.dumps({
            "document_id": document_id,
            "version_no": ver["version_no"],
            "content_hash": ver["content_hash"],
            "filename": ver["filename"],
            "title": doc["title"],
            "doc_type": doc["doc_type"],
            "classification": doc["classification"],
            "jurisdiction": doc["jurisdiction"],
            "case_id": case["id"],
            "case_number": case["case_number"],
            "case_title": case["title"],
        }).encode()
        request = Request(
            f"{config.RAG_BACKEND_URL}/api/internal/index", data=body, method="POST",
            headers={"X-Internal-Key": config.RAG_INTERNAL_KEY, "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=30) as response:
            response.read()
    except Exception:
        log.exception("Could not request Legal RAG indexing for document %s", document_id)


@router.post("", response_model=DocumentDetail, status_code=201)
def create_document(
    file: UploadFile = File(...),
    title: str = Form(...),
    jurisdiction: str = Form(...),
    case_number: str | None = Form(default=None),
    doc_type: str = Form(default="unclassified"),
    classification: str = Form(default=Classification.RESTRICTED.value),
    is_child_sensitive: bool = Form(default=False),
    note: str | None = Form(default=None),
    principal: Principal = Depends(current_principal),
    background_tasks: BackgroundTasks = None,
) -> DocumentDetail:
    """Upload a new document (version 1) and extract its text."""
    if not has_permission(principal, "documents:upload"):
        _deny(principal, None, "create", "Permission 'documents:upload' is required.")
    try:
        cls = Classification(classification)
    except ValueError:
        raise HTTPException(
            400, f"classification must be one of {[c.value for c in Classification]}"
        )
    if cls is Classification.SEALED and not has_permission(principal, "documents:seal"):
        _deny(principal, None, "create", "Only authorized judicial officers or registrars may create sealed documents.")

    # Scope always derives from verified principal, never from untrusted form input.
    effective_jurisdiction = (
        jurisdiction
        if check_jurisdiction_access(principal, jurisdiction) and principal.has_cross_jurisdiction
        else principal.jurisdiction
    )
    case_id: str | None = None
    if case_number:
        linked = query_one("SELECT * FROM cases WHERE case_number = ?", (case_number,))
        if linked:
            case_id = linked["id"]
            if linked.get("is_child_sensitive"):
                is_child_sensitive = True

    content_hash, size = _ingest(file)
    document_id = str(uuid.uuid4())
    version_id = str(uuid.uuid4())
    now = _now()

    with cursor() as cur:
        cur.execute(
            """INSERT INTO documents
               (id, case_id, case_number, title, doc_type, jurisdiction, classification,
                is_child_sensitive, created_at, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                document_id,
                case_id,
                case_number,
                title,
                doc_type,
                effective_jurisdiction,
                cls.value,
                1 if is_child_sensitive else 0,
                now,
                principal.user_id,
            ),
        )
        cur.execute(
            """INSERT INTO document_versions
               (id, document_id, version_no, filename, media_type, size_bytes,
                content_hash, uploaded_at, uploaded_by, note, extraction_status)
               VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
            (
                version_id,
                document_id,
                file.filename,
                file.content_type,
                size,
                content_hash,
                now,
                principal.user_id,
                note,
            ),
        )

    _run_extraction(version_id, document_id, title, content_hash, file.filename or "")
    _audit(principal, document_id, "create", True, f"v1 {content_hash[:12]}")
    background_tasks.add_task(_request_rag_index, document_id, version_id)
    return get_document(document_id, principal=principal)


@router.post("/{document_id}/versions", response_model=DocumentDetail)
def add_version(
    document_id: str,
    file: UploadFile = File(...),
    note: str | None = Form(default=None),
    principal: Principal = Depends(current_principal),
    background_tasks: BackgroundTasks = None,
) -> DocumentDetail:
    """Supersede a document with a new immutable version."""
    doc = _load_document(document_id)
    _require_read(principal, doc, "add_version")
    if not has_permission(principal, "documents:upload"):
        _deny(principal, document_id, "add_version", "Permission 'documents:upload' is required.")

    content_hash, size = _ingest(file)
    latest = _latest_version(document_id)
    next_no = (latest["version_no"] + 1) if latest else 1
    if latest and latest["content_hash"] == content_hash:
        raise HTTPException(
            409,
            f"Identical to version {latest['version_no']} (same content hash); nothing to supersede.",
        )

    version_id = str(uuid.uuid4())
    with cursor() as cur:
        cur.execute(
            """INSERT INTO document_versions
               (id, document_id, version_no, filename, media_type, size_bytes,
                content_hash, uploaded_at, uploaded_by, note, extraction_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
            (
                version_id,
                document_id,
                next_no,
                file.filename,
                file.content_type,
                size,
                content_hash,
                _now(),
                principal.user_id,
                note,
            ),
        )
    _run_extraction(version_id, document_id, doc["title"], content_hash, file.filename or "")
    _audit(principal, document_id, "add_version", True, f"v{next_no}")
    background_tasks.add_task(_request_rag_index, document_id, version_id)
    return get_document(document_id, principal=principal)


@router.get("", response_model=list[DocumentSummary])
def list_documents(
    case_number: str | None = Query(default=None),
    doc_type: str | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    principal: Principal = Depends(current_principal),
) -> list[DocumentSummary]:
    clauses, params = [], []
    if case_number:
        clauses.append("d.case_number = ?")
        params.append(case_number)
    if doc_type:
        clauses.append("d.doc_type = ?")
        params.append(doc_type)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    rows = query_all(
        f"""SELECT d.*,
                   (SELECT COUNT(*) FROM document_versions v WHERE v.document_id = d.id)
                       AS version_count,
                   (SELECT MAX(v.uploaded_at) FROM document_versions v
                        WHERE v.document_id = d.id) AS last_updated
            FROM documents d {where}
            ORDER BY d.created_at DESC LIMIT ?""",
        (*params, limit * 4),
    )
    visible = [r for r in rows if can_access_document(principal, r)][:limit]
    return [
        DocumentSummary(
            document_id=r["id"],
            title=r["title"],
            case_number=r["case_number"],
            doc_type=r["doc_type"],
            jurisdiction=r["jurisdiction"],
            classification=r["classification"],
            created_at=r["created_at"],
            created_by=r["created_by"],
            version_count=r["version_count"],
            last_updated=r["last_updated"],
        )
        for r in visible
    ]


@router.post("/videos", response_model=VideoDocumentOut, status_code=201)
def create_video_document(
    body: VideoDocumentCreate,
    principal: Principal = Depends(current_principal),
) -> VideoDocumentOut:
    """Record metadata for a video already stored under its case-number folder."""
    if not has_permission(principal, "documents:upload"):
        _deny(principal, None, "create_video", "Permission 'documents:upload' is required.")

    filename = Path(body.filename)
    suffix = filename.suffix.lower()
    if filename.name != body.filename or suffix not in config.VIDEO_SUFFIXES:
        raise HTTPException(400, "filename must be a supported video file name.")

    root = VIDEO_DIR.resolve()
    video_path = (root / body.case_number / body.filename).resolve()
    if not video_path.is_relative_to(root):
        raise HTTPException(
            400, "case_number and filename must identify a file under the video directory."
        )
    if not video_path.is_file():
        raise HTTPException(404, "Stored video file was not found.")

    linked = query_one("SELECT id, is_child_sensitive FROM cases WHERE case_number = ?", (body.case_number,))
    case_id = linked["id"] if linked else None
    is_child_sensitive = 1 if (linked and linked.get("is_child_sensitive")) else 0

    media_type = mimetypes.guess_type(body.filename)[0] or "application/octet-stream"
    video_document_id = str(uuid.uuid4())
    created_at = _now()
    with cursor() as cur:
        cur.execute(
            """INSERT INTO video_documents
               (id, case_id, case_number, title, filename, doc_type, media_type,
                jurisdiction, classification, is_child_sensitive, created_at, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                video_document_id,
                case_id,
                body.case_number,
                body.title,
                body.filename,
                body.doc_type,
                media_type,
                principal.jurisdiction,
                Classification.RESTRICTED.value,
                is_child_sensitive,
                created_at,
                principal.user_id,
            ),
        )
    _audit(principal, video_document_id, "create_video", True, body.filename)
    return VideoDocumentOut(
        video_document_id=video_document_id,
        case_number=body.case_number,
        title=body.title,
        filename=body.filename,
        doc_type=body.doc_type,
        media_type=media_type,
        jurisdiction=principal.jurisdiction,
        classification=Classification.RESTRICTED.value,
        created_at=created_at,
        created_by=principal.user_id,
    )


@router.get("/videos", response_model=list[VideoDocumentOut])
def list_video_documents(
    limit: int = Query(default=50, le=200),
    principal: Principal = Depends(current_principal),
) -> list[VideoDocumentOut]:
    rows = query_all("SELECT * FROM video_documents ORDER BY created_at DESC LIMIT ?", (limit * 4,))
    visible = [row for row in rows if can_access_document(principal, row)][:limit]
    return [
        VideoDocumentOut(
            video_document_id=row["id"],
            case_number=row["case_number"],
            title=row["title"],
            filename=row["filename"],
            doc_type=row["doc_type"],
            media_type=row["media_type"],
            jurisdiction=row["jurisdiction"],
            classification=row["classification"],
            created_at=row["created_at"],
            created_by=row["created_by"],
        )
        for row in visible
    ]


@router.get("/search", response_model=list[SearchHit])
def search_documents(
    q: str = Query(..., min_length=2, description="Full-text query over extracted document text"),
    limit: int = Query(default=25, le=100),
    principal: Principal = Depends(current_principal),
) -> list[SearchHit]:
    hits = search.search(principal, q, limit)
    _audit(principal, None, "search", True, f"q_len={len(q)} hits={len(hits)}")
    return [SearchHit(**h) for h in hits]


@router.get("/{document_id}", response_model=DocumentDetail)
def get_document(
    document_id: str,
    principal: Principal = Depends(current_principal),
) -> DocumentDetail:
    doc = _load_document(document_id)
    _require_read(principal, doc, "read")
    versions = query_all(
        "SELECT * FROM document_versions WHERE document_id = ? ORDER BY version_no",
        (document_id,),
    )
    return DocumentDetail(
        document_id=doc["id"],
        title=doc["title"],
        case_number=doc["case_number"],
        doc_type=doc["doc_type"],
        jurisdiction=doc["jurisdiction"],
        classification=doc["classification"],
        created_at=doc["created_at"],
        created_by=doc["created_by"],
        versions=[_version_out(v) for v in versions],
    )


@router.get("/{document_id}/content")
def download(
    document_id: str,
    version: int | None = Query(default=None, description="Defaults to the latest version"),
    principal: Principal = Depends(current_principal),
):
    doc = _load_document(document_id)
    _require_read(principal, doc, "download")
    if not has_permission(principal, "documents:download"):
        _deny(principal, document_id, "download", "Permission 'documents:download' is required.")
    row = (
        query_one(
            "SELECT * FROM document_versions WHERE document_id = ? AND version_no = ?",
            (document_id, version),
        )
        if version is not None
        else _latest_version(document_id)
    )
    if not row:
        raise HTTPException(404, "Unknown version.")
    path = storage.ensure_local(row["content_hash"])
    if not path.exists():
        raise HTTPException(410, "Stored content is missing from the blob store.")
    return FileResponse(
        path,
        media_type=row["media_type"] or "application/octet-stream",
        filename=row["filename"],
    )


@router.get("/{document_id}/text")
def get_text(
    document_id: str,
    version: int | None = Query(default=None),
    principal: Principal = Depends(current_principal),
) -> dict:
    doc = _load_document(document_id)
    _require_read(principal, doc, "read_text")
    row = (
        query_one(
            "SELECT * FROM document_versions WHERE document_id = ? AND version_no = ?",
            (document_id, version),
        )
        if version is not None
        else _latest_version(document_id)
    )
    if not row:
        raise HTTPException(404, "Unknown version.")
    return {
        "document_id": document_id,
        "version_no": row["version_no"],
        "extraction_status": row["extraction_status"],
        "markdown": row["markdown"],
        "fields": json.loads(row["fields_json"]) if row["fields_json"] else None,
        "extraction_error": row["extraction_error"],
    }


@router.post("/{document_id}/versions/{version_no}/reextract", response_model=VersionOut)
def reextract(
    document_id: str,
    version_no: int,
    principal: Principal = Depends(current_principal),
) -> VersionOut:
    doc = _load_document(document_id)
    _require_read(principal, doc, "reextract")
    if not has_permission(principal, "documents:upload"):
        _deny(principal, document_id, "reextract", "Permission 'documents:upload' is required.")
    row = query_one(
        "SELECT * FROM document_versions WHERE document_id = ? AND version_no = ?",
        (document_id, version_no),
    )
    if not row:
        raise HTTPException(404, "Unknown version.")
    if Path(row["filename"]).suffix.lower() in config.VIDEO_SUFFIXES:
        raise HTTPException(400, "Video files do not support text extraction.")
    if not extraction.is_configured():
        raise HTTPException(503, "VISION_AGENT_API_KEY is not configured on this server.")

    _run_extraction(row["id"], document_id, doc["title"], row["content_hash"], row["filename"])
    refreshed = query_one("SELECT * FROM document_versions WHERE id = ?", (row["id"],))
    return _version_out(refreshed)


@router.post("/{document_id}/versions/{version_no}/sign", response_model=AttestationOut)
def sign_version(
    document_id: str,
    version_no: int,
    reason: str | None = Form(default=None),
    principal: Principal = Depends(current_principal),
) -> AttestationOut:
    """Attest a version with HMAC-SHA256 (tamper evidence; not PKI e-signature)."""
    doc = _load_document(document_id)
    _require_read(principal, doc, "sign")
    if not has_permission(principal, "documents:sign"):
        _deny(principal, document_id, "sign", "Permission 'documents:sign' is required.")
    row = query_one(
        "SELECT * FROM document_versions WHERE document_id = ? AND version_no = ?",
        (document_id, version_no),
    )
    if not row:
        raise HTTPException(404, "Unknown version.")

    rec = seals.attest(
        version_id=row["id"],
        content_hash=row["content_hash"],
        kind="signature",
        actor_id=principal.user_id,
        actor_role=principal.role.value,
        reason=reason,
    )
    _audit(principal, document_id, "sign", True, f"v{version_no}")
    return AttestationOut(**seals.verify_attestation(rec, row["content_hash"]))


@router.post("/{document_id}/versions/{version_no}/seal", response_model=AttestationOut)
def seal_version(
    document_id: str,
    version_no: int,
    reason: str | None = Form(default=None),
    principal: Principal = Depends(current_principal),
) -> AttestationOut:
    """Apply the court seal (HMAC-SHA256; not PKI)."""
    doc = _load_document(document_id)
    _require_read(principal, doc, "seal")
    if not has_permission(principal, "documents:seal"):
        _deny(principal, document_id, "seal", "Permission 'documents:seal' is required.")
    row = query_one(
        "SELECT * FROM document_versions WHERE document_id = ? AND version_no = ?",
        (document_id, version_no),
    )
    if not row:
        raise HTTPException(404, "Unknown version.")

    rec = seals.attest(
        version_id=row["id"],
        content_hash=row["content_hash"],
        kind="seal",
        actor_id=principal.user_id,
        actor_role=principal.role.value,
        reason=reason,
    )
    _audit(principal, document_id, "seal", True, f"v{version_no} seal={rec['seal_number']}")
    return AttestationOut(**seals.verify_attestation(rec, row["content_hash"]))


@router.get("/{document_id}/integrity")
def integrity(
    document_id: str,
    principal: Principal = Depends(current_principal),
) -> dict:
    doc = _load_document(document_id)
    _require_read(principal, doc, "integrity")
    versions = query_all(
        "SELECT * FROM document_versions WHERE document_id = ? ORDER BY version_no",
        (document_id,),
    )
    report = []
    for v in versions:
        bytes_ok = storage.verify(v["content_hash"])
        attestations = seals.for_version(v["id"], v["content_hash"], blob_verified=bytes_ok)
        report.append({
            "version_no": v["version_no"],
            "content_hash": v["content_hash"],
            "blob_present": storage.ensure_local(v["content_hash"]).exists(),
            "bytes_match_hash": bytes_ok,
            "attestations": [
                {
                    "kind": a["kind"],
                    "actor_id": a["actor_id"],
                    "seal_number": a["seal_number"],
                    "valid": a["valid"],
                    "signature_valid": a["signature_valid"],
                    "covers_current_content": a["covers_current_content"],
                    "blob_verified": a["blob_verified"],
                }
                for a in attestations
            ],
        })
    return {
        "document_id": document_id,
        "intact": all(v["bytes_match_hash"] for v in report),
        "signature_scheme_note": "HMAC-SHA256 tamper evidence only (not legally verifiable PKI e-signature).",
        "versions": report,
    }


@router.get("/{document_id}/audit")
def audit_trail(
    document_id: str,
    limit: int = Query(default=100, le=500),
    principal: Principal = Depends(current_principal),
) -> dict:
    doc = _load_document(document_id)
    _require_read(principal, doc, "audit")
    if not has_permission(principal, "documents:audit"):
        _deny(principal, document_id, "audit", "Permission 'documents:audit' is required.")
    return {
        "document_id": document_id,
        "entries": query_all(
            "SELECT at, actor_id, actor_role, jurisdiction, action, allowed, detail "
            "FROM access_log WHERE document_id = ? ORDER BY id DESC LIMIT ?",
            (document_id, limit),
        ),
    }
