"""Content-addressed blob store.

Files are stored under their SHA-256, not their filename. Three properties
fall out of that for free, all of which this feature needs:

  * tamper evidence -- the path *is* the hash, so a modified byte cannot
    occupy the same slot as the bytes that were signed or sealed,
  * deduplication -- re-filing an identical annexure across cases costs one
    copy, while each case still gets its own version row,
  * safe filenames -- the user's original filename never touches the
    filesystem, so path traversal via upload name is not possible.
"""
import hashlib
import os
import shutil
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from pathlib import Path
from typing import BinaryIO

import app.config as config

if config.CLOUDINARY_URL:
    import cloudinary
    cloudinary.config(
        cloud_name=config.CLOUDINARY_CLOUD_NAME,
        api_key=config.CLOUDINARY_API_KEY,
        api_secret=config.CLOUDINARY_API_SECRET,
    )

# Module-level alias preserved so existing tests monkeypatching `storage.BLOB_DIR` keep working.
BLOB_DIR = config.BLOB_DIR
_CHUNK = 1024 * 1024


class FileTooLargeError(ValueError):
    """Raised when an upload stream exceeds MAX_UPLOAD_MB."""


class StorageError(RuntimeError):
    """The file could not be saved to the document store."""


# ── document store on the Legal RAG machine ──────────────────────────────────
# Documents-page uploads in a format the Legal RAG pipeline reads (PDF and
# scanned images) are kept on the machine that runs the Legal RAG backend
# (backend/data/court_files/) instead of Cloudinary, so that backend can index
# them straight from disk. Everything else (videos, other formats, evidence
# uploads) still goes to Cloudinary. See backend/app/routers/internal.py.
def _rag_file_url(content_hash: str) -> str:
    return f"{config.RAG_BACKEND_URL}/api/internal/files/{content_hash}"


def _push_to_rag(content_hash: str, path: Path) -> None:
    """Send a stored blob to the Legal RAG machine. Raises StorageError."""
    try:
        with path.open("rb") as body:
            request = Request(
                _rag_file_url(content_hash), data=body, method="PUT",
                headers={
                    "X-Internal-Key": config.RAG_INTERNAL_KEY,
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(path.stat().st_size),
                },
            )
            with urlopen(request, timeout=config.RAG_TIMEOUT_S) as response:
                response.read()
    except HTTPError as e:
        raise StorageError(
            f"Document store on the Legal RAG server refused the file (HTTP {e.code}).") from e
    except (URLError, OSError) as e:
        raise StorageError(
            f"Document store on the Legal RAG server is unreachable at {config.RAG_BACKEND_URL}.") from e


def _fetch_from_rag(content_hash: str, path: Path) -> bool:
    """Copy a blob back from the Legal RAG machine. False if it isn't there
    (or the machine can't be reached); raises if the bytes don't match."""
    request = Request(_rag_file_url(content_hash), headers={"X-Internal-Key": config.RAG_INTERNAL_KEY})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".fetch-{uuid.uuid4().hex}"
    try:
        with urlopen(request, timeout=config.RAG_TIMEOUT_S) as response, tmp.open("wb") as target:
            shutil.copyfileobj(response, target)
    except (HTTPError, URLError, OSError):
        tmp.unlink(missing_ok=True)
        return False
    if hash_file(tmp) != content_hash:
        tmp.unlink()
        raise ValueError("Blob from the Legal RAG server failed integrity verification.")
    os.replace(tmp, path)
    return True


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def blob_path(content_hash: str) -> Path:
    """Two-level fan-out so one directory never holds a million entries."""
    return BLOB_DIR / content_hash[:2] / content_hash[2:4] / content_hash


def store_stream(src: BinaryIO, max_bytes: int | None = None,
                 to_rag: bool = False) -> tuple[str, int]:
    """Stream to a unique temp file, enforce size limit while reading, hash, then move.

    to_rag: keep the file on the Legal RAG machine instead of Cloudinary (when
    RAG_BACKEND_URL is set). Raises StorageError if that fails."""
    BLOB_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BLOB_DIR / f".incoming-{uuid.uuid4().hex}"
    limit = max_bytes if max_bytes is not None else config.MAX_UPLOAD_MB * 1024 * 1024
    h = hashlib.sha256()
    size = 0
    try:
        with tmp.open("wb") as out:
            while chunk := src.read(_CHUNK):
                size += len(chunk)
                if limit and size > limit:
                    raise FileTooLargeError(f"File exceeds the {config.MAX_UPLOAD_MB}MB limit.")
                h.update(chunk)
                out.write(chunk)
        digest = h.hexdigest()
        final = blob_path(digest)
        final.parent.mkdir(parents=True, exist_ok=True)
        if final.exists():
            tmp.unlink()
        else:
            shutil.move(str(tmp), str(final))
        if to_rag and config.RAG_BACKEND_URL:
            # Legal RAG documents: stored on the RAG machine, not Cloudinary.
            _push_to_rag(digest, final)
        elif config.CLOUDINARY_URL:
            import cloudinary.uploader
            cloudinary.uploader.upload(
                str(final),
                resource_type="raw",
                public_id=f"court/blobs/{digest}",
                overwrite=True,
                unique_filename=False,
            )
        return digest, size
    finally:
        if tmp.exists():
            tmp.unlink()


def verify(content_hash: str) -> bool:
    """Re-hash a stored blob and compare. Used by the integrity endpoint."""
    path = ensure_local(content_hash)
    return path.exists() and hash_file(path) == content_hash


def ensure_local(content_hash: str) -> Path:
    """Path of a blob on this machine, copying it in first if needed: from the
    Legal RAG machine (Legal RAG documents), else from Cloudinary."""
    path = blob_path(content_hash)
    if path.exists():
        return path
    if config.RAG_BACKEND_URL and _fetch_from_rag(content_hash, path):
        return path
    if not config.CLOUDINARY_URL:
        return path
    import cloudinary.utils
    url, _ = cloudinary.utils.cloudinary_url(
        f"court/blobs/{content_hash}", resource_type="raw", secure=True
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urlopen(url, timeout=60) as response, path.open("wb") as target:
            shutil.copyfileobj(response, target)
    except HTTPError:
        return path
    if hash_file(path) != content_hash:
        path.unlink()
        raise ValueError("Downloaded blob failed integrity verification.")
    return path
