"""Stateless HTTP Basic authentication and the authorization rules.

Every request carries its own credentials; nothing about the client is remembered between requests.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from dataclasses import dataclass

from flask import current_app, g, request

from .problems import ApiProblem

REALM = 'Basic realm="Pi Drive", charset="UTF-8"'
OWNER = "owner"
GUEST = "guest"


@dataclass(frozen=True)
class User:
    username: str
    role: str  # OWNER or GUEST

    @property
    def is_owner(self) -> bool:
        return self.role == OWNER

    @property
    def can_write(self) -> bool:
        return self.is_owner


@dataclass(frozen=True)
class Account:
    user: User
    password_hash: bytes


def _hash(password: str) -> bytes:
    return hashlib.sha256(password.encode("utf-8")).digest()


def build_accounts(config) -> dict[str, Account]:
    return {
        config.owner_user: Account(User(config.owner_user, OWNER), _hash(config.owner_password)),
        config.guest_user: Account(User(config.guest_user, GUEST), _hash(config.guest_password)),
    }


def unauthorized(detail: str) -> ApiProblem:
    return ApiProblem(401, detail, headers={"WWW-Authenticate": REALM})


def forbidden(detail: str) -> ApiProblem:
    return ApiProblem(403, detail)


def _authenticate() -> User | None:
    header = request.headers.get("Authorization")
    if header is None:
        return None
    scheme, _, param = header.strip().partition(" ")
    if scheme.lower() != "basic" or not param.strip():
        raise unauthorized("Only the Basic authentication scheme is supported.")
    try:
        decoded = base64.b64decode(param.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise unauthorized("The Basic credentials are not valid base64-encoded UTF-8.") from None
    username, sep, password = decoded.partition(":")
    if not sep:
        raise unauthorized("The Basic credentials must have the form username:password.")

    accounts: dict[str, Account] = current_app.extensions["pidrive"]["accounts"]
    account = accounts.get(username)
    # Compare against a dummy hash for unknown users too, so timing does not reveal usernames.
    expected = account.password_hash if account else _hash("\0unknown-user\0")
    if not hmac.compare_digest(_hash(password), expected) or account is None:
        raise unauthorized("Wrong username or password.")
    return account.user


def current_user() -> User | None:
    """The authenticated user, or None for anonymous requests.

    Credentials that are present but wrong always give 401, even on public resources.
    """
    if "user_checked" not in g:
        g.user = _authenticate()
        g.user_checked = True
    return g.user


def require_user() -> User:
    user = current_user()
    if user is None:
        raise unauthorized("This resource requires authentication.")
    return user


def require_owner() -> User:
    user = require_user()
    if not user.is_owner:
        raise forbidden(f"User '{user.username}' is not allowed to perform this operation.")
    return user


def can_read(user: User, rel_path: str) -> bool:
    """Owner reads everything; guest only reads inside the guest folder."""
    if user.is_owner:
        return True
    guest_folder = current_app.extensions["pidrive"]["config"].guest_folder
    first = rel_path.strip("/").split("/", 1)[0]
    return first == guest_folder
