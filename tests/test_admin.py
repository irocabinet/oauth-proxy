"""Tests for the /admin dashboard + /admin/cleanup actions."""

from __future__ import annotations

import base64
import sqlite3


def test_admin_requires_auth(client):
    resp = client.get("/admin")
    assert resp.status_code == 401
    assert "WWW-Authenticate" in resp.headers
    assert "Basic" in resp.headers["WWW-Authenticate"]


def test_admin_wrong_password_rejected(client):
    raw = b"admin:wrongpass"
    headers = {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    resp = client.get("/admin", headers=headers)
    assert resp.status_code == 401


def test_admin_correct_auth_shows_dashboard(client, basic_auth_header):
    resp = client.get("/admin", headers=basic_auth_header)
    assert resp.status_code == 200
    assert b"Admin dashboard" in resp.data
    assert b"Ultimele 50 callback-uri" in resp.data
    assert b"Coduri active" in resp.data


def test_admin_dashboard_lists_recent_callbacks(
    client, basic_auth_header, new_state
):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "AC-VIS"},
    )
    resp = client.get("/admin", headers=basic_auth_header)
    assert resp.status_code == 200
    assert new_state[:8].encode() in resp.data


def test_cleanup_expired_removes_old_rows(
    client, basic_auth_header, new_state, db_path
):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "OLD-CODE"},
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE auth_codes SET created_at = datetime('now', '-1 day') "
            "WHERE state = ?",
            (new_state,),
        )
        conn.commit()

    dash = client.get("/admin", headers=basic_auth_header)
    assert dash.status_code == 200
    with client.session_transaction() as sess:
        csrf_token = sess["_csrf"]

    resp = client.post(
        "/admin/cleanup",
        headers=basic_auth_header,
        data={"csrf_token": csrf_token, "action": "expired"},
    )
    assert resp.status_code in (302, 303)

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM auth_codes WHERE state = ?",
            (new_state,),
        ).fetchone()
        assert row[0] == 0


def test_cleanup_requires_csrf(client, basic_auth_header):
    resp = client.post(
        "/admin/cleanup",
        headers=basic_auth_header,
        data={"action": "expired"},
    )
    assert resp.status_code == 400


def test_cleanup_purge_all_clears_logs(
    client, basic_auth_header, new_state, db_path
):
    client.get(
        "/anaf/callback",
        query_string={"state": new_state, "code": "X"},
    )

    client.get("/admin", headers=basic_auth_header)
    with client.session_transaction() as sess:
        csrf_token = sess["_csrf"]

    resp = client.post(
        "/admin/cleanup",
        headers=basic_auth_header,
        data={"csrf_token": csrf_token, "action": "purge_all"},
    )
    assert resp.status_code in (302, 303)

    with sqlite3.connect(db_path) as conn:
        n_codes = conn.execute("SELECT COUNT(*) FROM auth_codes").fetchone()[0]
        n_log = conn.execute("SELECT COUNT(*) FROM requests_log").fetchone()[0]
    assert n_codes == 0
    assert n_log == 0


def test_healthz_is_public(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "ok"
    assert "time" in body


def test_index_is_public(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"ContaCMI OAuth Proxy" in resp.data
