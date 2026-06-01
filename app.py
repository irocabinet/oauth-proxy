"""ContaCMI OAuth callback proxy.

This Flask application is the public HTTPS endpoint that ANAF (Romania's tax
authority) redirects the user's browser to after they consent to OAuth2
authorization. The ContaCMI desktop app cannot itself expose an HTTPS callback
URL (most clients sit behind CGNAT and have no public IP / domain), so this
proxy receives the ``code`` + ``state`` pair, stashes it in SQLite for ~5
minutes, and lets the desktop app poll for it by ``state`` UUID.

Design constraints:

* The proxy NEVER sees the ANAF ``client_secret``. The desktop client exchanges
  the code for tokens server-to-server with ANAF directly.
* SQLite only — PythonAnywhere free tier has slow cold imports, so we avoid
  SQLAlchemy and any heavy ORM.
* Codes are single-use: ``/poll`` atomically marks them ``consumed=1`` the
  first time they are returned.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import sqlite3
import sys
from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv missing is non-fatal — env may be set directly
    load_dotenv = None  # type: ignore[assignment]


__version__ = "1.0.0"

LOCAL_TZ = ZoneInfo("Europe/Bucharest")
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

# Status values used in `requests_log.status`. Centralised so tests can assert
# against the same constants instead of magic strings.
STATUS_RECEIVED = "received"
STATUS_CONSUMED = "consumed"
STATUS_ERROR = "error"
STATUS_INVALID_STATE = "invalid_state"
STATUS_EXPIRED = "expired"


# --------------------------------------------------------------------------- #
# App factory
# --------------------------------------------------------------------------- #


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    """Build and configure the Flask app.

    A factory is used so the test suite can instantiate the app against an
    isolated SQLite file (per-test temp dir) without polluting the production
    DB path or relying on import-time side effects.
    """
    # Load .env from oauth-proxy/ if python-dotenv is available. We do this
    # before reading os.environ so that env vars in .env take effect.
    base_dir = Path(__file__).resolve().parent
    if load_dotenv is not None:
        load_dotenv(base_dir / ".env", override=False)

    app = Flask(__name__, instance_relative_config=False)

    # ---- configuration -------------------------------------------------- #
    app.config["VERSION"] = __version__
    app.config["ADMIN_USER"] = os.environ.get("ADMIN_USER", "admin")
    app.config["ADMIN_PASS"] = os.environ.get("ADMIN_PASS", "")
    app.config["CODE_TTL_SECONDS"] = int(os.environ.get("CODE_TTL_SECONDS", "300"))
    app.config["DENYLIST_PREFIXES"] = tuple(
        p.strip().lower()
        for p in os.environ.get("DENYLIST_PREFIXES", "").split(",")
        if p.strip()
    )
    app.config["SECRET_KEY"] = (
        os.environ.get("FLASK_SECRET_KEY") or secrets.token_urlsafe(32)
    )

    db_path_str = os.environ.get("DB_PATH", "instance/proxy.db")
    db_path = Path(db_path_str)
    if not db_path.is_absolute():
        db_path = base_dir / db_path
    app.config["DB_PATH"] = str(db_path)
    app.config["SCHEMA_PATH"] = str(base_dir / "schema.sql")

    if test_config:
        app.config.update(test_config)

    # ---- middleware ----------------------------------------------------- #
    if os.environ.get("PROXY_TRUST", "0") == "1":
        # PythonAnywhere terminates TLS in their nginx layer; trust one hop of
        # X-Forwarded-For / X-Forwarded-Proto so request.remote_addr reflects
        # the real client IP for our log table.
        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1
        )

    # ---- logging -------------------------------------------------------- #
    _configure_logging(app)

    # ---- DB lifecycle --------------------------------------------------- #
    _ensure_db(app)
    app.teardown_appcontext(_close_db)

    # ---- routes --------------------------------------------------------- #
    _register_routes(app)

    return app


# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #


def _configure_logging(app: Flask) -> None:
    """Send INFO logs to stdout so PythonAnywhere's server log captures them."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    root = logging.getLogger()
    # Avoid duplicate handlers when create_app() runs multiple times in tests.
    if not any(isinstance(h, logging.StreamHandler) for h in root.handlers):
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    app.logger.setLevel(logging.INFO)


def _short(state: str | None) -> str:
    """Truncate a state UUID for log lines so we don't leak the full token."""
    if not state:
        return "-"
    return state[:8]


# --------------------------------------------------------------------------- #
# DB helpers
# --------------------------------------------------------------------------- #


def _ensure_db(app: Flask) -> None:
    """Create the SQLite file + schema if it doesn't exist yet.

    Runs once at startup. We deliberately don't run any migrations here — if
    the schema changes, the operator can drop the DB from the admin dashboard
    or via shell, and the next boot rebuilds it.
    """
    db_path = Path(app.config["DB_PATH"])
    db_path.parent.mkdir(parents=True, exist_ok=True)

    schema_path = Path(app.config["SCHEMA_PATH"])
    schema_sql = schema_path.read_text(encoding="utf-8")

    with sqlite3.connect(db_path) as conn:
        conn.executescript(schema_sql)
        conn.commit()


def _get_db() -> sqlite3.Connection:
    """Return a per-request sqlite3 connection cached on ``flask.g``."""
    conn = g.get("_db")
    if conn is None:
        from flask import current_app

        conn = sqlite3.connect(
            current_app.config["DB_PATH"],
            isolation_level=None,  # autocommit; we open explicit transactions
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        g._db = conn  # type: ignore[attr-defined]
    return conn


def _close_db(_exc: BaseException | None) -> None:
    conn = g.pop("_db", None)
    if conn is not None:
        conn.close()


def _log_request(
    state: str | None, ip: str | None, status: str, message: str | None = None
) -> None:
    """Insert a row into ``requests_log``. Best-effort; never raises."""
    try:
        db = _get_db()
        db.execute(
            "INSERT INTO requests_log (state, ip, status, message) "
            "VALUES (?, ?, ?, ?)",
            (state, ip, status, message),
        )
    except sqlite3.Error as exc:
        logging.getLogger(__name__).warning("requests_log insert failed: %s", exc)


def _maybe_opportunistic_cleanup(ttl: int) -> None:
    """With 1% probability, prune old / consumed codes.

    PythonAnywhere free has no cron, so we piggy-back tiny maintenance bursts
    on real traffic. Threshold is 2*TTL so a /poll request that arrives right
    at TTL doesn't race with cleanup.
    """
    if secrets.randbelow(100) != 0:
        return
    try:
        db = _get_db()
        db.execute(
            "DELETE FROM auth_codes WHERE consumed = 1 "
            "OR created_at <= datetime('now', ?)",
            (f"-{2 * ttl} seconds",),
        )
    except sqlite3.Error as exc:
        logging.getLogger(__name__).warning("opportunistic cleanup failed: %s", exc)


# --------------------------------------------------------------------------- #
# Auth helpers
# --------------------------------------------------------------------------- #


def _check_basic_auth() -> bool:
    """Verify HTTP Basic credentials in constant time.

    Returning False here triggers the 401 challenge in ``_require_admin``.
    """
    from flask import current_app

    auth = request.authorization
    if not auth or not auth.username or not auth.password:
        return False
    expected_user = current_app.config["ADMIN_USER"]
    expected_pass = current_app.config["ADMIN_PASS"]
    if not expected_pass:
        # Refuse to authenticate if no password is configured — fails closed.
        return False
    user_ok = compare_digest(auth.username.encode(), expected_user.encode())
    pass_ok = compare_digest(auth.password.encode(), expected_pass.encode())
    return user_ok and pass_ok


def _require_admin() -> Any | None:
    """Return a 401 response if Basic Auth fails, else None."""
    if _check_basic_auth():
        return None
    return (
        "Autentificare necesara",
        401,
        {"WWW-Authenticate": 'Basic realm="ContaCMI OAuth Proxy admin"'},
    )


def _csrf_token() -> str:
    """Issue a stable per-session CSRF token for admin forms."""
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def _check_csrf() -> bool:
    submitted = request.form.get("csrf_token", "")
    expected = session.get("_csrf", "")
    if not submitted or not expected:
        return False
    return compare_digest(submitted.encode(), expected.encode())


def _is_valid_state(state: str | None) -> bool:
    """Accept canonical UUID format (matches what ContaCMI desktop generates)."""
    if not state:
        return False
    if len(state) > 64:
        return False
    return bool(UUID_RE.match(state))


def _is_denied(state: str) -> bool:
    from flask import current_app

    prefixes = current_app.config["DENYLIST_PREFIXES"]
    if not prefixes:
        return False
    s = state.lower()
    return any(s.startswith(p) for p in prefixes)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #


def _register_routes(app: Flask) -> None:  # noqa: C901 - route table is naturally long
    log = logging.getLogger("oauth_proxy")

    @app.route("/", methods=["GET"])
    def index() -> Any:
        return render_template("index.html", version=app.config["VERSION"])

    @app.route("/healthz", methods=["GET"])
    def healthz() -> Any:
        return jsonify(
            status="ok",
            time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )

    @app.route("/anaf/callback", methods=["GET"])
    def anaf_callback() -> Any:
        ttl = app.config["CODE_TTL_SECONDS"]
        _maybe_opportunistic_cleanup(ttl)

        state = request.args.get("state", "").strip() or None
        code = request.args.get("code", "").strip() or None
        err = request.args.get("error", "").strip() or None
        err_desc = request.args.get("error_description", "").strip() or None
        ip = request.remote_addr

        if err:
            msg = err_desc or err
            log.info("callback error state=%s err=%s", _short(state), err)
            _log_request(state, ip, STATUS_ERROR, msg)
            return render_template(
                "callback_err.html", error=err, description=err_desc
            ), 200

        if not _is_valid_state(state) or _is_denied(state or ""):
            log.info("callback invalid_state state=%s", _short(state))
            _log_request(state, ip, STATUS_INVALID_STATE, "malformed or denied")
            return render_template(
                "callback_err.html",
                error="invalid_state",
                description="Parametru `state` invalid sau respins.",
            ), 400

        if not code:
            log.info("callback missing_code state=%s", _short(state))
            _log_request(state, ip, STATUS_ERROR, "missing code parameter")
            return render_template(
                "callback_err.html",
                error="missing_code",
                description="Parametru `code` lipsa.",
            ), 400

        db = _get_db()
        try:
            db.execute("BEGIN")
            # Upsert: idempotent if ANAF redirects twice (e.g. user refresh).
            db.execute(
                "INSERT INTO auth_codes (state, code, created_at, consumed) "
                "VALUES (?, ?, CURRENT_TIMESTAMP, 0) "
                "ON CONFLICT(state) DO UPDATE SET "
                "  code = excluded.code, "
                "  created_at = CURRENT_TIMESTAMP, "
                "  consumed = 0",
                (state, code),
            )
            db.execute("COMMIT")
        except sqlite3.Error:
            db.execute("ROLLBACK")
            raise

        log.info("callback received state=%s ip=%s", _short(state), ip)
        _log_request(state, ip, STATUS_RECEIVED, None)
        return render_template("callback_ok.html"), 200

    @app.route("/poll", methods=["GET"])
    def poll() -> Any:
        ttl = app.config["CODE_TTL_SECONDS"]
        _maybe_opportunistic_cleanup(ttl)

        state = request.args.get("state", "").strip() or None
        ip = request.remote_addr

        def _resp(payload: dict[str, Any], status: int) -> Any:
            resp = jsonify(payload)
            resp.status_code = status
            resp.headers["Cache-Control"] = "no-store"
            return resp

        if not _is_valid_state(state):
            log.info("poll bad_state state=%s", _short(state))
            _log_request(state, ip, STATUS_INVALID_STATE, "poll bad_state")
            return _resp({"status": "error", "message": "bad_state"}, 400)

        db = _get_db()
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT code, consumed, created_at, "
                "  (CAST((julianday('now') - julianday(created_at)) * 86400 "
                "    AS INTEGER)) AS age_seconds "
                "FROM auth_codes WHERE state = ?",
                (state,),
            ).fetchone()

            if row is None:
                db.execute("COMMIT")
                log.info("poll pending state=%s", _short(state))
                return _resp({"status": "pending"}, 202)

            if row["consumed"]:
                db.execute("COMMIT")
                log.info("poll already_consumed state=%s", _short(state))
                return _resp({"status": "consumed"}, 410)

            if row["age_seconds"] is not None and row["age_seconds"] > ttl:
                db.execute("COMMIT")
                log.info("poll expired state=%s", _short(state))
                _log_request(state, ip, STATUS_EXPIRED, None)
                return _resp({"status": "expired"}, 410)

            cur = db.execute(
                "UPDATE auth_codes SET consumed = 1 "
                "WHERE state = ? AND consumed = 0",
                (state,),
            )
            if cur.rowcount == 0:
                # Lost a race with a concurrent poller — treat as consumed.
                db.execute("COMMIT")
                log.info("poll race_consumed state=%s", _short(state))
                return _resp({"status": "consumed"}, 410)
            db.execute("COMMIT")
        except sqlite3.Error:
            db.execute("ROLLBACK")
            raise

        log.info("poll consumed state=%s ip=%s", _short(state), ip)
        _log_request(state, ip, STATUS_CONSUMED, None)
        return _resp({"status": "ready", "code": row["code"]}, 200)

    @app.route("/admin", methods=["GET"])
    def admin_dashboard() -> Any:
        auth_err = _require_admin()
        if auth_err is not None:
            return auth_err

        db = _get_db()
        ttl = app.config["CODE_TTL_SECONDS"]
        log.info("admin dashboard accessed user=%s", request.authorization.username)

        counters_24h = dict(
            db.execute(
                "SELECT status, COUNT(*) AS n FROM requests_log "
                "WHERE ts >= datetime('now', '-1 day') "
                "GROUP BY status"
            ).fetchall()
        )
        counters_month = dict(
            db.execute(
                "SELECT status, COUNT(*) AS n FROM requests_log "
                "WHERE ts >= datetime('now', 'start of month') "
                "GROUP BY status"
            ).fetchall()
        )
        totals = {
            "requests_log": db.execute(
                "SELECT COUNT(*) AS n FROM requests_log"
            ).fetchone()["n"],
            "auth_codes": db.execute(
                "SELECT COUNT(*) AS n FROM auth_codes"
            ).fetchone()["n"],
        }

        recent = [
            {
                "ts_local": _to_local(r["ts"]),
                "state_short": _short(r["state"]),
                "ip": r["ip"] or "-",
                "status": r["status"],
                "message": r["message"] or "",
            }
            for r in db.execute(
                "SELECT ts, state, ip, status, message FROM requests_log "
                "ORDER BY ts DESC LIMIT 50"
            ).fetchall()
        ]

        active = [
            {
                "ts_local": _to_local(r["created_at"]),
                "state_short": _short(r["state"]),
                "seconds_remaining": max(0, ttl - int(r["age_seconds"] or 0)),
            }
            for r in db.execute(
                "SELECT state, created_at, "
                "  (CAST((julianday('now') - julianday(created_at)) * 86400 "
                "    AS INTEGER)) AS age_seconds "
                "FROM auth_codes WHERE consumed = 0 "
                "  AND created_at > datetime('now', ?) "
                "ORDER BY created_at DESC",
                (f"-{ttl} seconds",),
            ).fetchall()
        ]

        return render_template(
            "admin_dashboard.html",
            counters_24h=counters_24h,
            counters_month=counters_month,
            totals=totals,
            recent=recent,
            active=active,
            ttl=ttl,
            csrf_token=_csrf_token(),
            version=app.config["VERSION"],
        )

    @app.route("/admin/cleanup", methods=["POST"])
    def admin_cleanup() -> Any:
        auth_err = _require_admin()
        if auth_err is not None:
            return auth_err
        if not _check_csrf():
            log.warning("admin csrf failed")
            abort(400)

        action = request.form.get("action", "")
        db = _get_db()
        ttl = app.config["CODE_TTL_SECONDS"]

        if action == "expired":
            cur = db.execute(
                "DELETE FROM auth_codes WHERE consumed = 1 "
                "OR created_at <= datetime('now', ?)",
                (f"-{ttl} seconds",),
            )
            log.info("admin cleanup expired removed=%s", cur.rowcount)
        elif action == "purge_all":
            db.execute("DELETE FROM auth_codes")
            db.execute("DELETE FROM requests_log")
            db.execute("DELETE FROM sqlite_sequence WHERE name='requests_log'")
            log.info("admin purge_all done")
        else:
            abort(400)

        return redirect(url_for("admin_dashboard"))


# --------------------------------------------------------------------------- #
# Small utilities used by templates
# --------------------------------------------------------------------------- #


def _to_local(ts_value: Any) -> str:
    """Convert a SQLite TIMESTAMP value to Europe/Bucharest wall-clock string.

    SQLite returns either a ``datetime`` (if PARSE_DECLTYPES picked it up) or
    a ``str``; we coerce to UTC-aware then convert.
    """
    if ts_value is None:
        return "-"
    if isinstance(ts_value, str):
        try:
            dt = datetime.fromisoformat(ts_value)
        except ValueError:
            return ts_value
    elif isinstance(ts_value, datetime):
        dt = ts_value
    else:
        return str(ts_value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# WSGI / dev entry point
# --------------------------------------------------------------------------- #

app = create_app()


if __name__ == "__main__":  # pragma: no cover - dev convenience only
    app.run(host="127.0.0.1", port=5050, debug=True)
