"""/shares, /shares/{id} and the public download /shares/{id}/content."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

from flask import Blueprint, request, send_file

from ..auth import User, current_user, forbidden, require_owner
from ..db import get_db
from ..httputil import CURIES, accepts, page_links, paging, prepare, read_json, represent
from ..limits import limit_creation
from ..problems import ApiProblem
from ..storage import (
    file_etag,
    file_href,
    media_type_of,
    normalize,
    now_iso,
    resolve,
)

bp = Blueprint("shares", __name__)

ACCEPT_POST = "application/json"
MAX_HOURS = 720


def _share_href(share_id: str) -> str:
    return f"/shares/{share_id}"


def share_doc(user: User, share: sqlite3.Row) -> dict:
    links = {
        "self": {"href": _share_href(share["id"])},
        "collection": {"href": "/shares"},
        "related": {"href": file_href(share["path"]), "title": "The shared file"},
        "enclosure": {"href": f"{_share_href(share['id'])}/content", "title": "Public download link"},
    }
    if share["created_by"] == user.username:
        links["edit"] = {"href": _share_href(share["id"]), "title": "DELETE revokes the share"}
    return {
        "id": share["id"],
        "file": file_href(share["path"]),
        "createdBy": share["created_by"],
        "createdAt": share["created_at"],
        "expiresAt": share["expires_at"],
        "expired": share["expires_at"] <= now_iso(),
        "downloads": share["downloads"],
        "_links": links,
    }


def _load(share_id: str) -> sqlite3.Row:
    row = get_db().execute("SELECT * FROM shares WHERE id = ?", (share_id,)).fetchone()
    if row is None:
        raise ApiProblem(404, "No such share. It may have been revoked.")
    return row


# ---------------------------------------------------------------- collection


@bp.route("/shares", methods=["GET", "POST"])
@accepts(post=ACCEPT_POST)
@limit_creation
def shares():
    media_type, _ = prepare()
    user = require_owner()
    if request.method == "POST":
        return _create(user, media_type)

    page, size = paging()
    db = get_db()
    total = db.execute("SELECT COUNT(*) FROM shares WHERE created_by = ?", (user.username,)).fetchone()[0]
    rows = db.execute(
        "SELECT * FROM shares WHERE created_by = ? ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
        (user.username, size, (page - 1) * size),
    ).fetchall()
    links, total_pages = page_links("/shares", page, size, total)
    items = [share_doc(user, row) for row in rows]
    links.update({"up": {"href": "/"}, "curies": CURIES})
    if items:
        links["item"] = [{"href": item["_links"]["self"]["href"]} for item in items]
    doc = {
        "page": page,
        "size": size,
        "totalItems": total,
        "totalPages": total_pages,
        "_links": links,
        "_embedded": {"item": items},
    }
    return represent(doc, media_type, cache_control="private, no-cache", vary_authorization=True)


def _file_from_href(value) -> str:
    """Resolve the `file` member (a /files/{path} URI, relative or absolute) to a relative path."""
    error = ApiProblem(
        422,
        "The request content is invalid.",
        type_="validation-error",
        errors=[{"pointer": "#/file", "detail": "must be the URI of an existing file, e.g. /files/guest/a.pdf"}],
    )
    if not isinstance(value, str):
        raise error
    parts = urlsplit(value)
    if parts.netloc and parts.netloc != request.host:
        raise error
    if not parts.path.startswith("/files/") or parts.path.endswith("/content") or parts.query:
        raise error
    raw = "/".join(unquote(segment) for segment in parts.path[len("/files/"):].split("/"))
    try:
        rel = normalize(raw)
    except ApiProblem:
        raise error from None
    if not rel or not resolve(rel).is_file():
        raise error
    return rel


def _create(user: User, media_type: str):
    body = read_json(ACCEPT_POST, "Accept-Post", ACCEPT_POST)
    if not isinstance(body, dict):
        raise ApiProblem(
            422, "The request content is invalid.", type_="validation-error",
            errors=[{"pointer": "", "detail": "the body must be a JSON object"}],
        )
    errors = [
        {"pointer": f"#/{key}", "detail": "unknown member"}
        for key in sorted(set(body) - {"file", "expiresInHours"})
    ]
    hours = body.get("expiresInHours", 24)
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= MAX_HOURS:
        errors.append({"pointer": "#/expiresInHours", "detail": f"must be an integer from 1 to {MAX_HOURS}"})
    try:
        rel = _file_from_href(body.get("file"))
    except ApiProblem as exc:
        errors = exc.extensions["errors"] + errors
        rel = None
    if errors:
        raise ApiProblem(422, "The request content is invalid.", type_="validation-error", errors=errors)

    now = datetime.now(timezone.utc).replace(microsecond=0)
    share_id = secrets.token_urlsafe(16)
    db = get_db()
    db.execute(
        "INSERT INTO shares (id, path, created_by, created_at, expires_at, downloads) VALUES (?, ?, ?, ?, ?, 0)",
        (
            share_id, rel, user.username,
            now.isoformat().replace("+00:00", "Z"),
            (now + timedelta(hours=hours)).isoformat().replace("+00:00", "Z"),
        ),
    )
    db.commit()
    location = _share_href(share_id)
    return represent(
        share_doc(user, _load(share_id)),
        media_type,
        status=201,
        cache_control="no-store",
        headers={"Location": location, "Content-Location": location},
    )


# ---------------------------------------------------------------- item


@bp.route("/shares/<share_id>", methods=["GET", "DELETE"])
def share(share_id: str):
    media_type, _ = prepare()
    user = require_owner()
    row = _load(share_id)
    if request.method == "DELETE":
        # Identity based rule: only the user who created the share may revoke it.
        if row["created_by"] != user.username:
            raise forbidden("Only the user who created this share may revoke it.")
        db = get_db()
        db.execute("DELETE FROM shares WHERE id = ?", (share_id,))
        db.commit()
        return "", 204
    return represent(share_doc(user, row), media_type, cache_control="private, no-cache", vary_authorization=True)


@bp.get("/shares/<share_id>/content")
def share_content(share_id: str):
    """Public: whoever knows the id may download, no account needed."""
    current_user()  # wrong credentials are still 401
    row = _load(share_id)
    if row["expires_at"] <= now_iso():
        raise ApiProblem(410, f"This share expired at {row['expires_at']}.", type_="share-expired")
    target = resolve(row["path"])
    if not target.is_file():
        raise ApiProblem(404, "The shared file no longer exists.")
    media_type = media_type_of(target.name)
    if request.accept_mimetypes and request.accept_mimetypes.best_match([media_type]) is None:
        raise ApiProblem(406, "This file is only available as its own media type.", available=[media_type])

    st = target.stat()
    response = send_file(
        target,
        mimetype=media_type,
        as_attachment=request.args.get("download") == "1",
        download_name=target.name,
        conditional=True,
        etag=file_etag(target),
        last_modified=st.st_mtime,
        max_age=None,
    )
    # Revocable: must not be kept by Cloudflare or any other shared cache.
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["Link"] = f'<{_share_href(share_id)}>; rel="up"'
    if request.method == "GET" and response.status_code in (200, 206):
        db = get_db()
        db.execute("UPDATE shares SET downloads = downloads + 1 WHERE id = ?", (share_id,))
        db.commit()
    return response
