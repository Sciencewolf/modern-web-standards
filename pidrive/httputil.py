"""HTTP helpers: building representations with validators, conditional GET, the Allow header."""

from __future__ import annotations

import base64
import hashlib
import json

from flask import Response, current_app, request
from werkzeug.exceptions import MethodNotAllowed, NotFound
from werkzeug.routing import RequestRedirect

from .auth import User, current_user
from .negotiation import API_TYPES, negotiate, serialize
from .problems import ApiProblem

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


def paging(default_size: int = 50, max_size: int = 100) -> tuple[int, int]:
    """Read ?page and ?size; invalid values are a 400 problem."""
    def number(name: str, default: int, low: int, high: int | None) -> int:
        raw = request.args.get(name)
        if raw is None:
            return default
        if not raw.isdigit() or int(raw) < low or (high is not None and int(raw) > high):
            limit = f"between {low} and {high}" if high is not None else f">= {low}"
            raise ApiProblem(
                400, f"Query parameter '{name}' must be an integer {limit}.", type_="malformed-request"
            )
        return int(raw)

    return number("page", 1, 1, None), number("size", default_size, 1, max_size)


def check_if_match(current_etags: set[str] | None) -> None:
    """RFC 9110 If-Match (strong comparison). current_etags is None when the resource does not exist."""
    if "If-Match" in request.headers:
        if_match = request.if_match
        if if_match.star_tag:
            ok = current_etags is not None
        else:
            ok = current_etags is not None and any(if_match.contains(tag) for tag in current_etags)
        if not ok:
            raise ApiProblem(412, "The If-Match precondition does not match the current representation.")
    if "If-None-Match" in request.headers and request.method not in ("GET", "HEAD"):
        if_none_match = request.if_none_match
        if current_etags is not None and (
            if_none_match.star_tag or any(if_none_match.contains_weak(tag) for tag in current_etags)
        ):
            raise ApiProblem(412, "The If-None-Match precondition failed: the resource already exists.")


def read_json(required_type: str, accept_header: str, accept_value: str):
    """Check Content-Type (415) and parse the JSON body (400)."""
    if request.mimetype != required_type:
        raise ApiProblem(
            415,
            f"The request body must be {required_type}.",
            headers={accept_header: accept_value},
        )
    try:
        return json.loads(request.get_data(cache=False) or b"")
    except (ValueError, UnicodeDecodeError):
        raise ApiProblem(400, "The request body is not valid JSON.", type_="malformed-request") from None


def page_links(base_href: str, page: int, size: int, total: int) -> tuple[dict, int]:
    """IANA first/prev/next/last links (and self) for a paged collection. Returns (links, total_pages)."""
    total_pages = max(1, -(-total // size))

    def href(p: int) -> dict:
        return {"href": f"{base_href}?page={p}&size={size}"}

    links = {"self": href(page), "first": href(1), "last": href(total_pages)}
    if page > 1:
        links["prev"] = href(min(page - 1, total_pages))
    if page < total_pages:
        links["next"] = href(page + 1)
    return links, total_pages
