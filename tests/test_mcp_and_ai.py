"""Tests for ChangeFlow MCP Server (JSON-RPC 2.0) and Zero-Onboarding AI Command Orchestrator."""

from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

from backend import db as db_mod
from backend.main import app
from backend.services.ledger import append_event


@pytest.fixture()
def temp_db(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PLATFORM_ADMIN_KEY", "test-platform-key")
    monkeypatch.setattr(db_mod, "DEFAULT_DB_PATH", path)
    db_mod.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)


def _signup_headers(
    client: TestClient,
    email: str,
    role: str,
    name: str = "Test User",
    admin_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    if admin_headers:
        inv = client.post("/api/auth/invites", headers=admin_headers, json={"role": role})
        assert inv.status_code == 200, inv.text
        invite_code = inv.json()["invite_code"]
    else:
        ws = client.post(
            "/api/platform/workspaces",
            headers={"X-Platform-Admin-Key": "test-platform-key"},
            json={"name": f"Workspace for {email}", "role": role},
        )
        assert ws.status_code == 200, ws.text
        invite_code = ws.json()["invite_code"]
    r = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "password123", "name": name, "role": role, "invite_code": invite_code},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_mcp_jsonrpc_lifecycle_and_rbac(temp_db):
    client = TestClient(app)

    # Unauthenticated MCP rejected
    assert client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).status_code == 401

    admin_headers = _signup_headers(client, "mcp-admin@test.io", "CCB Admin", "MCP Admin")
    auditor_headers = _signup_headers(client, "mcp-auditor@test.io", "Read-Only Auditor", "MCP Auditor", admin_headers=admin_headers)

    # 1. Initialize & list tools/resources
    r_init = client.post("/api/mcp", headers=admin_headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert r_init.status_code == 200
    assert r_init.json()["result"]["serverInfo"]["name"] == "deltaledger-mcp"

    r_tools = client.post("/api/mcp", headers=admin_headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = {t["name"] for t in r_tools.json()["result"]["tools"]}
    assert {"get_workspace_overview", "ingest_messy_input", "log_forward_event", "create_pcn_from_text"}.issubset(tool_names)

    r_res = client.post("/api/mcp", headers=admin_headers, json={"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "changeflow://workspace"}})
    assert r_res.status_code == 200

    # 2. Create PCN via MCP
    r_cp = client.post(
        "/api/mcp",
        headers=admin_headers,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "create_pcn_from_text",
                "arguments": {
                    "case_id": "PCN-2026-MCP-01",
                    "supplier": "ApexSemi",
                    "raw_mpn": "STM32F407VGT6TR",
                    "title": "Fab 3 to Fab 7",
                    "plant_code": "IN01",
                    "raw_text": "PCN-2026-MCP-01 Supplier: ApexSemi MPN: STM32F407VGT6TR",
                },
            },
        },
    )
    assert r_cp.json()["result"]["structuredContent"]["created"] is True

    # Add an LTB_PO approval to verify ripple preview
    r_apr = client.post(
        "/api/cases/PCN-2026-MCP-01/events",
        headers=admin_headers,
        json={
            "event_type": "APPROVAL_CREATED",
            "summary": "LTB PO",
            "payload": {"approval_id": "APR-02", "scope": "LTB_PO", "title": "LTB PO", "status": "APPROVED"},
        },
    )
    assert r_apr.status_code == 200

    # 3. Staged ripple preview (confirm=False) does NOT mutate DB
    r_prev = client.post(
        "/api/mcp",
        headers=admin_headers,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "log_forward_event",
                "arguments": {
                    "case_id": "PCN-2026-MCP-01",
                    "event_type": "SCHEDULE_SLIP",
                    "summary": "Fab 7 samples +3w",
                    "payload": {"delta_weeks": 3},
                    "confirm": False,
                },
            },
        },
    )
    prev_out = r_prev.json()["result"]["structuredContent"]
    assert prev_out["staged"] is True
    assert "APR-02" in prev_out["will_mark_stale"]

    # 4. Read-Only Auditor blocked on MCP write tools
    r_ro = client.post(
        "/api/mcp",
        headers=auditor_headers,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "log_forward_event",
                "arguments": {
                    "case_id": "PCN-2026-MCP-01",
                    "event_type": "SCHEDULE_SLIP",
                    "summary": "Blocked",
                    "payload": {"delta_weeks": 3},
                    "confirm": True,
                },
            },
        },
    )
    assert r_ro.json()["error"]["code"] == -32003

    # 5. Commit with confirm=True
    r_commit = client.post(
        "/api/mcp",
        headers=admin_headers,
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "log_forward_event",
                "arguments": {
                    "case_id": "PCN-2026-MCP-01",
                    "event_type": "SCHEDULE_SLIP",
                    "summary": "Fab 7 samples +3w",
                    "payload": {"delta_weeks": 3},
                    "confirm": True,
                },
            },
        },
    )
    assert r_commit.json()["result"]["structuredContent"]["committed"] is True


def test_ai_command_center_zero_onboarding(temp_db):
    client = TestClient(app)
    assert client.post("/api/ai/command", json={"message": "Hello"}).status_code == 401
    admin_headers = _signup_headers(client, "ai-admin@test.io", "CCB Admin", "AI Admin")

    # Create case first via MCP
    client.post(
        "/api/mcp",
        headers=admin_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "create_pcn_from_text",
                "arguments": {
                    "case_id": "PCN-2026-ST-0841",
                    "supplier": "ApexSemi",
                    "raw_mpn": "STM32F407VGT6TR",
                    "raw_text": "PCN-2026-ST-0841 STM32F407VGT6TR",
                },
            },
        },
    )

    # 1. Paste messy multi-event WhatsApp dump directly into AI chat
    wa_dump = (
        "FlexTech Pune: all 3,200 consignment pcs of STM32F407VGT6 are DC 2640.\n"
        "Pune Line 2: AOI false-call spike at 18.4% (> 0.5% limit) FAIL on Matte Sn.\n"
        "Stuttgart DE01: confirmed weekly burn = 650/wk for IPN-10042.\n"
    )
    r_wa = client.post("/api/ai/command", headers=admin_headers, json={"message": wa_dump})
    assert r_wa.status_code == 200
    d_wa = r_wa.json()
    assert d_wa["mutated"] is True
    confirm_actions = [a for a in d_wa["actions"] if "confirm_inbox_event" in a]
    assert len(confirm_actions) == 3

    # 2. Natural language schedule delay stages ripple preview action card
    r_delay = client.post("/api/ai/command", headers=admin_headers, json={"message": "Log +3w sample delay on ST-0841"})
    assert r_delay.status_code == 200
    d_delay = r_delay.json()
    assert d_delay["mutated"] is False
    assert any(a.get("tool") == "log_forward_event" and a["arguments"]["confirm"] is True for a in d_delay["actions"])

    # 3. Overview query returns live workspace summary
    r_ov = client.post("/api/ai/command", headers=admin_headers, json={"message": "What needs my attention right now?"})
    assert r_ov.status_code == 200
    assert "Active PCN" in r_ov.json()["answer"]

    # 4. General grounded query cites live case & ledger
    r_q = client.post("/api/ai/command", headers=admin_headers, json={"message": "What changed recently in the ledger?"})
    assert r_q.status_code == 200
    assert any("EVT-" in c for c in r_q.json()["citations"])


def test_google_adk_agent_hierarchy_and_tools(temp_db):
    from backend.services.adk_agent import (
        _ctx_role,
        root_agent,
        tool_get_workspace_overview,
        tool_log_forward_event,
    )

    assert root_agent.name == "deltaledger_coordinator"
    sub_names = {a.name for a in root_agent.sub_agents}
    assert sub_names == {"intake_and_triage_agent", "plant_and_doa_agent", "ledger_and_execution_agent"}

    ov = tool_get_workspace_overview()
    assert "active_pcns" in ov

    tok = _ctx_role.set("Read-Only Auditor")
    try:
        err = tool_log_forward_event("PCN-X", "REALITY_UPDATE", "Blocked", confirm=True)
        assert "Read-Only Auditor" in err["error"]
    finally:
        _ctx_role.reset(tok)


def test_ai_chat_history_and_background_jobs(temp_db):
    import time
    client = TestClient(app)
    admin_headers = _signup_headers(client, "jobs-admin@test.io", "CCB Admin", "Jobs Admin")
    auditor_headers = _signup_headers(client, "jobs-auditor@test.io", "Read-Only Auditor", "Jobs Auditor", admin_headers=admin_headers)

    # 1. AI Chat History persistence
    r1 = client.post("/api/ai/command", headers=admin_headers, json={"message": "What needs my attention right now?"})
    assert r1.status_code == 200
    sid = r1.json()["session_id"]
    assert sid.startswith("SES-")

    r_ses = client.get("/api/ai/sessions", headers=admin_headers)
    assert any(s["session_id"] == sid and s["message_count"] == 2 for s in r_ses.json()["sessions"])

    r_hist = client.get(f"/api/ai/sessions/{sid}", headers=admin_headers)
    assert r_hist.status_code == 200
    assert len(r_hist.json()["messages"]) == 2

    # 2. Background / Long-Running Jobs + RBAC
    r_ro = client.post("/api/jobs", headers=auditor_headers, json={"job_type": "AI_DEEP_AUDIT"})
    assert r_ro.status_code == 403

    r_job = client.post("/api/jobs", headers=admin_headers, json={"job_type": "AI_DEEP_AUDIT"})
    assert r_job.status_code == 202
    jid = r_job.json()["job_id"]

    # Wait briefly for ThreadPoolExecutor job completion
    status = None
    for _ in range(20):
        jr = client.get(f"/api/jobs/{jid}", headers=admin_headers).json()
        status = jr["status"]
        if status in ("COMPLETED", "FAILED"):
            break
        time.sleep(0.05)
    assert status == "COMPLETED"


def test_inline_ai_assist_and_ghost_drafts(temp_db):
    client = TestClient(app)
    assert client.post("/api/ai/inline-assist", json={"kind": "quarantine_cell", "payload": {}}).status_code == 401
    admin_headers = _signup_headers(client, "inline-admin@test.io", "CCB Admin", "Inline Admin")
    auditor_headers = _signup_headers(client, "inline-auditor@test.io", "Read-Only Auditor", "Inline Auditor", admin_headers=admin_headers)

    r_q = client.post(
        "/api/ai/inline-assist",
        headers=admin_headers,
        json={"kind": "quarantine_cell", "payload": {"table_name": "sap.csv", "col_name": "Burn", "raw_value": "#REF!"}},
    )
    assert r_q.status_code == 200
    assert r_q.json()["can_apply"] is True
    assert "#REF!" in r_q.json()["explanation"]

    r_ro = client.post(
        "/api/ai/inline-assist",
        headers=auditor_headers,
        json={"kind": "quarantine_cell", "payload": {"table_name": "sap.csv", "col_name": "Burn", "raw_value": "#REF!"}},
    )
    assert r_ro.status_code == 200
    assert r_ro.json()["can_apply"] is False

    r_ghost = client.post("/api/ai/inline-assist", headers=admin_headers, json={"kind": "ghost_update", "payload": {}})
    assert r_ghost.status_code == 200
    assert r_ghost.json()["ghost_text"]
