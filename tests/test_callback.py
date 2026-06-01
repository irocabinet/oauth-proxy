"""Tests for the /anaf/callback route."""

from __future__ import annotations

import sqlite3
import uuid


def test_callback_stores_code(client, new_state, db_path):
    resp = client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "AUTHCODE-111"},
    )
    assert resp.status_code == 200
    assert b"reusita" in resp.data.lower() or b"Autorizare" in resp.data

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT code, consumed FROM auth_codes WHERE state = ?",
            (new_state,),
        ).fetchone()
        assert row is not None
        assert row[0] == "AUTHCODE-111"
        assert row[1] == 0
        log_status = conn.execute(
            "SELECT status FROM requests_log WHERE state = ?", (new_state,)
        ).fetchone()
        assert log_status == ("received",)


def test_callback_idempotent_with_same_state(client, new_state, db_path):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "FIRST"},
    )
    resp = client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "SECOND"},
    )
    assert resp.status_code == 200

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT code, consumed FROM auth_codes WHERE state = ?",
            (new_state,),
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == "SECOND"
        assert rows[0][1] == 0


def test_callback_error_param_renders_error_page(client, new_state, db_path):
    resp = client.get(
        "/anaf/callback",
        query_string={
            "state": new_state,
            "error": "access_denied",
            "error_description": "Utilizatorul a refuzat",
        },
    )
    assert resp.status_code == 200
    assert b"Eroare" in resp.data
    assert b"access_denied" in resp.data

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT status, message FROM requests_log WHERE state = ?",
            (new_state,),
        ).fetchone()
        assert row is not None
        assert row[0] == "error"
        assert "refuzat" in (row[1] or "")


def test_callback_missing_params_returns_400(client):
    bad_state = "not-a-uuid"
    resp = client.get(
        "/anaf/callback",
        query_string={"state": bad_state, "code": "x"},
    )
    assert resp.status_code == 400
    assert b"invalid_state" in resp.data or b"invalid" in resp.data.lower()


def test_callback_missing_code_returns_400(client, new_state):
    resp = client.get(
        "/anaf/callback",
        query_string={"state": new_state},
    )
    assert resp.status_code == 400
    assert b"missing_code" in resp.data or b"code" in resp.data


def test_callback_no_state_returns_400(client):
    resp = client.get(
        "/anaf/callback",
        query_string={"code": "AUTHCODE-XYZ"},
    )
    assert resp.status_code == 400


def test_callback_denylisted_state_rejected(monkeypatch, tmp_path):
    bad_prefix = "deadbeef"
    state = bad_prefix + "-0000-0000-0000-000000000000"

    monkeypatch.setenv("DB_PATH", str(tmp_path / "p.db"))
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASS", "x")
    monkeypatch.setenv("DENYLIST_PREFIXES", bad_prefix)
    monkeypatch.setenv("FLASK_SECRET_KEY", "x")

    import importlib

    import app as app_module

    importlib.reload(app_module)
    flask_app = app_module.create_app(
        test_config={
            "TESTING": True,
            "DB_PATH": str(tmp_path / "p.db"),
            "ADMIN_USER": "admin",
            "ADMIN_PASS": "x",
            "DENYLIST_PREFIXES": (bad_prefix,),
            "SECRET_KEY": "x",
            "CODE_TTL_SECONDS": 300,
        }
    )
    with flask_app.test_client() as c:
        resp = c.get(
            "/anaf/callback", query_string={"state": state, "code": "x"}
        )
    assert resp.status_code == 400
