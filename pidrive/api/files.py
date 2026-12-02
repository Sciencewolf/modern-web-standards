"""/files/{path} (metadata) and /files/{path}/content (the bytes)."""

from __future__ import annotations

from flask import Blueprint, current_app, request, send_file

from ..auth import User, can_read, forbidden, require_owner, require_user
from ..hal import editable_part, file_doc
from ..httputil import accepts, check_if_match, entity_etags, prepare, read_json, represent
from ..patch import merge_patch, validate_file_patch
from ..problems import ApiProblem
from ..services import move_to_trash, record_new_file, rename, save_meta, touch_meta
from ..storage import (
    clean_name,
    file_etag,
    file_href,
    folder_href,
    join,
    media_type_of,
    normalize,
    parent_of,
    resolve,
    validation_error,
    write_stream,
)

bp = Blueprint("files", __name__)

MERGE_PATCH = "application/merge-patch+json"


def _readable_rel(user: User, path: str) -> str:
    rel = normalize(path)
    if not rel:
        raise ApiProblem(404, "No such file.")
    if not can_read(user, rel):
        raise forbidden(f"User '{user.username}' may not access this file.")
    return rel


def _existing_file(user: User, path: str):
    rel = _readable_rel(user, path)
    target = resolve(rel)
    if not target.is_file():
        detail = "No such file."
        if target.is_dir():
            detail += f" It is a folder: {folder_href(rel)}"
        raise ApiProblem(404, detail)
    return rel, target


# ---------------------------------------------------------------- metadata


@bp.route("/files/<meta:path>", methods=["GET", "PATCH", "DELETE"])
@accepts(patch=MERGE_PATCH)
def file_metadata(path: str):
    if request.method == "PATCH":
        return _patch(path)
    if request.method == "DELETE":
        return _delete(path)
    media_type, _ = prepare()
    user = require_user()
    rel, target = _existing_file(user, path)
    return represent(
        file_doc(user, rel, target), media_type, cache_control="private, no-cache", vary_authorization=True
    )


def _patch(path: str):
    media_type, _ = prepare()
    user = require_owner()
    rel, target = _existing_file(user, path)
    check_if_match(entity_etags(file_doc(user, rel, target)))
    patch = read_json(MERGE_PATCH, "Accept-Patch", MERGE_PATCH)

    current = editable_part(rel, target)
    result = validate_file_patch(merge_patch(current, patch), patch)
    name = clean_name(result["name"], "#/name", for_file=True)

    headers = {}
    if name != target.name:
        new_rel = join(parent_of(rel), name)
        new_target = target.with_name(name)
        if new_target.exists():
            raise ApiProblem(409, f"'{name}' already exists in this folder.", type_="conflict")
        rename(target, new_target, rel, new_rel)
        rel, target = new_rel, new_target
        headers = {"Location": file_href(rel), "Content-Location": file_href(rel)}
    save_meta(rel, result["description"], result["tags"])
    return represent(file_doc(user, rel, target), media_type, cache_control="no-store", headers=headers)


def _delete(path: str):
    prepare()
    user = require_owner()
    rel, target = _existing_file(user, path)
    check_if_match(entity_etags(file_doc(user, rel, target)))
    move_to_trash(rel, target, user)
    return "", 204


# ---------------------------------------------------------------- content


@bp.route("/files/<path:path>/content", methods=["GET", "PUT"])
def file_content(path: str):
    if request.method == "PUT":
        return _put_content(path)

    user = require_user()
    rel, target = _existing_file(user, path)
    media_type = media_type_of(target.name)
    # Exactly one representation: 406 only if Accept excludes it.
    if request.accept_mimetypes and request.accept_mimetypes.best_match([media_type]) is None:
        raise ApiProblem(
            406, "This file is only available as its own media type.", available=[media_type]
        )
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
    response.headers["Cache-Control"] = "private, no-cache"
    return response


def _put_content(path: str):
    media_type, _ = prepare()
    user = require_owner()
    rel = _readable_rel(user, path)
    name = rel.rsplit("/", 1)[-1]
    if clean_name(name, "#/path", for_file=True) != name:
        raise validation_error("#/path", "the file name must be NFC-normalized without surrounding spaces")

    target = resolve(rel)
    if target.is_dir():
        raise ApiProblem(409, "A folder exists at this path.", type_="conflict")
    parent = target.parent
    probe = parent
    while not probe.exists():
        probe = probe.parent
    if not probe.is_dir():
        raise ApiProblem(409, "A parent of this path is a file, not a folder.", type_="conflict")

    exists = target.is_file()
    check_if_match({file_etag(target)} if exists else None)

    parent.mkdir(parents=True, exist_ok=True)
    write_stream(target, request.stream, max_bytes=current_app.config["MAX_CONTENT_LENGTH"])
    if exists:
        touch_meta(rel)
        return "", 204, {"ETag": f'"{file_etag(target)}"', "Cache-Control": "no-store"}
    record_new_file(rel, user)
    location = file_href(rel)
    return represent(
        file_doc(user, rel, target),
        media_type,
        status=201,
        cache_control="no-store",
        headers={"Location": location, "Content-Location": location},
    )
