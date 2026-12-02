"""Cross-cutting request/response hooks: request id, OPTIONS, CORS, CSP, security and cache headers."""

from __future__ import annotations

import logging
import re
import time
import uuid

from flask import Flask, current_app, g, request

from .httputil import PiResponse, allowed_methods, format_allow

logger = logging.getLogger("pidrive")

CSP_API = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
CSP_DOCS = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
# Uploaded HTML/SVG must never run script on our origin.
CSP_FILE_BYTES = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; media-src 'self'; "
    "sandbox; frame-ancestors 'none'"
)
FILE_BYTES_PATH = re.compile(r"^/(files/.+|shares/[^/]+)/content$")

CORS_ALLOW_METHODS = "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS"
CORS_ALLOW_HEADERS = (
    "Authorization, Content-Type, Accept, If-Match, If-None-Match, If-Modified-Since, "
    "If-Unmodified-Since, X-Request-ID"
)
CORS_EXPOSE_HEADERS = (
    "ETag, Last-Modified, Location, Content-Location, Link, Allow, Accept-Patch, Accept-Post, "
    "Retry-After, WWW-Authenticate, Content-Disposition, X-Request-ID"
)
REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _is_preflight() -> bool:
    return (
        request.method == "OPTIONS"
        and "Origin" in request.headers
        and "Access-Control-Request-Method" in request.headers
    )


def _csp_for(path: str) -> str:
    if path == "/docs" or path.startswith("/docs/"):
        return CSP_DOCS
    if FILE_BYTES_PATH.match(path):
        return CSP_FILE_BYTES
    return CSP_API


def _accept_headers(methods: list[str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    rule = request.url_rule
    view = current_app.view_functions.get(rule.endpoint) if rule is not None else None
    if view is None:
        return headers
    if "POST" in methods and getattr(view, "accept_post", None):
        headers["Accept-Post"] = view.accept_post
    if "PATCH" in methods and getattr(view, "accept_patch", None):
        headers["Accept-Patch"] = view.accept_patch
    return headers


def _before_request():
    g.started = time.perf_counter()
    incoming = request.headers.get("X-Request-ID", "")
    g.request_id = incoming if REQUEST_ID.match(incoming) else uuid.uuid4().hex[:16]

    if request.method != "OPTIONS":
        return None
    if _is_preflight():
        # Browsers never send credentials on a preflight: answer without authentication.
        return PiResponse(status=204)
    methods = allowed_methods()
    if not methods:
        return None  # unknown path: routing raises the 404 problem
    response = PiResponse(status=204)
    response.headers["Allow"] = format_allow(methods)
    response.headers.update(_accept_headers(methods))
    return response


def _apply_cors(response) -> None:
    origin = request.headers.get("Origin")
    if not origin:
        return
    origins = current_app.extensions["pidrive"]["config"].cors_origins
    if "*" in origins:
        response.headers["Access-Control-Allow-Origin"] = "*"
    elif origin in origins:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.vary.add("Origin")
    else:
        return
    if _is_preflight():
        response.headers["Access-Control-Allow-Methods"] = CORS_ALLOW_METHODS
        response.headers["Access-Control-Allow-Headers"] = CORS_ALLOW_HEADERS
        response.headers["Access-Control-Max-Age"] = "600"
    else:
        response.headers["Access-Control-Expose-Headers"] = CORS_EXPOSE_HEADERS


def _after_request(response):
    if response.status_code == 204:
        response.headers.pop("Content-Type", None)  # nothing to describe
    response.headers["X-Request-ID"] = g.get("request_id", "-")
    response.headers["Content-Security-Policy"] = _csp_for(request.path)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    if (200 <= response.status_code < 300 or response.status_code == 304) and "Allow" not in response.headers:
        methods = allowed_methods()
        if methods:
            response.headers["Allow"] = format_allow(methods)
    _apply_cors(response)

    elapsed = (time.perf_counter() - g.get("started", time.perf_counter())) * 1000
    logger.info(
        "[%s] %s %s -> %s (%.1f ms)",
        g.get("request_id"), request.method, request.path, response.status_code, elapsed,
    )
    return response


def register_hooks(app: Flask) -> None:
    app.before_request(_before_request)
    app.after_request(_after_request)
