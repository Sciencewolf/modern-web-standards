"""Rate limiting of the operations that create things (uploads, subfolders, shares).

The counters are server state, but not client session state: no request depends on an earlier one.
"""

from __future__ import annotations

from flask import current_app, request
from flask_limiter import Limiter


def client_key() -> str:
    config = current_app.extensions["pidrive"]["config"]
    # Behind the Cloudflare Tunnel the real client address is in CF-Connecting-IP.
    if config.trust_proxy and request.headers.get("CF-Connecting-IP"):
        return request.headers["CF-Connecting-IP"]
    return request.remote_addr or "unknown"


def creation_limit() -> str:
    return current_app.extensions["pidrive"]["config"].rate_limit


limiter = Limiter(key_func=client_key, storage_uri="memory://", headers_enabled=True)

# Decorator for views: only POST is limited, reads are never throttled.
limit_creation = limiter.limit(creation_limit, methods=["POST"])
