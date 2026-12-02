"""Configuration read from environment variables."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("pidrive")

# Development defaults only. Real deployments set OWNER_PASSWORD / GUEST_PASSWORD.
DEV_OWNER_PASSWORD = "owner-dev-password"
DEV_GUEST_PASSWORD = "guest-dev-password"


def _int(env: dict, name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


@dataclass(frozen=True)
class Config:
    data_dir: Path
    db_path: Path
    guest_folder: str = "guest"
    owner_user: str = "aron"
    owner_password: str = DEV_OWNER_PASSWORD
    guest_user: str = "guest"
    guest_password: str = DEV_GUEST_PASSWORD
    cors_origins: tuple[str, ...] = ("*",)
    max_upload_mb: int = 512
    trust_proxy: int = 0
    rate_limit: str = "30 per minute"
    testing: bool = False

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        env = dict(os.environ if env is None else env)
        data_dir = Path(env.get("DATA_DIR", "/app/data")).resolve()
        db_path = Path(env.get("DB_PATH") or data_dir / ".pidrive.sqlite3").resolve()

        owner_password = env.get("OWNER_PASSWORD") or DEV_OWNER_PASSWORD
        guest_password = env.get("GUEST_PASSWORD") or DEV_GUEST_PASSWORD
        if owner_password == DEV_OWNER_PASSWORD or guest_password == DEV_GUEST_PASSWORD:
            logger.warning(
                "Using development default passwords. Set OWNER_PASSWORD and GUEST_PASSWORD "
                "before exposing the server."
            )

        origins = tuple(
            o.strip() for o in env.get("CORS_ORIGINS", "*").split(",") if o.strip()
        ) or ("*",)

        guest_folder = env.get("GUEST_FOLDER", "guest").strip().strip("/")
        if not guest_folder or "/" in guest_folder or guest_folder.startswith("."):
            raise ValueError(f"GUEST_FOLDER must be a single visible folder name, got {guest_folder!r}")

        owner_user = env.get("OWNER_USER", "aron")
        guest_user = env.get("GUEST_USER", "guest")
        if owner_user == guest_user:
            raise ValueError("OWNER_USER and GUEST_USER must differ")

        return cls(
            data_dir=data_dir,
            db_path=db_path,
            guest_folder=guest_folder,
            owner_user=owner_user,
            owner_password=owner_password,
            guest_user=guest_user,
            guest_password=guest_password,
            cors_origins=origins,
            max_upload_mb=_int(env, "MAX_UPLOAD_MB", 512),
            trust_proxy=_int(env, "TRUST_PROXY", 0),
            rate_limit=env.get("RATE_LIMIT", "30 per minute"),
        )
