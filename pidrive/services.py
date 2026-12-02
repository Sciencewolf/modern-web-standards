"""Operations that touch both the file system and SQLite: metadata, renames, trashing."""

from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path

from .auth import User
from .db import get_db
from .storage import folder_size, move, now_iso, trash_dir


def _subtree(rel: str) -> tuple[str, tuple]:
    """SQL condition matching a path and everything below it (no LIKE, so '%' and '_' are safe)."""
    prefix = rel + "/"
    return "(path = ? OR substr(path, 1, ?) = ?)", (rel, len(prefix), prefix)


def load_meta(rel: str) -> sqlite3.Row | None:
    return get_db().execute("SELECT * FROM file_meta WHERE path = ?", (rel,)).fetchone()


def record_new_file(rel: str, user: User) -> None:
    """A file was created through the API: (re)start its metadata row."""
    now = now_iso()
    db = get_db()
    db.execute(
        "INSERT OR REPLACE INTO file_meta (path, description, tags, created_by, created_at, updated_at) "
        "VALUES (?, NULL, '[]', ?, ?, ?)",
        (rel, user.username, now, now),
    )
    db.commit()


def touch_meta(rel: str) -> None:
    db = get_db()
    db.execute("UPDATE file_meta SET updated_at = ? WHERE path = ?", (now_iso(), rel))
    db.commit()


def save_meta(rel: str, description: str | None, tags: list[str]) -> None:
    now = now_iso()
    db = get_db()
    db.execute(
        "INSERT INTO file_meta (path, description, tags, created_by, created_at, updated_at) "
        "VALUES (?, ?, ?, NULL, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET description = excluded.description, tags = excluded.tags, "
        "updated_at = excluded.updated_at",
        (rel, description, json.dumps(tags, ensure_ascii=False), now, now),
    )
    db.commit()


def rename(source: Path, target: Path, old_rel: str, new_rel: str) -> None:
    """Move an entry on disk and carry its metadata and shares to the new path."""
    move(source, target)
    db = get_db()
    where, params = _subtree(old_rel)
    offset = len(old_rel) + 1
    for table in ("file_meta", "shares"):
        db.execute(
            f"UPDATE {table} SET path = ? || substr(path, ?) WHERE {where}",
            (new_rel, offset, *params),
        )
    db.commit()


def active_shares(rel: str) -> list[sqlite3.Row]:
    return get_db().execute(
        "SELECT * FROM shares WHERE path = ? AND expires_at > ? ORDER BY created_at",
        (rel, now_iso()),
    ).fetchall()


def move_to_trash(rel: str, path: Path, user: User) -> str:
    """Move a file or folder into DATA_DIR/.trash/{id}; keep its metadata, drop its shares."""
    trash_id = secrets.token_urlsafe(12)
    is_dir = path.is_dir()
    size = folder_size(path) if is_dir else path.stat().st_size
    db = get_db()
    where, params = _subtree(rel)
    meta_rows = [dict(row) for row in db.execute(f"SELECT * FROM file_meta WHERE {where}", params)]

    move(path, trash_dir() / trash_id)
    try:
        db.execute(
            "INSERT INTO trash (id, original_path, name, type, size, deleted_by, deleted_at, meta) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                trash_id, rel, path.name, "folder" if is_dir else "file", size,
                user.username, now_iso(), json.dumps(meta_rows, ensure_ascii=False),
            ),
        )
        db.execute(f"DELETE FROM file_meta WHERE {where}", params)
        db.execute(f"DELETE FROM shares WHERE {where}", params)
        db.commit()
    except Exception:
        db.rollback()
        move(trash_dir() / trash_id, path)
        raise
    return trash_id
