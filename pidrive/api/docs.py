"""/openapi.yaml, the Swagger UI page /docs and its vendored assets /docs/{asset}."""

from __future__ import annotations

import mimetypes
from functools import lru_cache
from pathlib import Path

from flask import Blueprint, request

from ..auth import current_user
from ..httputil import PiResponse, make_etag
from ..problems import ApiProblem

bp = Blueprint("docs", __name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = PROJECT_ROOT / "openapi.yaml"
SWAGGER_DIR = Path(__file__).resolve().parents[1] / "static" / "swagger-ui"
ASSETS = {
    "swagger-ui-bundle.js",
    "swagger-ui.css",
    "swagger-initializer.js",
    "favicon-16x16.png",
    "favicon-32x32.png",
}
YAML_TYPES = ["application/yaml", "application/openapi+yaml", "text/yaml"]


@lru_cache(maxsize=None)
def _read(path: Path) -> bytes:
    return path.read_bytes()


def _static(body: bytes, content_type: str, cache_control: str) -> PiResponse:
    response = PiResponse(body)
    response.headers["Content-Type"] = content_type
    response.headers["Cache-Control"] = cache_control
    response.set_etag(make_etag(content_type, body))
    response.make_conditional(request)
    return response


def _negotiate(offers: list[str]) -> str:
    accept = request.accept_mimetypes
    if not accept:
        return offers[0]
    best = accept.best_match(offers)
    if best is None:
        raise ApiProblem(406, "This resource is not available in the requested media type.", available=offers)
    return best


@bp.get("/openapi.yaml")
def openapi():
    current_user()
    media_type = _negotiate(YAML_TYPES)
    response = _static(_read(SPEC_PATH), f"{media_type}; charset=utf-8", "public, no-cache")
    response.vary.add("Accept")
    return response


@bp.get("/docs")
def docs():
    current_user()
    _negotiate(["text/html"])
    return _static(_read(SWAGGER_DIR / "index.html"), "text/html; charset=utf-8", "public, no-cache")


@bp.get("/docs/<asset>")
def docs_asset(asset: str):
    current_user()
    if asset not in ASSETS:
        raise ApiProblem(404, "No such documentation asset.")
    content_type = mimetypes.guess_type(asset)[0] or "application/octet-stream"
    if content_type.startswith("text/") or content_type.endswith("javascript"):
        content_type += "; charset=utf-8"
    return _static(_read(SWAGGER_DIR / asset), content_type, "public, max-age=86400")
