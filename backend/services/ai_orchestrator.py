"""Agentic AI Command Orchestrator for ChangeFlow.

Routes all user messages, messy inputs, and operational commands directly through
the Google ADK multi-agent system (when GOOGLE_API_KEY/GEMINI_API_KEY is set),
with a minimal deterministic offline fallback when no live LLM is reachable.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from backend.db import get_conn
from backend.mcp_server import execute_mcp_tool
from backend.services.adk_agent import has_google_api_key, run_adk_agent
from backend.services.copilot import answer_grounded_question


def _find_target_case(message: str, active_case_id: Optional[str], overview: Dict[str, Any]) -> Optional[str]:
    low = message.lower()
    for c in overview.get("active_pcns", []):
        cid = c["case_id"]
        if cid.lower() in low or cid.split("-")[-1].lower() in low or c["base_mpn"].lower() in low:
            return cid
    if active_case_id:
        return active_case_id
    pcns = overview.get("active_pcns", [])
    return pcns[0]["case_id"] if pcns else None


def _live_state_snapshot(conn: Any, current_view: Optional[str], data_file: Optional[str], target_cid: Optional[str]) -> str:
    inbox_cnt = conn.execute("SELECT COUNT(*) AS c FROM inbox_items WHERE status='pending'").fetchone()["c"]
    pcns = [dict(r) for r in conn.execute("SELECT case_id, supplier, base_mpn, status FROM pcn_cases").fetchall()]
    tables = [r["table_name"] for r in conn.execute("SELECT table_name FROM plant_data_tables").fetchall()]
    emps = conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"]
    pbs = [r["plant_code"] for r in conn.execute("SELECT plant_code FROM playbooks").fetchall()]
    return (
        f"Current UI View: {current_view or 'unknown'} | Data File: {data_file or 'None'} | Active Case: {target_cid or 'None'}\n"
        f"Inbox Pending: {inbox_cnt} | PCNs: {json.dumps(pcns)} | Plant Tables: {tables} | Employees: {emps} | Playbooks: {pbs}"
    )


def _offline_fallback(
    msg: str,
    target_cid: Optional[str],
    overview: Dict[str, Any],
    role: str,
    actor_id: str,
) -> Dict[str, Any]:
    """Minimal deterministic fallback used only when no LLM API key or network is available."""
    low = msg.lower()
    lines = [l for l in msg.splitlines() if l.strip()]
    if len(lines) >= 2 or msg.startswith("{"):
        if role == "Read-Only Auditor":
            return {"answer": "Read-Only Auditor cannot ingest data.", "citations": [], "actions": [], "mutated": False}
        res = execute_mcp_tool("ingest_messy_input", {"content": msg, "source_channel": "AI Chat Drop"}, role=role, actor_id=actor_id)
        actions: List[Dict[str, Any]] = []
        if res.get("routed_to") == "plant_data":
            actions.append({"label": "Sync Plant Data", "tool": "sync_plant_data", "arguments": {}, "style": "primary"})
            return {"answer": f"Normalized `{res['table_name']}` ({res['rows']} rows).", "citations": [res["table_name"]], "actions": actions, "mutated": True}
        for p in res.get("proposed_events") or []:
            actions.append({"label": f"Confirm: {p['event_type']}", "confirm_inbox_event": {"object_id": res["object_id"], "temp_id": p["temp_id"], "case_id": p.get("target_case_id") or target_cid}, "style": "primary"})
        return {"answer": f"Ingested `{res['filename']}` as `{res['classification']}`.", "citations": [res["filename"]], "actions": actions, "mutated": True}

    m_delay = re.search(r"(?:log|add|delay|slip).*?\+?\s*(\d+(?:\.\d+)?)\s*(?:w|wk|wks|weeks?)", low)
    if m_delay and target_cid:
        weeks = float(m_delay.group(1))
        prev = execute_mcp_tool("log_forward_event", {"case_id": target_cid, "event_type": "SCHEDULE_SLIP", "summary": msg, "payload": {"delta_weeks": weeks}, "confirm": False}, role=role, actor_id=actor_id)
        return {
            "answer": f"Staged +{weeks:g}w schedule slip on `{target_cid}`.",
            "citations": prev.get("will_mark_stale", []),
            "actions": [{"label": f"Confirm +{weeks:g}w Slip on {target_cid}", "tool": "log_forward_event", "arguments": {"case_id": target_cid, "event_type": "SCHEDULE_SLIP", "summary": msg, "payload": {"delta_weeks": weeks}, "confirm": True}, "style": "primary"}],
            "mutated": False,
        }

    if any(k in low for k in ("attention", "overview", "status")):
        pcns = overview["active_pcns"]
        return {"answer": f"Workspace: {len(pcns)} Active PCN(s), {len(overview['inbox_pending'])} Inbox item(s).", "citations": [c["case_id"] for c in pcns[:3]], "actions": [], "mutated": False}

    with get_conn() as conn:
        qa = answer_grounded_question(conn, msg, target_cid)
    return {
        "answer": qa["answer"],
        "citations": qa.get("citations", []),
        "actions": [{"label": "+ Create New PCN", "modal": "new_pcn", "style": "primary"}] if not target_cid else [],
        "mutated": False,
        "refused_missing_data": qa.get("refused_missing_data", False),
    }


def handle_ai_command(
    message: str,
    case_id: Optional[str] = None,
    current_view: Optional[str] = None,
    data_file: Optional[str] = None,
    role: str = "CCB Admin",
    actor_id: str = "ai-user",
) -> Dict[str, Any]:
    """Route every request directly through the Google ADK Multi-Agent Coordinator."""
    msg = (message or "").strip()
    if not msg:
        return {"answer": "Ask anything, paste any messy email/chat/CSV, or issue a command.", "citations": [], "actions": [], "mutated": False}

    overview = execute_mcp_tool("get_workspace_overview", {}, role=role, actor_id=actor_id)
    target_cid = _find_target_case(msg, case_id, overview)

    if has_google_api_key():
        with get_conn() as conn:
            snap = _live_state_snapshot(conn, current_view, data_file, target_cid)
        adk_res = run_adk_agent(msg, snap, role=role, actor_id=actor_id, session_id=f"{actor_id}:{role}")
        if adk_res is not None:
            if target_cid and not any(a.get("navigate") for a in adk_res.get("actions", [])):
                adk_res["actions"].append({"label": f"Open {target_cid}", "navigate": {"type": "case", "caseId": target_cid, "sub": "Overview & Live Ledger"}, "style": "secondary"})
            return adk_res

    return _offline_fallback(msg, target_cid, overview, role, actor_id)
