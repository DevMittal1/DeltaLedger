"""Database layer for ChangeFlow production backend.

Supports Managed PostgreSQL (via DATABASE_URL) and SQLite (local/test default),
with strict append-only triggers enforcing Zero Time Travel on changeflow_event_ledger.
"""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Optional, Sequence, Tuple

import psycopg
from psycopg.rows import dict_row


DEFAULT_DB_PATH = os.environ.get(
    "CHANGEFLOW_DB_PATH",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "changeflow.db"),
)

_ctx_workspace_id: ContextVar[str] = ContextVar("deltaledger_workspace_id", default="WS-DEFAULT")
_INITIALIZED_WORKSPACES: set[str] = set()


def get_current_workspace() -> str:
    return _ctx_workspace_id.get() or "WS-DEFAULT"


def set_current_workspace(workspace_id: Optional[str]):
    return _ctx_workspace_id.set((workspace_id or "WS-DEFAULT").strip() or "WS-DEFAULT")


def reset_current_workspace(token) -> None:
    _ctx_workspace_id.reset(token)


def _clean_ws_slug(workspace_id: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", workspace_id.lower())


def _workspace_sqlite_path(workspace_id: str, base_path: Optional[str] = None) -> str:
    base = base_path or DEFAULT_DB_PATH
    if not workspace_id or workspace_id == "WS-DEFAULT":
        return base
    base_dir = os.path.dirname(base) or "."
    return os.path.join(base_dir, f"ws_{_clean_ws_slug(workspace_id)}.db")


def _get_database_url(db_path: Optional[str] = None) -> str:
    # If an explicit SQLite path is passed (e.g., pytest temp_db), use SQLite
    if db_path and db_path.endswith(".db"):
        return ""
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def _is_postgres(db_path: Optional[str] = None) -> bool:
    url = _get_database_url(db_path)
    return url.startswith("postgresql://")


def _translate_sql_for_pg(sql: str, *, escape_percent: bool = False) -> str:
    """Translate SQLite-dialect queries to PostgreSQL cleanly."""
    out = re.sub(
        r"strftime\(\s*'%Y-%m-%dT%H:%M:%SZ'\s*,\s*'now'\s*\)",
        "to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')",
        sql,
        flags=re.IGNORECASE,
    )
    if re.search(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", out, re.IGNORECASE):
        out = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", out, flags=re.IGNORECASE)
        out = out.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"

    # Replace ? placeholders outside single-quoted string literals with %s
    # and escape literal % when executing with params so psycopg doesn't treat them as placeholders.
    parts: list[str] = []
    in_sq = False
    i = 0
    while i < len(out):
        ch = out[i]
        if ch == "'":
            in_sq = not in_sq
            parts.append(ch)
        elif ch == "?" and not in_sq:
            parts.append("%s")
        elif ch == "%" and escape_percent:
            parts.append("%%")
        else:
            parts.append(ch)
        i += 1
    return "".join(parts)


class _PgConnWrapper:
    """Thin wrapper over psycopg.Connection matching sqlite3.Connection.execute()."""

    def __init__(self, pg_conn: psycopg.Connection[Any]) -> None:
        self._conn = pg_conn

    def execute(self, sql: str, params: Sequence[Any] | Tuple[Any, ...] = ()) -> Any:
        has_params = bool(params)
        pg_sql = _translate_sql_for_pg(sql, escape_percent=has_params)
        cur = self._conn.cursor(row_factory=dict_row)
        cur.execute(pg_sql, tuple(params) if has_params else None)
        return cur

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


_SQLITE_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS changeflow_event_ledger (
    seq_id               INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id             TEXT UNIQUE NOT NULL,
    case_id              TEXT NOT NULL,
    plant_code           TEXT,
    event_type           TEXT NOT NULL,
    actor_id             TEXT NOT NULL,
    actor_role           TEXT NOT NULL,
    source_channel       TEXT NOT NULL,
    source_object_id     TEXT,
    payload_json         TEXT NOT NULL,
    supersedes_event_id  TEXT,
    ripple_summary       TEXT,
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_ledger_case_seq ON changeflow_event_ledger (case_id, seq_id ASC);
CREATE INDEX IF NOT EXISTS idx_ledger_created ON changeflow_event_ledger (created_at DESC);

CREATE TRIGGER IF NOT EXISTS trg_prevent_ledger_update
BEFORE UPDATE ON changeflow_event_ledger
BEGIN
    SELECT RAISE(ABORT, 'changeflow_event_ledger is append-only: UPDATE prohibited');
END;

CREATE TRIGGER IF NOT EXISTS trg_prevent_ledger_delete
BEFORE DELETE ON changeflow_event_ledger
BEGIN
    SELECT RAISE(ABORT, 'changeflow_event_ledger is append-only: DELETE prohibited');
END;
"""

_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS changeflow_event_ledger (
    seq_id               BIGSERIAL UNIQUE,
    event_id             TEXT PRIMARY KEY,
    case_id              TEXT NOT NULL,
    plant_code           TEXT,
    event_type           TEXT NOT NULL,
    actor_id             TEXT NOT NULL,
    actor_role           TEXT NOT NULL,
    source_channel       TEXT NOT NULL,
    source_object_id     TEXT,
    payload_json         TEXT NOT NULL,
    supersedes_event_id  TEXT,
    ripple_summary       TEXT,
    created_at           TEXT NOT NULL DEFAULT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
);

CREATE INDEX IF NOT EXISTS idx_ledger_case_seq ON changeflow_event_ledger (case_id, seq_id ASC);
CREATE INDEX IF NOT EXISTS idx_ledger_created ON changeflow_event_ledger (created_at DESC);

CREATE OR REPLACE FUNCTION prevent_ledger_mutation() RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'changeflow_event_ledger is strictly append-only: % is prohibited', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_ledger_update ON changeflow_event_ledger;
CREATE TRIGGER trg_prevent_ledger_update
    BEFORE UPDATE ON changeflow_event_ledger
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();

DROP TRIGGER IF EXISTS trg_prevent_ledger_delete ON changeflow_event_ledger;
CREATE TRIGGER trg_prevent_ledger_delete
    BEFORE DELETE ON changeflow_event_ledger
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();
"""

_SHARED_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS pcn_cases (
    case_id              TEXT PRIMARY KEY,
    folder_name          TEXT NOT NULL,
    supplier             TEXT NOT NULL,
    base_mpn             TEXT NOT NULL,
    raw_mpn              TEXT NOT NULL,
    ipn                  TEXT NOT NULL,
    title                TEXT NOT NULL,
    route_class          TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'active',
    severity             TEXT NOT NULL DEFAULT 'warning',
    ack_deadline         TEXT,
    ltb_cutoff           TEXT,
    cutover_date         TEXT,
    qual_weeks           REAL NOT NULL DEFAULT 8,
    oem_review_weeks     REAL NOT NULL DEFAULT 4,
    rev_exposed_usd      REAL NOT NULL DEFAULT 0,
    change_vectors_json  TEXT NOT NULL DEFAULT '[]',
    version_num          INTEGER NOT NULL DEFAULT 1,
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS inbox_items (
    object_id             TEXT PRIMARY KEY,
    sha256                TEXT UNIQUE NOT NULL,
    filename              TEXT NOT NULL,
    source_channel        TEXT NOT NULL,
    mime_type             TEXT NOT NULL,
    size_bytes            INTEGER NOT NULL DEFAULT 0,
    content_text          TEXT NOT NULL DEFAULT '',
    storage_path          TEXT,
    status                TEXT NOT NULL DEFAULT 'pending',
    classification        TEXT NOT NULL DEFAULT 'EVIDENCE',
    suggested_action      TEXT NOT NULL DEFAULT 'file_pcn',
    suggested_case_id     TEXT,
    extracted_fields_json TEXT NOT NULL DEFAULT '[]',
    proposed_events_json  TEXT NOT NULL DEFAULT '[]',
    created_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS case_files (
    id               TEXT PRIMARY KEY,
    case_id          TEXT NOT NULL,
    filename         TEXT NOT NULL,
    file_type        TEXT NOT NULL,
    size_bytes       INTEGER NOT NULL DEFAULT 0,
    sha256           TEXT NOT NULL,
    source_channel   TEXT NOT NULL,
    content_text     TEXT NOT NULL DEFAULT '',
    storage_path     TEXT,
    meta             TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS plant_data_tables (
    id               TEXT PRIMARY KEY,
    table_name       TEXT UNIQUE NOT NULL,
    source_type      TEXT NOT NULL,
    columns_json     TEXT NOT NULL,
    rows_json        TEXT NOT NULL,
    anomalies_json   TEXT NOT NULL DEFAULT '[]',
    metadata_json    TEXT NOT NULL DEFAULT '{}',
    last_synced_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS plant_stock_snapshots (
    plant_code           TEXT NOT NULL,
    ipn                  TEXT NOT NULL,
    base_mpn             TEXT NOT NULL,
    usable_qty           REAL NOT NULL DEFAULT 0,
    qa_hold_qty          REAL NOT NULL DEFAULT 0,
    blocked_scrap_qty    REAL NOT NULL DEFAULT 0,
    cm_consignment_qty   REAL NOT NULL DEFAULT 0,
    cm_turnkey_qty       REAL NOT NULL DEFAULT 0,
    weekly_burn          REAL,
    burn_status          TEXT NOT NULL DEFAULT 'OK',
    open_po_summary      TEXT NOT NULL DEFAULT 'None',
    updated_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (plant_code, ipn)
);

CREATE TABLE IF NOT EXISTS open_pos (
    po_key           TEXT PRIMARY KEY,
    po_number        TEXT NOT NULL,
    plant_code       TEXT NOT NULL,
    ipn              TEXT NOT NULL,
    raw_mpn          TEXT NOT NULL,
    base_mpn         TEXT NOT NULL,
    qty              REAL NOT NULL DEFAULT 0,
    unit_price_usd   REAL NOT NULL DEFAULT 0,
    currency         TEXT NOT NULL DEFAULT 'USD',
    fx_rate          REAL NOT NULL DEFAULT 1.0,
    delivery_date    TEXT,
    date_ambiguous   INTEGER NOT NULL DEFAULT 0,
    ncnr_flag        INTEGER NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'OPEN'
);

CREATE TABLE IF NOT EXISTS bom_aml (
    id                   TEXT PRIMARY KEY,
    ipn                  TEXT NOT NULL,
    base_mpn             TEXT NOT NULL,
    raw_mpn              TEXT NOT NULL,
    plant_code           TEXT,
    pack_qty_per_reel    REAL,
    oem_customer         TEXT,
    annual_rev_usd       REAL NOT NULL DEFAULT 0,
    qualification_status TEXT NOT NULL DEFAULT 'PRIMARY'
);

CREATE TABLE IF NOT EXISTS employees (
    employee_id           TEXT PRIMARY KEY,
    name                  TEXT NOT NULL,
    role                  TEXT NOT NULL,
    department            TEXT NOT NULL DEFAULT '',
    primary_plants_json   TEXT NOT NULL DEFAULT '[]',
    status                TEXT NOT NULL DEFAULT 'ACTIVE',
    ooo_until             TEXT,
    ooo_delegate_id       TEXT,
    ncnr_ltb_cap_usd      REAL NOT NULL DEFAULT 0,
    eo_writeoff_cap_usd   REAL NOT NULL DEFAULT 0,
    escalation_manager_id TEXT,
    notify_channel        TEXT NOT NULL DEFAULT 'email'
);

CREATE TABLE IF NOT EXISTS playbooks (
    plant_code           TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    standard             TEXT NOT NULL DEFAULT '',
    pattern              TEXT NOT NULL DEFAULT '',
    notice_days          INTEGER NOT NULL DEFAULT 90,
    ncnr_cap_usd         REAL NOT NULL DEFAULT 50000,
    eo_writeoff_cap_usd  REAL NOT NULL DEFAULT 10000,
    requires_oem_psw     INTEGER NOT NULL DEFAULT 0,
    bans_bright_sn       INTEGER NOT NULL DEFAULT 0,
    locale_date_hint     TEXT NOT NULL DEFAULT 'DMY',
    updated_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS sla_rules (
    rule_id              TEXT PRIMARY KEY,
    event_type           TEXT NOT NULL,
    condition_json       TEXT NOT NULL DEFAULT '{}',
    actions_json         TEXT NOT NULL DEFAULT '[]',
    enabled              INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS fx_rates (
    currency             TEXT PRIMARY KEY,
    usd_rate             REAL NOT NULL,
    effective_date       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_chat_sessions (
    session_id           TEXT PRIMARY KEY,
    title                TEXT NOT NULL DEFAULT 'New Conversation',
    actor_id             TEXT NOT NULL DEFAULT 'ai-user',
    role                 TEXT NOT NULL DEFAULT 'CCB Admin',
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS ai_chat_messages (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id           TEXT NOT NULL,
    sender               TEXT NOT NULL,
    text                 TEXT NOT NULL,
    citations_json       TEXT NOT NULL DEFAULT '[]',
    actions_json         TEXT NOT NULL DEFAULT '[]',
    provider             TEXT NOT NULL DEFAULT 'adk',
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_ai_msg_session ON ai_chat_messages (session_id, id ASC);

CREATE TABLE IF NOT EXISTS background_jobs (
    job_id               TEXT PRIMARY KEY,
    job_type             TEXT NOT NULL,
    title                TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'QUEUED',
    progress_pct         INTEGER NOT NULL DEFAULT 0,
    actor_id             TEXT NOT NULL DEFAULT 'system',
    role                 TEXT NOT NULL DEFAULT 'CCB Admin',
    params_json          TEXT NOT NULL DEFAULT '{}',
    result_json          TEXT,
    error_text           TEXT,
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    started_at           TEXT,
    finished_at          TEXT
);

CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id         TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS users (
    user_id              TEXT PRIMARY KEY,
    email                TEXT UNIQUE NOT NULL,
    name                 TEXT NOT NULL,
    password_hash        TEXT NOT NULL,
    role                 TEXT NOT NULL DEFAULT 'SQE Quality',
    workspace_id         TEXT NOT NULL DEFAULT 'WS-DEFAULT',
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS invites (
    invite_code          TEXT PRIMARY KEY,
    role                 TEXT NOT NULL,
    workspace_id         TEXT NOT NULL DEFAULT 'WS-DEFAULT',
    created_by           TEXT NOT NULL,
    used_by              TEXT,
    used_at              TEXT,
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS access_requests (
    request_id           TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    email                TEXT NOT NULL,
    company              TEXT NOT NULL,
    notes                TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT 'pending',
    invite_code          TEXT,
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
"""


def _ensure_auth_columns_pg(cur: Any) -> None:
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS workspace_id TEXT NOT NULL DEFAULT 'WS-DEFAULT'")
    cur.execute("ALTER TABLE invites ADD COLUMN IF NOT EXISTS workspace_id TEXT NOT NULL DEFAULT 'WS-DEFAULT'")


def _ensure_auth_columns_sqlite(conn: sqlite3.Connection) -> None:
    for tbl in ("users", "invites"):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        if cols and "workspace_id" not in cols:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'WS-DEFAULT'")


def init_db(db_path: Optional[str] = None) -> str:
    """Initialize all ChangeFlow tables and append-only ledger triggers."""
    if _is_postgres(db_path):
        url = _get_database_url(db_path)
        pg_shared = _translate_sql_for_pg(_SHARED_TABLES_SQL).replace(
            "INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY"
        )
        with psycopg.connect(url) as conn:
            with conn.cursor() as cur:
                cur.execute(_PG_SCHEMA)
                cur.execute(pg_shared)
                _ensure_auth_columns_pg(cur)
            conn.commit()
        return url

    path = db_path or DEFAULT_DB_PATH
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_SQLITE_SCHEMA + "\n" + _SHARED_TABLES_SQL)
        _ensure_auth_columns_sqlite(conn)
        conn.commit()
    finally:
        conn.close()
    return path


def init_workspace_db(workspace_id: str, db_path: Optional[str] = None) -> None:
    """Lazily initialize an isolated schema (Postgres) or SQLite file for a tenant workspace."""
    if not workspace_id or workspace_id == "WS-DEFAULT":
        return
    cache_key = f"{_get_database_url(db_path) or DEFAULT_DB_PATH}:{workspace_id}"
    if cache_key in _INITIALIZED_WORKSPACES:
        return

    if _is_postgres(db_path):
        schema = f"ws_{_clean_ws_slug(workspace_id)}"
        pg_shared = _translate_sql_for_pg(_SHARED_TABLES_SQL).replace(
            "INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY"
        )
        with psycopg.connect(_get_database_url(db_path)) as conn:
            with conn.cursor() as cur:
                cur.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
                cur.execute(f"SET search_path TO {schema}")
                cur.execute(_PG_SCHEMA)
                cur.execute(pg_shared)
            conn.commit()
        _INITIALIZED_WORKSPACES.add(cache_key)
        return

    ws_path = _workspace_sqlite_path(workspace_id, db_path)
    conn = sqlite3.connect(ws_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_SQLITE_SCHEMA + "\n" + _SHARED_TABLES_SQL)
        conn.commit()
    finally:
        conn.close()
    _INITIALIZED_WORKSPACES.add(cache_key)


@contextmanager
def get_shared_conn(db_path: Optional[str] = None) -> Iterator[Any]:
    """Context manager for shared platform/auth tables (users, invites, workspaces, access_requests)."""
    if _is_postgres(db_path):
        pg_conn = psycopg.connect(_get_database_url(db_path))
        wrapper = _PgConnWrapper(pg_conn)
        try:
            yield wrapper
            pg_conn.commit()
        except Exception:
            pg_conn.rollback()
            raise
        finally:
            pg_conn.close()
        return

    path = db_path or DEFAULT_DB_PATH
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def get_conn(db_path: Optional[str] = None) -> Iterator[Any]:
    """Context manager yielding a workspace-isolated PostgreSQL or SQLite connection."""
    ws_id = get_current_workspace()
    if _is_postgres(db_path):
        if ws_id != "WS-DEFAULT":
            init_workspace_db(ws_id, db_path)
        pg_conn = psycopg.connect(_get_database_url(db_path))
        wrapper = _PgConnWrapper(pg_conn)
        try:
            if ws_id != "WS-DEFAULT":
                schema = f"ws_{_clean_ws_slug(ws_id)}"
                with pg_conn.cursor() as cur:
                    cur.execute(f"SET search_path TO {schema}")
            yield wrapper
            pg_conn.commit()
        except Exception:
            pg_conn.rollback()
            raise
        finally:
            pg_conn.close()
        return

    if db_path is not None:
        path = db_path
    else:
        if ws_id != "WS-DEFAULT":
            init_workspace_db(ws_id)
        path = _workspace_sqlite_path(ws_id)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
