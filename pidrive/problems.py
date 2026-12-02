"""RFC 9457 problem details: the exception type, the registry of API problem types and the renderer."""

from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET

from flask import Response, g, request, url_for
from werkzeug.exceptions import HTTPException, MethodNotAllowed
from werkzeug.http import HTTP_STATUS_CODES

logger = logging.getLogger("pidrive")

PROBLEM_JSON = "application/problem+json"
PROBLEM_XML = "application/problem+xml"
PROBLEM_NS = "urn:ietf:rfc:7807"

# API specific problem types, dereferenceable at /problems/{type}.
PROBLEM_TYPES: dict[str, dict] = {
    "malformed-request": {
        "status": 400,
        "title": "Malformed request",
        "description": "The request could not be parsed: invalid JSON, invalid query parameters "
        "or a path that tries to leave the storage root.",
    },
    "validation-error": {
        "status": 422,
        "title": "Validation failed",
        "description": "The request body is well-formed but its content is invalid. The `errors` "
        "member lists each problem with a JSON Pointer (`pointer`) and a message (`detail`).",
    },
    "conflict": {
        "status": 409,
        "title": "Conflict",
        "description": "The request conflicts with the current state of the target resource, "
        "e.g. a name that is already taken.",
    },
    "share-expired": {
        "status": 410,
        "title": "Share expired",
        "description": "The share link existed but its expiry time has passed.",
    },
    "rate-limited": {
        "status": 429,
        "title": "Too many requests",
        "description": "The client sent too many requests. Retry after the number of seconds in "
        "the `Retry-After` header.",
    },
}


class ApiProblem(Exception):
    """Raise anywhere in a view to answer with a problem details document."""

    def __init__(
        self,
        status: int,
        detail: str | None = None,
        *,
        type_: str | None = None,
        title: str | None = None,
        headers: dict[str, str] | None = None,
        **extensions,
    ):
        super().__init__(detail or title or str(status))
        if type_ is not None and type_ not in PROBLEM_TYPES:
            raise ValueError(f"Unknown problem type {type_!r}")
        self.status = status
        self.detail = detail
        self.type_ = type_
        self.title = title or (
            PROBLEM_TYPES[type_]["title"] if type_ else HTTP_STATUS_CODES.get(status, "Error")
        )
        self.headers = headers or {}
        self.extensions = extensions


def _type_uri(type_: str | None) -> str:
    if type_ is None:
        return "about:blank"
    return url_for("root.problem_type", type_=type_, _external=True)


def _prefers_xml() -> bool:
    offers = [
        PROBLEM_JSON,
        "application/json",
        "application/hal+json",
        PROBLEM_XML,
        "application/xml",
        "application/hal+xml",
    ]
    best = request.accept_mimetypes.best_match(offers) if request.accept_mimetypes else None
    return best is not None and best.endswith("xml")


def _xml_value(parent: ET.Element, name: str, value) -> None:
    el = ET.SubElement(parent, name)
    if value is None:
        return
    if isinstance(value, bool):
        el.text = "true" if value else "false"
    elif isinstance(value, dict):
        for key, inner in value.items():
            _xml_value(el, key, inner)
    elif isinstance(value, (list, tuple)):
        # RFC 9457 Appendix B: array members are <i> elements.
        for item in value:
            _xml_value(el, "i", item)
    else:
        el.text = str(value)


def problem_document(problem: ApiProblem) -> dict:
    doc = {
        "type": _type_uri(problem.type_),
        "title": problem.title,
        "status": problem.status,
    }
    if problem.detail:
        doc["detail"] = problem.detail
    doc["instance"] = request.path
    doc["requestId"] = g.get("request_id")
    doc.update(problem.extensions)
    return doc


def render_problem(problem: ApiProblem) -> Response:
    doc = problem_document(problem)
    if _prefers_xml():
        root = ET.Element("problem", xmlns=PROBLEM_NS)
        for key, value in doc.items():
            _xml_value(root, key, value)
        ET.indent(root)
        body = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        mimetype = PROBLEM_XML
    else:
        body = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
        mimetype = PROBLEM_JSON
    response = Response(body, status=problem.status, mimetype=mimetype)
    if mimetype == PROBLEM_XML:
        response.headers["Content-Type"] = f"{PROBLEM_XML}; charset=utf-8"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Accept"
    for name, value in problem.headers.items():
        response.headers[name] = value
    return response


def problem_from_http_exception(exc: HTTPException) -> ApiProblem:
    headers: dict[str, str] = {}
    code = exc.code or 500
    # Keep headers Werkzeug or extensions attach (Retry-After from Flask-Limiter, WWW-Authenticate ...).
    for name, value in exc.get_headers():
        if name.lower() not in ("content-type", "content-length"):
            headers[name] = value
    if isinstance(exc, MethodNotAllowed) and exc.valid_methods:
        from .httputil import format_allow

        headers["Allow"] = format_allow(exc.valid_methods)
    type_ = "rate-limited" if code == 429 else None
    detail = exc.description if exc.description else None
    return ApiProblem(code, detail, type_=type_, headers=headers)


def register_error_handlers(app) -> None:
    @app.errorhandler(ApiProblem)
    def _api_problem(exc: ApiProblem):
        return render_problem(exc)

    @app.errorhandler(HTTPException)
    def _http_exception(exc: HTTPException):
        if exc.code is not None and exc.code < 400:
            return exc  # e.g. RequestRedirect for a missing trailing slash
        return render_problem(problem_from_http_exception(exc))

    @app.errorhandler(Exception)
    def _unhandled(exc: Exception):
        logger.exception("[%s] Unhandled error", g.get("request_id"))
        return render_problem(
            ApiProblem(500, "An unexpected error occurred. Quote the requestId when reporting it.")
        )
