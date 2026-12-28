"""Deterministic manufacturing math, unit/currency conversion, DoA selection, and MES cutover logic.

All functions in this module are pure and deterministic. No LLM arithmetic is permitted.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_FX_TO_USD: Dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "INR": 0.012,
    "GBP": 1.27,
    "JPY": 0.0067,
    "CNY": 0.14,
}


def calc_stock_cover(usable_qty: Optional[float], weekly_burn: Optional[float]) -> Optional[float]:
    """Calculate weeks of usable stock cover. Returns None if burn is missing or <= 0."""
    if usable_qty is None or weekly_burn is None or weekly_burn <= 0:
        return None
    return round(usable_qty / weekly_burn, 1)


def calc_critical_path_float(
    usable_qty: Optional[float],
    weekly_burn: Optional[float],
    qual_weeks: float,
    oem_review_weeks: float = 0.0,
) -> Dict[str, Optional[float]]:
    """Calculate backward critical-path float (cover - total_critical_path) and deficit gap."""
    cover = calc_stock_cover(usable_qty, weekly_burn)
    total_critical_wks = round(max(0.0, qual_weeks) + max(0.0, oem_review_weeks), 1)
    if cover is None:
        return {
            "cover_weeks": None,
            "critical_path_weeks": total_critical_wks,
            "float_weeks": None,
            "deficit_weeks": None,
        }
    float_wks = round(cover - total_critical_wks, 1)
    deficit_wks = round(max(0.0, total_critical_wks - cover), 1)
    return {
        "cover_weeks": cover,
        "critical_path_weeks": total_critical_wks,
        "float_weeks": float_wks,
        "deficit_weeks": deficit_wks,
    }


def convert_uom_to_ea(qty: float, uom: str, pack_qty_per_reel: Optional[float] = None) -> Tuple[float, Optional[str]]:
    """Convert REEL/BOX/PCS/EA quantities into EA using BOM pack quantity."""
    u = (uom or "EA").strip().upper()
    if u in ("EA", "PCS", "PC", "EACH", "UNIT", "UNITS"):
        return float(qty), None
    if u in ("REEL", "REELS", "RL", "BOX", "BOXES", "TRAY", "TRAYS"):
        if pack_qty_per_reel and pack_qty_per_reel > 0:
            return float(qty) * float(pack_qty_per_reel), None
        return float(qty), f"MISSING_PACK_QTY_FOR_{u}"
    return float(qty), f"UNKNOWN_UOM_{u}"


def convert_demand_to_weekly(qty: float, period: str) -> float:
    """Convert monthly/daily/weekly demand to weekly burn (monthly -> qty / 4.33)."""
    p = (period or "PER_WEEK").strip().upper()
    if p in ("PER_MONTH", "MONTHLY", "MONTH", "MO", "/MO"):
        return round(float(qty) / 4.33, 2)
    if p in ("PER_DAY", "DAILY", "DAY", "/DAY"):
        return round(float(qty) * 5.0, 2)
    if p in ("PER_QUARTER", "QUARTERLY", "QTR"):
        return round(float(qty) / 13.0, 2)
    return round(float(qty), 2)


def convert_currency_to_usd(
    amount: float,
    currency: str,
    fx_rates: Optional[Dict[str, float]] = None,
) -> Tuple[float, float]:
    """Convert monetary amount to USD using versioned FX rates. Returns (usd_amount, rate_used)."""
    rates = {**DEFAULT_FX_TO_USD, **(fx_rates or {})}
    cur = (currency or "USD").strip().upper()
    rate = rates.get(cur, 1.0)
    return round(float(amount) * rate, 2), rate


def calc_mes_breakpoint(new_start_dc_or_lot: str) -> Dict[str, str]:
    """Compute MES cutover breakpoint invariant: old_rev_end = new_rev_start - 1.

    Supports numeric date codes (e.g., '2714' or 'DC 2714' -> old_end='2713')
    and trailing-integer lot numbers (e.g., 'LOT-1050' -> old_end='LOT-1049').
    """
    raw = (new_start_dc_or_lot or "").strip()
    if not raw or raw.upper() in ("TBD", "N/A", "NULL"):
        return {"new_start": raw or "TBD", "old_end": "TBD"}

    m = re.search(r"(\d+)(?!.*\d)", raw)
    if not m:
        return {"new_start": raw, "old_end": f"PRE-{raw}"}
    num_str = m.group(1)
    val = int(num_str)
    prev_val = max(0, val - 1)
    prev_str = str(prev_val).zfill(len(num_str))
    old_end = raw[: m.start(1)] + prev_str + raw[m.end(1) :]
    return {"new_start": raw, "old_end": old_end}


def evaluate_asymmetric_doa(
    ltb_amount_usd: float,
    eo_amount_usd: float,
    playbook: Optional[Dict[str, Any]],
    employees: List[Dict[str, Any]],
    plant_code: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate NCNR LTB commitments and E&O write-offs independently (ASC 330 separation).

    Never bundles E&O write-off into LTB purchase order totals.
    """
    pb_ltb_cap = float((playbook or {}).get("ncnr_cap_usd", 50000.0))
    pb_eo_cap = float((playbook or {}).get("eo_writeoff_cap_usd", 10000.0))

    ltb_gate_required = ltb_amount_usd > pb_ltb_cap
    eo_gate_required = eo_amount_usd > pb_eo_cap

    def _find_approver(cap_field: str, amount: float) -> Optional[Dict[str, Any]]:
        candidates = []
        for emp in employees:
            cap = float(emp.get(cap_field) or 0.0)
            if cap < amount:
                continue
            plants = emp.get("primary_plants") or []
            plant_match = not plant_code or not plants or plant_code in plants or "ALL" in plants
            if plant_match:
                candidates.append(emp)
        if not candidates:
            # Fallback to any employee with sufficient cap across org
            candidates = [e for e in employees if float(e.get(cap_field) or 0.0) >= amount]
        candidates.sort(key=lambda e: float(e.get(cap_field) or 0.0))
        return candidates[0] if candidates else None

    ltb_approver = _find_approver("ncnr_ltb_cap_usd", ltb_amount_usd) if ltb_gate_required else None
    eo_approver = _find_approver("eo_writeoff_cap_usd", eo_amount_usd) if eo_gate_required else None

    return {
        "ltb_amount_usd": round(ltb_amount_usd, 2),
        "playbook_ltb_cap_usd": pb_ltb_cap,
        "ltb_doa_required": ltb_gate_required,
        "ltb_approver": ltb_approver,
        "eo_amount_usd": round(eo_amount_usd, 2),
        "playbook_eo_cap_usd": pb_eo_cap,
        "eo_doa_required": eo_gate_required,
        "eo_approver": eo_approver,
        "asc330_separated": True,
    }


def parse_flexible_date(raw: str, locale_hint: str = "DMY") -> Tuple[Optional[str], bool]:
    """Parse ISO, DD/MM/YYYY, MM/DD/YYYY, and DD-Mon-YYYY dates to ISO YYYY-MM-DD.

    Returns (iso_date_or_none, is_ambiguous).
    """
    s = (raw or "").strip()
    if not s or s.upper() in ("NULL", "N/A", "TBD", "#REF!"):
        return None, False

    # ISO YYYY-MM-DD
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        try:
            datetime.strptime(s, "%Y-%m-%d")
            return s, False
        except ValueError:
            return None, False

    # DD-Mon-YYYY (e.g. 15-May-2027)
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d"), False
        except ValueError:
            pass

    # Slash or dash numeric: DD/MM/YYYY vs MM/DD/YYYY
    m = re.match(r"^(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})$", s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if a > 12 and 1 <= b <= 12:
            # Unambiguous DD/MM/YYYY
            try:
                return datetime(y, b, a).strftime("%Y-%m-%d"), False
            except ValueError:
                return None, False
        if b > 12 and 1 <= a <= 12:
            # Unambiguous MM/DD/YYYY
            try:
                return datetime(y, a, b).strftime("%Y-%m-%d"), False
            except ValueError:
                return None, False
        if 1 <= a <= 12 and 1 <= b <= 12:
            # Ambiguous when a != b; use plant locale hint
            ambiguous = a != b
            try:
                if locale_hint.upper() == "MDY":
                    return datetime(y, a, b).strftime("%Y-%m-%d"), ambiguous
                return datetime(y, b, a).strftime("%Y-%m-%d"), ambiguous
            except ValueError:
                return None, False

    return None, False
