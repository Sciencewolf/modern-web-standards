"""HTTP helpers: building representations with validators, conditional GET, the Allow header."""

from __future__ import annotations

import base64
import hashlib

from flask import Response, current_app, request
from werkzeug.exceptions import MethodNotAllowed, NotFound
from werkzeug.routing import RequestRedirect

from .auth import User, current_user
from .negotiation import API_TYPES, negotiate, serialize

METHOD_ORDER = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

CURIES = [{"name": "pd", "href": "/rels/{rel}", "templated": True}]


class PiResponse(Response):
    """Werkzeug strips Last-Modified and Allow from 304 responses; RFC 9110 lets us keep them."""

    def get_wsgi_headers(self, environ):
        headers = super().get_wsgi_headers(environ)
        if self.status_code == 304:
            for name in ("Last-Modified", "Allow"):
                value = self.headers.get(name)
                if value is not None and name not in headers:
                    headers[name] = value
        return headers


def format_allow(methods) -> str:
    present = {m.upper() for m in methods} | {"OPTIONS"}
    if "GET" in present:
        present.add("HEAD")
    ordered = [m for m in METHOD_ORDER if m in present]
    ordered += sorted(present - set(METHOD_ORDER))
    return ", ".join(ordered)


def allowed_methods(path: str | None = None) -> list[str]:
    """Methods routed for the path (not filtered by permission; OPTIONS reports the same)."""
    adapter = current_app.url_map.bind_to_environ(request.environ)
    try:
        return adapter.allowed_methods(path if path is not None else request.path)
    except (NotFound, MethodNotAllowed, RequestRedirect):
        return []


def accepts(*, post: str | None = None, patch: str | None = None):
    """Declare the request media types of a view; OPTIONS reports them as Accept-Post / Accept-Patch."""

    def decorator(view):
        view.accept_post = post
        view.accept_patch = patch
        return view

    return decorator


def make_etag(media_type: str, body: bytes) -> str:
    digest = hashlib.sha256(media_type.encode("ascii") + b"\n" + body).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")[:24]


def prepare(offers: list[str] | None = None) -> tuple[str, User | None]:
    """Evaluate negotiation (406) before authentication (401), in that order."""
    media_type = negotiate(offers or API_TYPES)
    user = current_user()
    return media_type, user


def represent(
    doc: dict,
    media_type: str,
    *,
    cache_control: str,
    vary_authorization: bool = False,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> Response:
    """Serialize a HAL document, attach validators and answer conditional GETs with 304."""
    body, content_type = serialize(doc, media_type)
    response = PiResponse(body, status=status)
    response.headers["Content-Type"] = content_type
    response.headers["Cache-Control"] = cache_control
    response.vary.add("Accept")
    if vary_authorization:
        response.vary.add("Authorization")
    for name, value in (headers or {}).items():
        response.headers[name] = value
    if status == 200:
        response.set_etag(make_etag(media_type, body))
        if request.method in ("GET", "HEAD"):
            response.make_conditional(request)
    return response


def entity_etags(doc: dict, offers: list[str] | None = None) -> set[str]:
    """Strong ETags of every media type variant of a document (for If-Match on writes)."""
    return {make_etag(t, serialize(doc, t)[0]) for t in (offers or API_TYPES)}
