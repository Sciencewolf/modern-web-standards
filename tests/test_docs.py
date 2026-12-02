"""The OpenAPI description, its consistency with the routes, and the Swagger UI."""

import re
from pathlib import Path

import pytest
import yaml
from openapi_spec_validator import validate

SPEC_PATH = Path(__file__).resolve().parents[1] / "openapi.yaml"
# Flask argument names that the description calls differently.
PARAM_NAMES = {"share_id": "id", "trash_id": "id", "type_": "type"}
HTTP_METHODS = {"get", "head", "post", "put", "patch", "delete", "options"}


@pytest.fixture(scope="module")
def spec():
    return yaml.safe_load(SPEC_PATH.read_text())


def test_spec_is_valid_openapi_31(spec):
    assert spec["openapi"].startswith("3.1")
    validate(spec)


def _spec_path(rule) -> str:
    def repl(match):
        name = match.group(1)
        return "{" + PARAM_NAMES.get(name, name) + "}"

    return re.sub(r"<(?:[a-z]+:)?([a-z_]+)>", repl, rule.rule)


def test_every_route_and_method_is_documented(app, spec):
    routed: dict[str, set[str]] = {}
    for rule in app.url_map.iter_rules():
        routed.setdefault(_spec_path(rule), set()).update(m.lower() for m in rule.methods)
    documented = {path: set(ops) & HTTP_METHODS for path, ops in spec["paths"].items()}
    assert routed == documented


def test_every_documented_operation_has_responses(spec):
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            if method in HTTP_METHODS:
                assert op["responses"], f"{method.upper()} {path}"


def test_openapi_is_served(client):
    r = client.get("/openapi.yaml")
    assert r.status_code == 200
    assert r.mimetype == "application/yaml"
    assert r.headers["Cache-Control"] == "public, no-cache"
    assert yaml.safe_load(r.data)["info"]["title"] == "Pi Drive"
    assert client.get("/openapi.yaml", headers={"If-None-Match": r.headers["ETag"]}).status_code == 304
    assert client.get("/openapi.yaml", headers={"Accept": "application/json"}).status_code == 406


def test_swagger_ui_page_has_relaxed_csp_and_no_inline_script(client):
    r = client.get("/docs")
    assert r.status_code == 200 and r.mimetype == "text/html"
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "'unsafe-eval'" not in csp
    html = r.get_data(as_text=True)
    assert re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html) == []
    for asset in re.findall(r'(?:src|href)="(/docs/[^"]+)"', html):
        a = client.get(asset)
        assert a.status_code == 200, asset
        assert a.headers["Cache-Control"] == "public, max-age=86400"
        assert "script-src 'self'" in a.headers["Content-Security-Policy"]


def test_swagger_initializer_points_at_spec(client):
    js = client.get("/docs/swagger-initializer.js").get_data(as_text=True)
    assert 'url: "/openapi.yaml"' in js and '"options"' in js


def test_unknown_docs_asset_is_404(client):
    assert client.get("/docs/index.html").status_code == 404
    assert client.get("/docs/LICENSE").status_code == 404


def test_api_csp_stays_strict(client):
    assert client.get("/openapi.yaml").headers["Content-Security-Policy"].startswith("default-src 'none'; frame")
