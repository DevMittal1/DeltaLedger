"""Persistent Background & Long-Running Task Runner + AI Chat History Store."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.db import get_conn, get_current_workspace, reset_current_workspace, set_current_workspace
from backend.services.ledger import project_case
from backend.services.plant_normalizer import sync_plant_data_to_active_cases
from backend.services.rule_engine import run_sla_sweep


_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="changeflow-bg")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- AI CHAT HISTORY STORE ----------
def create_ai_session(actor_id: str = "ai-user", role: str = "CCB Admin", title: str = "New Conversation") -> Dict[str, Any]:
    sid = f"SES-{uuid.uuid4().hex[:8].upper()}"
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO ai_chat_sessions (session_id, title, actor_id, role, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (sid, title[:80], actor_id, role, now, now),
        )
    return {"session_id": sid, "title": title[:80], "actor_id": actor_id, "role": role, "created_at": now, "updated_at": now}


def list_ai_sessions(limit: int = 30) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT s.*, (SELECT COUNT(*) FROM ai_chat_messages m WHERE m.session_id = s.session_id) AS message_count
            FROM ai_chat_sessions s
            ORDER BY s.updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_ai_session_messages(session_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        ses = conn.execute("SELECT * FROM ai_chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        if not ses:
            return None
        msgs = conn.execute(
            "SELECT * FROM ai_chat_messages WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        out_msgs = []
        for m in msgs:
            out_msgs.append(
                {
                    "id": m["id"],
                    "from": m["sender"],
                    "text": m["text"],
                    "citations": json.loads(m["citations_json"] or "[]"),
                    "actions": json.loads(m["actions_json"] or "[]"),
                    "provider": m["provider"],
                    "created_at": m["created_at"],
                }
            )
        return {**dict(ses), "messages": out_msgs}


def append_ai_message(
    session_id: str,
    sender: str,
    text: str,
    citations: Optional[List[str]] = None,
    actions: Optional[List[Dict[str, Any]]] = None,
    provider: str = "adk",
    actor_id: str = "ai-user",
    role: str = "CCB Admin",
) -> str:
    now = _now_iso()
    with get_conn() as conn:
        ses = conn.execute("SELECT * FROM ai_chat_sessions WHERE session_id = ?", (session_id,)).fetchone()
        if not ses:
            title = text.strip().splitlines()[0][:56] if sender == "user" and text.strip() else "New Conversation"
            conn.execute(
                "INSERT INTO ai_chat_sessions (session_id, title, actor_id, role, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, title, actor_id, role, now, now),
            )
        elif ses["title"] == "New Conversation" and sender == "user" and text.strip():
            conn.execute(
                "UPDATE ai_chat_sessions SET title = ?, updated_at = ? WHERE session_id = ?",
                (text.strip().splitlines()[0][:56], now, session_id),
            )
        else:
            conn.execute("UPDATE ai_chat_sessions SET updated_at = ? WHERE session_id = ?", (now, session_id))

        conn.execute(
            """
            INSERT INTO ai_chat_messages (session_id, sender, text, citations_json, actions_json, provider, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                sender,
                text,
                json.dumps(citations or []),
                json.dumps(actions or []),
                provider,
                now,
            ),
        )
    return session_id


def delete_ai_session(session_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM ai_chat_messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM ai_chat_sessions WHERE session_id = ?", (session_id,))


# ---------- LONG-RUNNING / BACKGROUND JOBS ----------
def _update_job(job_id: str, **fields: Any) -> None:
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [job_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE background_jobs SET {cols} WHERE job_id = ?", vals)


def _execute_job_sync(
    job_id: str,
    job_type: str,
    params: Dict[str, Any],
    actor_id: str,
    role: str,
    workspace_id: str = "WS-DEFAULT",
) -> None:
    tok = set_current_workspace(workspace_id)
    try:
        _execute_job_inner(job_id, job_type, params, actor_id, role)
    finally:
        reset_current_workspace(tok)


def _execute_job_inner(job_id: str, job_type: str, params: Dict[str, Any], actor_id: str, role: str) -> None:
    _update_job(job_id, status="RUNNING", progress_pct=15, started_at=_now_iso())
    try:
        result: Dict[str, Any] = {}
        with get_conn() as conn:
            if job_type == "SLA_SWEEP":
                _update_job(job_id, progress_pct=50)
                evs = run_sla_sweep(conn)
                result = {"events_emitted": len(evs), "summary": f"SLA sweep emitted {len(evs)} event(s)."}

            elif job_type == "BULK_PLANT_SYNC":
                _update_job(job_id, progress_pct=50)
                res = sync_plant_data_to_active_cases(conn, actor_id, role)
                result = {"synced_events": res["synced_events"], "summary": f"Delta sync emitted {res['synced_events']} PLANT_SYNC event(s)."}

            elif job_type == "BATCH_INBOX_TRIAGE":
                rows = conn.execute("SELECT object_id, filename, classification, suggested_case_id, proposed_events_json FROM inbox_items WHERE status = 'pending'").fetchall()
                _update_job(job_id, progress_pct=65)
                items = [
                    {
                        "object_id": r["object_id"],
                        "filename": r["filename"],
                        "classification": r["classification"],
                        "suggested_case_id": r["suggested_case_id"],
                        "proposed_events": len(json.loads(r["proposed_events_json"] or "[]")),
                    }
                    for r in rows
                ]
                result = {"pending_items": len(items), "items": items, "summary": f"Triaged {len(items)} pending Inbox item(s)."}

            elif job_type == "AI_DEEP_AUDIT":
                case_rows = conn.execute("SELECT case_id FROM pcn_cases WHERE status = 'active'").fetchall()
                total = max(1, len(case_rows))
                findings: List[Dict[str, Any]] = []
                for idx, cr in enumerate(case_rows, start=1):
                    proj = project_case(conn, cr["case_id"])
                    if proj:
                        stale = [a["id"] for a in proj["approvals"] if a["status"] == "STALE"]
                        missing_burn = [p["plant_code"] for p in proj["plants"] if p["weekly_burn"] is None]
                        failed_rd = [r["cat"] for r in proj["readings"] if r["status"] == "FAIL"]
                        findings.append({
                            "case_id": proj["case_id"],
                            "worst_float_weeks": proj["worst_float_weeks"],
                            "stale_approvals": stale,
                            "missing_burn_plants": missing_burn,
                            "failed_readings": failed_rd,
                            "open_tasks": len([t for t in proj["tasks"] if not t["done"]]),
                        })
                    _update_job(job_id, progress_pct=min(95, 20 + int(75 * idx / total)))
                result = {
                    "audited_cases": len(findings),
                    "findings": findings,
                    "summary": f"Completed deep audit across {len(findings)} active PCN(s).",
                }
            else:
                raise ValueError(f"Unsupported job_type: {job_type}")

        _update_job(job_id, status="COMPLETED", progress_pct=100, result_json=json.dumps(result), finished_at=_now_iso())
    except Exception as exc:
        _update_job(job_id, status="FAILED", error_text=str(exc), finished_at=_now_iso())


def enqueue_background_job(
    job_type: str,
    title: Optional[str] = None,
    params: Optional[Dict[str, Any]] = None,
    actor_id: str = "system",
    role: str = "CCB Admin",
    run_async: bool = True,
) -> Dict[str, Any]:
    """Create a persistent background job and dispatch it to the worker pool."""
    jid = f"JOB-{uuid.uuid4().hex[:8].upper()}"
    now = _now_iso()
    jtitle = title or job_type.replace("_", " ").title()
    pjson = json.dumps(params or {})
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO background_jobs (job_id, job_type, title, status, progress_pct, actor_id, role, params_json, created_at)
            VALUES (?, ?, ?, 'QUEUED', 0, ?, ?, ?, ?)
            """,
            (jid, job_type, jtitle, actor_id, role, pjson, now),
        )
    ws_id = get_current_workspace()
    if run_async:
        _EXECUTOR.submit(_execute_job_sync, jid, job_type, params or {}, actor_id, role, ws_id)
    else:
        _execute_job_sync(jid, job_type, params or {}, actor_id, role, ws_id)
    return get_background_job(jid) or {"job_id": jid, "status": "QUEUED"}


def list_background_jobs(limit: int = 25) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM background_jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["params"] = json.loads(d.pop("params_json") or "{}")
            d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
            out.append(d)
        return out


def get_background_job(job_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM background_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["params"] = json.loads(d.pop("params_json") or "{}")
        d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
        return d
