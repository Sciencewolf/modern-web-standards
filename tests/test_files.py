"""Folders, file metadata, file content: CRUD, permissions, preconditions, merge patch, trash."""

import io
import json
import xml.etree.ElementTree as ET

import pytest

MERGE = "application/merge-patch+json"


@pytest.fixture
def put(client, owner):
    def _put(path, data=b"hello", **headers):
        return client.put(f"/files/{path}/content", data=data, headers={**owner, **headers})

    return _put


def upload(client, headers, folder, name, data=b"data"):
    url = "/folders" if not folder else f"/folders/{folder}"
    return client.post(
        url,
        data={"file": (io.BytesIO(data), name)},
        content_type="multipart/form-data",
        headers=headers,
    )


# ---------------------------------------------------------------- folders


def test_root_folder_owner(client, owner):
    r = client.get("/folders", headers=owner)
    assert r.status_code == 200
    body = r.get_json()
    assert body["path"] == "" and body["type"] == "folder"
    assert body["_links"]["up"]["href"] == "/"
    assert "pd:upload" in body["_links"] and "edit" not in body["_links"]
    names = [i["name"] for i in body["_embedded"]["item"]]
    assert names == ["guest"]
    assert r.headers["Cache-Control"] == "private, no-cache"
    assert "Authorization" in r.headers["Vary"]


def test_guest_sees_only_guest_folder(client, owner, guest, put):
    put("private.txt")
    client.post("/folders", json={"name": "work"}, headers=owner)
    body = client.get("/folders", headers=guest).get_json()
    assert [i["name"] for i in body["_embedded"]["item"]] == ["guest"]
    assert "pd:upload" not in body["_links"]
    assert client.get("/folders/work", headers=guest).status_code == 403
    assert client.get("/files/private.txt", headers=guest).status_code == 403
    assert client.get("/files/private.txt/content", headers=guest).status_code == 403


def test_folders_require_auth(client):
    r = client.get("/folders")
    assert r.status_code == 401 and "WWW-Authenticate" in r.headers


def test_upload_creates_file_201(client, owner):
    r = upload(client, owner, "guest", "a.txt", b"abc")
    assert r.status_code == 201
    assert r.headers["Location"] == "/files/guest/a.txt"
    assert r.headers["Cache-Control"] == "no-store"
    body = r.get_json()
    assert body["size"] == 3 and body["mediaType"] == "text/plain"
    listing = client.get("/folders/guest", headers=owner).get_json()
    assert [i["name"] for i in listing["_embedded"]["item"]] == ["a.txt"]
    assert listing["_links"]["item"][0]["href"] == "/files/guest/a.txt"


def test_upload_existing_name_is_409(client, owner):
    upload(client, owner, "guest", "a.txt")
    r = upload(client, owner, "guest", "a.txt")
    assert r.status_code == 409
    assert r.get_json()["type"].endswith("/problems/conflict")


def test_upload_reserved_and_missing_part_are_422(client, owner):
    assert upload(client, owner, "guest", "content").status_code == 422
    r = client.post("/folders/guest", data={"other": "x"}, content_type="multipart/form-data", headers=owner)
    assert r.status_code == 422
    assert r.get_json()["errors"][0]["pointer"] == "#/file"


def test_guest_cannot_write(client, guest):
    assert upload(client, guest, "guest", "a.txt").status_code == 403
    assert client.post("/folders/guest", json={"name": "x"}, headers=guest).status_code == 403
    assert client.put("/files/guest/a.txt/content", data=b"x", headers=guest).status_code == 403


def test_post_with_wrong_content_type_is_415(client, owner):
    r = client.post("/folders/guest", data="x", content_type="text/plain", headers=owner)
    assert r.status_code == 415
    assert r.headers["Accept-Post"] == "multipart/form-data, application/json"


def test_create_subfolder(client, owner):
    r = client.post("/folders/guest", json={"name": "photos"}, headers=owner)
    assert r.status_code == 201
    assert r.headers["Location"] == "/folders/guest/photos"
    assert client.post("/folders/guest", json={"name": "photos"}, headers=owner).status_code == 409
    bad = client.post("/folders/guest", json={"name": "x", "color": "red"}, headers=owner)
    assert bad.status_code == 422
    malformed = client.post("/folders/guest", data="{nope", content_type="application/json", headers=owner)
    assert malformed.status_code == 400


def test_folder_paging(client, owner, put):
    for i in range(5):
        put(f"guest/f{i}.txt")
    body = client.get("/folders/guest?page=2&size=2", headers=owner).get_json()
    assert [i["name"] for i in body["_embedded"]["item"]] == ["f2.txt", "f3.txt"]
    links = body["_links"]
    assert links["prev"]["href"].endswith("page=1&size=2")
    assert links["next"]["href"].endswith("page=3&size=2")
    assert links["last"]["href"].endswith("page=3&size=2")
    assert client.get("/folders/guest?size=0", headers=owner).status_code == 400
    assert client.get("/folders/guest?page=x", headers=owner).status_code == 400


def test_protected_folders_cannot_be_deleted(client, owner):
    assert client.delete("/folders/guest", headers=owner).status_code == 409
    assert client.delete("/folders", headers=owner).status_code == 409


def test_delete_folder_moves_to_trash(app, client, owner, put):
    put("work/a.txt")
    assert client.delete("/folders/work", headers=owner).status_code == 204
    assert client.get("/folders/work", headers=owner).status_code == 404
    with app.app_context():
        from pidrive.db import get_db

        row = get_db().execute("SELECT * FROM trash").fetchone()
        assert row["original_path"] == "work" and row["type"] == "folder"
        assert json.loads(row["meta"])[0]["path"] == "work/a.txt"


def test_put_on_folder_is_405_with_allow(client, owner):
    r = client.put("/folders/guest", headers=owner)
    assert r.status_code == 405
    assert r.headers["Allow"] == "GET, HEAD, POST, DELETE, OPTIONS"


# ---------------------------------------------------------------- paths


@pytest.mark.parametrize("path", ["/files/..%2Fsecret", "/files/a/../b", "/folders/a//b"])
def test_traversal_is_400(client, owner, path):
    r = client.get(path, headers=owner)
    assert r.status_code == 400, r.get_json()


def test_hidden_files_are_invisible(client, owner):
    assert client.get("/files/.pidrive.sqlite3/content", headers=owner).status_code == 404
    assert client.get("/folders/.trash", headers=owner).status_code == 404


def test_file_vs_folder_confusion_is_404(client, owner, put):
    put("guest/a.txt")
    assert client.get("/files/guest", headers=owner).status_code == 404
    assert client.get("/folders/guest/a.txt", headers=owner).status_code == 404


# ---------------------------------------------------------------- content


def test_put_creates_then_replaces(client, owner, put):
    r = put("docs/a.txt", b"one")
    assert r.status_code == 201
    assert r.headers["Location"] == "/files/docs/a.txt"
    r = put("docs/a.txt", b"two")
    assert r.status_code == 204
    assert r.headers["ETag"]
    assert client.get("/files/docs/a.txt/content", headers=owner).data == b"two"


def test_put_preconditions(client, owner, put):
    put("a.txt", b"one")
    assert put("a.txt", b"x", **{"If-None-Match": "*"}).status_code == 412
    assert put("new.txt", b"x", **{"If-None-Match": "*"}).status_code == 201
    etag = client.get("/files/a.txt/content", headers=owner).headers["ETag"]
    assert put("a.txt", b"two", **{"If-Match": '"stale"'}).status_code == 412
    assert put("a.txt", b"two", **{"If-Match": etag}).status_code == 204


def test_put_conflicts(client, owner, put):
    put("a.txt")
    assert put("a.txt/b.txt").status_code == 409  # parent is a file
    assert put("guest").status_code == 409  # a folder lives there


def test_content_conditional_get(client, owner, put):
    put("a.txt", b"hello")
    r = client.get("/files/a.txt/content", headers=owner)
    assert r.status_code == 200 and r.data == b"hello"
    assert r.headers["Cache-Control"] == "private, no-cache"
    assert r.headers["Content-Security-Policy"].endswith("sandbox; frame-ancestors 'none'")
    assert "Last-Modified" in r.headers and r.headers["Accept-Ranges"] == "bytes"
    etag, last_modified = r.headers["ETag"], r.headers["Last-Modified"]

    not_modified = client.get("/files/a.txt/content", headers={**owner, "If-None-Match": etag})
    assert not_modified.status_code == 304 and not_modified.data == b""
    assert not_modified.headers["ETag"] == etag
    assert not_modified.headers["Last-Modified"] == last_modified
    assert not_modified.headers["Cache-Control"] == "private, no-cache"

    by_date = client.get("/files/a.txt/content", headers={**owner, "If-Modified-Since": last_modified})
    assert by_date.status_code == 304


def test_content_range_and_download(client, owner, put):
    put("a.txt", b"0123456789")
    r = client.get("/files/a.txt/content", headers={**owner, "Range": "bytes=2-4"})
    assert r.status_code == 206 and r.data == b"234"
    d = client.get("/files/a.txt/content?download=1", headers=owner)
    assert d.headers["Content-Disposition"].startswith("attachment")


def test_content_406(client, owner, put):
    put("a.txt")
    r = client.get("/files/a.txt/content", headers={**owner, "Accept": "image/png"})
    assert r.status_code == 406
    assert r.get_json()["available"] == ["text/plain"]


def test_patch_on_content_is_405(client, owner, put):
    put("a.txt")
    r = client.patch("/files/a.txt/content", headers=owner)
    assert r.status_code == 405
    assert r.headers["Allow"] == "GET, HEAD, PUT, OPTIONS"


# ---------------------------------------------------------------- metadata


def test_file_metadata_links(client, owner, guest, put):
    put("guest/a.pdf", b"%PDF")
    body = client.get("/files/guest/a.pdf", headers=owner).get_json()
    links = body["_links"]
    assert body["mediaType"] == "application/pdf" and body["tags"] == []
    assert links["up"]["href"] == "/folders/guest"
    assert links["enclosure"]["href"] == "/files/guest/a.pdf/content"
    assert {"edit", "edit-media", "pd:create-share"} <= set(links)
    assert body["_embedded"]["pd:shares"] == []

    guest_body = client.get("/files/guest/a.pdf", headers=guest).get_json()
    assert not {"edit", "edit-media", "pd:create-share"} & set(guest_body["_links"])
    assert "_embedded" not in guest_body


def test_file_metadata_xml(client, owner, put):
    put("a.txt")
    r = client.get("/files/a.txt", headers={**owner, "Accept": "application/hal+xml"})
    root = ET.fromstring(r.data)
    assert root.get("href") == "/files/a.txt"
    assert root.find("tags") is not None
    assert {"edit-media", "enclosure"} <= {link.get("rel") for link in root.findall("link")}


def test_metadata_conditional_get(client, owner, put):
    put("a.txt")
    etag = client.get("/files/a.txt", headers=owner).headers["ETag"]
    assert client.get("/files/a.txt", headers={**owner, "If-None-Match": etag}).status_code == 304


def test_merge_patch(client, owner, put):
    put("a.txt")
    r = client.patch(
        "/files/a.txt",
        data=json.dumps({"description": "hello", "tags": ["x", "y"]}),
        content_type=MERGE,
        headers=owner,
    )
    assert r.status_code == 200
    assert r.get_json()["description"] == "hello" and r.get_json()["tags"] == ["x", "y"]

    r = client.patch("/files/a.txt", data=json.dumps({"description": None}), content_type=MERGE, headers=owner)
    assert r.get_json()["description"] is None and r.get_json()["tags"] == ["x", "y"]


def test_merge_patch_rename_moves_resource(client, owner, put):
    put("a.txt")
    client.patch("/files/a.txt", data=json.dumps({"tags": ["keep"]}), content_type=MERGE, headers=owner)
    r = client.patch("/files/a.txt", data=json.dumps({"name": "b.txt"}), content_type=MERGE, headers=owner)
    assert r.status_code == 200
    assert r.headers["Location"] == "/files/b.txt"
    assert r.get_json()["tags"] == ["keep"]
    assert client.get("/files/a.txt", headers=owner).status_code == 404

    put("c.txt")
    clash = client.patch("/files/c.txt", data=json.dumps({"name": "b.txt"}), content_type=MERGE, headers=owner)
    assert clash.status_code == 409


def test_merge_patch_errors(client, owner, guest, put):
    put("a.txt")
    wrong_type = client.patch("/files/a.txt", json={"description": "x"}, headers=owner)
    assert wrong_type.status_code == 415
    assert wrong_type.headers["Accept-Patch"] == MERGE

    invalid = client.patch(
        "/files/a.txt",
        data=json.dumps({"name": None, "size": 3, "tags": "x"}),
        content_type=MERGE,
        headers=owner,
    )
    assert invalid.status_code == 422
    pointers = {e["pointer"] for e in invalid.get_json()["errors"]}
    assert pointers == {"#/name", "#/size", "#/tags"}

    assert client.patch("/files/a.txt", data="[1]", content_type=MERGE, headers=owner).status_code == 422
    assert client.patch("/files/a.txt", data="{", content_type=MERGE, headers=owner).status_code == 400
    assert client.patch("/files/a.txt", data="{}", content_type=MERGE, headers=guest).status_code == 403


def test_patch_if_match(client, owner, put):
    put("a.txt")
    etag = client.get("/files/a.txt", headers=owner).headers["ETag"]
    stale = client.patch(
        "/files/a.txt", data="{}", content_type=MERGE, headers={**owner, "If-Match": '"nope"'}
    )
    assert stale.status_code == 412
    ok = client.patch("/files/a.txt", data="{}", content_type=MERGE, headers={**owner, "If-Match": etag})
    assert ok.status_code == 200


def test_options_reports_accept_headers(client):
    assert client.options("/files/a.txt").headers["Accept-Patch"] == MERGE
    folder = client.options("/folders/guest")
    assert folder.headers["Accept-Post"] == "multipart/form-data, application/json"
    assert folder.headers["Allow"] == "GET, HEAD, POST, DELETE, OPTIONS"


def test_delete_file_to_trash(client, owner, put):
    put("a.txt")
    assert client.delete("/files/a.txt", headers={**owner, "If-Match": '"nope"'}).status_code == 412
    assert client.delete("/files/a.txt", headers=owner).status_code == 204
    assert client.get("/files/a.txt", headers=owner).status_code == 404


def test_data_survives_restart(tmp_path, client, owner, put):
    from pidrive import create_app

    put("a.txt")
    client.patch("/files/a.txt", data=json.dumps({"description": "kept"}), content_type=MERGE, headers=owner)
    restarted = create_app(client.application.extensions["pidrive"]["config"]).test_client()
    assert restarted.get("/files/a.txt", headers=owner).get_json()["description"] == "kept"


def test_unicode_names_are_kept(client, owner, put):
    r = upload(client, owner, "guest", "árvíztűrő tükörfúrógép.txt")
    assert r.status_code == 201
    assert r.headers["Location"] == "/files/guest/%C3%A1rv%C3%ADzt%C5%B1r%C5%91%20t%C3%BCk%C3%B6rf%C3%BAr%C3%B3g%C3%A9p.txt"
    assert client.get(r.headers["Location"], headers=owner).get_json()["name"] == "árvíztűrő tükörfúrógép.txt"
    assert put("guest/ő.txt").status_code == 201


@pytest.mark.parametrize("name", ["a:b.txt", "a*b", ".hidden", "x\x01y"])
def test_bad_names_are_422(client, owner, name):
    assert upload(client, owner, "guest", name).status_code == 422
