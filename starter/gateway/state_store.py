"""Durable gateway state in SQLite (GATEWAY_SPEC 4.14): approvals, the approval counter, daily proposal totals and sessions.

The gateway keeps its in-memory dicts as the working copy and writes every change through to this store; at startup it
loads the store back. Each write is one transaction, so a crash never leaves half a change.

An approval record maps to one row in `approvals` (one column per field, approval_id as the primary key) plus one row
per decision in `approval_decisions`. `need` and `args_redacted` are nested objects whose shape varies by rule, so they
are stored as JSON text in their own column.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    approval_id   TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    agent         TEXT,
    tool          TEXT NOT NULL,
    layer         TEXT,
    args_redacted TEXT NOT NULL,          -- JSON
    reason        TEXT,
    need          TEXT NOT NULL,          -- JSON
    status        TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'consumed', 'expired')),
    call_key      TEXT NOT NULL
);
-- one OPEN approval per exact call; consumed and expired ones stay as history and the same call may be asked again
CREATE UNIQUE INDEX IF NOT EXISTS approvals_open_call
    ON approvals (call_key) WHERE status IN ('pending', 'approved', 'rejected');
CREATE TABLE IF NOT EXISTS approval_decisions (
    approval_id TEXT NOT NULL REFERENCES approvals(approval_id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    by_user     TEXT NOT NULL,
    roles       TEXT NOT NULL,            -- JSON list
    decision    TEXT NOT NULL,
    comment     TEXT,
    at          TEXT NOT NULL,
    PRIMARY KEY (approval_id, seq)
);
CREATE TABLE IF NOT EXISTS meta (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_proposed (
    day       TEXT PRIMARY KEY,
    total_eur REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    jti     TEXT PRIMARY KEY,
    calls   INTEGER NOT NULL DEFAULT 0,
    tainted INTEGER NOT NULL DEFAULT 0
);
"""

# record field -> column. A record field missing here is refused, so nothing is ever dropped silently.
FIELDS = {
    "approval_id": "approval_id",
    "created_at": "created_at",
    "expires_at": "expires_at",
    "agent": "agent",
    "tool": "tool",
    "layer": "layer",
    "args_redacted": "args_redacted",
    "reason": "reason",
    "need": "need",
    "status": "status",
    "key": "call_key",
}
JSON_FIELDS = {"args_redacted", "need"}


def open_db(path: Path) -> sqlite3.Connection:
    """Open (or create) the state database and make sure the tables exist."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def save_approval(conn: sqlite3.Connection, record: dict, counter: int | None = None) -> None:
    """Insert or update one approval and its decisions. Pass counter when the record is new, so both commit together."""
    unknown = set(record) - set(FIELDS) - {"decisions"}
    if unknown:
        raise ValueError(f"approval record has fields with no column: {sorted(unknown)}")
    columns = list(FIELDS.values())
    values = [json.dumps(record.get(f)) if f in JSON_FIELDS else record.get(f) for f in FIELDS]
    updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c != "approval_id")
    with conn:
        conn.execute(
            f"INSERT INTO approvals ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
            f"ON CONFLICT (approval_id) DO UPDATE SET {updates}",
            values,
        )
        conn.execute("DELETE FROM approval_decisions WHERE approval_id = ?", (record["approval_id"],))
        conn.executemany(
            "INSERT INTO approval_decisions (approval_id, seq, by_user, roles, decision, comment, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (record["approval_id"], i, d["by"], json.dumps(d.get("roles", [])), d["decision"], d.get("comment"), d["at"])
                for i, d in enumerate(record.get("decisions", []))
            ],
        )
        if counter is not None:
            conn.execute("INSERT OR REPLACE INTO meta (name, value) VALUES ('approvals_counter', ?)", (str(counter),))


def save_daily(conn: sqlite3.Connection, day: str, total_eur: float) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO daily_proposed (day, total_eur) VALUES (?, ?)", (day, total_eur))


def save_session(conn: sqlite3.Connection, jti: str, calls: int, tainted: bool) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO sessions (jti, calls, tainted) VALUES (?, ?, ?)", (jti, calls, int(tainted)))


def reset(conn: sqlite3.Connection) -> None:
    """Forget approvals, daily totals and sessions (the audit log and tool pins live elsewhere and are kept)."""
    with conn:
        for table in ("approval_decisions", "approvals", "meta", "daily_proposed", "sessions"):
            conn.execute(f"DELETE FROM {table}")  # table names are fixed above, never user input


def load_state(conn: sqlite3.Connection) -> dict:
    """Everything needed to rebuild the gateway's in-memory state after a restart."""
    decisions: dict[str, list] = {}
    for approval_id, by_user, roles, decision, comment, at in conn.execute(
        "SELECT approval_id, by_user, roles, decision, comment, at FROM approval_decisions ORDER BY approval_id, seq"
    ):
        decisions.setdefault(approval_id, []).append(
            {"by": by_user, "roles": json.loads(roles), "decision": decision, "comment": comment, "at": at}
        )

    approvals, approvals_by_key = {}, {}
    cur = conn.execute(f"SELECT {', '.join(FIELDS.values())} FROM approvals ORDER BY approval_id")  # newest last, so the key index points at it
    for row in cur:
        record = {}
        for field, value in zip(FIELDS, row):
            if field == "layer" and value is None:
                continue  # records created before the layer field existed
            record[field] = json.loads(value) if field in JSON_FIELDS else value
        record["decisions"] = decisions.get(record["approval_id"], [])
        approvals[record["approval_id"]] = record
        approvals_by_key[record["key"]] = record["approval_id"]

    row = conn.execute("SELECT value FROM meta WHERE name = 'approvals_counter'").fetchone()
    sessions = conn.execute("SELECT jti, calls, tainted FROM sessions").fetchall()
    return {
        "approvals": approvals,
        "approvals_by_key": approvals_by_key,
        "approvals_counter": int(row[0]) if row else 0,
        "daily_proposed": dict(conn.execute("SELECT day, total_eur FROM daily_proposed").fetchall()),
        "session_calls": {jti: calls for jti, calls, _ in sessions},
        "tainted_sessions": {jti for jti, _, tainted in sessions if tainted},
    }
