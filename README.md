# Pi Drive

Pi Drive is a personal file storage service that runs in Docker on a Raspberry Pi, published
through a Cloudflare Tunnel. It is a RESTful Web API at **Level 3 of the Richardson Maturity
Model**: a client only needs the entry point `/` and discovers everything else by following
HAL links.

Pi Drive has three kinds of users:

- **Owner:** the one real user, who may read and write everything.
- **Guest:** an account for demos and read-only clients. It may only read inside the guest
  folder and can never change anything.
- **Anyone with a share link:** can download one shared file without an account.

Stack: Python 3.13, Flask 3, SQLite, gunicorn. API description: OpenAPI 3.1 with a
self-hosted Swagger UI. Tests: pytest and a Bruno collection.

---

## Contents

1. [Quick start](#quick-start)
2. [Resources](#resources)
3. [REST constraints](#rest-constraints)
4. [Richardson Maturity Model](#richardson-maturity-model)
5. [Hypermedia](#hypermedia)
6. [Content negotiation](#content-negotiation)
7. [Methods and semantics](#methods-and-semantics)
8. [Status codes](#status-codes)
9. [Error handling](#error-handling)
10. [Caching](#caching)
11. [Authentication and authorization](#authentication-and-authorization)
12. [Security](#security)
13. [Persistence](#persistence)
14. [API documentation](#api-documentation)
15. [Testing](#testing)
16. [Requirement checklist](#requirement-checklist)
17. [Design decisions](#design-decisions)

---

## Quick start

### Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
DATA_DIR=./data .venv/bin/flask --app server run --port 8080
```

You can also use the production server locally:

```bash
DATA_DIR=./data .venv/bin/gunicorn server:app --bind 127.0.0.1:8080 --workers 1 --threads 8
```

Then open:

- <http://localhost:8080/>: the entry point.
- <http://localhost:8080/docs>: Swagger UI (use **Authorize** for Basic auth).

### Demo users

| User | Role | Development password (only if the env var is not set) |
|---|---|---|
| `aron` (`OWNER_USER`) | owner: read and write everything | `owner-dev-password` |
| `guest` (`GUEST_USER`) | guest: read-only, only inside `GUEST_FOLDER` | `guest-dev-password` |

The development passwords exist only for local runs, and the server logs a warning when it
uses them. In a real deployment set `OWNER_PASSWORD` and `GUEST_PASSWORD`; see
[`.env.example`](.env.example) for all settings.

### Docker

```bash
docker build -t pi-drive .
docker run -d --name pi-drive -p 8080:8080 \
  -v "$PWD/data:/app/data" \
  -e OWNER_PASSWORD=change-me -e GUEST_PASSWORD=change-me-too \
  -e TRUST_PROXY=1 \
  pi-drive
```

The image runs gunicorn as an unprivileged user, and its `HEALTHCHECK` calls `GET /health`.
`TRUST_PROXY=1` is only needed behind a reverse proxy (cloudflared): with it, the app takes the
client address and scheme from the forwarded headers.

### Raspberry Pi with Cloudflare Tunnel

The live demo runs at **<https://mwsdemo.martonaron.dev>**, next to other containers on the same Pi.

```bash
git clone https://github.com/Sciencewolf/modern-web-standards.git
cd modern-web-standards
./deploy.sh
```

`deploy.sh` does the following:

1. Builds the image and labels it with the git commit.
2. Creates `/srv/pi-drive/data` and gives it to the container user.
3. On the first run, generates random `OWNER_PASSWORD` and `GUEST_PASSWORD` into
   `/etc/pi-drive/prod.env` (mode 600). Later deploys reuse them.
4. Starts the container with `--restart unless-stopped` on `127.0.0.1:8090` (not reachable from
   the network, only through the tunnel) and `TRUST_PROXY=1`.
5. Waits for the Docker health check.

`./deploy.sh stop` removes the container but keeps the data and the secrets.

To publish the container, the existing `cloudflared` tunnel gets one more ingress rule, placed
before the catch-all rule:

```yaml
ingress:
  - hostname: mwsdemo.martonaron.dev
    service: http://localhost:8090
  # ... existing rules ...
  - service: http_status:404
```

A DNS route connects the hostname to the tunnel (a proxied `CNAME` to
`<TUNNEL_ID>.cfargotunnel.com`):

```bash
cloudflared tunnel route dns <TUNNEL_NAME_OR_ID> mwsdemo.martonaron.dev
```

Cloudflare terminates HTTPS, and `cloudflared` forwards to the container. The app takes the
original scheme, host and client address from the forwarded headers, so problem `type` URIs
are `https://mwsdemo.martonaron.dev/problems/...`. The Bruno `pi` environment points at the live
demo; it only touches its own `guest/bruno-test` and `bruno-private` folders and removes them
afterwards.

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `/app/data` | storage root (a bind mount on the Pi) |
| `DB_PATH` | `$DATA_DIR/.pidrive.sqlite3` | SQLite database (hidden, never listed or served) |
| `OWNER_USER` / `OWNER_PASSWORD` | `aron` / dev default | the owner account |
| `GUEST_USER` / `GUEST_PASSWORD` | `guest` / dev default | the guest account |
| `GUEST_FOLDER` | `guest` | the only top-level folder the guest may read; created on startup |
| `CORS_ORIGINS` | `*` | comma-separated allowed origins |
| `MAX_UPLOAD_MB` | `512` | request body limit (larger bodies get `413`) |
| `RATE_LIMIT` | `30 per minute` | limit for `POST` on folders and shares, per client |
| `TRUST_PROXY` | `0` | number of reverse proxies in front of the app |

### Tests

```bash
.venv/bin/python -m pytest -q
```

For the Bruno collection, start the server on port 8080 first, then:

```bash
cp bruno/.env.example bruno/.env
```

```bash
cd bruno && npx @usebruno/cli@4.3.0 run --env local -r
```

---

## Resources

| # | URI pattern | Methods | Kind | Auth |
|---|---|---|---|---|
| 1 | `/` | GET HEAD OPTIONS | entry point | public |
| 2 | `/folders`, `/folders/{path}` | GET HEAD POST DELETE OPTIONS | **collection** of entries (folders and files) | owner, or guest inside the guest folder; writes: owner |
| 3 | `/files/{path}` | GET HEAD PATCH DELETE OPTIONS | **item**: file metadata | as above |
| 4 | `/files/{path}/content` | GET HEAD PUT OPTIONS | the file's bytes | as above |
| 5 | `/shares` | GET HEAD POST OPTIONS | **collection** of share links | owner |
| 6 | `/shares/{id}` | GET HEAD DELETE OPTIONS | **item**: a share link | owner (DELETE: only its creator) |
| 7 | `/shares/{id}/content` | GET HEAD OPTIONS | the shared bytes | public: the id is the secret |
| 8 | `/trash` | GET HEAD DELETE OPTIONS | **collection** of deleted entries | owner |
| 9 | `/trash/{id}` | GET HEAD POST DELETE OPTIONS | **item**: a deleted file or folder | owner |
| 10 | `/me` | GET HEAD OPTIONS | the authenticated user | any user |
| 11 | `/rels/{rel}` | GET HEAD OPTIONS | documentation of an extension link relation | public |
| 12 | `/problems/{type}` | GET HEAD OPTIONS | documentation of a problem type | public |
| 13 | `/openapi.yaml`, `/docs`, `/docs/{asset}` | GET HEAD OPTIONS | OpenAPI description, Swagger UI | public |
| 14 | `/health` | GET HEAD OPTIONS | liveness probe for Docker | public |

The resource types are related to each other:

- **Folder and file (containment):** a folder lists its entries in `item` links, and each entry
  links back to its folder with `up` and `collection`.
- **File and share:** a share points to its file with `related`. The file embeds its active
  shares (`_embedded["pd:shares"]`). Renaming a file carries its shares to the new path, and
  deleting the file revokes them.
- **File or folder and trash entry:** a trash entry remembers the original path, and
  `POST /trash/{id}` puts the entry back there.

---

## REST constraints

Pi Drive satisfies all of Roy Fielding's REST constraints. Code-on-demand, the optional one,
is used only by the documentation.

### Client-server

The API only stores files and describes them. How the files are presented is up to the
client. Swagger UI, the Bruno collection, `curl` and any future web or CLI client all use the
same API and know nothing about the server's internals: they never see that the files live
on a bind mount, or that the metadata lives in SQLite. The server, in turn, knows nothing
about the clients' screens. The two sides can change independently as long as the uniform
interface stays the same.

### Stateless

Every request carries everything needed to understand it:

- **Credentials:** HTTP Basic credentials go in the `Authorization` header of every request.
  The server keeps no session, sets no cookies and has no `secret_key`. The predecessor
  project used a signed session cookie to remember which profile folders were unlocked; this
  was removed because it was conversational state stored on behalf of the client.
- **Pagination:** the page and the page size are in the URI (`?page=2&size=20`), and the
  `next` / `prev` links carry them.
- **Rename and restore:** these tell the client the new URI in `Location`; there is no
  "current folder" on the server.

The server does keep some state, but none of it is client session state:

- **Resource state:** the files on disk, and in SQLite the file metadata, the shares and the
  trash. This is the data the API is about.
- **Rate-limit counters:** a per-address budget. No request depends on an earlier one to be
  understood; the only effect is that a client over the limit receives `429`.

A pytest test (`test_no_session_cookie`) asserts that no response sets a cookie.

### Cacheable

Every `GET` and `HEAD` response says whether and how it may be cached (`Cache-Control`). Every
representation also carries a validator, so caches can revalidate it with a conditional request:

- **API representations:** a strong `ETag` computed from the body bytes and the media type.
  The XML and JSON variants therefore have different ETags.
- **File bytes:** a strong `ETag` and a `Last-Modified` header.

A cache that sends `If-None-Match` or `If-Modified-Since` back receives `304 Not Modified`.
Representations that depend on the user say so with `Vary: Accept, Authorization`, and they
are marked `private`. The server sits behind Cloudflare, so a `public` response to an
authenticated request could be served from the shared cache to someone else. See
[Caching](#caching) for the full table.

### Uniform interface

The four sub-constraints:

- **Identification of resources.** Every resource has its own URI pattern (see the resource
  table above). A file's metadata (`/files/{path}`) and its bytes (`/files/{path}/content`)
  are deliberately two resources with two URIs.
- **Manipulation through representations.** Clients change resources only by sending
  representations:
  - the new bytes of a file: `PUT /files/{path}/content`;
  - a JSON Merge Patch of a file's metadata: `PATCH /files/{path}`;
  - a multipart upload or a `{"name": ...}` document: `POST /folders/{path}`;
  - a share request that references the file by its URI: `POST /shares`.
- **Self-descriptive messages.** Each message explains itself with standard means:
  - methods with their RFC 9110 semantics;
  - registered media types (`application/hal+json`, `application/hal+xml`,
    `application/merge-patch+json`, `application/problem+json`, ...);
  - accurate status codes;
  - `Allow`, `Accept-Post` and `Accept-Patch`, which tell the client what it can send;
  - `Location` on `201` responses;
  - RFC 9457 problem details for every error.
- **Hypermedia as the engine of application state (HATEOAS).** The client follows links.
  Reaching the bytes of a file from scratch takes four requests and no knowledge of the URI
  structure:
  1. `GET /` → follow `_links["pd:root-folder"]`.
  2. `GET /folders` → follow `_embedded.item[name=guest]._links.self`.
  3. `GET /folders/guest` → follow the file's `_links.self`.
  4. `GET /files/guest/a.pdf` → follow `_links.enclosure` to `/files/guest/a.pdf/content`.

  Controls appear only when they can be used. The owner gets `edit`, `edit-media`,
  `pd:upload` and `pd:create-share`; the guest gets none of them, because it may not write.
  The Bruno folder *01 Discovery* walks the API this way: every URI it uses is taken from
  the previous response.

### Layered system

A request passes through several layers: the client, Cloudflare's edge, the Cloudflare
Tunnel (`cloudflared`), Docker's port mapping, gunicorn, and finally Flask. The client
cannot tell how many layers there are and does not need to. The API helps the intermediaries
behave correctly:

- **Shared caches:** `Cache-Control` and `Vary` are set so that shared caches never mix up
  users. Revocable share downloads are `private`, so Cloudflare does not keep serving them
  after a revoke.
- **Edge filtering:** the layers can act on their own. A URL that climbs above the site root at the
  HTTP level, such as `/files/..%2F..%2Fetc%2Fpasswd`, is rejected by Cloudflare's edge with an HTML
  `400` before it ever reaches the Pi. A traversal that only shows up after decoding inside the
  path (`/files/a%2F..%2F..%2Fsecret.txt`) reaches the API, which answers with its own
  `400` problem document. The Bruno request uses the second form so it tests the API itself.
- **Proxies:** `TRUST_PROXY` tells the app how many proxies to trust for the client address
  and scheme. Behind the tunnel the rate limiter keys on `CF-Connecting-IP`.

### Code-on-demand (optional)

The API itself does not require it. The interactive documentation at `/docs` is the one
place where the server sends JavaScript (the vendored Swagger UI) that the client runs.

---

## Richardson Maturity Model

| Level | How Pi Drive meets it |
|---|---|
| 1: Resources | Many resources, each with its own URI (folders, files, file content, shares, trash entries, users, documentation). |
| 2: HTTP verbs | `GET`/`HEAD` are safe, `PUT`/`DELETE` are idempotent, `POST` creates, `PATCH` applies a merge patch, `OPTIONS` lists methods; the status codes are accurate (`201` + `Location`, `204`, `304`, `401` vs `403`, `409`, `412`, ...). |
| 3: Hypermedia controls | HAL `_links` on every representation, a single entry point, IANA link relations, documented extension relations, controls that depend on permissions. |

---

## Hypermedia

### Format

The API uses HAL ([draft-kelly-json-hal](https://www.ietf.org/archive/id/draft-kelly-json-hal-11.html))
in JSON, and HAL XML (draft-michaud-xml-hal) for clients that want XML. On top of the body
links, the entry point sends a `Link` header with `service-desc` and `service-doc`.

A file as the owner sees it (`GET /files/guest/report.pdf`, `Accept: application/hal+json`):

```json
{
  "name": "report.pdf",
  "path": "guest/report.pdf",
  "type": "file",
  "size": 13,
  "mediaType": "application/pdf",
  "description": "Quarterly report",
  "tags": ["work"],
  "createdAt": "2026-12-02T10:02:37Z",
  "modifiedAt": "2026-12-02T10:02:37Z",
  "_links": {
    "self": {"href": "/files/guest/report.pdf"},
    "curies": [{"name": "pd", "href": "/rels/{rel}", "templated": true}],
    "up": {"href": "/folders/guest"},
    "collection": {"href": "/folders/guest"},
    "enclosure": {"href": "/files/guest/report.pdf/content", "type": "application/pdf"},
    "edit": {"href": "/files/guest/report.pdf", "title": "PATCH application/merge-patch+json or DELETE"},
    "edit-media": {"href": "/files/guest/report.pdf/content", "title": "PUT the new bytes"},
    "pd:create-share": {"href": "/shares", "title": "POST application/json {\"file\": \"/files/guest/report.pdf\"}"}
  },
  "_embedded": {"pd:shares": []}
}
```

The same resource with `Accept: application/hal+xml`:

```xml
<?xml version='1.0' encoding='utf-8'?>
<resource href="/files/guest/report.pdf">
  <link rel="curies" name="pd" href="/rels/{rel}" templated="true" />
  <link rel="up" href="/folders/guest" />
  <link rel="collection" href="/folders/guest" />
  <link rel="enclosure" href="/files/guest/report.pdf/content" type="application/pdf" />
  <link rel="edit" href="/files/guest/report.pdf" title="PATCH application/merge-patch+json or DELETE" />
  <link rel="edit-media" href="/files/guest/report.pdf/content" title="PUT the new bytes" />
  <link rel="pd:create-share" href="/shares" title="POST application/json {&quot;file&quot;: &quot;/files/guest/report.pdf&quot;}" />
  <name>report.pdf</name>
  <path>guest/report.pdf</path>
  <type>file</type>
  <size>13</size>
  <mediaType>application/pdf</mediaType>
  <description>Quarterly report</description>
  <tags>
    <tag>work</tag>
  </tags>
  <createdAt>2026-12-02T10:02:37Z</createdAt>
  <modifiedAt>2026-12-02T10:02:37Z</modifiedAt>
</resource>
```

### Link relations

These relations come from the
[IANA link relations registry](https://www.iana.org/assignments/link-relations/); 15 distinct
ones are used:

| Relation | Where | Points to |
|---|---|---|
| `self` | everywhere | the resource itself |
| `up` | folder, file, trash entry, `/me`, docs resources | the parent folder or owning resource |
| `item` | folders, `/shares`, `/trash` | the members (also embedded in `_embedded.item`) |
| `collection` | file, folder, share, trash entry | the collection the item belongs to |
| `edit` | file, folder, share, trash entry (owner only) | the URI to PATCH or DELETE |
| `edit-media` | file (owner only) | `/files/{path}/content`, where the new bytes are PUT |
| `enclosure` | file, folder entries, share | where the bytes are downloaded |
| `related` | share | the shared file's metadata |
| `first`, `prev`, `next`, `last` | folders, `/shares`, `/trash` | pagination |
| `service-desc` | entry point (body and `Link` header) | `/openapi.yaml` |
| `service-doc` | entry point (body and `Link` header) | `/docs` |

Extension relations use the CURIE `pd`. Each one is documented at `/rels/{rel}`, so it can be
dereferenced:

| Relation | Where | Meaning |
|---|---|---|
| `pd:root-folder` | entry point, `/me` | the storage root |
| `pd:folder`, `pd:file` | entry point (templated), `/me` | a folder or file by path |
| `pd:shares`, `pd:trash` | entry point, `/me` (owner) | the share and trash collections |
| `pd:me` | entry point | the authenticated user |
| `pd:upload` | folder (owner only) | POST target for uploads and subfolders |
| `pd:create-share` | file (owner only) | POST target to share this file |
| `pd:restore` | trash entry | POST target that restores the entry |
| `pd:shares` (embedded) | file (owner only) | the file's active shares |

---

## Content negotiation

| Media type | Used for |
|---|---|
| `application/hal+json` | default for every API resource |
| `application/json` | the same document, when explicitly asked for |
| `application/hal+xml`, `application/xml` | HAL XML |
| `application/problem+json`, `application/problem+xml` | errors; XML when the client prefers XML |
| the file's own type | `/files/{path}/content`, `/shares/{id}/content` |
| `application/yaml` | `/openapi.yaml` |

The server picks the representation with `Accept` (RFC 9110 §12.5.1), and responses that
depend on it carry `Vary: Accept`. With no `Accept` header, or `*/*`, the answer is
`application/hal+json`. Browsers are a good example of negotiation at work: Chrome sends
`text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8`. HTML is not offered, and
`application/xml` (q=0.9) ranks above `*/*` (q=0.8), so a browser receives **HAL XML**, exactly
as its own `Accept` header asks. Clients that send no `Accept`, or only `*/*`, get HAL JSON. When no
offered type is acceptable the answer is `406`, and the problem document lists the types
that are available:

```bash
curl -i http://localhost:8080/ -H 'Accept: application/hal+xml'
curl -i http://localhost:8080/ -H 'Accept: text/csv'          # 406, "available": [...]
```

---

## Methods and semantics

| Resource | GET/HEAD | POST | PUT | PATCH | DELETE | OPTIONS |
|---|---|---|---|---|---|---|
| `/` | ✓ | | | | | ✓ |
| `/folders[/{path}]` | ✓ | upload file / create subfolder | | | to trash | ✓ (+`Accept-Post`) |
| `/files/{path}` | ✓ | | | merge patch | to trash | ✓ (+`Accept-Patch`) |
| `/files/{path}/content` | ✓ | | create or replace | | | ✓ |
| `/shares` | ✓ | create share | | | | ✓ (+`Accept-Post`) |
| `/shares/{id}` | ✓ | | | | revoke | ✓ |
| `/shares/{id}/content` | ✓ | | | | | ✓ |
| `/trash` | ✓ | | | | empty | ✓ |
| `/trash/{id}` | ✓ | restore | | | delete permanently | ✓ |
| `/me`, `/rels/*`, `/problems/*`, docs, `/health` | ✓ | | | | | ✓ |

Every other method gets `405` with an `Allow` header. Notes on the semantics (RFC 9110):

- **PUT** `/files/{path}/content` stores the request body as the file. It is idempotent:
  repeating it leaves the same state. It answers `201` + `Location` when it creates the file
  and `204` when it replaces it, and missing parent folders are created. The client chooses
  the URI, which is why PUT is the right method here.
- **POST** `/folders/{path}` creates a **new** member whose URI the server determines (the
  uploaded file's name, cleaned up). If the name is already taken the answer is `409`,
  because overwriting is PUT's job. POST is also used to restore a trash entry and to create
  a share: neither is idempotent, and the server chooses the result's URI (or restores
  something in another place).
- **PATCH** `/files/{path}` takes `application/merge-patch+json` (RFC 7396) and applies it to
  `{"name", "description", "tags"}`:
  - `null` removes a member, so `description` becomes null. Removing `name` is `422`.
  - Arrays (`tags`) are replaced as a whole.
  - Changing `name` renames the file. The response then carries the new URI in `Location`
    and `Content-Location`.
  - Read-only or unknown members (`size`, `path`, ...) are `422`.
- **DELETE** on files and folders moves them to the trash (`204`). Repeating it gives `404`,
  but the state stays the same, so DELETE is still idempotent. `DELETE /trash/{id}` and
  `DELETE /trash` delete permanently.
- **OPTIONS** answers `204` with `Allow` (and `Accept-Post` / `Accept-Patch`) and needs no
  authentication, because it only reveals the method list.
- **HEAD** returns exactly the headers of the corresponding GET (Content-Length, ETag,
  Cache-Control), without a body.

---

## Status codes

Every code below appears in at least one Bruno request.

| Code | When | Bruno request |
|---|---|---|
| 200 | GET, PATCH | *01 Discovery / Entry point*, *05 / JSON Merge Patch description and tags* |
| 201 + `Location` | upload, subfolder, PUT create, share, restore | *03 / Upload hello.txt*, *06 / PUT creates a file*, *07 / Create a share*, *08 / Restore via pd:restore* |
| 204 | DELETE, PUT replace, OPTIONS | *06 / PUT again replaces it*, *07 / Owner revokes the share*, *01 / OPTIONS entry point* |
| 206 | byte range | *06 / Range request is 206* |
| 304 | conditional GET by ETag and by date | *05 / Conditional GET with If-None-Match is 304*, *06 / If-Modified-Since is 304* |
| 400 | malformed JSON, bad paging parameters, path traversal | *05 / Malformed JSON is 400*, *10 / Path traversal is 400* |
| 401 + `WWW-Authenticate` | no credentials, wrong credentials | *04 / No credentials is 401*, *04 / Wrong password is 401 even on a public resource* |
| 403 | guest writes, guest outside the guest folder, guest on shares/trash, not the share's creator | *04 / Guest opens an owner-only folder is 403*, *07 / Guest cannot revoke the share* |
| 404 | unknown resource, hidden file, revoked share | *10 / Unknown route is a 404 problem*, *07 / Revoked share link is 404* |
| 405 + `Allow` | unsupported method | *03 / PUT on a folder is 405*, *10 / Method not allowed is 405 with Allow* |
| 406 | no acceptable representation | *02 / Accept text/csv is 406* |
| 409 | name taken, protected folder, rename collision, restore onto an occupied path | *03 / Upload hello.txt again is 409*, *03 / Deleting the guest folder is 409* |
| 410 | expired share | pytest `test_expired_share_is_410` (a share lives at least one hour) |
| 412 | `If-Match` mismatch, `If-None-Match: *` on an existing file | *05 / PATCH with stale If-Match is 412*, *06 / PUT with If-None-Match * on an existing file is 412* |
| 413 | body above `MAX_UPLOAD_MB` | handled by Werkzeug and turned into a problem document; not in Bruno (it would need a large upload) |
| 415 + `Accept-Post`/`Accept-Patch` | wrong `Content-Type` | *05 / PATCH with application/json is 415*, *07 / Share with text/plain is 415* |
| 422 | invalid merge patch result, invalid share or folder request | *05 / PATCH removing the name is 422*, *07 / Share an unknown file is 422* |
| 429 + `Retry-After` | rate limit | pytest `test_rate_limit_429` (Bruno does not hammer the server) |

---

## Error handling

Every error, including Werkzeug's own (`404`, `405`, `413`, ...) and unexpected `500`s, is
an RFC 9457 problem details document. The format follows `Accept`: `application/problem+xml`
when the client prefers XML, `application/problem+json` otherwise. Every problem has
`instance` (the request path) and `requestId` (also in the `X-Request-ID` header, to match
log lines). Errors are `Cache-Control: no-store` and still carry the CORS and CSP headers.

```json
{
  "type": "http://localhost:8080/problems/validation-error",
  "title": "Validation failed",
  "status": 422,
  "detail": "The request content is invalid.",
  "instance": "/shares",
  "requestId": "b3dc6fc26bd24cdb",
  "errors": [
    {"pointer": "#/file", "detail": "must be the URI of an existing file, e.g. /files/guest/a.pdf"},
    {"pointer": "#/expiresInHours", "detail": "must be an integer from 1 to 720"}
  ]
}
```

```xml
<?xml version='1.0' encoding='utf-8'?>
<problem xmlns="urn:ietf:rfc:7807">
  <type>about:blank</type>
  <title>Not Found</title>
  <status>404</status>
  <detail>The requested URL was not found on the server. ...</detail>
  <instance>/nope</instance>
  <requestId>d76e7d829e2e43e4</requestId>
</problem>
```

Plain HTTP errors use `about:blank`. The API-specific types are documented at
`/problems/{type}`:

| Type | Status | Meaning |
|---|---|---|
| `malformed-request` | 400 | invalid JSON, invalid query parameters, `..` in a path |
| `validation-error` | 422 | invalid content; `errors[]` with JSON Pointers |
| `conflict` | 409 | name taken, protected folder, occupied restore path |
| `share-expired` | 410 | the share link expired |
| `rate-limited` | 429 | too many requests; see `Retry-After` |

---

## Caching

| Resource | `Cache-Control` | Validators |
|---|---|---|
| `/` | `public, max-age=3600` (identical for every user) | ETag |
| `/rels/*`, `/problems/*`, `/docs/{asset}` | `public, max-age=86400` | ETag |
| `/openapi.yaml`, `/docs` | `public, no-cache` | ETag |
| folders, file metadata, `/me`, `/shares*`, `/trash*` | `private, no-cache` + `Vary: Accept, Authorization` | ETag |
| file content | `private, no-cache` | strong ETag, `Last-Modified`, `Accept-Ranges: bytes` |
| `/shares/{id}/content` | `private, no-cache` (revocable, must not stay in Cloudflare) | ETag, `Last-Modified` |
| `/health`, `201` responses, all errors | `no-store` | - |

Conditional requests (RFC 9110 §13):

1. `GET /files/guest/a.txt/content` → `200`, `ETag: "b5f6..."`, `Last-Modified: ...`.
2. The same request with `If-None-Match: "b5f6..."` → `304`, no body. The `304` keeps `ETag`,
   `Cache-Control`, `Vary` and `Last-Modified`.
3. `If-Modified-Since` works the same way. If both headers are present, `If-None-Match` wins.
4. **Optimistic locking:** `PUT .../content` or `PATCH /files/...` with `If-Match: "<old etag>"`
   gets `412` if someone changed the resource in the meantime. With
   `PUT .../content` + `If-None-Match: *`, the request only creates the file: `412` if it
   already exists.

---

## Authentication and authorization

Authentication is HTTP Basic (RFC 7617) and stateless. It is acceptable here because:

- the public site is HTTPS-only (Cloudflare);
- the assignment explicitly allows it;
- it lets every request carry its own credentials, which the stateless constraint requires.

Passwords come from environment variables; in memory only their SHA-256 hashes are kept, and
they are compared in constant time.

| Operation | anonymous | guest | owner |
|---|---|---|---|
| `/`, docs, `/rels/*`, `/problems/*`, `/openapi.yaml`, `/health` | ✓ | ✓ | ✓ |
| `/me` | 401 | ✓ | ✓ |
| read folders/files inside `GUEST_FOLDER` | 401 | ✓ | ✓ |
| read anything else | 401 | **403** | ✓ |
| `POST`/`PUT`/`PATCH`/`DELETE` on folders and files | 401 | **403** | ✓ |
| `/shares`, `/shares/{id}`, `/trash*` | 401 | **403** | ✓ |
| `DELETE /shares/{id}` | 401 | 403 | ✓ **only if `createdBy` is this user** |
| `GET /shares/{id}/content` | ✓ | ✓ | ✓ |

The rules:

- **401 or 403:** `401` (with `WWW-Authenticate: Basic realm="Pi Drive", charset="UTF-8"`)
  means "who are you?": the credentials are missing or wrong. `403` means "I know who you
  are, and you may not".
- **Wrong credentials:** present but wrong credentials are never treated as anonymous; they
  get `401` even on public resources.
- **Two kinds of restriction:** the API restricts by role (the guest is read-only and limited
  to its folder) and by identity. Revoking a share is checked as
  `share.created_by == user.username`, not as a role check.
- **Hidden entries:** the guest does not even see folders it cannot read. They are left out
  of its root listing instead of being shown without links.

```bash
curl -i http://localhost:8080/me                                 # 401
curl -i -u guest:GUEST_PASSWORD http://localhost:8080/me         # 200, role guest
curl -i -u guest:GUEST_PASSWORD -X DELETE http://localhost:8080/files/guest/a.txt   # 403
```

---

## Security

### CORS

CORS works for every operation, including the authenticated ones, and for error responses:

- **Allowed origins:** `CORS_ORIGINS`, `*` by default.
- **Preflights** (`OPTIONS` with `Origin` and `Access-Control-Request-Method`) get `204`
  without authentication, because browsers never send credentials on a preflight. The
  answer contains:
  - `Access-Control-Allow-Methods: GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS`;
  - `Access-Control-Allow-Headers: Authorization, Content-Type, Accept, If-Match, If-None-Match, ...`.
    `Authorization` must be listed explicitly: the `*` wildcard does not cover it.
  - `Access-Control-Max-Age: 600`.
- **Actual responses** (errors included) carry `Access-Control-Allow-Origin` and
  `Access-Control-Expose-Headers`, so scripts can read `ETag`, `Location`, `Allow`,
  `WWW-Authenticate`, `Retry-After` and the rest.
- **No credentials mode:** `Access-Control-Allow-Credentials` is never combined with `*`. It is
  not needed, because `fetch` sends an explicit `Authorization` header without credentials mode.

### Content-Security-Policy

Every response has a CSP. There are three policies:

| Responses | Policy | Why |
|---|---|---|
| API (JSON, XML, problems) | `default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'` | data is never rendered as an active page |
| `/docs`, `/docs/*` (Swagger UI) | `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; ...` | Swagger UI needs its own scripts and styles and must call the API |
| file bytes (`/files/*/content`, `/shares/*/content`) | `default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; media-src 'self'; sandbox; frame-ancestors 'none'` | **user content**: an uploaded `evil.html` or a scripted SVG is served from our origin; `sandbox` and `default-src 'none'` stop it from running script with access to the API |

Swagger UI is vendored (swagger-ui-dist 5.35.0, no CDN), and its start-up code is a separate
file (`/docs/swagger-initializer.js`). Because there is no inline `<script>`,
`script-src 'self'` is enough and `unsafe-inline` / `unsafe-eval` are not needed. Every
response also has `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.

### Storage

- **Path traversal:** paths are validated segment by segment. `..`, `.` and empty segments
  are `400`, and every path is checked again after resolution to stay inside `DATA_DIR`.
- **Hidden entries:** names starting with `.` do not exist for the API (`404`). This
  protects the SQLite database, the trash directory and temporary upload files.
- **Symlinks** are never listed or followed.
- **Atomic writes:** uploads and PUTs go to a temporary file first and are swapped in with
  `os.replace`, so a broken upload never leaves half a file. Bodies above `MAX_UPLOAD_MB`
  are `413`, even for chunked uploads.
- **Rate limiting:** Flask-Limiter limits `POST` on folders and shares (`RATE_LIMIT`, default
  30 per minute per client). Over the limit the answer is a `429` problem with
  `Retry-After`. Reads are never limited.

---

## Persistence

- **Files** are plain files under `DATA_DIR`, a bind mount on the Pi.
- **Metadata** lives in SQLite (`$DATA_DIR/.pidrive.sqlite3`, WAL mode), in three tables:
  - `file_meta`: description, tags, creator and timestamps per file;
  - `shares`: id, path, creator, expiry, download counter;
  - `trash`: original path, type, size, who deleted it and when, and the metadata needed to
    restore it.
- **Trashed entries** are moved to `DATA_DIR/.trash/{id}` and stay there until they are
  restored or purged.
- **Renames** update the metadata and the shares in the same step.
- **Files copied onto the disk by hand** work too: their metadata falls back to the
  filesystem.

Everything survives a restart, and two tests show it:

- pytest `test_data_survives_restart` creates a file with a description, builds a new app
  instance on the same data directory and reads the description back;
- the Bruno run proves that shares and trash entries are read from the database across
  separate requests.

---

## API documentation

- **`/openapi.yaml`** ([`openapi.yaml`](openapi.yaml)) is an OpenAPI 3.1 description. It
  covers every resource and every method, `HEAD` and `OPTIONS` included, plus the parameters,
  request bodies (multipart, JSON, merge patch, raw bytes), all four representation media
  types, the response headers (`ETag`, `Location`, `Allow`, `Accept-Post`, `Accept-Patch`,
  `Retry-After`, ...), every status code with its problem details schema, and the Basic
  security scheme. It is checked with `openapi-spec-validator`, and a pytest test compares
  it with Flask's URL map, so no route or method can be missing.
- **`/docs`** is the interactive Swagger UI. Use **Authorize** to send Basic credentials.
  "Try it out" works for every method, including `HEAD` and `OPTIONS`.

---

## Testing

### pytest

Run it with `pytest -q`; 104 tests take about a second. They cover:

- negotiation edge cases (none, `*/*`, the browser header, XML, `text/csv`);
- the problem format of every error class;
- OPTIONS and HEAD on every route;
- CSP and `Cache-Control` on every GET;
- 304 by ETag and by date;
- PUT with 201, 204 and 412;
- merge patch with rename, 409 and 422;
- trash and restore, share expiry (410) and the creator-only revoke;
- rate limiting (429), path traversal and Unicode file names;
- persistence across a restart;
- spec validity and the route/spec comparison.

### Bruno

The collection in [`bruno/`](bruno) has 99 requests in 11 folders. Each one asserts the
status code, the headers and the body, and the non-obvious ones have a `docs` block that
names the requirement they prove.

| Folder | Demonstrates |
|---|---|
| 01 Discovery | entry point, HEAD, OPTIONS, navigation by following links, `/rels`, `/problems`, OpenAPI, Swagger UI |
| 02 Content negotiation | HAL JSON, JSON, HAL XML, XML, `*/*`, 406, problem+xml |
| 03 Folders and upload | POST JSON and multipart (201 + Location), 409, paging links, 415, 422, OPTIONS with `Accept-Post`, 405 |
| 04 Authentication and authorization | 401 (missing and wrong), `/me` per role, guest limits (403), links that depend on permissions |
| 05 File metadata and PATCH | ETag, 304, merge patch with `If-Match`, 412, 415, 422 with pointers, 400, rename with a new `Location` |
| 06 File content and conditional requests | PUT 201 and 204, `If-None-Match` and `If-Modified-Since` (304), HEAD, Range (206), 412 twice, 406, 405 |
| 07 Shares | create by file URI, public download, 304, 422, 415, guest 403, creator-only revoke, 404 after revoke |
| 08 Trash | delete, 404, trash listing, restore (201 + Location), permanent delete |
| 09 CORS and security headers | preflight, exposed headers on success and error, the three CSP policies |
| 10 Errors | 404 problem, traversal (400), hidden file (404), bad paging (400), 405 |
| 99 Cleanup | removes everything the run created, so it can run again right away |

The collection runs headless and passes twice in a row against a freshly started server.
`bruno/.env` holds the passwords; it is git-ignored, and the committed
`bruno/.env.example` contains only the development defaults.

---

## Requirement checklist

| Requirement | Where it is satisfied | Bruno request(s) |
|---|---|---|
| Stateless, no session | Basic auth on every request, no cookie or secret key (`pidrive/auth.py`) | 04 / No credentials is 401 |
| README explains each constraint | [REST constraints](#rest-constraints) | - |
| Single entry point + navigation | `GET /` (`pidrive/api/root.py`) | 01 / Entry point → Follow pd:root-folder → Follow item to the guest folder |
| HAL (or Link header) | HAL JSON and HAL XML (`pidrive/negotiation.py`), `Link` header on `/` | 01 / Entry point, 02 / Accept hal+xml |
| ≥ 5 IANA link relations | 15 used (see [Link relations](#link-relations)) | 05 / Get file metadata, 07 / Create a share |
| ≥ 5 resource types, 2 related entities | 14 URI patterns; folder ⟷ file ⟷ share, trash | 03, 05, 07, 08 |
| JSON/XML + `Accept` negotiation, 406 | `pidrive/negotiation.py` | 02 Content negotiation |
| OPTIONS everywhere, GET + HEAD | `pidrive/hooks.py` (OPTIONS), Flask HEAD; pytest over every route | 01 / HEAD entry point, 03 / OPTIONS folder |
| POST/PUT, DELETE | folders, content, shares, trash | 03, 06, 07, 08 |
| PATCH with JSON Merge Patch | `PATCH /files/{path}` (`pidrive/patch.py`) | 05 / JSON Merge Patch description and tags |
| 201 + Location, 401 vs 403, 406, 415 | everywhere it applies | 03 / Upload hello.txt, 04, 02 / Accept text/csv is 406, 05 / PATCH with application/json is 415 |
| RFC 9457 for all errors | `pidrive/problems.py` (API, Werkzeug and 500 errors) | 10 Errors, 02 / Error as problem+xml |
| `Cache-Control` on all GETs | `represent()` + default `no-store` (`pidrive/hooks.py`) | 01 / Entry point, 06 / Download content |
| Conditional GET, 304 | ETag on every representation, plus Last-Modified on bytes | 05 / Conditional GET…, 06 / If-None-Match is 304, 06 / If-Modified-Since is 304 |
| Persistence across restart | files + SQLite (`pidrive/db.py`) | pytest `test_data_survives_restart` |
| Auth, 2+ users, identity/permission restriction | owner + guest, guest folder, creator-only revoke | 04, 07 / Guest cannot revoke the share |
| CORS incl. authenticated operations | `pidrive/hooks.py` | 09 / CORS preflight…, 09 / Authenticated request with Origin |
| CSP on all responses, relaxed for Swagger UI | three policies in `pidrive/hooks.py` | 09 / Strict CSP…, 09 / Relaxed CSP…, 09 / Uploaded HTML is sandboxed |
| OpenAPI + Swagger UI | `openapi.yaml`, `/docs` (`pidrive/api/docs.py`) | 01 / OpenAPI description, 01 / Swagger UI |
| Bruno incl. errors and conditional requests | `bruno/` | all folders |

---

## Design decisions

Ambiguous points, the reading that was chosen, and deliberate deviations:

- **Guest model.** There is one plain storage tree. The owner may do everything; the guest
  may only read inside `GUEST_FOLDER`. Folders the guest cannot read are hidden from its
  listings rather than shown without links.
- **Protected folders.** The storage root and the guest folder cannot be deleted (`409`).
- **Hidden paths are 404, traversal is 400.** A dot-segment (`.pidrive.sqlite3`, `.trash`)
  is reported as not existing, so clients cannot probe for it. `..` and empty segments are
  rejected as malformed.
- **Unicode file names.** Names keep their accents (`árvíztűrő.txt`); only `/ \ : * ? " < > |`,
  control characters and a leading `.` are rejected. Werkzeug's `secure_filename` was not
  used because it strips non-ASCII letters.
- **The name `content` is reserved for files**, because `/files/{path}/content` is the
  bytes sub-resource. A route converter makes sure the metadata route never matches a path
  ending in `/content`, so `PATCH`/`DELETE` there give `405` instead of hitting the wrong
  resource.
- **POST never overwrites.** An upload onto an existing name is `409`; replacing a file is
  PUT's job.
- **PATCH is strict.** Unknown and read-only members are `422` instead of being ignored,
  because a merge patch must describe a valid target document.
- **`OPTIONS` needs no authentication.** It reveals only the method list, and CORS
  preflights cannot carry credentials anyway.
- **`If-Match` on JSON resources** matches the ETag of any media type variant, because a
  client may have fetched the XML.
- **The entry point is the same for every user**, so it can be `public`. Everything that
  depends on the user is deeper in the API and is `private`.
- **Share downloads are `private`, not `public`.** Otherwise Cloudflare could keep serving a
  revoked link.
- **Browsers get XML.** The server honours the `q` values exactly (RFC 9110) instead of
  special-casing browsers. Chrome ranks `application/xml` above `*/*`, so it receives HAL XML.
- **`/health` is not negotiated.** It is always plain JSON for the Docker `HEALTHCHECK`.
- **Not in Bruno:** `410`, `413` and `429`. A share lives at least one hour, and the other
  two would need a huge upload or flooding the server. pytest covers all three.
