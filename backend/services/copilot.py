"""Ledger-Grounded Copilot Q&A with Strict Citations & NULL Refusal Guardrail."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

from backend.services.ledger import project_case


def answer_grounded_question(
    conn: sqlite3.Connection,
    question: str,
    case_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Answer user questions strictly from live ledger events, Playbooks, DoA, and Plant Data.

    Always cites EVT-xx IDs and source filenames. Refuses to speculate on NULL/missing values.
    """
    q = (question or "").strip()
    ql = q.lower()
    active_rows = conn.execute("SELECT case_id FROM pcn_cases WHERE status = 'active' ORDER BY created_at DESC").fetchall()
    if not active_rows:
        inb_cnt = conn.execute("SELECT COUNT(*) AS c FROM inbox_items WHERE status = 'pending'").fetchone()["c"]
        pd_cnt = conn.execute("SELECT COUNT(*) AS c FROM plant_data_tables").fetchone()["c"]
        pb_cnt = conn.execute("SELECT COUNT(*) AS c FROM playbooks").fetchone()["c"]
        emp_cnt = conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"]
        return {
            "answer": (
                f"Live Workspace: 0 Active PCNs, {inb_cnt} Inbox item(s), {pd_cnt} Plant Data table(s), "
                f"{pb_cnt} Playbook(s), and {emp_cnt} Employee(s).\n"
                "Paste any supplier notice, WhatsApp chat, or ERP CSV directly here (or drag & drop a file anywhere) to create your first PCN or ingest Plant Data."
            ),
            "citations": [],
            "refused_missing_data": False,
        }

    target_id = case_id or active_rows[0]["case_id"]
    proj = project_case(conn, target_id)
    if not proj:
        proj = project_case(conn, active_rows[0]["case_id"])
    assert proj is not None

    citations: List[str] = []

    # 1. Missing / NULL burn check (explicit refusal to guess)
    missing_plants = [p for p in proj["plants"] if p["weekly_burn"] is None]
    if missing_plants and any(w in ql for w in ("burn", "float", "cover", "stuttgart", "missing", "null")):
        names = ", ".join(f"{p['plant_code']} ({p['burn_status']})" for p in missing_plants)
        return {
            "answer": f"Cannot compute stock cover or float for {names} on {proj['case_id']} because weekly burn is NULL/quarantined. I will not guess missing burn rates — resolve the MISSING_PLANT_BURN task or sync Plant Data.",
            "citations": [f"{proj['case_id']}::{e['short_id']}" for e in proj["ledger"][:2]],
            "refused_missing_data": True,
        }

    # 2. Recent ledger changes
    if any(w in ql for w in ("recent", "ledger", "chang", "what happened", "history", "latest")):
        recent = proj["ledger"][:3]
        citations = [f"{e['short_id']} ({e['event_type']})" for e in recent]
        lines = [
            f"{e['short_id']} [{e['event_type']} · {e['actor_id']}]: {e['payload'].get('summary') or e['ripple_summary']}"
            for e in recent
        ]
        return {
            "answer": f"Latest ledger events for {proj['case_id']}:\n" + "\n".join(lines),
            "citations": citations,
            "refused_missing_data": False,
        }

    # 3. Stale approvals & DoA / Budget
    if any(w in ql for w in ("stale", "budget", "doa", "sign", "approv", "ltb", "e&o")):
        doa = proj["doa_evaluation"]
        stale = [a for a in proj["approvals"] if a["status"] == "STALE"]
        stale_txt = ""
        if stale:
            stale_txt = " Stale approvals: " + "; ".join(
                f"{a['id']} (triggered by {a.get('stale_trigger_event_id')}: {a.get('stale_reason')})"
                for a in stale
            ) + "."
        ltb_app = doa["ltb_approver"]["name"] if doa.get("ltb_approver") else "Unassigned"
        eo_app = doa["eo_approver"]["name"] if doa.get("eo_approver") else "Unassigned"
        citations = [e["short_id"] for e in proj["ledger"][:3]]
        return {
            "answer": (
                f"For {proj['case_id']}: LTB total is ${doa['ltb_amount_usd']:,.2f} "
                f"(Playbook cap ${doa['playbook_ltb_cap_usd']:,.0f} → {'DoA Required: ' + ltb_app if doa['ltb_doa_required'] else 'Within Cap'}). "
                f"ASC 330 E&O Reserve is ${doa['eo_amount_usd']:,.2f} "
                f"(Playbook cap ${doa['playbook_eo_cap_usd']:,.0f} → {'Separate Write-Off Gate: ' + eo_app if doa['eo_doa_required'] else 'Within Cap'})."
                f"{stale_txt}"
            ),
            "citations": citations,
            "refused_missing_data": False,
        }

    # 4. Shop-floor readings
    if any(w in ql for w in ("floor", "read", "aoi", "lab", "test", "pass", "fail")):
        open_r = [r for r in proj["readings"] if r["status"] != "PASS"]
        citations = [e["short_id"] for e in proj["ledger"] if "READING" in e["event_type"]]
        if not open_r:
            return {
                "answer": f"All {len(proj['readings'])} shop-floor readings on {proj['case_id']} are PASS.",
                "citations": citations,
                "refused_missing_data": False,
            }
        return {
            "answer": f"{len(open_r)} shop-floor reading(s) pending/failed on {proj['case_id']}: " + ", ".join(f"{r['cat']}={r['status']} ({r['actual']})" for r in open_r),
            "citations": citations,
            "refused_missing_data": False,
        }

    # 5. General summary
    citations = [e["short_id"] for e in proj["ledger"][:2]] + [f["filename"] for f in proj["files"][:2]]
    open_tasks = [t for t in proj["tasks"] if not t["done"]]
    return {
        "answer": (
            f"{proj['case_id']} ({proj['base_mpn']}, {proj['supplier']}): "
            f"{len(proj['ledger'])} immutable ledger events, {len(open_tasks)} open task(s), "
            f"critical path {proj['critical_path_weeks']}w, worst plant float {proj['worst_float_weeks']}w."
        ),
        "citations": citations,
        "refused_missing_data": False,
    }
