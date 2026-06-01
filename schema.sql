-- Schema for the ContaCMI OAuth callback proxy.
--
-- Two tables only — we keep the storage layer intentionally tiny so the proxy
-- stays cheap on PythonAnywhere free tier and so that "blow it all away" is a
-- one-liner from the admin dashboard.

CREATE TABLE IF NOT EXISTS auth_codes (
  state       TEXT PRIMARY KEY,
  code        TEXT NOT NULL,
  created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  consumed    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_auth_codes_created_at ON auth_codes(created_at);

CREATE TABLE IF NOT EXISTS requests_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  state       TEXT,
  ip          TEXT,
  status      TEXT NOT NULL,  -- received | consumed | error | invalid_state | expired
  message     TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_log_ts ON requests_log(ts);
