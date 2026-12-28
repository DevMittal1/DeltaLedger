"""AI & MCP Evaluation Harness for ChangeFlow.

Scores:
1. Structured Field Extraction Accuracy
2. Multi-Event Splitting Recall
3. AI Command Tool-Routing Accuracy
4. Grounded Citation & NULL-Refusal Guardrail
"""

from __future__ import annotations

import os
import tempfile

from backend import db as db_mod
from backend.services.ai_orchestrator import handle_ai_command
from backend.services.ledger import append_event
from backend.services.multimodal_intake import extract_structured_fields, ingest_to_inbox


def run_evals() -> int:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db_mod.DEFAULT_DB_PATH = path
    db_mod.init_db(path)

    results = []
    try:
        # Eval 1: Structured Extraction
        notice = "Supplier: Murata Electronics\nPDN-2026-MU-091\nMPN: C0805C104K5RACTU\nLTB Cutoff: 2027-05-01\nCutover Date: 2027-07-01"
        fields = {f["key"]: f["value"] for f in extract_structured_fields(notice, "murata.eml")}
        e1 = (
            fields.get("pcn_id") == "PDN-2026-MU-091"
            and fields.get("mpn") == "C0805C104K5RACTU"
            and fields.get("ltb_cutoff") == "2027-05-01"
        )
        results.append(("Extraction Accuracy (Notice Fields)", e1))

        # Eval 2: Multi-Event Splitting
        with db_mod.get_conn(path) as conn:
            conn.execute(
                "INSERT INTO pcn_cases (case_id, folder_name, supplier, base_mpn, raw_mpn, ipn, title, route_class) "
                "VALUES ('PCN-2026-ST-0841', 'PCN-2026-ST-0841', 'ApexSemi', 'STM32F407VGT6', 'STM32F407VGT6TR', 'IPN-10042', 'Fab 3->7', 'Route C')"
            )
            append_event(conn, "PCN-2026-ST-0841", "PLANT_SYNC", "sync", "System", "ERP", {"usable_qty": 6800, "weekly_burn": None, "burn_status": "QUARANTINED:NULL"}, plant_code="DE01", ripple_summary="Synced DE01 with NULL burn")
            wa = (
                "FlexTech Pune: all 3,200 consignment pcs of STM32F407VGT6 are DC 2640.\n"
                "Pune Line 2: AOI false-call spike at 18.4% (> 0.5% limit) FAIL on Matte Sn.\n"
                "Stuttgart DE01: confirmed weekly burn = 650/wk for IPN-10042.\n"
            )
            inb = ingest_to_inbox(conn, "wa.txt", "text/plain", wa.encode(), "WhatsApp")
            e2 = len(inb["proposed_events"]) == 3
            results.append(("Multi-Event Splitting (3/3 events)", e2))

        # Eval 3: AI Command Tool Routing (staged schedule slip)
        cmd = handle_ai_command("Log +3w sample delay on ST-0841", case_id="PCN-2026-ST-0841")
        e3 = (
            not cmd["mutated"]
            and any(a.get("tool") == "log_forward_event" and a["arguments"]["confirm"] is True for a in cmd["actions"])
        )
        results.append(("AI Command Tool Routing (Staged Slip)", e3))

        # Eval 4: NULL-Refusal & Citation Guardrail
        refusal = handle_ai_command("What is the Stuttgart float and burn rate?", case_id="PCN-2026-ST-0841")
        e4 = bool(refusal.get("refused_missing_data")) and len(refusal.get("citations", [])) > 0
        results.append(("NULL-Refusal & Citation Guardrail", e4))

        passed = sum(1 for _, ok in results if ok)
        print(f"\nChangeFlow AI & MCP Eval Scorecard: {passed}/{len(results)} passed")
        for name, ok in results:
            print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
        return 0 if passed == len(results) else 1
    finally:
        if os.path.exists(path):
            os.remove(path)


if __name__ == "__main__":
    raise SystemExit(run_evals())
