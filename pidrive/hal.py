"""HAL representations of folders and files. Links depend on what the current user may do."""

from __future__ import annotations

import json
import math
from pathlib import Path

from .auth import User, can_read
from .httputil import CURIES
from .services import active_shares, load_meta
from .storage import (
    Entry,
    content_href,
    file_href,
    folder_href,
    iso_from_timestamp,
    list_folder,
    media_type_of,
    parent_of,
    protected_paths,
)


def entry_summary(entry: Entry) -> dict:
    if entry.is_dir:
        return {
            "name": entry.name,
            "path": entry.rel,
            "type": "folder",
            "modifiedAt": iso_from_timestamp(entry.mtime),
            "_links": {"self": {"href": folder_href(entry.rel)}},
        }
    media_type = media_type_of(entry.name)
    return {
        "name": entry.name,
        "path": entry.rel,
        "type": "file",
        "size": entry.size,
        "mediaType": media_type,
        "modifiedAt": iso_from_timestamp(entry.mtime),
        "_links": {
            "self": {"href": file_href(entry.rel)},
            "enclosure": {"href": content_href(entry.rel), "type": media_type},
        },
    }


def _page_href(rel: str, page: int, size: int) -> dict:
    return {"href": f"{folder_href(rel)}?page={page}&size={size}"}


def folder_doc(user: User, rel: str, path: Path, page: int, size: int) -> dict:
    entries = [e for e in list_folder(path) if can_read(user, e.rel)]
    total = len(entries)
    total_pages = max(1, math.ceil(total / size))
    items = entries[(page - 1) * size : page * size]

    links: dict = {
        "self": _page_href(rel, page, size),
        "curies": CURIES,
        "first": _page_href(rel, 1, size),
        "last": _page_href(rel, total_pages, size),
    }
    if page > 1:
        links["prev"] = _page_href(rel, min(page - 1, total_pages), size)
    if page < total_pages:
        links["next"] = _page_href(rel, page + 1, size)
    links["up"] = {"href": folder_href(parent_of(rel))} if rel else {"href": "/", "title": "Entry point"}
    if rel:
        links["collection"] = {"href": folder_href(parent_of(rel))}
    if user.can_write:
        if rel not in protected_paths():
            links["edit"] = {"href": folder_href(rel), "title": "DELETE moves the folder to the trash"}
        links["pd:upload"] = {
            "href": folder_href(rel),
            "title": "POST multipart/form-data (part 'file') or application/json {\"name\": ...}",
        }
    if items:
        links["item"] = [{"href": item["_links"]["self"]["href"]} for item in map(entry_summary, items)]

    return {
        "name": path.name if rel else "",
        "path": rel,
        "type": "folder",
        "modifiedAt": iso_from_timestamp(path.stat().st_mtime),
        "page": page,
        "size": size,
        "totalItems": total,
        "totalPages": total_pages,
        "_links": links,
        "_embedded": {"item": [entry_summary(e) for e in items]},
    }


def editable_part(rel: str, path: Path) -> dict:
    """The document a JSON Merge Patch is applied to."""
    meta = load_meta(rel)
    return {
        "name": path.name,
        "description": meta["description"] if meta else None,
        "tags": json.loads(meta["tags"]) if meta else [],
    }


def file_doc(user: User, rel: str, path: Path) -> dict:
    st = path.stat()
    meta = load_meta(rel)
    media_type = media_type_of(path.name)
    created = meta["created_at"] if meta else iso_from_timestamp(getattr(st, "st_birthtime", st.st_ctime))
    doc: dict = {
        "name": path.name,
        "path": rel,
        "type": "file",
        "size": st.st_size,
        "mediaType": media_type,
        "description": meta["description"] if meta else None,
        "tags": json.loads(meta["tags"]) if meta else [],
        "createdAt": created,
        "modifiedAt": iso_from_timestamp(st.st_mtime),
    }
    links: dict = {
        "self": {"href": file_href(rel)},
        "curies": CURIES,
        "up": {"href": folder_href(parent_of(rel))},
        "collection": {"href": folder_href(parent_of(rel))},
        "enclosure": {"href": content_href(rel), "type": media_type},
    }
    if user.can_write:
        links["edit"] = {"href": file_href(rel), "title": "PATCH application/merge-patch+json or DELETE"}
        links["edit-media"] = {"href": content_href(rel), "title": "PUT the new bytes"}
        links["pd:create-share"] = {
            "href": "/shares",
            "title": f'POST application/json {{"file": "{file_href(rel)}"}}',
        }
    doc["_links"] = links
    if user.is_owner:
        doc["_embedded"] = {
            "pd:shares": [
                {
                    "id": share["id"],
                    "expiresAt": share["expires_at"],
                    "_links": {"self": {"href": f"/shares/{share['id']}"}},
                }
                for share in active_shares(rel)
            ]
        }
    return doc
