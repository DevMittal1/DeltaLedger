"""Database layer for ChangeFlow production backend.

Supports SQLite (default zero-config local runtime) with strict append-only triggers
enforcing Zero Time Travel on changeflow_event_ledger.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from typing import Iterator, Optional


DEFAULT_DB_PATH = os.environ.get(
    "CHANGEFLOW_DB_PATH",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "changeflow.db"),
)


def _ensure_parent_dir(path: str) -> None:
    if path != ":memory:" and not path.startswith("file:"):
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)


def init_db(db_path: Optional[str] = None) -> str:
    """Initialize all ChangeFlow tables and append-only ledger triggers."""
    path = db_path or DEFAULT_DB_PATH
    _ensure_parent_dir(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(
            """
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
                employee_id          TEXT PRIMARY KEY,
                name                 TEXT NOT NULL,
                role                 TEXT NOT NULL,
                department           TEXT NOT NULL DEFAULT '',
                primary_plants_json  TEXT NOT NULL DEFAULT '[]',
                status               TEXT NOT NULL DEFAULT 'ACTIVE',
                ooo_until            TEXT,
                ooo_delegate_id      TEXT,
                ncnr_ltb_cap_usd     REAL NOT NULL DEFAULT 0,
                eo_writeoff_cap_usd  REAL NOT NULL DEFAULT 0,
                escalation_manager_id TEXT,
                notify_channel       TEXT NOT NULL DEFAULT 'email'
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
            """
        )
        conn.commit()
    finally:
        conn.close()
    return path


@contextmanager
def get_conn(db_path: Optional[str] = None) -> Iterator[sqlite3.Connection]:
    """Context manager yielding a configured SQLite connection."""
    path = db_path or DEFAULT_DB_PATH
    _ensure_parent_dir(path)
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
