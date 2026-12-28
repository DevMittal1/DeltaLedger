"""Declarative Event-to-Ripple & SLA Escalation Rule Engine."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from backend.services.doa_router import resolve_owner
from backend.services.ledger import append_event, project_case


DEFAULT_RULES = [
    {
        "rule_id": "RULE_SCHEDULE_SLIP_STALE",
        "event_type": "SCHEDULE_SLIP",
        "condition": {"min_delta_weeks": 0.1},
        "actions": [
            {
                "type": "INVALIDATE_APPROVALS",
                "scopes": ["LTB_PO", "HOLD_LETTER"],
                "reason_template": "Schedule slipped (+{delta_weeks}w). Re-confirm LTB coverage and Hold Letter.",
            },
            {
                "type": "SPAWN_TASK",
                "role": "Buyer / Planner",
                "priority": "Blocking",
                "title_template": "Expand LTB coverage & extend Supplier Hold Letter (+{delta_weeks}w slip)",
                "sla_hours": 24,
                "escalate_after_hours": 48,
            },
        ],
    },
    {
        "rule_id": "RULE_AMENDMENT_SLIP",
        "event_type": "AMENDMENT",
        "condition": {"min_delta_weeks": 0.1},
        "actions": [
            {
                "type": "INVALIDATE_APPROVALS",
                "scopes": ["LTB_PO", "HOLD_LETTER"],
                "reason_template": "Supplier Amendment revised schedule (+{delta_weeks}w). Re-confirm LTB PO.",
            },
            {
                "type": "SPAWN_TASK",
                "role": "Buyer / Planner",
                "priority": "Blocking",
                "title_template": "Review Supplier Amendment & update LTB quote / Hold Letter",
                "sla_hours": 24,
                "escalate_after_hours": 48,
            },
        ],
    },
    {
        "rule_id": "RULE_READING_FAIL_ISOLATED",
        "event_type": "READING_FAIL",
        "condition": {},
        "actions": [
            {
                "type": "INVALIDATE_APPROVALS",
                "scopes": ["PRODUCTION_RELEASE"],
                "reason_template": "Shop-floor reading failed ({cat}). Production release blocked until remediated.",
            },
            {
                "type": "SPAWN_TASK",
                "role": "SMT Process",
                "priority": "Blocking",
                "title_template": "Remediate failed {cat} reading ({actual})",
                "sla_hours": 24,
                "escalate_after_hours": 48,
            },
        ],
    },
    {
        "rule_id": "RULE_EXTERNAL_REJECT_ISOLATED",
        "event_type": "EXTERNAL_REJECT",
        "condition": {},
        "actions": [
            {
                "type": "SPAWN_TASK",
                "role": "SQE Quality",
                "priority": "Blocking",
                "title_template": "Address external gate rejection: {body} ({doc})",
                "sla_hours": 24,
                "escalate_after_hours": 72,
            },
        ],
    },
]


def ensure_default_rules(conn: sqlite3.Connection) -> None:
    cnt = conn.execute("SELECT COUNT(*) AS c FROM sla_rules").fetchone()["c"]
    if cnt == 0:
        for r in DEFAULT_RULES:
            conn.execute(
                "INSERT INTO sla_rules (rule_id, event_type, condition_json, actions_json, enabled) VALUES (?, ?, ?, ?, 1)",
                (r["rule_id"], r["event_type"], json.dumps(r["condition"]), json.dumps(r["actions"])),
            )


def import_sla_rules_json(conn: sqlite3.Connection, raw_text: str) -> Dict[str, Any]:
    data = json.loads(raw_text)
    rules = data if isinstance(data, list) else data.get("rules", [])
    count = 0
    for r in rules:
        rid = r.get("rule_id") or r.get("id") or f"RULE-{uuid.uuid4().hex[:6].upper()}"
        et = r.get("event_type") or r.get("trigger_event")
        if not et:
            continue
        cond = r.get("condition") or {}
        acts = r.get("actions") or []
        conn.execute(
            """
            INSERT INTO sla_rules (rule_id, event_type, condition_json, actions_json, enabled)
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(rule_id) DO UPDATE SET
                event_type=excluded.event_type,
                condition_json=excluded.condition_json,
                actions_json=excluded.actions_json
            """,
            (rid, et, json.dumps(cond), json.dumps(acts)),
        )
        count += 1
    return {"imported": count}


def list_sla_rules(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    ensure_default_rules(conn)
    rows = conn.execute("SELECT * FROM sla_rules ORDER BY rule_id").fetchall()
    return [
        {
            "rule_id": r["rule_id"],
            "event_type": r["event_type"],
            "condition": json.loads(r["condition_json"]),
            "actions": json.loads(r["actions_json"]),
            "enabled": bool(r["enabled"]),
        }
        for r in rows
    ]


def evaluate_event_rules(
    conn: sqlite3.Connection,
    case_id: str,
    trigger_event: Dict[str, Any],
    actor_id: str = "rule-engine",
    actor_role: str = "System",
) -> List[Dict[str, Any]]:
    """Evaluate declarative rules for a committed event and append resulting ripple events."""
    ensure_default_rules(conn)
    et = trigger_event["event_type"]
    payload = trigger_event.get("payload") or {}
    plant_code = trigger_event.get("plant_code") or payload.get("plant_code")

    rules = conn.execute(
        "SELECT * FROM sla_rules WHERE event_type = ? AND enabled = 1",
        (et,),
    ).fetchall()
    if not rules:
        return []

    proj = project_case(conn, case_id)
    if not proj:
        return []

    if not plant_code and proj["plants"]:
        plant_code = proj["plants"][0]["plant_code"]

    spawned: List[Dict[str, Any]] = []
    for r in rules:
        cond = json.loads(r["condition_json"] or "{}")
        if "min_delta_weeks" in cond:
            if float(payload.get("delta_weeks") or 0) < float(cond["min_delta_weeks"]):
                continue

        actions = json.loads(r["actions_json"] or "[]")
        for act in actions:
            atype = act.get("type")
            if atype == "INVALIDATE_APPROVALS":
                scopes = set(act.get("scopes") or [])
                for apr in proj["approvals"]:
                    if apr["status"] in ("APPROVED", "PENDING") and (not scopes or apr.get("scope") in scopes):
                        reason = (act.get("reason_template") or "Invalidated by upstream event.").format(
                            delta_weeks=payload.get("delta_weeks", 0),
                            cat=payload.get("cat", ""),
                            actual=payload.get("actual", ""),
                        )
                        ev = append_event(
                            conn,
                            case_id=case_id,
                            event_type="APPROVAL_STALE",
                            actor_id=actor_id,
                            actor_role=actor_role,
                            source_channel="Rule Engine",
                            plant_code=plant_code,
                            supersedes_event_id=trigger_event["short_id"],
                            ripple_summary=f"Marked {apr['id']} STALE (scoped to {apr.get('scope')}).",
                            payload={
                                "approval_id": apr["id"],
                                "reason": reason,
                                "trigger_event_id": trigger_event["short_id"],
                            },
                        )
                        spawned.append(ev)

            elif atype == "SPAWN_TASK":
                role = act.get("role", "SQE Quality")
                routed = resolve_owner(conn, plant_code, role)
                title = (act.get("title_template") or "Follow-up task").format(
                    delta_weeks=payload.get("delta_weeks", 0),
                    cat=payload.get("cat", ""),
                    actual=payload.get("actual", ""),
                    body=payload.get("body", "OEM"),
                    doc=payload.get("doc", "Gate"),
                )
                tid = f"T-{uuid.uuid4().hex[:5].upper()}"
                ev = append_event(
                    conn,
                    case_id=case_id,
                    event_type="TASK_ASSIGN",
                    actor_id=actor_id,
                    actor_role=actor_role,
                    source_channel="Rule Engine",
                    plant_code=plant_code,
                    supersedes_event_id=trigger_event["short_id"],
                    ripple_summary=f"Spawned {act.get('priority', 'Blocking')} task → {routed['owner_id']}. {routed['note']}",
                    payload={
                        "task_id": tid,
                        "title": title,
                        "owner_id": routed["owner_id"],
                        "delegated_from": routed["delegated_from"],
                        "priority": act.get("priority", "Blocking"),
                        "due": "TBD",
                        "sla_hours": act.get("sla_hours", 24),
                        "escalate_after_hours": act.get("escalate_after_hours", 48),
                        "escalation_manager_id": routed["escalation_manager_id"],
                    },
                )
                spawned.append(ev)
    return spawned


def run_sla_sweep(conn: sqlite3.Connection, now_utc: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Evaluate open tasks against sla_hours and escalate_after_hours."""
    now = now_utc or datetime.now(timezone.utc)
    cases = conn.execute("SELECT case_id FROM pcn_cases WHERE status = 'active'").fetchall()
    escalations: List[Dict[str, Any]] = []
    for c in cases:
        proj = project_case(conn, c["case_id"])
        if not proj:
            continue
        for t in proj["tasks"]:
            if t["done"] or t["escalated"]:
                continue
            try:
                created = datetime.fromisoformat(t["created_at"].replace("Z", "+00:00"))
            except Exception:
                continue
            age_hours = (now - created).total_seconds() / 3600.0
            if age_hours >= float(t.get("escalate_after_hours") or 72):
                mgr = t.get("escalation_manager_id") or "CCB Admin"
                ev = append_event(
                    conn,
                    case_id=c["case_id"],
                    event_type="ESCALATION",
                    actor_id="sla-monitor",
                    actor_role="System",
                    source_channel="SLA Scheduler",
                    plant_code=t.get("plant_code"),
                    ripple_summary=f"Task {t['id']} breached {t.get('escalate_after_hours')}h SLA; auto-CC'd {mgr}.",
                    payload={"task_id": t["id"], "escalation_manager_id": mgr, "age_hours": round(age_hours, 1)},
                )
                escalations.append(ev)
            elif age_hours >= float(t.get("sla_hours") or 24) and not t["nudged"]:
                ev = append_event(
                    conn,
                    case_id=c["case_id"],
                    event_type="NUDGE",
                    actor_id="sla-monitor",
                    actor_role="System",
                    source_channel="SLA Scheduler",
                    plant_code=t.get("plant_code"),
                    ripple_summary=f"Automated {t.get('sla_hours')}h SLA reminder sent for task {t['id']}.",
                    payload={"task_id": t["id"], "age_hours": round(age_hours, 1)},
                )
                escalations.append(ev)
    return escalations
