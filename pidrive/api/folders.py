"""/folders and /folders/{path}: list, upload a file, create a subfolder, move to the trash."""

from __future__ import annotations

from flask import Blueprint, current_app, request

from ..auth import User, can_read, forbidden, require_owner, require_user
from ..hal import file_doc, folder_doc
from ..httputil import accepts, paging, prepare, read_json, represent
from ..limits import limit_creation
from ..problems import ApiProblem
from ..services import move_to_trash, record_new_file
from ..storage import (
    clean_name,
    file_href,
    folder_href,
    join,
    normalize,
    protected_paths,
    resolve,
    validation_error,
    write_stream,
)

bp = Blueprint("folders", __name__)

ACCEPT_POST = "multipart/form-data, application/json"
METHODS = ["GET", "POST", "DELETE"]


def _existing_folder(user: User, path: str):
    rel = normalize(path)
    if rel and not can_read(user, rel):
        raise forbidden(f"User '{user.username}' may not access this folder.")
    target = resolve(rel)
    if not target.is_dir():
        detail = "No such folder."
        if target.is_file():
            detail += f" It is a file: {file_href(rel)}"
        raise ApiProblem(404, detail)
    return rel, target


@bp.route("/folders", methods=METHODS, defaults={"path": ""})
@bp.route("/folders/<path:path>", methods=METHODS)
@accepts(post=ACCEPT_POST)
@limit_creation
def folder(path: str):
    if request.method == "POST":
        return _post(path)
    if request.method == "DELETE":
        return _delete(path)
    return _get(path)


def _get(path: str):
    media_type, _ = prepare()
    user = require_user()
    rel, target = _existing_folder(user, path)
    page, size = paging()
    doc = folder_doc(user, rel, target, page, size)
    return represent(doc, media_type, cache_control="private, no-cache", vary_authorization=True)


def _post(path: str):
    media_type, _ = prepare()
    user = require_owner()
    rel, target = _existing_folder(user, path)

    if request.mimetype == "multipart/form-data":
        return _upload(user, rel, target, media_type)
    if request.mimetype == "application/json":
        return _create_subfolder(rel, target, media_type, user)
    raise ApiProblem(
        415,
        "POST a file as multipart/form-data (part 'file') or a subfolder as application/json.",
        headers={"Accept-Post": ACCEPT_POST},
    )


def _upload(user: User, rel: str, target, media_type: str):
    upload = request.files.get("file")
    if upload is None:
        raise validation_error("#/file", "a multipart part named 'file' is required")
    # Some clients send a full path as the file name; keep only its last segment.
    raw_name = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = clean_name(raw_name, "#/file", for_file=True)
    new_rel = join(rel, name)
    destination = target / name
    if destination.exists():
        raise ApiProblem(
            409,
            f"'{name}' already exists in this folder. PUT {file_href(new_rel)}/content replaces it.",
            type_="conflict",
        )
    write_stream(destination, upload.stream, max_bytes=current_app.config["MAX_CONTENT_LENGTH"])
    record_new_file(new_rel, user)
    location = file_href(new_rel)
    return represent(
        file_doc(user, new_rel, destination),
        media_type,
        status=201,
        cache_control="no-store",
        headers={"Location": location, "Content-Location": location},
    )


def _create_subfolder(rel: str, target, media_type: str, user: User):
    body = read_json("application/json", "Accept-Post", ACCEPT_POST)
    if not isinstance(body, dict):
        raise validation_error("", "the body must be a JSON object")
    unknown = sorted(set(body) - {"name"})
    if unknown:
        raise validation_error(f"#/{unknown[0]}", "unknown member")
    name = clean_name(body.get("name"), "#/name", for_file=False)
    new_rel = join(rel, name)
    destination = target / name
    if destination.exists():
        raise ApiProblem(409, f"'{name}' already exists in this folder.", type_="conflict")
    destination.mkdir()
    location = folder_href(new_rel)
    return represent(
        folder_doc(user, new_rel, destination, 1, 50),
        media_type,
        status=201,
        cache_control="no-store",
        headers={"Location": location, "Content-Location": location},
    )


def _delete(path: str):
    prepare()
    user = require_owner()
    rel, target = _existing_folder(user, path)
    if rel in protected_paths():
        raise ApiProblem(409, "The storage root and the guest folder cannot be deleted.", type_="conflict")
    move_to_trash(rel, target, user)
    return "", 204

