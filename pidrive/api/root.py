"""Entry point, the authenticated user, documentation of link relations and problem types, health."""

from __future__ import annotations

import json

from flask import Blueprint, Response, current_app, url_for

from ..auth import require_user
from ..httputil import CURIES, prepare, represent
from ..problems import PROBLEM_TYPES, ApiProblem
from ..rels import EXTENSION_RELS

bp = Blueprint("root", __name__)

SERVICE_LINKS = (
    '</openapi.yaml>; rel="service-desc"; type="application/yaml", '
    '</docs>; rel="service-doc"; type="text/html"'
)


@bp.get("/")
def entry_point():
    media_type, _user = prepare()
    doc = {
        "name": "Pi Drive",
        "description": "Personal file storage on a Raspberry Pi. Follow the links.",
        "_links": {
            "self": {"href": "/"},
            "curies": CURIES,
            "pd:root-folder": {"href": "/folders", "title": "Storage root"},
            "pd:folder": {"href": "/folders/{path}", "templated": True},
            "pd:file": {"href": "/files/{path}", "templated": True},
            "pd:shares": {"href": "/shares", "title": "Share links (owner only)"},
            "pd:trash": {"href": "/trash", "title": "Trash (owner only)"},
            "pd:me": {"href": "/me", "title": "The authenticated user"},
            "service-desc": {"href": "/openapi.yaml", "type": "application/yaml"},
            "service-doc": {"href": "/docs", "type": "text/html"},
        },
    }
    # Identical for every user, so a shared cache may keep it.
    return represent(doc, media_type, cache_control="public, max-age=3600", headers={"Link": SERVICE_LINKS})


@bp.get("/me")
def me():
    media_type, _ = prepare()
    user = require_user()
    config = current_app.extensions["pidrive"]["config"]
    links = {
        "self": {"href": "/me"},
        "up": {"href": "/", "title": "Entry point"},
        "curies": CURIES,
        "pd:root-folder": {"href": "/folders"},
    }
    if user.is_owner:
        links["pd:shares"] = {"href": "/shares"}
        links["pd:trash"] = {"href": "/trash"}
    else:
        links["pd:folder"] = {"href": f"/folders/{config.guest_folder}", "title": "Readable folder"}
    doc = {
        "username": user.username,
        "role": user.role,
        "canWrite": user.can_write,
        "readableFolders": None if user.is_owner else [config.guest_folder],
        "_links": links,
    }
    return represent(doc, media_type, cache_control="private, no-cache", vary_authorization=True)


@bp.get("/rels/<rel>")
def link_relation(rel: str):
    media_type, _ = prepare()
    description = EXTENSION_RELS.get(rel)
    if description is None:
        raise ApiProblem(404, f"There is no link relation named 'pd:{rel}'.")
    doc = {
        "rel": f"pd:{rel}",
        "uri": url_for("root.link_relation", rel=rel, _external=True),
        "description": description,
        "_links": {"self": {"href": f"/rels/{rel}"}, "up": {"href": "/"}},
    }
    return represent(doc, media_type, cache_control="public, max-age=86400")


@bp.get("/problems/<type_>")
def problem_type(type_: str):
    media_type, _ = prepare()
    info = PROBLEM_TYPES.get(type_)
    if info is None:
        raise ApiProblem(404, f"There is no problem type named '{type_}'.")
    doc = {
        "type": url_for("root.problem_type", type_=type_, _external=True),
        "title": info["title"],
        "status": info["status"],
        "description": info["description"],
        "_links": {"self": {"href": f"/problems/{type_}"}, "up": {"href": "/"}},
    }
    return represent(doc, media_type, cache_control="public, max-age=86400")


@bp.get("/health")
def health():
    """Liveness probe for the Docker HEALTHCHECK. Not negotiated on purpose: always plain JSON."""
    return Response(
        json.dumps({"status": "ok"}),
        mimetype="application/json",
        headers={"Cache-Control": "no-store"},
    )
