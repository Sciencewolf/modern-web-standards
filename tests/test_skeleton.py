"""Cross-cutting behaviour of the skeleton: negotiation, problems, auth, OPTIONS/HEAD, CORS, CSP, caching."""

import xml.etree.ElementTree as ET

import pytest

from .conftest import basic

API_PATHS = ["/", "/rels/me", "/problems/conflict"]


def test_entry_point_defaults_to_hal_json(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.content_type == "application/hal+json"
    links = r.get_json()["_links"]
    for rel in ("self", "pd:root-folder", "pd:shares", "pd:trash", "pd:me", "service-desc", "service-doc"):
        assert rel in links
    assert 'rel="service-desc"' in r.headers["Link"]


@pytest.mark.parametrize(
    "accept,expected",
    [
        ("*/*", "application/hal+json"),
        ("application/json", "application/json"),
        ("application/hal+xml", "application/hal+xml"),
        ("application/xml", "application/xml"),
        ("text/html,application/xhtml+xml,*/*;q=0.8", "application/hal+json"),
        # Chrome's real header ranks application/xml (0.9) above */* (0.8)
        ("text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8", "application/xml"),
    ],
)
def test_negotiation(client, accept, expected):
    r = client.get("/", headers={"Accept": accept})
    assert r.status_code == 200
    assert r.mimetype == expected
    assert "Accept" in r.headers["Vary"]


def test_hal_xml_shape(client):
    r = client.get("/", headers={"Accept": "application/hal+xml"})
    root = ET.fromstring(r.data)
    assert root.tag == "resource" and root.get("href") == "/"
    rels = {link.get("rel") for link in root.findall("link")}
    assert {"curies", "pd:root-folder", "service-desc"} <= rels
    assert root.findtext("name") == "Pi Drive"


def test_406_is_problem_json(client):
    r = client.get("/", headers={"Accept": "text/csv"})
    assert r.status_code == 406
    assert r.mimetype == "application/problem+json"
    body = r.get_json()
    assert body["status"] == 406 and body["instance"] == "/" and body["requestId"]
    assert "application/hal+json" in body["available"]
    assert r.headers["Cache-Control"] == "no-store"


def test_problem_xml_when_client_prefers_xml(client):
    r = client.get("/nope", headers={"Accept": "application/xml"})
    assert r.status_code == 404
    assert r.mimetype == "application/problem+xml"
    root = ET.fromstring(r.data)
    assert root.tag == "{urn:ietf:rfc:7807}problem"
    assert root.findtext("{urn:ietf:rfc:7807}status") == "404"


def test_405_has_allow_and_problem(client):
    r = client.delete("/")
    assert r.status_code == 405
    assert r.mimetype == "application/problem+json"
    assert r.headers["Allow"] == "GET, HEAD, OPTIONS"


def test_401_without_credentials(client):
    r = client.get("/me")
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"].startswith('Basic realm="Pi Drive"')
    assert r.mimetype == "application/problem+json"


@pytest.mark.parametrize(
    "header",
    ["Basic Zm9vOmJhcg==", "Basic !!!", "Bearer abc", basic(("aron", "wrong"))["Authorization"]],
)
def test_wrong_credentials_are_401_even_on_public_resources(client, header):
    r = client.get("/", headers={"Authorization": header})
    assert r.status_code == 401
    assert "WWW-Authenticate" in r.headers


def test_me_owner_and_guest(client, owner, guest):
    r = client.get("/me", headers=owner)
    assert r.status_code == 200
    body = r.get_json()
    assert body["role"] == "owner" and body["canWrite"] is True
    assert "pd:trash" in body["_links"]
    assert r.headers["Cache-Control"] == "private, no-cache"
    assert "Authorization" in r.headers["Vary"]

    body = client.get("/me", headers=guest).get_json()
    assert body["role"] == "guest" and body["canWrite"] is False
    assert "pd:trash" not in body["_links"]
    assert body["readableFolders"] == ["guest"]


def test_conditional_get_304(client):
    first = client.get("/")
    etag = first.headers["ETag"]
    r = client.get("/", headers={"If-None-Match": etag})
    assert r.status_code == 304
    assert r.data == b""
    assert r.headers["ETag"] == etag
    assert r.headers["Cache-Control"] == "public, max-age=3600"
    assert "Content-Security-Policy" in r.headers


def test_etag_differs_per_media_type(client):
    json_tag = client.get("/").headers["ETag"]
    xml_tag = client.get("/", headers={"Accept": "application/xml"}).headers["ETag"]
    assert json_tag != xml_tag


def test_unknown_rel_and_problem_type_are_404(client):
    assert client.get("/rels/nope").status_code == 404
    assert client.get("/problems/nope").status_code == 404


def test_problem_type_is_dereferenceable(client):
    body = client.get("/problems/validation-error").get_json()
    assert body["status"] == 422
    assert body["type"].endswith("/problems/validation-error")


def test_every_route_supports_options_and_head(app, client):
    for rule in app.url_map.iter_rules():
        if rule.arguments:
            continue
        assert "OPTIONS" in rule.methods and "HEAD" in rule.methods, rule
        r = client.options(rule.rule)
        assert r.status_code == 204, rule
        assert "OPTIONS" in r.headers["Allow"]
        assert "Content-Type" not in r.headers


@pytest.mark.parametrize("path", API_PATHS + ["/health"])
def test_head_matches_get_headers(client, path):
    get = client.get(path)
    head = client.head(path)
    assert head.status_code == get.status_code
    assert head.data == b""
    for name in ("Content-Type", "Content-Length", "ETag", "Cache-Control"):
        assert head.headers.get(name) == get.headers.get(name)


@pytest.mark.parametrize("path", API_PATHS + ["/health", "/me", "/nope"])
def test_csp_and_cache_control_on_every_get(client, path):
    r = client.get(path)
    assert r.headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert r.headers["Cache-Control"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Request-ID"]


def test_cors_preflight_without_credentials(client):
    r = client.options(
        "/me",
        headers={
            "Origin": "https://app.example",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert r.status_code == 204
    assert r.headers["Access-Control-Allow-Origin"] == "*"
    assert "Authorization" in r.headers["Access-Control-Allow-Headers"]
    assert "PATCH" in r.headers["Access-Control-Allow-Methods"]


def test_cors_on_authenticated_and_error_responses(client, owner):
    ok = client.get("/me", headers={**owner, "Origin": "https://app.example"})
    assert ok.headers["Access-Control-Allow-Origin"] == "*"
    assert "ETag" in ok.headers["Access-Control-Expose-Headers"]
    err = client.get("/me", headers={"Origin": "https://app.example"})
    assert err.status_code == 401
    assert err.headers["Access-Control-Allow-Origin"] == "*"
    assert "WWW-Authenticate" in err.headers["Access-Control-Expose-Headers"]


def test_request_id_is_echoed(client):
    r = client.get("/", headers={"X-Request-ID": "abc-123"})
    assert r.headers["X-Request-ID"] == "abc-123"


def test_no_session_cookie(client, owner):
    r = client.get("/me", headers=owner)
    assert "Set-Cookie" not in r.headers
