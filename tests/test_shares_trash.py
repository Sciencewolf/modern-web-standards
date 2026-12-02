"""Shares (incl. public download and expiry), trash (restore, purge) and rate limiting."""

import json

import pytest

from pidrive import create_app
from pidrive.config import Config

from .conftest import GUEST, OWNER


@pytest.fixture
def put(client, owner):
    def _put(path, data=b"hello"):
        r = client.put(f"/files/{path}/content", data=data, headers=owner)
        assert r.status_code in (201, 204)

    return _put


@pytest.fixture
def share(client, owner, put):
    def _share(path="guest/a.txt", **extra):
        put(path)
        r = client.post("/shares", json={"file": f"/files/{path}", **extra}, headers=owner)
        assert r.status_code == 201, r.get_json()
        return r

    return _share


# ---------------------------------------------------------------- shares


def test_create_share(client, owner, share):
    r = share(expiresInHours=2)
    body = r.get_json()
    assert r.headers["Location"] == f"/shares/{body['id']}"
    assert body["file"] == "/files/guest/a.txt" and body["createdBy"] == OWNER[0]
    assert body["downloads"] == 0 and body["expired"] is False
    links = body["_links"]
    assert links["related"]["href"] == "/files/guest/a.txt"
    assert links["enclosure"]["href"] == f"/shares/{body['id']}/content"
    assert "edit" in links


def test_share_accepts_absolute_file_uri(client, owner, put):
    put("a.txt")
    r = client.post("/shares", json={"file": "http://localhost/files/a.txt"}, headers=owner)
    assert r.status_code == 201


def test_share_shows_up_on_the_file(client, owner, share):
    share_id = share().get_json()["id"]
    embedded = client.get("/files/guest/a.txt", headers=owner).get_json()["_embedded"]["pd:shares"]
    assert [s["id"] for s in embedded] == [share_id]


def test_share_validation(client, owner, put):
    put("a.txt")
    r = client.post(
        "/shares", json={"file": "/files/nope.txt", "expiresInHours": 0, "color": 1}, headers=owner
    )
    assert r.status_code == 422
    assert {e["pointer"] for e in r.get_json()["errors"]} == {"#/file", "#/expiresInHours", "#/color"}
    assert client.post("/shares", json={"file": "/files/a.txt/content"}, headers=owner).status_code == 422
    assert client.post("/shares", json={"file": "/folders/guest"}, headers=owner).status_code == 422
    assert client.post("/shares", json={"file": "/files/a.txt", "expiresInHours": True}, headers=owner).status_code == 422
    assert client.post("/shares", json=[1], headers=owner).status_code == 422


def test_share_415_and_400(client, owner):
    r = client.post("/shares", data="file=/files/a.txt", content_type="text/plain", headers=owner)
    assert r.status_code == 415 and r.headers["Accept-Post"] == "application/json"
    assert client.post("/shares", data="{", content_type="application/json", headers=owner).status_code == 400


def test_shares_are_owner_only(client, guest, share):
    share_id = share().get_json()["id"]
    assert client.get("/shares").status_code == 401
    assert client.get("/shares", headers=guest).status_code == 403
    assert client.get(f"/shares/{share_id}", headers=guest).status_code == 403
    assert client.delete(f"/shares/{share_id}", headers=guest).status_code == 403


def test_list_shares(client, owner, share):
    share("guest/a.txt")
    share("guest/b.txt")
    body = client.get("/shares?size=1", headers=owner).get_json()
    assert body["totalItems"] == 2 and body["totalPages"] == 2
    assert len(body["_embedded"]["item"]) == 1 and "next" in body["_links"]


def test_public_download_counts_and_revocation(client, owner, share):
    share_id = share().get_json()["id"]
    r = client.get(f"/shares/{share_id}/content")  # no credentials
    assert r.status_code == 200 and r.data == b"hello"
    assert r.headers["Cache-Control"] == "private, no-cache"
    assert "sandbox" in r.headers["Content-Security-Policy"]
    etag = r.headers["ETag"]
    assert client.get(f"/shares/{share_id}/content", headers={"If-None-Match": etag}).status_code == 304
    assert client.get(f"/shares/{share_id}", headers=owner).get_json()["downloads"] == 1

    assert client.delete(f"/shares/{share_id}", headers=owner).status_code == 204
    assert client.get(f"/shares/{share_id}/content").status_code == 404


def test_wrong_credentials_on_public_download_are_401(client, share):
    share_id = share().get_json()["id"]
    r = client.get(f"/shares/{share_id}/content", headers={"Authorization": "Basic Zm9vOmJhcg=="})
    assert r.status_code == 401


def test_expired_share_is_410(app, client, share):
    share_id = share().get_json()["id"]
    with app.app_context():
        from pidrive.db import get_db

        db = get_db()
        db.execute("UPDATE shares SET expires_at = '2000-01-01T00:00:00Z' WHERE id = ?", (share_id,))
        db.commit()
    r = client.get(f"/shares/{share_id}/content")
    assert r.status_code == 410
    assert r.get_json()["type"].endswith("/problems/share-expired")


def test_only_the_creator_may_revoke(app, client, owner, share):
    share_id = share().get_json()["id"]
    with app.app_context():
        from pidrive.db import get_db

        db = get_db()
        db.execute("UPDATE shares SET created_by = 'someone-else' WHERE id = ?", (share_id,))
        db.commit()
    assert client.delete(f"/shares/{share_id}", headers=owner).status_code == 403


def test_rename_carries_shares_and_trash_drops_them(client, owner, share):
    share_id = share().get_json()["id"]
    client.patch(
        "/files/guest/a.txt", data=json.dumps({"name": "b.txt"}),
        content_type="application/merge-patch+json", headers=owner,
    )
    assert client.get(f"/shares/{share_id}", headers=owner).get_json()["file"] == "/files/guest/b.txt"
    assert client.get(f"/shares/{share_id}/content").data == b"hello"
    client.delete("/files/guest/b.txt", headers=owner)
    assert client.get(f"/shares/{share_id}", headers=owner).status_code == 404


# ---------------------------------------------------------------- trash


def _trash_id(client, owner):
    items = client.get("/trash", headers=owner).get_json()["_embedded"]["item"]
    return items[0]["id"]


def test_trash_listing_and_entry(client, owner, put):
    put("guest/a.txt")
    client.delete("/files/guest/a.txt", headers=owner)
    body = client.get("/trash", headers=owner).get_json()
    assert body["totalItems"] == 1
    entry = body["_embedded"]["item"][0]
    assert entry["originalPath"] == "guest/a.txt" and entry["deletedBy"] == OWNER[0]
    r = client.get(f"/trash/{entry['id']}", headers=owner)
    assert r.status_code == 200
    assert r.get_json()["_links"]["pd:restore"]["href"] == f"/trash/{entry['id']}"


def test_restore_file_with_metadata(client, owner, put):
    put("a.txt")
    client.patch(
        "/files/a.txt", data=json.dumps({"description": "keep me"}),
        content_type="application/merge-patch+json", headers=owner,
    )
    client.delete("/files/a.txt", headers=owner)
    trash_id = _trash_id(client, owner)
    r = client.post(f"/trash/{trash_id}", headers=owner)
    assert r.status_code == 201
    assert r.headers["Location"] == "/files/a.txt"
    assert r.get_json()["description"] == "keep me"
    assert client.get(f"/trash/{trash_id}", headers=owner).status_code == 404


def test_restore_folder_recreates_parents(client, owner, put):
    put("work/deep/a.txt")
    client.delete("/folders/work/deep", headers=owner)
    client.delete("/folders/work", headers=owner)
    items = client.get("/trash", headers=owner).get_json()["_embedded"]["item"]
    deep = next(i for i in items if i["originalPath"] == "work/deep")
    r = client.post(f"/trash/{deep['id']}", headers=owner)
    assert r.status_code == 201 and r.headers["Location"] == "/folders/work/deep"
    assert client.get("/files/work/deep/a.txt/content", headers=owner).data == b"hello"


def test_restore_onto_occupied_path_is_409(client, owner, put):
    put("a.txt", b"old")
    client.delete("/files/a.txt", headers=owner)
    put("a.txt", b"new")
    assert client.post(f"/trash/{_trash_id(client, owner)}", headers=owner).status_code == 409


def test_permanent_delete_and_empty(client, owner, put):
    for name in ("a.txt", "b.txt"):
        put(name)
        client.delete(f"/files/{name}", headers=owner)
    assert client.delete(f"/trash/{_trash_id(client, owner)}", headers=owner).status_code == 204
    assert client.get("/trash", headers=owner).get_json()["totalItems"] == 1
    assert client.delete("/trash", headers=owner).status_code == 204
    assert client.get("/trash", headers=owner).get_json()["totalItems"] == 0
    assert client.get("/folders/.trash", headers=owner).status_code == 404


def test_trash_is_owner_only(client, guest):
    assert client.get("/trash").status_code == 401
    assert client.get("/trash", headers=guest).status_code == 403
    assert client.delete("/trash", headers=guest).status_code == 403


def test_trash_options(client):
    r = client.options("/trash/abc")
    assert r.headers["Allow"] == "GET, HEAD, POST, DELETE, OPTIONS"
    assert client.options("/trash").headers["Allow"] == "GET, HEAD, DELETE, OPTIONS"


# ---------------------------------------------------------------- rate limiting


def test_rate_limit_429(tmp_path, owner):
    app = create_app(
        Config(
            data_dir=tmp_path / "d", db_path=tmp_path / "d" / "db.sqlite3",
            owner_user=OWNER[0], owner_password=OWNER[1],
            guest_user=GUEST[0], guest_password=GUEST[1],
            rate_limit="2 per minute", testing=True,
        )
    )
    client = app.test_client()
    statuses = [
        client.post("/folders/guest", json={"name": f"f{i}"}, headers=owner).status_code for i in range(3)
    ]
    assert statuses == [201, 201, 429]
    r = client.post("/folders/guest", json={"name": "x"}, headers=owner)
    assert r.mimetype == "application/problem+json"
    assert r.get_json()["type"].endswith("/problems/rate-limited")
    assert int(r.headers["Retry-After"]) > 0
    # reads are never limited
    assert client.get("/folders/guest", headers=owner).status_code == 200
