"""Forward-Only Event Ledger & Case State Projector (Zero Time Travel).

Past facts are immutable once inserted. Current case state is projected deterministically
by replaying changeflow_event_ledger in chronological order.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.services.deterministic_math import (
    calc_critical_path_float,
    calc_mes_breakpoint,
    evaluate_asymmetric_doa,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_event_id(conn: sqlite3.Connection, case_id: str) -> str:
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM changeflow_event_ledger WHERE case_id = ?",
        (case_id,),
    ).fetchone()
    n = (row["cnt"] if row else 0) + 1
    return f"{case_id}::EVT-{n:02d}"


def short_evt_id(full_event_id: str) -> str:
    """Return display event ID such as EVT-01 from CASE::EVT-01."""
    if "::" in full_event_id:
        return full_event_id.split("::", 1)[1]
    return full_event_id


def append_event(
    conn: sqlite3.Connection,
    case_id: str,
    event_type: str,
    actor_id: str,
    actor_role: str,
    source_channel: str,
    payload: Dict[str, Any],
    plant_code: Optional[str] = None,
    source_object_id: Optional[str] = None,
    supersedes_event_id: Optional[str] = None,
    ripple_summary: Optional[str] = None,
) -> Dict[str, Any]:
    """Append a single immutable event to changeflow_event_ledger."""
    event_id = _next_event_id(conn, case_id)
    created_at = _utc_now_iso()
    conn.execute(
        """
        INSERT INTO changeflow_event_ledger (
            event_id, case_id, plant_code, event_type, actor_id, actor_role,
            source_channel, source_object_id, payload_json, supersedes_event_id,
            ripple_summary, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            case_id,
            plant_code,
            event_type,
            actor_id,
            actor_role,
            source_channel,
            source_object_id,
            json.dumps(payload),
            supersedes_event_id,
            ripple_summary or "",
            created_at,
        ),
    )
    return {
        "event_id": event_id,
        "short_id": short_evt_id(event_id),
        "case_id": case_id,
        "plant_code": plant_code,
        "event_type": event_type,
        "actor_id": actor_id,
        "actor_role": actor_role,
        "source_channel": source_channel,
        "source_object_id": source_object_id,
        "payload": payload,
        "supersedes_event_id": supersedes_event_id,
        "ripple_summary": ripple_summary or "",
        "created_at": created_at,
    }


def get_case_ledger(conn: sqlite3.Connection, case_id: str, reverse: bool = True) -> List[Dict[str, Any]]:
    """Fetch all immutable ledger events for a case."""
    order = "DESC" if reverse else "ASC"
    rows = conn.execute(
        f"SELECT * FROM changeflow_event_ledger WHERE case_id = ? ORDER BY seq_id {order}",
        (case_id,),
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "seq_id": r["seq_id"],
                "event_id": r["event_id"],
                "short_id": short_evt_id(r["event_id"]),
                "case_id": r["case_id"],
                "plant_code": r["plant_code"],
                "event_type": r["event_type"],
                "actor_id": r["actor_id"],
                "actor_role": r["actor_role"],
                "source_channel": r["source_channel"],
                "source_object_id": r["source_object_id"],
                "payload": json.loads(r["payload_json"]),
                "supersedes_event_id": r["supersedes_event_id"],
                "ripple_summary": r["ripple_summary"],
                "created_at": r["created_at"],
            }
        )
    return out


def project_case(conn: sqlite3.Connection, case_id: str) -> Optional[Dict[str, Any]]:
    """Materialize current case state deterministically from the append-only ledger."""
    case_row = conn.execute("SELECT * FROM pcn_cases WHERE case_id = ?", (case_id,)).fetchone()
    if not case_row:
        return None

    events = get_case_ledger(conn, case_id, reverse=False)
    playbooks = {
        r["plant_code"]: dict(r)
        for r in conn.execute("SELECT * FROM playbooks").fetchall()
    }
    employees = []
    for r in conn.execute("SELECT * FROM employees").fetchall():
        d = dict(r)
        d["primary_plants"] = json.loads(d.pop("primary_plants_json") or "[]")
        employees.append(d)

    # Projected mutable view (rebuilt purely from events)
    qual_weeks = float(case_row["qual_weeks"])
    oem_review_weeks = float(case_row["oem_review_weeks"])
    ack_deadline = case_row["ack_deadline"]
    ltb_cutoff = case_row["ltb_cutoff"]
    cutover_date = case_row["cutover_date"]
    version_num = int(case_row["version_num"])

    plants: Dict[str, Dict[str, Any]] = {}
    readings: Dict[str, Dict[str, Any]] = {}
    budget: Dict[str, Dict[str, Any]] = {}
    approvals: Dict[str, Dict[str, Any]] = {}
    tasks: Dict[str, Dict[str, Any]] = {}
    external_gates: Dict[str, Dict[str, Any]] = {}
    extracted_facts: List[Dict[str, Any]] = []

    for ev in events:
        et = ev["event_type"]
        p = ev["payload"]
        pcode = ev["plant_code"] or p.get("plant_code")

        if et == "EXTRACTION":
            for f in p.get("extracted_fields", []):
                extracted_facts.append(f)
            if p.get("qual_weeks") is not None:
                qual_weeks = float(p["qual_weeks"])
            if p.get("oem_review_weeks") is not None:
                oem_review_weeks = float(p["oem_review_weeks"])

        elif et == "FACT_LOCKED":
            if "extracted_field" in p:
                extracted_facts.append(p["extracted_field"])

        elif et == "PLANT_SYNC" and pcode:
            if pcode not in plants:
                pb = playbooks.get(pcode, {})
                plants[pcode] = {
                    "plant_code": pcode,
                    "name": pb.get("name", pcode),
                    "usable_qty": 0.0,
                    "qa_hold_qty": 0.0,
                    "blocked_scrap_qty": 0.0,
                    "cm_consignment_qty": 0.0,
                    "cm_turnkey_qty": 0.0,
                    "weekly_burn": None,
                    "burn_status": "OK",
                    "open_po_summary": "None",
                    "cutover_stage": "Data Triage",
                    "breakpoint_new_start": "TBD",
                    "breakpoint_old_end": "TBD",
                    "disposition": "Use-Up",
                    "gate_active": True,
                }
            pl = plants[pcode]
            for k in ("usable_qty", "qa_hold_qty", "blocked_scrap_qty", "cm_consignment_qty", "cm_turnkey_qty", "weekly_burn"):
                if k in p and p[k] is not None:
                    pl[k] = float(p[k])
            if "burn_status" in p:
                pl["burn_status"] = p["burn_status"]
            if "open_po_summary" in p:
                pl["open_po_summary"] = p["open_po_summary"]
            if pl["weekly_burn"] and pl["weekly_burn"] > 0 and pl["cutover_stage"] == "Data Triage":
                pl["cutover_stage"] = "Gap Quantified"

        elif et in ("SCHEDULE_SLIP", "AMENDMENT", "REALITY_UPDATE"):
            if p.get("delta_weeks") is not None:
                qual_weeks = max(0.0, qual_weeks + float(p["delta_weeks"]))
            if p.get("qual_weeks") is not None:
                qual_weeks = float(p["qual_weeks"])
            if p.get("ltb_cutoff"):
                ltb_cutoff = p["ltb_cutoff"]
            if p.get("cutover_date"):
                cutover_date = p["cutover_date"]
            if p.get("ack_deadline"):
                ack_deadline = p["ack_deadline"]
            if et == "AMENDMENT":
                version_num += 1
            if pcode and pcode in plants:
                if p.get("usable_qty") is not None:
                    plants[pcode]["usable_qty"] = float(p["usable_qty"])
                if p.get("weekly_burn") is not None:
                    plants[pcode]["weekly_burn"] = float(p["weekly_burn"])
                    plants[pcode]["burn_status"] = "OK"

        elif et in ("READING_CREATED", "READING_PASS", "READING_FAIL"):
            rid = p.get("reading_id") or p.get("id")
            if rid:
                cur = readings.get(rid, {
                    "id": rid,
                    "cat": p.get("cat", "Verification"),
                    "check": p.get("check", ""),
                    "target": p.get("target", ""),
                    "actual": p.get("actual", "Pending"),
                    "status": "PENDING",
                    "owner_id": p.get("owner_id", "Unassigned"),
                })
                for k in ("cat", "check", "target", "actual", "owner_id"):
                    if p.get(k) is not None:
                        cur[k] = p[k]
                if et == "READING_PASS":
                    cur["status"] = "PASS"
                elif et == "READING_FAIL":
                    cur["status"] = "FAIL"
                elif p.get("status"):
                    cur["status"] = p["status"]
                readings[rid] = cur

        elif et == "BUDGET_LINE":
            bid = p.get("budget_id") or p.get("id")
            if bid:
                budget[bid] = {
                    "id": bid,
                    "item": p.get("item", "Cost Line"),
                    "amount_usd": float(p.get("amount_usd", 0.0)),
                    "bucket": p.get("bucket", "LTB Material"),
                    "payer": p.get("payer", "TBD"),
                    "plant_code": pcode,
                }

        elif et == "APPROVAL_CREATED":
            aid = p.get("approval_id")
            if aid:
                approvals[aid] = {
                    "id": aid,
                    "case_id": case_id,
                    "plant_code": pcode,
                    "scope": p.get("scope", "GENERAL"),
                    "title": p.get("title", "Approval Gate"),
                    "why": p.get("why", ""),
                    "impact": p.get("impact", ""),
                    "required_roles": p.get("required_roles", ["CCB Admin"]),
                    "assigned_to": p.get("assigned_to"),
                    "delegated_from": p.get("delegated_from"),
                    "status": p.get("status", "PENDING"),
                    "stale_reason": None,
                    "stale_trigger_event_id": None,
                    "draft": p.get("draft", ""),
                }

        elif et == "APPROVAL_DECISION":
            aid = p.get("approval_id")
            if aid and aid in approvals:
                approvals[aid]["status"] = p.get("decision", "APPROVED")
                approvals[aid]["stale_reason"] = None
                approvals[aid]["stale_trigger_event_id"] = None
                if p.get("draft") is not None:
                    approvals[aid]["draft"] = p["draft"]

        elif et == "APPROVAL_STALE":
            aid = p.get("approval_id")
            if aid and aid in approvals:
                approvals[aid]["status"] = "STALE"
                approvals[aid]["stale_reason"] = p.get("reason", "Upstream reality change")
                approvals[aid]["stale_trigger_event_id"] = p.get("trigger_event_id") or ev["short_id"]

        elif et == "TASK_ASSIGN":
            tid = p.get("task_id")
            if tid:
                tasks[tid] = {
                    "id": tid,
                    "case_id": case_id,
                    "plant_code": pcode,
                    "title": p.get("title", "Action Item"),
                    "owner_id": p.get("owner_id", "Unassigned"),
                    "delegated_from": p.get("delegated_from"),
                    "due": p.get("due", "TBD"),
                    "priority": p.get("priority", "Normal"),
                    "done": bool(p.get("done", False)),
                    "nudged": False,
                    "sla_hours": p.get("sla_hours", 48),
                    "escalate_after_hours": p.get("escalate_after_hours", 72),
                    "escalation_manager_id": p.get("escalation_manager_id"),
                    "escalated": False,
                    "created_at": ev["created_at"],
                }

        elif et == "TASK_COMPLETE":
            tid = p.get("task_id")
            if tid and tid in tasks:
                tasks[tid]["done"] = bool(p.get("done", True))

        elif et == "TASK_REASSIGN":
            tid = p.get("task_id")
            if tid and tid in tasks:
                tasks[tid]["owner_id"] = p.get("owner_id", tasks[tid]["owner_id"])
                tasks[tid]["delegated_from"] = p.get("delegated_from")

        elif et == "NUDGE":
            tid = p.get("task_id")
            if tid and tid in tasks:
                tasks[tid]["nudged"] = True

        elif et == "ESCALATION":
            tid = p.get("task_id")
            if tid and tid in tasks:
                tasks[tid]["escalated"] = True

        elif et in ("EXTERNAL_GATE_CREATED", "EXTERNAL_APPROVAL", "EXTERNAL_REJECT"):
            gid = p.get("gate_id")
            if gid:
                cur = external_gates.get(gid, {
                    "id": gid,
                    "body": p.get("body", "Customer / Agency"),
                    "doc": p.get("doc", "Qualification Gate"),
                    "status": "IN_PREP",
                    "note": p.get("note", ""),
                })
                if p.get("body"):
                    cur["body"] = p["body"]
                if p.get("doc"):
                    cur["doc"] = p["doc"]
                if p.get("note"):
                    cur["note"] = p["note"]
                if et == "EXTERNAL_APPROVAL":
                    cur["status"] = "APPROVED"
                elif et == "EXTERNAL_REJECT":
                    cur["status"] = "REJECTED"
                elif p.get("status"):
                    cur["status"] = p["status"]
                external_gates[gid] = cur

        elif et == "FLOOR_GATE" and pcode and pcode in plants:
            plants[pcode]["gate_active"] = bool(p.get("gate_active", True))
            if p.get("breakpoint_new_start"):
                bp = calc_mes_breakpoint(p["breakpoint_new_start"])
                plants[pcode]["breakpoint_new_start"] = bp["new_start"]
                plants[pcode]["breakpoint_old_end"] = bp["old_end"]
            if p.get("disposition"):
                plants[pcode]["disposition"] = p["disposition"]

    # Compute deterministic plant metrics & critical-path float
    plant_list: List[Dict[str, Any]] = []
    worst_float: Optional[float] = None
    for pcode, pl in plants.items():
        metrics = calc_critical_path_float(
            pl["usable_qty"], pl["weekly_burn"], qual_weeks, oem_review_weeks
        )
        pl_out = {**pl, **metrics}
        plant_list.append(pl_out)
        if metrics["float_weeks"] is not None:
            if worst_float is None or metrics["float_weeks"] < worst_float:
                worst_float = metrics["float_weeks"]

    # Compute Asymmetric DoA summary
    budget_list = list(budget.values())
    ltb_total = sum(b["amount_usd"] for b in budget_list if "LTB" in b["bucket"].upper())
    eo_total = sum(b["amount_usd"] for b in budget_list if "E&O" in b["bucket"].upper() or "WRITE" in b["bucket"].upper())
    primary_plant = plant_list[0]["plant_code"] if plant_list else (next(iter(playbooks), None))
    doa_eval = evaluate_asymmetric_doa(
        ltb_total, eo_total, playbooks.get(primary_plant), employees, primary_plant
    )

    files_rows = conn.execute(
        "SELECT * FROM case_files WHERE case_id = ? ORDER BY created_at DESC",
        (case_id,),
    ).fetchall()
    files = [dict(r) for r in files_rows]

    task_list = list(tasks.values())
    reading_list = list(readings.values())
    approval_list = list(approvals.values())

    done_locked = [t for t in task_list if t["done"]] + [
        {"id": r["id"], "title": f"{r['cat']}: {r['actual']}", "type": "reading"}
        for r in reading_list
        if r["status"] == "PASS"
    ]
    active_blocked = (
        [{"id": a["id"], "title": f"STALE: {a['title']}", "type": "approval"} for a in approval_list if a["status"] == "STALE"]
        + [{"id": r["id"], "title": f"FLOOR FAIL: {r['cat']} ({r['actual']})", "type": "reading"} for r in reading_list if r["status"] == "FAIL"]
        + [{"id": t["id"], "title": t["title"], "owner_id": t["owner_id"], "type": "task"} for t in task_list if not t["done"] and t["priority"] == "Blocking"]
    )
    future_remaining = [t for t in task_list if not t["done"] and t["priority"] != "Blocking"]

    return {
        "case_id": case_row["case_id"],
        "folder_name": case_row["folder_name"],
        "supplier": case_row["supplier"],
        "base_mpn": case_row["base_mpn"],
        "raw_mpn": case_row["raw_mpn"],
        "ipn": case_row["ipn"],
        "title": case_row["title"],
        "route_class": case_row["route_class"],
        "status": case_row["status"],
        "severity": case_row["severity"],
        "ack_deadline": ack_deadline,
        "ltb_cutoff": ltb_cutoff,
        "cutover_date": cutover_date,
        "qual_weeks": qual_weeks,
        "oem_review_weeks": oem_review_weeks,
        "critical_path_weeks": round(qual_weeks + oem_review_weeks, 1),
        "worst_float_weeks": worst_float,
        "rev_exposed_usd": float(case_row["rev_exposed_usd"]),
        "change_vectors": json.loads(case_row["change_vectors_json"] or "[]"),
        "version_num": version_num,
        "plants": plant_list,
        "readings": reading_list,
        "budget": budget_list,
        "budget_total_usd": round(sum(b["amount_usd"] for b in budget_list), 2),
        "doa_evaluation": doa_eval,
        "approvals": approval_list,
        "tasks": task_list,
        "external_gates": list(external_gates.values()),
        "extracted_facts": extracted_facts,
        "files": files,
        "ledger": list(reversed(events)),
        "readiness_buckets": {
            "done_locked": done_locked,
            "active_blocked": active_blocked,
            "future_remaining": future_remaining,
        },
    }
