"""Backup-first SQLite migration runner for the Indian Family Court backend.

Usage:
    ./.venv/bin/python -m app.migrations.runner
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import app.config as config
import app.db as db


def backup_sqlite_db(db_path: Path | None = None, backup_dir: Path | None = None) -> Path | None:
    """Create a consistent SQLite backup before running schema migrations."""
    target = Path(db_path or db.DB_PATH)
    if not target.exists():
        return None
    out_dir = Path(backup_dir or config.DB_BACKUP_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = out_dir / f"{target.stem}.bak-{stamp}{target.suffix}"
    # Use SQLite's online backup API for consistency even if WAL has frames.
    src = sqlite3.connect(target)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup_path


def verify_sqlite_integrity(db_path: Path | None = None) -> dict:
    target = Path(db_path or db.DB_PATH)
    conn = sqlite3.connect(target)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            ).fetchall()
        ]
        migrations = []
        if "schema_migrations" in tables:
            migrations = [
                {"version": r[0], "description": r[1], "applied_at": r[2]}
                for r in conn.execute(
                    "SELECT version, description, applied_at FROM schema_migrations ORDER BY applied_at"
                ).fetchall()
            ]
        return {
            "integrity": integrity,
            "foreign_key_issues": [list(r) for r in fk_issues],
            "table_count": len(tables),
            "migrations": migrations,
        }
    finally:
        conn.close()


def run_migrations(backup: bool = True) -> dict:
    backup_path = None
    if backup and not db.DATABASE_URL:
        backup_path = backup_sqlite_db()
    db.init_db()
    result = {"backup_path": str(backup_path) if backup_path else None}
    if not db.DATABASE_URL:
        result["verification"] = verify_sqlite_integrity()
    return result


def restore_backup(backup_path: Path, db_path: Path | None = None) -> None:
    """Rollback helper: replace the SQLite file with a previously saved backup."""
    target = Path(db_path or db.DB_PATH)
    if not backup_path.exists():
        raise FileNotFoundError(f"Backup not found: {backup_path}")
    shutil.copy2(backup_path, target)


if __name__ == "__main__":
    import json

    print(json.dumps(run_migrations(backup=True), indent=2))
