"""4-Stage Deterministic Plant Data Ingestion, Normalization, Quarantine & Delta Sync."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.services.deterministic_math import (
    DEFAULT_FX_TO_USD,
    convert_currency_to_usd,
    convert_demand_to_weekly,
    convert_uom_to_ea,
    parse_flexible_date,
)
from backend.services.doa_router import resolve_owner
from backend.services.ledger import append_event, project_case


BAD_CELL_TOKENS = {"NULL", "N/A", "NA", "#REF!", "#N/A", "#VALUE!", "#DIV/0!", "NONE", "-"}

HEADER_VOCAB = {
    "plant": ["plant", "werks", "site", "linked_plant", "plant_code"],
    "storage_loc": ["storage_loc", "storageloc", "lgort", "sloc", "location", "loc"],
    "ipn": ["ipn", "matnr", "internal_part", "part_id", "item_no"],
    "mpn": ["mpn", "mfrpn", "raw_mpn", "mfg_part", "part_number", "approved_mpn", "alt_mpn"],
    "batch": ["batch", "charg", "lot", "lot_no", "date_code"],
    "usable": ["usable", "labst", "unrestricted", "free", "on_hand", "qty_usable"],
    "qa_hold": ["qa_hold", "qahold", "insme", "qa", "hold", "insp"],
    "blocked": ["blocked", "speme", "scrap", "scrp", "quarantine"],
    "qty": ["qty", "menge", "quantity", "order_qty", "demand", "forecast", "burn", "weekly_burn"],
    "uom": ["uom", "meins", "unit", "unit_of_measure"],
    "period": ["period", "bucket", "cadence", "demand_period", "freq"],
    "po_number": ["po_number", "po", "ebeln", "open_po"],
    "delivery_date": ["delivery_date", "eindt", "due_date", "eta", "date"],
    "unit_price": ["unit_price", "netpr", "price", "unit_cost"],
    "currency": ["currency", "waers", "curr"],
    "ncnr": ["ncnr", "non_cancel", "ltb_flag"],
    "pack_qty": ["pack_qty", "pack_qty_per_reel", "reel_qty", "spq"],
    "oem": ["oem", "customer", "oem_customer", "program"],
    "annual_rev": ["annual_rev", "annual_rev_usd", "revenue", "rev_exposed"],
    "qual_status": ["qual_status", "qualification_status", "aml_status", "type", "primary_alt"],
}


def normalize_base_mpn(raw_mpn: str) -> str:
    """Strip common packaging/reel/tray/RoHS suffixes while preserving canonical base MPN."""
    s = (raw_mpn or "").strip().upper()
    if not s:
        return ""
    # Strip trailing packaging tokens iteratively
    patterns = [
        r"[-_]?TRAY$",
        r"[-_]?REEL$",
        r"[-_]?7800$",
        r"TR$",
        r"G4$",
        r"-RL$",
        r"-R$",
    ]
    changed = True
    while changed:
        changed = False
        for pat in patterns:
            ns = re.sub(pat, "", s)
            if ns != s and len(ns) >= 5:
                s = ns
                changed = True
    return s


def extract_plant_code(raw_plant: str) -> str:
    """Extract clean plant code (e.g. 'DE01') from labeled strings ('DE01 · Stuttgart')."""
    s = (raw_plant or "").strip().upper()
    if not s:
        return ""
    m = re.match(r"^([A-Z]{2}\d{2}|[A-Z0-9_-]{2,8})\b", s)
    if m:
        return m.group(1)
    return s.split("·")[0].strip()


def _is_bad_cell(val: Any) -> bool:
    if val is None:
        return True
    s = str(val).strip()
    if not s:
        return True
    return s.upper() in BAD_CELL_TOKENS


def _parse_number(val: Any) -> Tuple[Optional[float], bool]:
    """Return (number, is_bad_anomaly). Never coerces NULL/N/A/#REF! into 0."""
    if _is_bad_cell(val):
        return None, True
    s = str(val).strip()
    cleaned = re.sub(r"(/wk|/week|/mo|ea|pcs|usd|eur|\$|,|€)", "", s, flags=re.IGNORECASE).strip()
    try:
        return float(cleaned), False
    except ValueError:
        return None, True


def _map_columns(headers: List[str]) -> Dict[str, int]:
    """Map raw column headers to canonical semantic indices."""
    norm = [re.sub(r"[^a-z0-9]+", "_", h.strip().lower()).strip("_") for h in headers]
    mapping: Dict[str, int] = {}
    for canonical, aliases in HEADER_VOCAB.items():
        for idx, col in enumerate(norm):
            if col in aliases or any(col == a or col.startswith(a + "_") or col.endswith("_" + a) for a in aliases):
                if canonical not in mapping:
                    mapping[canonical] = idx
                    break
    return mapping


def _detect_header_and_parse_rows(raw_text: str) -> Tuple[List[str], List[List[str]], List[str]]:
    """Stage 1: Scan first 20 rows for ERP/PLM header row and skip banner lines."""
    lines = [l for l in raw_text.splitlines() if l.strip()]
    if not lines:
        return [], [], []

    delim = "\t" if "\t" in lines[0] or (len(lines) > 1 and "\t" in lines[1]) else ","
    parsed_lines: List[List[str]] = []
    for line in lines:
        reader = csv.reader(io.StringIO(line), delimiter=delim)
        row = [c.strip() for c in next(reader, [])]
        parsed_lines.append(row)

    header_idx = 0
    best_score = -1
    for i, row in enumerate(parsed_lines[:20]):
        if len(row) < 2:
            continue
        col_map = _map_columns(row)
        score = len(col_map)
        if score > best_score:
            best_score = score
            header_idx = i

    banner_lines = [" | ".join(r) for r in parsed_lines[:header_idx]]
    headers = parsed_lines[header_idx]
    data_rows = []
    for r in parsed_lines[header_idx + 1 :]:
        if not any(c.strip() for c in r):
            continue
        padded = r + [""] * max(0, len(headers) - len(r))
        data_rows.append(padded[: len(headers)])
    return headers, data_rows, banner_lines


def _classify_table_type(col_map: Dict[str, int], filename: str) -> str:
    fn = filename.lower()
    if "bom" in fn or "aml" in fn or "where_used" in fn or "pack_qty" in col_map or "oem" in col_map:
        return "BOM_AML"
    if "ekpo" in fn or re.search(r"(?:^|[_\-.])open_?pos?(?:[_\-.]|$)", fn) or "po_number" in col_map or "delivery_date" in col_map:
        return "OPEN_POS"
    if "forecast" in fn or "mrp" in fn or "burn" in fn or "period" in col_map:
        return "DEMAND_FORECAST"
    if "usable" in col_map or "qa_hold" in col_map or "blocked" in col_map or "storage_loc" in col_map:
        return "STOCK"
    return "GENERIC"


def _get_pack_qty(conn: sqlite3.Connection, ipn: str, base_mpn: str) -> Optional[float]:
    row = conn.execute(
        """
        SELECT pack_qty_per_reel FROM bom_aml
        WHERE pack_qty_per_reel IS NOT NULL AND (ipn = ? OR base_mpn = ?)
        LIMIT 1
        """,
        (ipn, base_mpn),
    ).fetchone()
    return float(row["pack_qty_per_reel"]) if row else None


def _get_fx_rates(conn: sqlite3.Connection) -> Dict[str, float]:
    rows = conn.execute("SELECT currency, usd_rate FROM fx_rates").fetchall()
    rates = dict(DEFAULT_FX_TO_USD)
    for r in rows:
        rates[r["currency"].upper()] = float(r["usd_rate"])
    return rates


def _quarantine_anomaly(
    conn: sqlite3.Connection,
    anomalies: List[Dict[str, Any]],
    anomaly_type: str,
    plant_code: str,
    ipn: str,
    raw_value: Any,
    detail: str,
) -> None:
    anomalies.append(
        {
            "type": anomaly_type,
            "plant_code": plant_code,
            "ipn": ipn,
            "raw_value": str(raw_value),
            "detail": detail,
        }
    )
    # If an active case matches this IPN, spawn a blocking missing-data task if not already open
    if ipn:
        cases = conn.execute(
            "SELECT case_id FROM pcn_cases WHERE status = 'active' AND ipn = ?",
            (ipn,),
        ).fetchall()
        for c in cases:
            proj = project_case(conn, c["case_id"])
            if not proj:
                continue
            title = f"Resolve {anomaly_type} for {plant_code} ({ipn}): {detail}"
            already = any(not t["done"] and anomaly_type in t["title"] and plant_code in t["title"] for t in proj["tasks"])
            if not already:
                routed = resolve_owner(conn, plant_code, "Buyer / Planner")
                append_event(
                    conn,
                    case_id=c["case_id"],
                    event_type="TASK_ASSIGN",
                    actor_id="plant-normalizer",
                    actor_role="System",
                    source_channel="Plant Data Quarantine",
                    plant_code=plant_code,
                    ripple_summary=f"Quarantined {raw_value} (never zeroed); spawned blocking task → {routed['owner_id']}.",
                    payload={
                        "task_id": f"T-Q-{uuid.uuid4().hex[:5].upper()}",
                        "title": title,
                        "owner_id": routed["owner_id"],
                        "delegated_from": routed["delegated_from"],
                        "priority": "Blocking",
                        "due": "TBD",
                        "sla_hours": 24,
                        "escalate_after_hours": 48,
                        "escalation_manager_id": routed["escalation_manager_id"],
                    },
                )


def ingest_plant_data(
    conn: sqlite3.Connection,
    table_name: str,
    raw_text: str,
    source_type: str = "Upload",
) -> Dict[str, Any]:
    """Run the full 4-stage Plant Data normalizer on CSV/TSV or nested EMS JSON."""
    text = (raw_text or "").strip()
    anomalies: List[Dict[str, Any]] = []
    silent_alerts: List[Dict[str, Any]] = []
    metadata: Dict[str, Any] = {"banner_lines": [], "deduped_rows": 0, "table_type": "GENERIC"}

    # Handle JSON (including nested EMS feeds like sites[].inventory[])
    if table_name.lower().endswith(".json") or text.startswith("{") or text.startswith("["):
        data = json.loads(text)
        flat_rows: List[List[str]] = []
        if isinstance(data, dict) and isinstance(data.get("sites"), list):
            metadata["table_type"] = "EMS_NESTED_JSON"
            headers = ["Plant", "Site", "IPN", "MPN", "Stock_Type", "Qty", "Lifecycle"]
            for site in data["sites"]:
                pcode = extract_plant_code(site.get("linked_plant") or site.get("plant_code") or site.get("site_id") or "")
                site_name = site.get("site_name") or site.get("site_id") or pcode
                for inv in site.get("inventory", []):
                    ipn = str(inv.get("ipn") or inv.get("matnr") or "").strip().upper()
                    raw_mpn = str(inv.get("mpn") or inv.get("mfrpn") or "").strip().upper()
                    base_mpn = normalize_base_mpn(raw_mpn)
                    stock_type = str(inv.get("stock_type") or inv.get("ownership") or "CONSIGNMENT").upper()
                    qty_val, is_bad = _parse_number(inv.get("qty") or inv.get("quantity") or inv.get("on_hand"))
                    lifecycle = str(inv.get("lifecycle") or inv.get("lifecycle_status") or "ACTIVE").upper()
                    flat_rows.append([pcode, site_name, ipn, raw_mpn, stock_type, str(qty_val if qty_val is not None else inv.get("qty")), lifecycle])

                    if is_bad:
                        _quarantine_anomaly(conn, anomalies, "MISSING_CM_QTY", pcode, ipn, inv.get("qty"), f"Bad EMS qty at {site_name}")
                    elif ipn and pcode:
                        if "TURNKEY" in stock_type:
                            conn.execute(
                                """
                                INSERT INTO plant_stock_snapshots (plant_code, ipn, base_mpn, cm_turnkey_qty)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(plant_code, ipn) DO UPDATE SET cm_turnkey_qty=excluded.cm_turnkey_qty, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
                                """,
                                (pcode, ipn, base_mpn, qty_val),
                            )
                        else:
                            conn.execute(
                                """
                                INSERT INTO plant_stock_snapshots (plant_code, ipn, base_mpn, cm_consignment_qty)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(plant_code, ipn) DO UPDATE SET cm_consignment_qty=excluded.cm_consignment_qty, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
                                """,
                                (pcode, ipn, base_mpn, qty_val),
                            )

                    # Surface silent lifecycle alerts into Inbox
                    if any(tok in lifecycle for tok in ("NRND", "EOL", "OBSOLETE", "SILENT")):
                        alert_obj = {
                            "site": site_name,
                            "plant_code": pcode,
                            "ipn": ipn,
                            "raw_mpn": raw_mpn,
                            "base_mpn": base_mpn,
                            "lifecycle": lifecycle,
                            "qty": qty_val,
                        }
                        silent_alerts.append(alert_obj)
                        sha = hashlib.sha256(f"SILENT::{table_name}::{pcode}::{ipn}::{lifecycle}".encode()).hexdigest()
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO inbox_items (
                                object_id, sha256, filename, source_channel, mime_type, size_bytes,
                                content_text, status, classification, suggested_action, extracted_fields_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 'SILENT_ALERT', 'new_pcn', ?)
                            """,
                            (
                                f"INB-SIL-{uuid.uuid4().hex[:6].upper()}",
                                sha,
                                f"Silent_Alert_{base_mpn or ipn}_{pcode}.json",
                                f"EMS Feed ({table_name})",
                                "application/json",
                                len(json.dumps(alert_obj)),
                                json.dumps(alert_obj, indent=2),
                                json.dumps([
                                    {"key": "mpn", "label": "Affected MPN", "value": raw_mpn, "confidence": 0.99, "verbatim_quote": lifecycle, "source_file": table_name, "location": site_name},
                                    {"key": "lifecycle", "label": "Silent Lifecycle", "value": lifecycle, "confidence": 0.99, "verbatim_quote": lifecycle, "source_file": table_name, "location": site_name},
                                ]),
                            ),
                        )
        else:
            arr = data if isinstance(data, list) else (data.get("rows") or [data])
            headers = list({k for item in arr if isinstance(item, dict) for k in item.keys()})
            flat_rows = [[str(item.get(h, "")) for h in headers] for item in arr if isinstance(item, dict)]

        _save_plant_table(conn, table_name, source_type, headers, flat_rows, anomalies, metadata)
        return {"table_name": table_name, "rows": len(flat_rows), "anomalies": anomalies, "silent_alerts": silent_alerts, "metadata": metadata}

    # CSV / TSV 4-stage pipeline
    headers, rows, banner_lines = _detect_header_and_parse_rows(text)
    metadata["banner_lines"] = banner_lines
    if not headers:
        return {"table_name": table_name, "rows": 0, "anomalies": [], "silent_alerts": [], "metadata": metadata}

    col_map = _map_columns(headers)
    table_type = _classify_table_type(col_map, table_name)
    metadata["table_type"] = table_type

    if table_type == "BOM_AML":
        for rw in rows:
            ipn = rw[col_map["ipn"]].strip().upper() if "ipn" in col_map else ""
            raw_mpn = rw[col_map["mpn"]].strip().upper() if "mpn" in col_map else ""
            base_mpn = normalize_base_mpn(raw_mpn)
            pcode = extract_plant_code(rw[col_map["plant"]]) if "plant" in col_map else ""
            pack_qty, _ = _parse_number(rw[col_map["pack_qty"]]) if "pack_qty" in col_map else (None, False)
            oem = rw[col_map["oem"]].strip() if "oem" in col_map else ""
            rev, _ = _parse_number(rw[col_map["annual_rev"]]) if "annual_rev" in col_map else (0.0, False)
            qstat = rw[col_map["qual_status"]].strip().upper() if "qual_status" in col_map else "PRIMARY"
            bid = hashlib.md5(f"{ipn}:{raw_mpn}:{pcode}:{oem}".encode()).hexdigest()[:12]
            conn.execute(
                """
                INSERT INTO bom_aml (id, ipn, base_mpn, raw_mpn, plant_code, pack_qty_per_reel, oem_customer, annual_rev_usd, qualification_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    pack_qty_per_reel=COALESCE(excluded.pack_qty_per_reel, bom_aml.pack_qty_per_reel),
                    annual_rev_usd=excluded.annual_rev_usd,
                    qualification_status=excluded.qualification_status
                """,
                (bid, ipn, base_mpn, raw_mpn, pcode, pack_qty, oem, rev or 0.0, qstat),
            )

    elif table_type == "STOCK":
        seen_keys = set()
        agg: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for rw in rows:
            pcode = extract_plant_code(rw[col_map["plant"]]) if "plant" in col_map else ""
            sloc = rw[col_map["storage_loc"]].strip().upper() if "storage_loc" in col_map else "MAIN"
            ipn = rw[col_map["ipn"]].strip().upper() if "ipn" in col_map else ""
            raw_mpn = rw[col_map["mpn"]].strip().upper() if "mpn" in col_map else ""
            base_mpn = normalize_base_mpn(raw_mpn)
            batch = rw[col_map["batch"]].strip().upper() if "batch" in col_map else ""
            uom = rw[col_map["uom"]].strip().upper() if "uom" in col_map else "EA"
            pack_qty, _ = _parse_number(rw[col_map["pack_qty"]]) if "pack_qty" in col_map else (None, False)
            if pack_qty is None:
                pack_qty = _get_pack_qty(conn, ipn, base_mpn)

            # Deduplicate repeated export rows on (plant, storage_loc, ipn, batch)
            if batch:
                dkey = (pcode, sloc, ipn, batch)
                if dkey in seen_keys:
                    metadata["deduped_rows"] += 1
                    continue
                seen_keys.add(dkey)

            bucket = agg.setdefault(
                (pcode, ipn, base_mpn),
                {"usable": 0.0, "qa": 0.0, "blocked": 0.0},
            )

            def _conv(raw_val: Any) -> float:
                num, bad = _parse_number(raw_val)
                if bad or num is None:
                    return 0.0
                ea_val, err = convert_uom_to_ea(num, uom, pack_qty)
                if err:
                    _quarantine_anomaly(conn, anomalies, err, pcode, ipn, raw_val, f"UOM {uom} without BOM pack qty")
                return ea_val

            if "usable" in col_map and not _is_bad_cell(rw[col_map["usable"]]):
                val = _conv(rw[col_map["usable"]])
                if any(k in sloc for k in ("QA", "INSP", "HOLD")):
                    bucket["qa"] += val
                elif any(k in sloc for k in ("SCRP", "SCRAP", "BLK", "BLOCK")):
                    bucket["blocked"] += val
                else:
                    bucket["usable"] += val
            elif "qty" in col_map and not _is_bad_cell(rw[col_map["qty"]]):
                val = _conv(rw[col_map["qty"]])
                if any(k in sloc for k in ("QA", "INSP", "HOLD")):
                    bucket["qa"] += val
                elif any(k in sloc for k in ("SCRP", "SCRAP", "BLK", "BLOCK")):
                    bucket["blocked"] += val
                else:
                    bucket["usable"] += val

            if "qa_hold" in col_map and not _is_bad_cell(rw[col_map["qa_hold"]]):
                bucket["qa"] += _conv(rw[col_map["qa_hold"]])
            if "blocked" in col_map and not _is_bad_cell(rw[col_map["blocked"]]):
                bucket["blocked"] += _conv(rw[col_map["blocked"]])

        for (pcode, ipn, base_mpn), vals in agg.items():
            if not pcode or not ipn:
                continue
            conn.execute(
                """
                INSERT INTO plant_stock_snapshots (plant_code, ipn, base_mpn, usable_qty, qa_hold_qty, blocked_scrap_qty)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(plant_code, ipn) DO UPDATE SET
                    base_mpn=COALESCE(NULLIF(excluded.base_mpn, ''), plant_stock_snapshots.base_mpn),
                    usable_qty=excluded.usable_qty,
                    qa_hold_qty=excluded.qa_hold_qty,
                    blocked_scrap_qty=excluded.blocked_scrap_qty,
                    updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
                """,
                (pcode, ipn, base_mpn, vals["usable"], vals["qa"], vals["blocked"]),
            )

    elif table_type == "DEMAND_FORECAST":
        for rw in rows:
            pcode = extract_plant_code(rw[col_map["plant"]]) if "plant" in col_map else ""
            ipn = rw[col_map["ipn"]].strip().upper() if "ipn" in col_map else ""
            raw_mpn = rw[col_map["mpn"]].strip().upper() if "mpn" in col_map else ""
            base_mpn = normalize_base_mpn(raw_mpn)
            period = rw[col_map["period"]].strip().upper() if "period" in col_map else "PER_WEEK"
            raw_q = rw[col_map["qty"]] if "qty" in col_map else ""
            num, bad = _parse_number(raw_q)
            if bad or num is None:
                _quarantine_anomaly(
                    conn, anomalies, "MISSING_PLANT_BURN", pcode, ipn, raw_q,
                    f"Demand cell '{raw_q}' quarantined (not zeroed)",
                )
                conn.execute(
                    """
                    INSERT INTO plant_stock_snapshots (plant_code, ipn, base_mpn, weekly_burn, burn_status)
                    VALUES (?, ?, ?, NULL, ?)
                    ON CONFLICT(plant_code, ipn) DO UPDATE SET
                        weekly_burn=NULL, burn_status=excluded.burn_status, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
                    """,
                    (pcode, ipn, base_mpn, f"QUARANTINED:{raw_q}"),
                )
            else:
                wk_burn = convert_demand_to_weekly(num, period)
                conn.execute(
                    """
                    INSERT INTO plant_stock_snapshots (plant_code, ipn, base_mpn, weekly_burn, burn_status)
                    VALUES (?, ?, ?, ?, 'OK')
                    ON CONFLICT(plant_code, ipn) DO UPDATE SET
                        weekly_burn=excluded.weekly_burn, burn_status='OK', updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
                    """,
                    (pcode, ipn, base_mpn, wk_burn),
                )

    elif table_type == "OPEN_POS":
        fx_rates = _get_fx_rates(conn)
        playbooks = {r["plant_code"]: dict(r) for r in conn.execute("SELECT * FROM playbooks").fetchall()}
        for rw in rows:
            po_num = rw[col_map["po_number"]].strip() if "po_number" in col_map else ""
            pcode = extract_plant_code(rw[col_map["plant"]]) if "plant" in col_map else ""
            ipn = rw[col_map["ipn"]].strip().upper() if "ipn" in col_map else ""
            raw_mpn = rw[col_map["mpn"]].strip().upper() if "mpn" in col_map else ""
            base_mpn = normalize_base_mpn(raw_mpn)
            qty, _ = _parse_number(rw[col_map["qty"]]) if "qty" in col_map else (0.0, False)
            price, _ = _parse_number(rw[col_map["unit_price"]]) if "unit_price" in col_map else (0.0, False)
            cur = rw[col_map["currency"]].strip().upper() if "currency" in col_map else "USD"
            usd_price, fx_used = convert_currency_to_usd(price or 0.0, cur, fx_rates)
            hint = playbooks.get(pcode, {}).get("locale_date_hint", "DMY")
            raw_dt = rw[col_map["delivery_date"]] if "delivery_date" in col_map else ""
            iso_dt, ambig = parse_flexible_date(raw_dt, hint)
            ncnr_raw = rw[col_map["ncnr"]].strip().upper() if "ncnr" in col_map else ""
            ncnr_flag = 1 if ncnr_raw in ("1", "YES", "TRUE", "Y", "NCNR") else 0
            po_key = f"{po_num}::{pcode}::{ipn}"
            conn.execute(
                """
                INSERT INTO open_pos (po_key, po_number, plant_code, ipn, raw_mpn, base_mpn, qty, unit_price_usd, currency, fx_rate, delivery_date, date_ambiguous, ncnr_flag, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN_AT_RISK')
                ON CONFLICT(po_key) DO UPDATE SET
                    qty=excluded.qty, unit_price_usd=excluded.unit_price_usd, currency=excluded.currency,
                    fx_rate=excluded.fx_rate, delivery_date=excluded.delivery_date, date_ambiguous=excluded.date_ambiguous, ncnr_flag=excluded.ncnr_flag
                """,
                (po_key, po_num, pcode, ipn, raw_mpn, base_mpn, qty or 0.0, usd_price, cur, fx_used, iso_dt, int(ambig), ncnr_flag),
            )
            if pcode and ipn:
                summary = f"PO {po_num} ({int(qty or 0):,} · {iso_dt or raw_dt})"
                conn.execute(
                    """
                    INSERT INTO plant_stock_snapshots (plant_code, ipn, base_mpn, open_po_summary)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(plant_code, ipn) DO UPDATE SET open_po_summary=excluded.open_po_summary
                    """,
                    (pcode, ipn, base_mpn, summary),
                )

    # Also handle combined Stock+Burn inline tables (e.g., edited in UI)
    if table_type in ("STOCK", "GENERIC") and "qty" in col_map and any("burn" in h.lower() for h in headers):
        burn_idx = next(i for i, h in enumerate(headers) if "burn" in h.lower())
        for rw in rows:
            pcode = extract_plant_code(rw[col_map["plant"]]) if "plant" in col_map else ""
            ipn = rw[col_map["ipn"]].strip().upper() if "ipn" in col_map else ""
            raw_mpn = rw[col_map["mpn"]].strip().upper() if "mpn" in col_map else ""
            base_mpn = normalize_base_mpn(raw_mpn)
            b_val, b_bad = _parse_number(rw[burn_idx])
            if pcode and (ipn or base_mpn):
                if b_bad:
                    _quarantine_anomaly(conn, anomalies, "MISSING_PLANT_BURN", pcode, ipn or base_mpn, rw[burn_idx], "Burn quarantined")
                else:
                    conn.execute(
                        """
                        INSERT INTO plant_stock_snapshots (plant_code, ipn, base_mpn, weekly_burn, burn_status)
                        VALUES (?, ?, ?, ?, 'OK')
                        ON CONFLICT(plant_code, ipn) DO UPDATE SET weekly_burn=excluded.weekly_burn, burn_status='OK'
                        """,
                        (pcode, ipn or base_mpn, base_mpn, b_val),
                    )

    _save_plant_table(conn, table_name, source_type, headers, rows, anomalies, metadata)
    return {
        "table_name": table_name,
        "rows": len(rows),
        "anomalies": anomalies,
        "silent_alerts": silent_alerts,
        "metadata": metadata,
    }


def _save_plant_table(
    conn: sqlite3.Connection,
    table_name: str,
    source_type: str,
    headers: List[str],
    rows: List[List[str]],
    anomalies: List[Dict[str, Any]],
    metadata: Dict[str, Any],
) -> None:
    tid = hashlib.md5(table_name.encode()).hexdigest()[:12]
    conn.execute(
        """
        INSERT INTO plant_data_tables (id, table_name, source_type, columns_json, rows_json, anomalies_json, metadata_json, last_synced_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        ON CONFLICT(table_name) DO UPDATE SET
            source_type=excluded.source_type,
            columns_json=excluded.columns_json,
            rows_json=excluded.rows_json,
            anomalies_json=excluded.anomalies_json,
            metadata_json=excluded.metadata_json,
            last_synced_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
        """,
        (tid, table_name, source_type, json.dumps(headers), json.dumps(rows), json.dumps(anomalies), json.dumps(metadata)),
    )


def sync_plant_data_to_active_cases(
    conn: sqlite3.Connection,
    actor_id: str = "plant-sync",
    actor_role: str = "System",
) -> Dict[str, Any]:
    """Delta Sync: Emit PLANT_SYNC events only for fields that actually changed."""
    active_cases = conn.execute("SELECT * FROM pcn_cases WHERE status = 'active'").fetchall()
    snaps = conn.execute("SELECT * FROM plant_stock_snapshots").fetchall()
    emitted: List[Dict[str, Any]] = []

    for c in active_cases:
        proj = project_case(conn, c["case_id"])
        if not proj:
            continue
        proj_plants = {p["plant_code"]: p for p in proj["plants"]}
        for sr in snaps:
            if sr["ipn"] != c["ipn"] and (not sr["base_mpn"] or sr["base_mpn"] != c["base_mpn"]):
                continue
            pcode = sr["plant_code"]
            cur = proj_plants.get(pcode, {})
            delta: Dict[str, Any] = {}
            changes_txt: List[str] = []

            for k in ("usable_qty", "qa_hold_qty", "blocked_scrap_qty", "cm_consignment_qty", "cm_turnkey_qty", "weekly_burn"):
                new_v = float(sr[k]) if sr[k] is not None else None
                old_v = float(cur[k]) if cur.get(k) is not None else None
                if new_v is not None and new_v != old_v:
                    delta[k] = new_v
                    changes_txt.append(f"{k}: {old_v}→{new_v}")

            if sr["burn_status"] != cur.get("burn_status"):
                delta["burn_status"] = sr["burn_status"]
            if sr["open_po_summary"] and sr["open_po_summary"] != cur.get("open_po_summary"):
                delta["open_po_summary"] = sr["open_po_summary"]
                changes_txt.append(f"PO={sr['open_po_summary']}")

            if delta:
                ev = append_event(
                    conn,
                    case_id=c["case_id"],
                    event_type="PLANT_SYNC",
                    actor_id=actor_id,
                    actor_role=actor_role,
                    source_channel="Plant Data Sync",
                    plant_code=pcode,
                    ripple_summary=f"Delta sync for {pcode}: {', '.join(changes_txt) or 'updated metadata'}.",
                    payload=delta,
                )
                emitted.append(ev)
    return {"synced_events": len(emitted), "events": emitted}
