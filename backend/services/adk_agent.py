"""Google ADK Multi-Agent Orchestrator for ChangeFlow.

Uses google-adk LlmAgent + Runner + InMemorySessionService with specialized sub-agents
for Intake/Triage, Plant Data/DoA, and Forward-Only Ledger Execution.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from typing import Any, Dict, List, Optional

from google.adk.agents import LlmAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from backend.db import get_conn
from backend.mcp_server import WRITE_TOOLS, execute_mcp_tool
from backend.services.background_jobs import enqueue_background_job, list_background_jobs
from backend.services.doa_router import list_employees


_ctx_role: contextvars.ContextVar[str] = contextvars.ContextVar("adk_role", default="CCB Admin")
_ctx_actor: contextvars.ContextVar[str] = contextvars.ContextVar("adk_actor", default="adk-user")
_ctx_actions: contextvars.ContextVar[Optional[List[Dict[str, Any]]]] = contextvars.ContextVar("adk_actions", default=None)
_ctx_citations: contextvars.ContextVar[Optional[List[str]]] = contextvars.ContextVar("adk_citations", default=None)
_ctx_mutated: contextvars.ContextVar[bool] = contextvars.ContextVar("adk_mutated", default=False)

ADK_MODEL = os.environ.get("ADK_MODEL", "gemini-3.8-flash")


def has_google_api_key() -> bool:
    return bool(os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY"))


def _call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    role = _ctx_role.get()
    actor = _ctx_actor.get()
    try:
        res = execute_mcp_tool(name, args, role=role, actor_id=actor)
    except PermissionError as exc:
        return {"error": str(exc)}

    cits = _ctx_citations.get()
    acts = _ctx_actions.get()
    if name in WRITE_TOOLS and not (name == "log_forward_event" and not args.get("confirm", False)):
        _ctx_mutated.set(True)

    if cits is not None:
        if isinstance(res, dict):
            if res.get("case_id"):
                cits.append(str(res["case_id"]))
            if isinstance(res.get("event"), dict) and res["event"].get("short_id"):
                cits.append(res["event"]["short_id"])
            if res.get("table_name"):
                cits.append(str(res["table_name"]))

    if acts is not None and isinstance(res, dict):
        if res.get("staged") and name == "log_forward_event":
            acts.append({
                "label": f"Confirm {args.get('event_type')} on {args.get('case_id')}",
                "tool": "log_forward_event",
                "arguments": {**args, "confirm": True},
                "style": "primary",
            })
        elif res.get("routed_to") == "plant_data":
            tname = res.get("table_name")
            acts.append({"label": "Sync Plant Data to Active PCNs", "tool": "sync_plant_data", "arguments": {}, "style": "primary"})
            if tname:
                acts.append({"label": "Open Plant Data", "navigate": {"type": "plant_data", "dataFile": tname}, "style": "secondary"})
        elif res.get("proposed_events"):
            oid = res.get("object_id")
            for p in res["proposed_events"]:
                acts.append({
                    "label": f"Confirm: {p['event_type']} ({p.get('plant_code') or p.get('target_case_id') or 'Event'})",
                    "confirm_inbox_event": {"object_id": oid, "temp_id": p["temp_id"], "case_id": p.get("target_case_id")},
                    "style": "primary",
                })
        elif res.get("classification") in ("NEW_PCN", "SILENT_ALERT") and res.get("object_id"):
            acts.append({"label": "Open Inbox", "navigate": {"type": "inbox"}, "style": "secondary"})
    return res


# ---------- ADK TOOL FUNCTIONS ----------
def tool_get_workspace_overview() -> Dict[str, Any]:
    """Get live overview of Inbox queue, Active PCNs, stale approvals, unassigned tasks, and missing plant burns."""
    return _call_tool("get_workspace_overview", {})


def tool_get_case_brief(case_id: str) -> Dict[str, Any]:
    """Get full projected state for a PCN case including plants, stock cover/float, readings, DoA evaluation, approvals, tasks, and ledger events."""
    return _call_tool("get_case_brief", {"case_id": case_id})


def tool_query_ledger(case_id: str, event_type: str = "") -> Dict[str, Any]:
    """Read immutable Forward-Only Event Ledger entries for a PCN case, optionally filtered by event_type."""
    return _call_tool("query_ledger", {"case_id": case_id, "event_type": event_type or None})


def tool_check_plant_anomalies() -> Dict[str, Any]:
    """List quarantined NULL/#REF!/N/A anomalies from Plant Data tables."""
    return _call_tool("check_plant_anomalies", {})


def tool_ingest_messy_input(content: str, filename: str = "chat_drop.txt", source_channel: str = "AI Chat") -> Dict[str, Any]:
    """Ingest raw email, WhatsApp chat, transcript, CSV, or EMS JSON. Extracts fields, detects silent alerts, splits multi-event dumps, or normalizes plant tables."""
    return _call_tool("ingest_messy_input", {"content": content, "filename": filename, "source_channel": source_channel})


def tool_create_pcn_from_text(
    raw_text: str,
    case_id: str = "",
    supplier: str = "",
    raw_mpn: str = "",
    title: str = "",
    plant_code: str = "",
) -> Dict[str, Any]:
    """Parse a supplier notice and create a new Active PCN folder with EVT-01 and initial triage task."""
    return _call_tool(
        "create_pcn_from_text",
        {
            "raw_text": raw_text,
            "case_id": case_id or None,
            "supplier": supplier or None,
            "raw_mpn": raw_mpn or None,
            "title": title or None,
            "plant_code": plant_code or None,
        },
    )


def tool_file_inbox_item(object_id: str, case_id: str) -> Dict[str, Any]:
    """File a pending Inbox item into an Active PCN's Original Files folder."""
    return _call_tool("file_inbox_item", {"object_id": object_id, "case_id": case_id})


def tool_log_forward_event(
    case_id: str,
    event_type: str,
    summary: str,
    delta_weeks: float = 0.0,
    plant_code: str = "",
    confirm: bool = False,
) -> Dict[str, Any]:
    """Log a forward-only event (SCHEDULE_SLIP, AMENDMENT, REALITY_UPDATE, EXTERNAL_REJECT, EXTERNAL_APPROVAL). Keep confirm=False first to preview downstream ripples."""
    payload: Dict[str, Any] = {}
    if delta_weeks:
        payload["delta_weeks"] = delta_weeks
    return _call_tool(
        "log_forward_event",
        {
            "case_id": case_id,
            "event_type": event_type,
            "summary": summary,
            "plant_code": plant_code or None,
            "payload": payload,
            "confirm": confirm,
        },
    )


def tool_record_reading(case_id: str, reading_id: str, status: str, actual: str = "") -> Dict[str, Any]:
    """Record a Shop-Floor reading result (PASS, FAIL, or PENDING)."""
    return _call_tool("record_reading", {"case_id": case_id, "reading_id": reading_id, "status": status, "actual": actual or status})


def tool_manage_task(
    case_id: str,
    action: str,
    task_id: str = "",
    title: str = "",
    owner_id: str = "",
    role: str = "",
    plant_code: str = "",
    priority: str = "Blocking",
) -> Dict[str, Any]:
    """Create, complete, reopen, reassign, or nudge a task on a PCN case."""
    return _call_tool(
        "manage_task",
        {
            "case_id": case_id,
            "action": action,
            "task_id": task_id or None,
            "title": title or None,
            "owner_id": owner_id or None,
            "role": role or None,
            "plant_code": plant_code or None,
            "priority": priority,
        },
    )


def tool_decide_approval(case_id: str, approval_id: str, decision: str) -> Dict[str, Any]:
    """Approve or reject an internal approval gate (APPROVED or REJECTED)."""
    return _call_tool("decide_approval", {"case_id": case_id, "approval_id": approval_id, "decision": decision})


def tool_sync_plant_data() -> Dict[str, Any]:
    """Run delta-only PLANT_SYNC across all Active PCNs from normalized Plant Data snapshots."""
    return _call_tool("sync_plant_data", {})


def tool_update_playbook(
    plant_code: str,
    name: str = "",
    notice_days: Optional[int] = None,
    ncnr_cap_usd: Optional[float] = None,
    eo_writeoff_cap_usd: Optional[float] = None,
) -> Dict[str, Any]:
    """Create or update a per-plant Playbook (notice window, NCNR LTB cap, E&O write-off cap)."""
    return _call_tool(
        "update_playbook",
        {
            "plant_code": plant_code,
            "name": name or None,
            "notice_days": notice_days,
            "ncnr_cap_usd": ncnr_cap_usd,
            "eo_writeoff_cap_usd": eo_writeoff_cap_usd,
        },
    )


def tool_run_sla_sweep() -> Dict[str, Any]:
    """Evaluate open tasks against SLA and escalation thresholds."""
    return _call_tool("run_sla_sweep", {})


def tool_list_inbox() -> Dict[str, Any]:
    """List all pending items in the Inbox with extracted fields and proposed events."""
    with get_conn() as conn:
        rows = conn.execute("SELECT object_id, filename, source_channel, classification, suggested_case_id FROM inbox_items WHERE status = 'pending'").fetchall()
        return {"pending_count": len(rows), "items": [dict(r) for r in rows]}


def tool_list_employees_and_playbooks() -> Dict[str, Any]:
    """List all employees (roles, primary plants, OOO status, DoA caps) and all configured per-plant Playbooks."""
    with get_conn() as conn:
        emps = list_employees(conn)
        pbs = [dict(r) for r in conn.execute("SELECT * FROM playbooks ORDER BY plant_code").fetchall()]
        return {"employees": emps, "playbooks": pbs}


def tool_start_background_job(job_type: str, title: str = "") -> Dict[str, Any]:
    """Start a long-running background task (AI_DEEP_AUDIT, BULK_PLANT_SYNC, SLA_SWEEP, or BATCH_INBOX_TRIAGE)."""
    role = _ctx_role.get()
    if role == "Read-Only Auditor":
        return {"error": "Read-Only Auditor cannot start background jobs."}
    return enqueue_background_job(job_type=job_type, title=title or None, actor_id=_ctx_actor.get(), role=role)


def tool_list_background_jobs() -> Dict[str, Any]:
    """List recent background and long-running jobs with their status, progress_pct, and results."""
    return {"jobs": list_background_jobs(limit=15)}


# ---------- GOOGLE ADK MULTI-AGENT HIERARCHY ----------
intake_agent = LlmAgent(
    name="intake_and_triage_agent",
    model=ADK_MODEL,
    description="Handles messy unstructured inputs (emails, WhatsApp dumps, CSV/JSON drops), Inbox filing, and creating new PCN folders.",
    instruction=(
        "You handle ChangeFlow intake and triage. When a user pastes raw emails, WhatsApp dumps, or files, "
        "call tool_ingest_messy_input, summarize extracted fields and split events clearly, and help file or create PCNs."
    ),
    tools=[tool_ingest_messy_input, tool_create_pcn_from_text, tool_file_inbox_item, tool_list_inbox, tool_get_workspace_overview],
)

plant_doa_agent = LlmAgent(
    name="plant_and_doa_agent",
    model=ADK_MODEL,
    description="Handles Plant Data anomalies (NULL/#REF!), delta PLANT_SYNC, stock cover/float, Org/OOO directory, and per-plant Playbooks & DoA caps.",
    instruction=(
        "You handle Plant Data, stock segregation, anomalies, Org/OOO directory, and Playbook DoA caps. "
        "Never guess NULL or quarantined burn values—explicitly report them as missing/quarantined."
    ),
    tools=[tool_check_plant_anomalies, tool_sync_plant_data, tool_update_playbook, tool_list_employees_and_playbooks, tool_get_case_brief],
)

ledger_agent = LlmAgent(
    name="ledger_and_execution_agent",
    model=ADK_MODEL,
    description="Handles Forward-Only Event Ledger queries, schedule slips, shop-floor readings, tasks, approvals, and SLA sweeps.",
    instruction=(
        "You manage ChangeFlow's append-only ledger and execution. Always cite exact EVT-xx IDs. "
        "When logging a schedule slip or forward event, call tool_log_forward_event with confirm=False first to preview ripples unless the user explicitly confirmed."
    ),
    tools=[tool_get_case_brief, tool_query_ledger, tool_log_forward_event, tool_record_reading, tool_manage_task, tool_decide_approval, tool_run_sla_sweep],
)

root_agent = LlmAgent(
    name="deltaledger_coordinator",
    model=ADK_MODEL,
    description="Zero-onboarding AI coordinator for DeltaLedger PCN-to-Readiness platform.",
    instruction=(
        "You are DeltaLedger's AI Command Center. Users rely on you to manage the entire platform from chat without needing to learn the UI. "
        "Always inspect live workspace state via tools before answering. Never invent numbers or guess NULL values. "
        "Delegate to intake_and_triage_agent for messy drops/Inbox/new PCNs, plant_and_doa_agent for Plant Data/anomalies/Playbooks, "
        "and ledger_and_execution_agent for ledger events, readings, tasks, and approvals."
    ),
    tools=[tool_get_workspace_overview, tool_get_case_brief, tool_start_background_job, tool_list_background_jobs],
    sub_agents=[intake_agent, plant_doa_agent, ledger_agent],
)

_session_service = InMemorySessionService()
_app = App(
    name="deltaledger",
    root_agent=root_agent,
    context_cache_config=ContextCacheConfig(),
)
_runner = Runner(app=_app, session_service=_session_service)


async def _run_adk_async(prompt: str, user_id: str, session_id: str) -> str:
    session = await _session_service.get_session(app_name="deltaledger", user_id=user_id, session_id=session_id)
    if session is None:
        await _session_service.create_session(app_name="deltaledger", user_id=user_id, session_id=session_id)

    content = types.Content(role="user", parts=[types.Part(text=prompt)])
    final_text = ""
    async for event in _runner.run_async(user_id=user_id, session_id=session_id, new_message=content):
        if event.is_final_response() and event.content and event.content.parts:
            final_text = "\n".join(p.text for p in event.content.parts if getattr(p, "text", None)).strip()
    return final_text


def run_adk_agent(
    message: str,
    live_state_snapshot: str,
    role: str = "CCB Admin",
    actor_id: str = "adk-user",
    session_id: str = "default",
) -> Optional[Dict[str, Any]]:
    """Run the Google ADK multi-agent coordinator if GOOGLE_API_KEY/GEMINI_API_KEY is configured."""
    if not has_google_api_key():
        return None

    # Ensure GOOGLE_API_KEY is populated if user only set GEMINI_API_KEY
    if not os.environ.get("GOOGLE_API_KEY") and os.environ.get("GEMINI_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]

    tok_role = _ctx_role.set(role)
    tok_actor = _ctx_actor.set(actor_id)
    tok_acts = _ctx_actions.set([])
    tok_cits = _ctx_citations.set([])
    tok_mut = _ctx_mutated.set(False)

    try:
        full_prompt = f"[LIVE WORKSPACE STATE]\n{live_state_snapshot}\n[User Role: {role}]\n\nUser: {message}"
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            # FastAPI sync endpoint runs in threadpool, so asyncio.run works; fallback if nested loop
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                answer = ex.submit(asyncio.run, _run_adk_async(full_prompt, actor_id, session_id)).result(timeout=45)
        else:
            answer = asyncio.run(_run_adk_async(full_prompt, actor_id, session_id))

        actions = list(dict.fromkeys([json.dumps(a, sort_keys=True) for a in (_ctx_actions.get() or [])]))
        parsed_actions = [json.loads(a) for a in actions]
        citations = list(dict.fromkeys(_ctx_citations.get() or []))
        return {
            "answer": answer or "Done.",
            "citations": citations,
            "actions": parsed_actions,
            "mutated": _ctx_mutated.get(),
            "provider": "google-adk",
        }
    except Exception as exc:
        msg = str(exc)
        logging.getLogger("changeflow.adk").warning("ADK agent fallback triggered: %s", msg)
        if "401" in msg or "UNAUTHENTICATED" in msg or "API key not valid" in msg:
            return {
                "answer": f"Google ADK Auth Error (401): Gemini rejected the API key in backend/.env. Check that GOOGLE_API_KEY starts with 'AIza...' with no quotes/spaces.\n\nDetails: {msg[:240]}",
                "citations": [],
                "actions": [],
                "mutated": False,
                "provider": "google-adk-error",
            }
        return None
    finally:
        _ctx_role.reset(tok_role)
        _ctx_actor.reset(tok_actor)
        _ctx_actions.reset(tok_acts)
        _ctx_citations.reset(tok_cits)
        _ctx_mutated.reset(tok_mut)
