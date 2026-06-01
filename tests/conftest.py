"""Shared pytest fixtures for the OAuth proxy test suite.

We point the app at a per-test temporary SQLite file and a known
Basic-Auth credential pair so each test can assume a clean DB and
predictable auth.
"""

from __future__ import annotations

import base64
import os
import sys
import uuid
from pathlib import Path
from typing import Iterator

import pytest

# Make sure ``app`` is importable when running ``pytest`` from the proxy folder.
PROXY_DIR = Path(__file__).resolve().parent.parent
if str(PROXY_DIR) not in sys.path:
    sys.path.insert(0, str(PROXY_DIR))


TEST_USER = "admin"
TEST_PASS = "testpass"


@pytest.fixture()
def app_instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Build a fresh app with a temp SQLite DB and known admin credentials."""
    db_file = tmp_path / "proxy.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("ADMIN_USER", TEST_USER)
    monkeypatch.setenv("ADMIN_PASS", TEST_PASS)
    monkeypatch.setenv("CODE_TTL_SECONDS", "300")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-secret-key-do-not-use-in-prod")
    monkeypatch.setenv("PROXY_TRUST", "0")
    monkeypatch.delenv("DENYLIST_PREFIXES", raising=False)

    # Reload the app module so create_app() picks up the patched env.
    import importlib

    import app as app_module

    importlib.reload(app_module)

    flask_app = app_module.create_app(
        test_config={
            "TESTING": True,
            "DB_PATH": str(db_file),
            "ADMIN_USER": TEST_USER,
            "ADMIN_PASS": TEST_PASS,
            "CODE_TTL_SECONDS": 300,
            "SECRET_KEY": "test-secret-key-do-not-use-in-prod",
            "DENYLIST_PREFIXES": tuple(),
        }
    )
    yield flask_app


@pytest.fixture()
def client(app_instance) -> Iterator:
    with app_instance.test_client() as client:
        yield client


@pytest.fixture()
def new_state() -> str:
    return str(uuid.uuid4())


@pytest.fixture()
def basic_auth_header() -> dict[str, str]:
    raw = f"{TEST_USER}:{TEST_PASS}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


@pytest.fixture()
def db_path(app_instance) -> str:
    return app_instance.config["DB_PATH"]
