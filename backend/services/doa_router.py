"""Org Directory, Plant-Scoped Routing, OOO Delegation & Asymmetric DoA Router."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from typing import Any, Dict, List, Optional


def _parse_plants(raw: str) -> List[str]:
    if not raw:
        return []
    return [p.strip().upper() for p in raw.replace(";", ",").replace("|", ",").split(",") if p.strip()]


def import_employees_table(conn: sqlite3.Connection, raw_text: str, filename: str = "") -> Dict[str, Any]:
    """Import employee_doa_matrix.csv or JSON into the employees table."""
    text = (raw_text or "").strip()
    if not text:
        return {"imported": 0}

    records: List[Dict[str, Any]] = []
    if filename.lower().endswith(".json") or text.startswith("["):
        data = json.loads(text)
        records = data if isinstance(data, list) else data.get("employees", [])
    else:
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            records.append({k.strip().lower(): (v.strip() if v is not None else "") for k, v in row.items()})

    count = 0
    for rec in records:
        emp_id = rec.get("employee_id") or rec.get("id")
        if not emp_id:
            continue
        name = rec.get("name") or rec.get("employee_name") or emp_id
        role = rec.get("role") or "SQE Quality"
        dept = rec.get("department") or rec.get("dept") or role
        plants_raw = rec.get("primary_plants") or rec.get("plants") or ""
        plants = plants_raw if isinstance(plants_raw, list) else _parse_plants(str(plants_raw))
        status = (rec.get("status") or "ACTIVE").upper()
        ooo_until = rec.get("ooo_until") or None
        if status.startswith("OOO_UNTIL_") and not ooo_until:
            ooo_until = status.replace("OOO_UNTIL_", "")
        ooo_del = rec.get("ooo_delegate_id") or None
        ltb_cap = float(str(rec.get("ncnr_ltb_cap_usd") or 0).replace(",", "").replace("$", "") or 0)
        eo_cap = float(str(rec.get("eo_writeoff_cap_usd") or 0).replace(",", "").replace("$", "") or 0)
        mgr = rec.get("escalation_manager_id") or None
        chan = rec.get("notify_channel") or "email"

        conn.execute(
            """
            INSERT INTO employees (
                employee_id, name, role, department, primary_plants_json, status,
                ooo_until, ooo_delegate_id, ncnr_ltb_cap_usd, eo_writeoff_cap_usd,
                escalation_manager_id, notify_channel
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(employee_id) DO UPDATE SET
                name=excluded.name,
                role=excluded.role,
                department=excluded.department,
                primary_plants_json=excluded.primary_plants_json,
                status=excluded.status,
                ooo_until=excluded.ooo_until,
                ooo_delegate_id=excluded.ooo_delegate_id,
                ncnr_ltb_cap_usd=excluded.ncnr_ltb_cap_usd,
                eo_writeoff_cap_usd=excluded.eo_writeoff_cap_usd,
                escalation_manager_id=excluded.escalation_manager_id,
                notify_channel=excluded.notify_channel
            """,
            (
                emp_id, name, role, dept, json.dumps(plants), status,
                ooo_until, ooo_del, ltb_cap, eo_cap, mgr, chan,
            ),
        )
        count += 1
    return {"imported": count}


def list_employees(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM employees ORDER BY name ASC").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["primary_plants"] = json.loads(d.pop("primary_plants_json") or "[]")
        out.append(d)
    return out


def _is_ooo(emp: Dict[str, Any]) -> bool:
    return str(emp.get("status") or "").upper().startswith("OOO")


def resolve_owner(
    conn: sqlite3.Connection,
    plant_code: Optional[str],
    role: str,
    required_cap_usd: float = 0.0,
    cap_field: str = "ncnr_ltb_cap_usd",
) -> Dict[str, Any]:
    """Resolve an active owner by (plant_code, role) with automatic OOO delegation."""
    employees = list_employees(conn)
    emp_by_id = {e["employee_id"]: e for e in employees}
    pcode = (plant_code or "").strip().upper()
    role_l = (role or "").strip().lower()

    def _role_match(e: Dict[str, Any]) -> bool:
        er = (e.get("role") or "").lower()
        return role_l in er or er in role_l

    def _plant_match(e: Dict[str, Any]) -> bool:
        pl = [x.upper() for x in (e.get("primary_plants") or [])]
        return not pcode or not pl or pcode in pl or "ALL" in pl

    matches = [e for e in employees if _role_match(e) and _plant_match(e)]
    if not matches and pcode:
        # Fallback to role match regardless of plant if no plant-specific owner
        matches = [e for e in employees if _role_match(e)]

    if not matches:
        return {
            "owner_id": "Unassigned",
            "delegated_from": None,
            "escalation_manager_id": None,
            "notify_channel": None,
            "note": f"No active owner for ({pcode or 'GLOBAL'}, {role}); assigned to Unassigned.",
        }

    # Prefer active owner with sufficient cap; if OOO, delegate
    primary = matches[0]
    if required_cap_usd > 0:
        cap_matches = [e for e in matches if float(e.get(cap_field) or 0) >= required_cap_usd]
        if cap_matches:
            cap_matches.sort(key=lambda e: float(e.get(cap_field) or 0))
            primary = cap_matches[0]
        else:
            # Escalate up the org directory to someone with sufficient cap
            org_cap = [e for e in employees if float(e.get(cap_field) or 0) >= required_cap_usd]
            if org_cap:
                org_cap.sort(key=lambda e: float(e.get(cap_field) or 0))
                primary = org_cap[0]

    if _is_ooo(primary):
        del_id = primary.get("ooo_delegate_id")
        delegate = emp_by_id.get(del_id) if del_id else None
        if delegate and not _is_ooo(delegate):
            if required_cap_usd <= 0 or float(delegate.get(cap_field) or 0) >= required_cap_usd:
                return {
                    "owner_id": delegate["employee_id"],
                    "delegated_from": primary["employee_id"],
                    "escalation_manager_id": delegate.get("escalation_manager_id") or primary.get("escalation_manager_id"),
                    "notify_channel": delegate.get("notify_channel"),
                    "note": f"Auto-delegated from {primary['name']} (OOO) → {delegate['name']}.",
                }
        mgr_id = primary.get("escalation_manager_id")
        mgr = emp_by_id.get(mgr_id) if mgr_id else None
        if mgr and not _is_ooo(mgr):
            return {
                "owner_id": mgr["employee_id"],
                "delegated_from": primary["employee_id"],
                "escalation_manager_id": mgr.get("escalation_manager_id"),
                "notify_channel": mgr.get("notify_channel"),
                "note": f"Escalated from {primary['name']} (OOO / insufficient delegate cap) → {mgr['name']}.",
            }
        return {
            "owner_id": "Unassigned",
            "delegated_from": primary["employee_id"],
            "escalation_manager_id": primary.get("escalation_manager_id"),
            "notify_channel": None,
            "note": f"{primary['name']} is OOO with no available delegate; assigned to Unassigned.",
        }

    return {
        "owner_id": primary["employee_id"],
        "delegated_from": None,
        "escalation_manager_id": primary.get("escalation_manager_id"),
        "notify_channel": primary.get("notify_channel"),
        "note": f"Routed to {primary['name']} ({primary['role']}).",
    }
