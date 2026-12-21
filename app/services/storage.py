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
import shutil
import uuid
from urllib.error import HTTPError
from urllib.request import urlopen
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


def store_stream(src: BinaryIO, max_bytes: int | None = None) -> tuple[str, int]:
    """Stream to a unique temp file, enforce size limit while reading, hash, then move."""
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
        if config.CLOUDINARY_URL:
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
    path = blob_path(content_hash)
    if path.exists() or not config.CLOUDINARY_URL:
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
