"""/trash and /trash/{id}: list, empty, restore (POST) and delete permanently."""

from __future__ import annotations

import json
import shutil
import sqlite3

from flask import Blueprint, request

from ..auth import User, require_owner
from ..db import get_db
from ..hal import file_doc, folder_doc
from ..httputil import CURIES, page_links, paging, prepare, represent
from ..problems import ApiProblem
from ..storage import file_href, folder_href, move, resolve, trash_dir

bp = Blueprint("trash", __name__)


def _entry_href(trash_id: str) -> str:
    return f"/trash/{trash_id}"


def trash_doc(row: sqlite3.Row) -> dict:
    original = row["original_path"]
    return {
        "id": row["id"],
        "name": row["name"],
        "originalPath": original,
        "type": row["type"],
        "size": row["size"],
        "deletedBy": row["deleted_by"],
        "deletedAt": row["deleted_at"],
        "_links": {
            "self": {"href": _entry_href(row["id"])},
            "collection": {"href": "/trash"},
            "up": {"href": "/trash"},
            "edit": {"href": _entry_href(row["id"]), "title": "DELETE removes it permanently"},
            "pd:restore": {"href": _entry_href(row["id"]), "title": "POST (no body) restores it to its original path"},
        },
    }


def _load(trash_id: str) -> sqlite3.Row:
    row = get_db().execute("SELECT * FROM trash WHERE id = ?", (trash_id,)).fetchone()
    if row is None:
        raise ApiProblem(404, "No such trash entry.")
    return row


def _remove_from_disk(trash_id: str) -> None:
    path = trash_dir() / trash_id
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


@bp.route("/trash", methods=["GET", "DELETE"])
def trash():
    media_type, _ = prepare()
    require_owner()
    db = get_db()
    if request.method == "DELETE":
        for row in db.execute("SELECT id FROM trash").fetchall():
            _remove_from_disk(row["id"])
            db.execute("DELETE FROM trash WHERE id = ?", (row["id"],))
            db.commit()
        return "", 204

    page, size = paging()
    total = db.execute("SELECT COUNT(*) FROM trash").fetchone()[0]
    rows = db.execute(
        "SELECT * FROM trash ORDER BY deleted_at DESC, id LIMIT ? OFFSET ?", (size, (page - 1) * size)
    ).fetchall()
    links, total_pages = page_links("/trash", page, size, total)
    items = [trash_doc(row) for row in rows]
    links.update({"up": {"href": "/"}, "curies": CURIES})
    if items:
        links["item"] = [{"href": item["_links"]["self"]["href"]} for item in items]
    doc = {
        "page": page,
        "size": size,
        "totalItems": total,
        "totalPages": total_pages,
        "totalSize": sum(row["size"] or 0 for row in db.execute("SELECT size FROM trash")),
        "_links": links,
        "_embedded": {"item": items},
    }
    return represent(doc, media_type, cache_control="private, no-cache", vary_authorization=True)


@bp.route("/trash/<trash_id>", methods=["GET", "POST", "DELETE"])
def trash_entry(trash_id: str):
    media_type, _ = prepare()
    user = require_owner()
    row = _load(trash_id)
    if request.method == "POST":
        return _restore(user, row, media_type)
    if request.method == "DELETE":
        _remove_from_disk(trash_id)
        db = get_db()
        db.execute("DELETE FROM trash WHERE id = ?", (trash_id,))
        db.commit()
        return "", 204
    return represent(trash_doc(row), media_type, cache_control="private, no-cache", vary_authorization=True)


def _restore(user: User, row: sqlite3.Row, media_type: str):
    rel = row["original_path"]
    target = resolve(rel)
    if target.exists() or target.is_symlink():
        raise ApiProblem(
            409, f"Something already exists at '{rel}'. Move it away first.", type_="conflict"
        )
    probe = target.parent
    while not probe.exists():
        probe = probe.parent
    if not probe.is_dir():
        raise ApiProblem(409, "A parent of the original path is now a file.", type_="conflict")

    source = trash_dir() / row["id"]
    if not source.exists():
        raise ApiProblem(404, "The trashed data is missing on disk.")
    target.parent.mkdir(parents=True, exist_ok=True)
    move(source, target)

    db = get_db()
    for meta in json.loads(row["meta"] or "[]"):
        db.execute(
            "INSERT OR REPLACE INTO file_meta (path, description, tags, created_by, created_at, updated_at) "
            "VALUES (:path, :description, :tags, :created_by, :created_at, :updated_at)",
            meta,
        )
    db.execute("DELETE FROM trash WHERE id = ?", (row["id"],))
    db.commit()

    if row["type"] == "folder":
        location, doc = folder_href(rel), folder_doc(user, rel, target, 1, 50)
    else:
        location, doc = file_href(rel), file_doc(user, rel, target)
    return represent(
        doc, media_type, status=201, cache_control="no-store",
        headers={"Location": location, "Content-Location": location},
    )
