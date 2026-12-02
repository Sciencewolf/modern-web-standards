import base64

import pytest

from pidrive import create_app
from pidrive.config import Config

OWNER = ("aron", "owner-test-password")
GUEST = ("guest", "guest-test-password")


@pytest.fixture
def app(tmp_path):
    config = Config(
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / ".pidrive.sqlite3",
        owner_user=OWNER[0],
        owner_password=OWNER[1],
        guest_user=GUEST[0],
        guest_password=GUEST[1],
        testing=True,
    )
    return create_app(config)


@pytest.fixture
def client(app):
    return app.test_client()


def basic(credentials: tuple[str, str]) -> dict[str, str]:
    token = base64.b64encode(f"{credentials[0]}:{credentials[1]}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
def owner():
    return basic(OWNER)


@pytest.fixture
def guest():
    return basic(GUEST)
