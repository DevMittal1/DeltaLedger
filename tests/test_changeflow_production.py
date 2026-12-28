"""Comprehensive production tests for ChangeFlow backend, normalizer, ledger, DoA, rules, Copilot, and RBAC."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile

import pytest
from fastapi.testclient import TestClient

from backend import db as db_mod
from backend.main import app
from backend.services.deterministic_math import (
    calc_critical_path_float,
    calc_mes_breakpoint,
    convert_currency_to_usd,
    convert_demand_to_weekly,
    convert_uom_to_ea,
    evaluate_asymmetric_doa,
    parse_flexible_date,
)
from backend.services.doa_router import import_employees_table, resolve_owner
from backend.services.ledger import append_event, project_case
from backend.services.multimodal_intake import ingest_to_inbox
from backend.services.plant_normalizer import (
    ingest_plant_data,
    normalize_base_mpn,
    sync_plant_data_to_active_cases,
)
from backend.services.rule_engine import evaluate_event_rules


@pytest.fixture()
def temp_db(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db_mod, "DEFAULT_DB_PATH", path)
    db_mod.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)


def test_ledger_append_only_immutability(temp_db):
    with db_mod.get_conn(temp_db) as conn:
        ev = append_event(
            conn,
            case_id="PCN-TEST-1",
            event_type="EXTRACTION",
            actor_id="tester",
            actor_role="CCB Admin",
            source_channel="Test",
            payload={"x": 1},
            ripple_summary="Initial",
        )
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute(
                "UPDATE changeflow_event_ledger SET ripple_summary = 'hacked' WHERE event_id = ?",
                (ev["event_id"],),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute(
                "DELETE FROM changeflow_event_ledger WHERE event_id = ?",
                (ev["event_id"],),
            )


def test_deterministic_math_and_dates():
    assert calc_critical_path_float(14200, 2840, 12, 4) == {
        "cover_weeks": 5.0,
        "critical_path_weeks": 16.0,
        "float_weeks": -11.0,
        "deficit_weeks": 11.0,
    }
    assert convert_uom_to_ea(8, "REEL", 2500) == (20000.0, None)
    assert convert_demand_to_weekly(6500, "PER_MONTH") == 1501.15
    assert convert_currency_to_usd(100, "EUR") == (108.0, 1.08)
    assert calc_mes_breakpoint("DC 2714") == {"new_start": "DC 2714", "old_end": "DC 2713"}
    assert parse_flexible_date("18/04/2027")[0] == "2027-04-18"
    assert parse_flexible_date("04/25/2027")[0] == "2027-04-25"
    assert parse_flexible_date("15-May-2027")[0] == "2027-05-15"
    assert parse_flexible_date("2027-03-05")[0] == "2027-03-05"
    assert normalize_base_mpn("STM32F407VGT6TR") == "STM32F407VGT6"
    assert normalize_base_mpn("STM32F407VGT6-TRAY") == "STM32F407VGT6"


def test_messy_plant_data_4stage_pipeline_and_delta_sync(temp_db):
    with db_mod.get_conn(temp_db) as conn:
        # 1. BOM/AML
        bom_csv = (
            "IPN,MPN,Plant,Pack_Qty_Per_Reel,OEM,Annual_Rev_USD,Qual_Status\n"
            "IPN-10042,STM32F407VGT6,IN01,2500,Tata EV,15000000,PRIMARY\n"
            "IPN-10042,STM32F407VGT6,DE01,2500,Bosch,10110000,PRIMARY\n"
            "IPN-10088,TPS54331DR,IN02,2500,Mahindra,6400000,PRIMARY\n"
            "IPN-10088,MP1584EN-LF-Z,IN02,2500,Mahindra,0,ALT_QUALIFIED\n"
        )
        ingest_plant_data(conn, "arena_bom_aml_where_used.csv", bom_csv)

        # 2. SAP MARD with 2 banner lines, duplicate DE01 batch, REEL -> EA, QA01/SCRP segregation
        mard_csv = (
            "SAP S/4HANA Export Generated 2026-12-28\n"
            "User: BATCH_JOB_ERP\n"
            "WERKS,LGORT,MATNR,MFRPN,CHARG,LABST,MEINS\n"
            "IN01 · Pune,MAIN,IPN-10042,STM32F407VGT6TR,B100,14200,EA\n"
            "IN01 · Pune,QA01,IPN-10042,STM32F407VGT6-TRAY,B101,4200,EA\n"
            "IN01 · Pune,SCRP,IPN-10042,STM32F407VGT6,B102,310,EA\n"
            "DE01 · Stuttgart,MAIN,IPN-10042,STM32F407VGT6,2641D9-FR,6800,PCS\n"
            "DE01 · Stuttgart,MAIN,IPN-10042,STM32F407VGT6,2641D9-FR,6800,PCS\n"
            "IN02 · Chennai,MAIN,IPN-10088,TPS54331DR,R01,8,REEL\n"
        )
        res_mard = ingest_plant_data(conn, "sap_mard_stock_export_raw.csv", mard_csv)
        assert len(res_mard["metadata"]["banner_lines"]) == 2
        assert res_mard["metadata"]["deduped_rows"] == 1

        in01_snap = conn.execute("SELECT * FROM plant_stock_snapshots WHERE plant_code='IN01' AND ipn='IPN-10042'").fetchone()
        assert in01_snap["usable_qty"] == 14200.0
        assert in01_snap["qa_hold_qty"] == 4200.0
        assert in01_snap["blocked_scrap_qty"] == 310.0

        de01_snap = conn.execute("SELECT * FROM plant_stock_snapshots WHERE plant_code='DE01' AND ipn='IPN-10042'").fetchone()
        assert de01_snap["usable_qty"] == 6800.0  # Deduplicated!

        in02_snap = conn.execute("SELECT * FROM plant_stock_snapshots WHERE plant_code='IN02' AND ipn='IPN-10088'").fetchone()
        assert in02_snap["usable_qty"] == 20000.0  # 8 REEL * 2500

        # 3. Create active PCN & test MRP dirty forecast quarantine + delta sync
        conn.execute(
            "INSERT INTO pcn_cases (case_id, folder_name, supplier, base_mpn, raw_mpn, ipn, title, route_class) VALUES ('PCN-2026-ST-0841', 'PCN-2026-ST-0841', 'ApexSemi', 'STM32F407VGT6', 'STM32F407VGT6TR', 'IPN-10042', 'Fab 3->7', 'Route C')"
        )
        mrp_csv = (
            "Plant,IPN,MPN,Demand,Period\n"
            "IN01,IPN-10042,STM32F407VGT6,2840,PER_WEEK\n"
            "IN02,IPN-10042,STM32F407VGT6,6500,PER_MONTH\n"
            "DE01,IPN-10042,STM32F407VGT6,NULL,PER_WEEK\n"
            "MX01,IPN-10042,STM32F407VGT6,#REF!,PER_WEEK\n"
        )
        res_mrp = ingest_plant_data(conn, "mrp_rolling_forecast_dirty.csv", mrp_csv)
        assert len(res_mrp["anomalies"]) == 2  # NULL and #REF! quarantined, never zeroed
        de01_after = conn.execute("SELECT * FROM plant_stock_snapshots WHERE plant_code='DE01' AND ipn='IPN-10042'").fetchone()
        assert de01_after["weekly_burn"] is None
        assert "QUARANTINED" in de01_after["burn_status"]

        # 4. Nested EMS JSON + silent NRND alert in Inbox
        ems_json = json.dumps({
            "sites": [{
                "site_id": "FT-PENANG",
                "linked_plant": "IN02",
                "inventory": [{"ipn": "IPN-10088", "mpn": "TPS54331DR", "stock_type": "CONSIGNMENT", "qty": 8500, "lifecycle": "NRND_NO_OFFICIAL_PCN"}]
            }]
        })
        res_ems = ingest_plant_data(conn, "flextech_ems_consignment_feed.json", ems_json)
        assert len(res_ems["silent_alerts"]) == 1
        inb_silent = conn.execute("SELECT * FROM inbox_items WHERE classification='SILENT_ALERT'").fetchall()
        assert len(inb_silent) == 1

        # 5. Delta-only sync: 1st run emits events, 2nd run emits 0!
        s1 = sync_plant_data_to_active_cases(conn)
        assert s1["synced_events"] > 0
        s2 = sync_plant_data_to_active_cases(conn)
        assert s2["synced_events"] == 0


def test_multimodal_split_ooo_delegation_and_rules(temp_db):
    with db_mod.get_conn(temp_db) as conn:
        emp_csv = (
            "employee_id,name,role,primary_plants,status,ooo_delegate_id,ncnr_ltb_cap_usd,eo_writeoff_cap_usd,escalation_manager_id,notify_channel\n"
            "rohan,Rohan Nair,Buyer / Planner,IN01,OOO_UNTIL_2027-01-10,vikram,25000,0,neha,slack\n"
            "vikram,Vikram Joshi,Buyer / Planner,IN01;IN02,ACTIVE,,50000,0,neha,slack\n"
            "arjun,Arjun Patel,SMT Process,IN01,ACTIVE,,0,0,priya,slack\n"
            "priya,Priya Menon,SQE Quality,IN01;DE01,ACTIVE,,0,0,ananya,email\n"
            "neha,Neha Verma,Finance Controller,ALL,ACTIVE,,100000,25000,ananya,email\n"
            "ananya,Ananya Deshmukh,VP Ops & Finance,ALL,ACTIVE,,500000,100000,,email\n"
        )
        import_employees_table(conn, emp_csv)

        # OOO delegation check: Rohan Nair -> Vikram Joshi
        routed = resolve_owner(conn, "IN01", "Buyer / Planner")
        assert routed["owner_id"] == "vikram"
        assert routed["delegated_from"] == "rohan"

        # Asymmetric DoA check: $138,225 LTB exceeds Neha ($100k) -> Ananya ($500k); $17,556 E&O -> Neha ($25k)
        doa = evaluate_asymmetric_doa(138225.0, 17556.0, {"ncnr_cap_usd": 50000, "eo_writeoff_cap_usd": 10000}, [
            {"employee_id": "neha", "name": "Neha Verma", "ncnr_ltb_cap_usd": 100000, "eo_writeoff_cap_usd": 25000, "primary_plants": ["ALL"]},
            {"employee_id": "ananya", "name": "Ananya Deshmukh", "ncnr_ltb_cap_usd": 500000, "eo_writeoff_cap_usd": 100000, "primary_plants": ["ALL"]},
        ], "IN01")
        assert doa["ltb_approver"]["employee_id"] == "ananya"
        assert doa["eo_approver"]["employee_id"] == "neha"

        # Multi-event splitting on WhatsApp export
        conn.execute(
            "INSERT INTO pcn_cases (case_id, folder_name, supplier, base_mpn, raw_mpn, ipn, title, route_class) VALUES ('PCN-2026-ST-0841', 'PCN-2026-ST-0841', 'ApexSemi', 'STM32F407VGT6', 'STM32F407VGT6TR', 'IPN-10042', 'Fab 3->7', 'Route C')"
        )
        wa_text = (
            "FlexTech Pune: all 3,200 consignment pcs of STM32F407VGT6 are DC 2640.\n"
            "Pune Line 2: AOI false-call spike at 18.4% (> 0.5% limit) FAIL on Matte Sn.\n"
            "Stuttgart DE01: confirmed weekly burn = 650/wk for IPN-10042.\n"
        )
        inb = ingest_to_inbox(conn, "whatsapp_floor_and_cm_export.txt", "text/plain", wa_text.encode(), "WhatsApp Export")
        assert len(inb["proposed_events"]) == 3
        types = {p["event_type"] for p in inb["proposed_events"]}
        assert types == {"REALITY_UPDATE", "READING_FAIL", "PLANT_SYNC"}

        # Rule Engine: Schedule slip invalidates scoped LTB_PO approval, leaves GENERAL intact
        append_event(conn, "PCN-2026-ST-0841", "APPROVAL_CREATED", "u", "Admin", "UI", {
            "approval_id": "APR-02", "scope": "LTB_PO", "title": "LTB PO", "status": "APPROVED"
        })
        append_event(conn, "PCN-2026-ST-0841", "APPROVAL_CREATED", "u", "Admin", "UI", {
            "approval_id": "APR-WH", "scope": "WAREHOUSE_QUARANTINE", "title": "WH Lock", "status": "APPROVED"
        })
        slip = append_event(conn, "PCN-2026-ST-0841", "SCHEDULE_SLIP", "u", "Admin", "Email", {"delta_weeks": 3}, plant_code="IN01")
        evaluate_event_rules(conn, "PCN-2026-ST-0841", slip)
        proj = project_case(conn, "PCN-2026-ST-0841")
        apr_map = {a["id"]: a for a in proj["approvals"]}
        assert apr_map["APR-02"]["status"] == "STALE"
        assert apr_map["APR-WH"]["status"] == "APPROVED"  # Isolated!


def _signup_headers(
    client: TestClient,
    email: str,
    role: str,
    name: str = "Test User",
    admin_headers: dict[str, str] | None = None,
    platform_key: str = "test-platform-key",
) -> dict[str, str]:
    if admin_headers:
        inv = client.post("/api/auth/invites", headers=admin_headers, json={"role": role})
        assert inv.status_code == 200, inv.text
        invite_code = inv.json()["invite_code"]
    else:
        ws = client.post(
            "/api/platform/workspaces",
            headers={"X-Platform-Admin-Key": platform_key},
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


def test_api_rbac_and_grounded_copilot(temp_db, monkeypatch):
    monkeypatch.setenv("PLATFORM_ADMIN_KEY", "test-platform-key")
    client = TestClient(app)

    # Landing page, Workspace app, & Platform operator page serve 200
    assert client.get("/").status_code == 200
    assert client.get("/app").status_code == 200
    assert client.get("/platform").status_code == 200

    # Protected API routes reject unauthenticated requests
    assert client.get("/api/workspace").status_code == 401
    assert client.post("/api/copilot/ask", json={"question": "Hello"}).status_code == 401

    # Even on an empty DB (0 users), public uninvited signup is blocked
    r_uninvited = client.post(
        "/api/auth/signup",
        json={"email": "stranger@evil.io", "password": "password123", "name": "Stranger", "role": "CCB Admin"},
    )
    assert r_uninvited.status_code == 403

    # Platform operator creates Workspace 1 and mints its CCB Admin invite
    admin_headers = _signup_headers(client, "admin@test.io", "CCB Admin", "CCB Admin")

    # Workspace CCB Admin cannot create other workspaces (platform-only)
    assert client.post("/api/platform/workspaces", headers=admin_headers, json={"name": "Rogue WS"}).status_code == 401

    # Additional teammates in Workspace 1 require a Workspace 1 CCB Admin invite
    auditor_headers = _signup_headers(client, "auditor@test.io", "Read-Only Auditor", "Auditor", admin_headers=admin_headers)

    # Landing page access request -> Platform Operator approval -> Isolated multi-tenant workspace
    r_req = client.post(
        "/api/access-requests",
        json={"name": "New Plant Admin", "email": "plant@oem.com", "company": "OEM Plant 2", "notes": "50 PCNs/qtr"},
    )
    assert r_req.status_code == 200
    req_id = r_req.json()["request_id"]
    # Customer CCB Admin cannot access platform waitlist requests
    assert client.get("/api/access-requests").status_code == 401
    assert client.get("/api/access-requests", headers=admin_headers).status_code == 401
    # Platform Operator with PLATFORM_ADMIN_KEY can list & approve
    r_plat_list = client.get("/api/access-requests", headers={"X-Platform-Admin-Key": "test-platform-key"})
    assert r_plat_list.status_code == 200
    r_app = client.post(
        f"/api/access-requests/{req_id}/approve",
        headers={"X-Platform-Admin-Key": "test-platform-key"},
        json={"role": "CCB Admin"},
    )
    assert r_app.status_code == 200
    ws2_invite = r_app.json()["invite_code"]
    assert ws2_invite.startswith("DL-")
    assert r_app.json()["workspace_id"].startswith("WS-")

    # Create case as CCB Admin
    r_create = client.post(
        "/api/cases",
        headers=admin_headers,
        json={
            "case_id": "PCN-2026-API-01",
            "supplier": "ApexSemi",
            "raw_mpn": "STM32F407VGT6TR",
            "title": "Fab 3 to Fab 7",
            "plant_code": "IN01",
        },
    )
    assert r_create.status_code == 200

    # Read-Only Auditor blocked from all mutations
    r_ro = client.post(
        "/api/cases/PCN-2026-API-01/events",
        headers=auditor_headers,
        json={"event_type": "REALITY_UPDATE", "summary": "Should fail"},
    )
    assert r_ro.status_code == 403

    # Grounded Copilot cites EVT-xx
    r_ai = client.post(
        "/api/copilot/ask",
        headers=admin_headers,
        json={"question": "What changed recently in the ledger?", "case_id": "PCN-2026-API-01"},
    )
    assert r_ai.status_code == 200
    body = r_ai.json()
    assert any("EVT-" in c for c in body["citations"])

    # Multi-tenant isolation: Workspace 2 admin signs up and does NOT see Workspace 1's PCN-2026-API-01
    r_ws2_signup = client.post(
        "/api/auth/signup",
        json={"email": "plant@oem.com", "password": "password123", "name": "New Plant Admin", "invite_code": ws2_invite},
    )
    assert r_ws2_signup.status_code == 200
    ws2_headers = {"Authorization": f"Bearer {r_ws2_signup.json()['token']}"}
    r_ws2_space = client.get("/api/workspace", headers=ws2_headers)
    assert r_ws2_space.status_code == 200
    assert r_ws2_space.json()["cases"] == []
