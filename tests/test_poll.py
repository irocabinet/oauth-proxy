"""Tests for the /poll route."""

from __future__ import annotations

import sqlite3
import uuid


def test_poll_pending_returns_202(client, new_state):
    resp = client.get("/poll", query_string={"state": new_state})
    assert resp.status_code == 202
    assert resp.get_json() == {"status": "pending"}
    assert resp.headers.get("Cache-Control") == "no-store"


def test_poll_returns_code_and_marks_consumed(client, new_state, db_path):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "AC-READY"},
    )
    resp = client.get("/poll", query_string={"state": new_state})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body == {"status": "ready", "code": "AC-READY"}

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT consumed FROM auth_codes WHERE state = ?",
            (new_state,),
        ).fetchone()
        assert row == (1,)


def test_poll_consumed_returns_410(client, new_state):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "AC-ONCE"},
    )
    first = client.get("/poll", query_string={"state": new_state})
    assert first.status_code == 200

    second = client.get("/poll", query_string={"state": new_state})
    assert second.status_code == 410
    assert second.get_json() == {"status": "consumed"}


def test_poll_expired_returns_410(client, new_state, db_path):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "AC-OLD"},
    )
    # Push created_at into the distant past so the TTL check trips.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE auth_codes SET created_at = datetime('now', '-1 day') "
            "WHERE state = ?",
            (new_state,),
        )
        conn.commit()

    resp = client.get("/poll", query_string={"state": new_state})
    assert resp.status_code == 410
    assert resp.get_json() == {"status": "expired"}


def test_poll_bad_state_returns_400(client):
    resp = client.get("/poll", query_string={"state": "not-a-uuid"})
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["status"] == "error"
    assert body["message"] == "bad_state"


def test_poll_no_state_returns_400(client):
    resp = client.get("/poll")
    assert resp.status_code == 400


def test_poll_after_idempotent_callback_uses_latest_code(
    client, new_state, db_path
):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "OLD"},
    )
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "NEW"},
    )
    resp = client.get("/poll", query_string={"state": new_state})
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ready", "code": "NEW"}
