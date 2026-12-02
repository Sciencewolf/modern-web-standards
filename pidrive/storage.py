"""File system access: safe path resolution, listing, atomic writes and moving entries to the trash."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import shutil
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from flask import current_app
from werkzeug.routing import PathConverter

from .problems import ApiProblem

TRASH_DIR = ".trash"
# A file called "content" would collide with the /files/{path}/content sub-resource.
RESERVED_FILE_NAMES = {"content"}
CHUNK = 1024 * 1024


class MetadataPathConverter(PathConverter):
    """Like <path:...> but never ends in /content, so /files/{path}/content is its own resource."""

    regex = r"(?:(?!/content$)[^/]).*?(?<!/content)"
    weight = 200


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def iso_from_timestamp(ts: float) -> str:
    return (
        datetime.fromtimestamp(ts, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    )


def root_dir() -> Path:
    return current_app.extensions["pidrive"]["config"].data_dir


def protected_paths() -> set[str]:
    """Folders that can never be deleted or renamed ("" is the storage root)."""
    return {"", current_app.extensions["pidrive"]["config"].guest_folder}


def normalize(raw: str) -> str:
    """Validate a client supplied relative path and return it in canonical form.

    Traversal attempts (`..`, `.`, empty segments, NUL) are 400; hidden segments (database,
    trash, temp files) are reported as 404 so clients cannot probe for them.
    """
    if raw in ("", "/"):
        return ""
    segments = raw.split("/")
    for segment in segments:
        if segment in ("", ".", "..") or "\0" in segment or "\\" in segment:
            raise ApiProblem(
                400,
                "The path contains an empty, '.' or '..' segment or an invalid character.",
                type_="malformed-request",
            )
    if any(segment.startswith(".") for segment in segments):
        raise ApiProblem(404, "No such file or folder.")
    return "/".join(segments)


def resolve(rel: str) -> Path:
    """Absolute path for a canonical relative path; refuses symlinks and anything outside the root."""
    root = root_dir()
    target = root.joinpath(*rel.split("/")) if rel else root
    current = root
    for part in rel.split("/") if rel else []:
        current = current / part
        if current.is_symlink():
            raise ApiProblem(404, "No such file or folder.")
    if os.path.commonpath([root, os.path.abspath(target)]) != str(root):
        raise ApiProblem(400, "The path leaves the storage root.", type_="malformed-request")
    return target


def rel_of(path: Path) -> str:
    return path.relative_to(root_dir()).as_posix() if path != root_dir() else ""


def parent_of(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def quote_path(rel: str) -> str:
    return "/".join(quote(segment, safe="") for segment in rel.split("/"))


def folder_href(rel: str) -> str:
    return "/folders" if not rel else f"/folders/{quote_path(rel)}"


def file_href(rel: str) -> str:
    return f"/files/{quote_path(rel)}"


def content_href(rel: str) -> str:
    return f"/files/{quote_path(rel)}/content"


def media_type_of(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


FORBIDDEN_CHARS = set('/\\:*?"<>|')


def clean_name(raw, pointer: str, *, for_file: bool) -> str:
    """Validate a new file or folder name (Unicode allowed); invalid names are 422 with a JSON Pointer."""
    if not isinstance(raw, str) or not raw.strip():
        raise validation_error(pointer, "must be a non-empty string")
    name = unicodedata.normalize("NFC", raw.strip())
    bad = sorted({ch for ch in name if ch in FORBIDDEN_CHARS or ord(ch) < 32 or ord(ch) == 127})
    if bad:
        shown = ", ".join(repr(ch) for ch in bad)
        raise validation_error(pointer, f"must not contain {shown}")
    if name.startswith("."):
        raise validation_error(pointer, "must not start with '.'")
    if len(name.encode("utf-8")) > 255:
        raise validation_error(pointer, "is longer than 255 bytes")
    if for_file and name.lower() in RESERVED_FILE_NAMES:
        raise validation_error(pointer, f"'{name}' is reserved for the /content sub-resource")
    return name


def validation_error(pointer: str, detail: str) -> ApiProblem:
    return ApiProblem(
        422,
        "The request content is invalid.",
        type_="validation-error",
        errors=[{"pointer": pointer, "detail": detail}],
    )


@dataclass(frozen=True)
class Entry:
    name: str
    rel: str
    is_dir: bool
    size: int
    mtime: float


def entry_of(path: Path) -> Entry:
    st = path.stat()
    return Entry(path.name, rel_of(path), path.is_dir(), st.st_size, st.st_mtime)


def list_folder(path: Path) -> list[Entry]:
    entries = []
    with os.scandir(path) as it:
        for item in it:
            if item.name.startswith(".") or item.is_symlink():
                continue
            if not (item.is_dir() or item.is_file()):
                continue
            entries.append(entry_of(Path(item.path)))
    entries.sort(key=lambda e: (not e.is_dir, e.name.casefold()))
    return entries


def file_etag(path: Path) -> str:
    """Strong validator for the file bytes, from size, mtime and inode."""
    st = path.stat()
    raw = f"{st.st_size}-{st.st_mtime_ns}-{st.st_ino}".encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def folder_size(path: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def write_stream(target: Path, stream, max_bytes: int) -> None:
    """Write a request body to a temp file next to the target and atomically replace it."""
    temp = target.parent / f".{target.name}.{uuid.uuid4().hex}.part"
    written = 0
    try:
        with open(temp, "wb") as out:
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise ApiProblem(413, f"The body is larger than {max_bytes} bytes.")
                out.write(chunk)
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()


def move(source: Path, target: Path) -> None:
    try:
        os.replace(source, target)
    except OSError:  # different file systems
        shutil.move(str(source), str(target))


def trash_dir() -> Path:
    path = root_dir() / TRASH_DIR
    path.mkdir(exist_ok=True)
    return path


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)
