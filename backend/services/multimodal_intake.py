"""Multimodal Input Ingestion: Gemini Vision/Structured JSON Extraction + Offline Regex Fallback."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import uuid
from typing import Any, Dict, List, Optional, Tuple

from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from pypdf import PdfReader

from backend.services.plant_normalizer import normalize_base_mpn


UPLOAD_DIR = os.environ.get(
    "CHANGEFLOW_UPLOAD_DIR",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "uploads"),
)

_logger = logging.getLogger("changeflow.intake")


# ---------- PYDANTIC SCHEMAS FOR GEMINI STRUCTURED OUTPUT ----------
class _LLMField(BaseModel):
    key: str = Field(description="Canonical key: pcn_id, supplier, mpn, ltb_cutoff, cutover_date, unit_price, delta_weeks, or other")
    label: str = Field(description="Human-readable label")
    value: str = Field(description="Extracted value")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence 0.0 to 1.0")
    verbatim_quote: str = Field(description="Exact quote from source text")
    location: str = Field(default="body", description="Page, line, or section")


class _LLMProposedEvent(BaseModel):
    event_type: str = Field(description="One of: READING_FAIL, PLANT_SYNC, SCHEDULE_SLIP, AMENDMENT, EXTERNAL_REJECT, REALITY_UPDATE, BUDGET_LINE")
    plant_code: Optional[str] = Field(default=None, description="Plant code if mentioned, e.g. IN01, IN02, DE01")
    target_case_id: Optional[str] = Field(default=None, description="Matching PCN ID if mentioned")
    summary: str = Field(description="Concise 1-sentence operational summary")
    confidence: float = Field(ge=0.0, le=1.0)
    verbatim_quote: str = Field(description="Exact quote supporting this event")
    location: str = Field(default="body")
    delta_weeks: Optional[float] = Field(default=None)
    weekly_burn: Optional[float] = Field(default=None)
    reading_cat: Optional[str] = Field(default=None)
    reading_actual: Optional[str] = Field(default=None)


class _LLMIntakeResult(BaseModel):
    fields: List[_LLMField] = Field(default_factory=list)
    proposed_events: List[_LLMProposedEvent] = Field(default_factory=list)


def _get_genai_client() -> Optional[genai.Client]:
    key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if not key:
        return None
    return genai.Client(api_key=key)


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def extract_text_from_bytes(filename: str, mime_type: str, raw_bytes: bytes) -> str:
    """Extract text from PDF, image (tesseract OCR or Gemini Vision fallback), or text/email/CSV/JSON."""
    lower = filename.lower()
    if lower.endswith(".pdf") or "pdf" in (mime_type or "").lower():
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            pages = [p.extract_text() or "" for p in reader.pages]
            txt = "\n".join(pages).strip()
            if txt:
                return txt
        except Exception:
            pass

    if any(lower.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp")) or "image/" in (mime_type or "").lower():
        suffix = os.path.splitext(filename)[1] or ".png"
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
                tmp.write(raw_bytes)
                tmp.flush()
                proc = subprocess.run(["tesseract", tmp.name, "stdout"], capture_output=True, text=True, timeout=15)
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout.strip()
        except Exception:
            pass
        # Gemini Vision fallback for scanned reel labels / images
        client = _get_genai_client()
        if client is not None:
            try:
                img_mime = mime_type if mime_type and mime_type.startswith("image/") else "image/png"
                resp = client.models.generate_content(
                    model=os.environ.get("ADK_MODEL", "gemini-3.8-flash"),
                    contents=[
                        "Transcribe all visible text, part numbers, lot numbers, date codes, and quantities verbatim from this manufacturing image.",
                        types.Part.from_bytes(data=raw_bytes, mime_type=img_mime),
                    ],
                )
                if resp.text:
                    return resp.text.strip()
            except Exception as exc:
                _logger.warning("Gemini Vision OCR fallback failed: %s", exc)
        return ""

    return raw_bytes.decode("utf-8", errors="replace").strip()


def _llm_analyze_unstructured(text: str, filename: str, known_cases: Optional[List[Dict[str, Any]]] = None) -> Optional[_LLMIntakeResult]:
    """Use Gemini Structured JSON Output to extract fields and split multi-event dumps."""
    client = _get_genai_client()
    if client is None or not text.strip():
        return None
    case_hint = ""
    if known_cases:
        case_hint = "Known Active PCNs: " + ", ".join(f"{c['case_id']} ({c['base_mpn']}, {c['supplier']})" for c in known_cases[:10])
    prompt = (
        f"Analyze this manufacturing PCN / supply-chain / shop-floor input ({filename}).\n"
        f"{case_hint}\n\n"
        "1. Extract all structured fields (pcn_id, supplier, mpn, ltb_cutoff in YYYY-MM-DD if possible, cutover_date, unit_price, delta_weeks) "
        "with honest confidence (0.0-1.0) and exact verbatim_quote.\n"
        "2. If the text contains operational updates (e.g., schedule slip, shop-floor reading failure, weekly burn rate, OEM rejection, or CM stock/date-code confirmation), "
        "split each distinct update into a separate proposed_event.\n\n"
        f"INPUT:\n{text[:12000]}"
    )
    try:
        resp = client.models.generate_content(
            model=os.environ.get("ADK_MODEL", "gemini-3.8-flash"),
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=_LLMIntakeResult,
                temperature=0.0,
            ),
        )
        if resp.text:
            return _LLMIntakeResult.model_validate_json(resp.text)
    except Exception as exc:
        _logger.warning("Gemini structured extraction fallback triggered: %s", exc)
    return None


def _regex_extract_fields(text: str, filename: str) -> List[Dict[str, Any]]:
    fields: List[Dict[str, Any]] = []
    if not text:
        return fields

    def _add(key: str, label: str, m: Optional[re.Match], conf: float, loc: str = "body") -> None:
        if not m:
            return
        val = m.group(1).strip()
        fields.append(
            {
                "key": key,
                "label": label,
                "value": val,
                "confidence": conf,
                "needs_review": conf < 0.85,
                "verbatim_quote": m.group(0).strip()[:160],
                "source_file": filename,
                "location": loc,
            }
        )

    _add("pcn_id", "PCN / PDN ID", re.search(r"\b((?:PCN|PDN|EOL|SILENT)-[A-Z0-9-]{4,})\b", text, re.I), 0.96)
    _add("supplier", "Supplier", re.search(r"(?:Supplier|Manufacturer|From)\s*[:\-]\s*([^\n·,;]+)", text, re.I), 0.88)
    _add("mpn", "Affected MPN", re.search(r"(?:Affected\s*MPN|MPN|Part(?:\s*Number)?)\s*[:\-]\s*([A-Z0-9-]{5,})", text, re.I), 0.92)
    _add("ltb_cutoff", "LTB Cutoff", re.search(r"(?:LTB(?:\s*Cutoff|\s*Date)?)\s*[:\-]?\s*(20\d{2}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})", text, re.I), 0.86)
    _add("cutover_date", "Cutover Date", re.search(r"(?:Cutover(?:\s*Date)?|Effective)\s*[:\-]?\s*(?:DC\s*\d{4}\s*\()?(20\d{2}-\d{2}-\d{2})", text, re.I), 0.84)
    _add("unit_price", "Unit Price ($)", re.search(r"\$(\d+(?:\.\d{1,4})?)\s*(?:/\s*EA|per\s*unit|each)?", text, re.I), 0.80)
    _add("delta_weeks", "Schedule Slip (weeks)", re.search(r"\+\s*(\d+(?:\.\d+)?)\s*(?:w|wk|wks|weeks?)\b", text, re.I), 0.82)
    return fields


def extract_structured_fields(text: str, filename: str) -> List[Dict[str, Any]]:
    """Extract candidate fields via Gemini Structured JSON (with deterministic regex fallback)."""
    llm_res = _llm_analyze_unstructured(text, filename)
    if llm_res and llm_res.fields:
        return [
            {
                "key": f.key,
                "label": f.label,
                "value": f.value,
                "confidence": f.confidence,
                "needs_review": f.confidence < 0.85,
                "verbatim_quote": f.verbatim_quote[:160],
                "source_file": filename,
                "location": f.location,
            }
            for f in llm_res.fields
        ]
    return _regex_extract_fields(text, filename)


def _regex_split_events(
    cases: List[Dict[str, Any]],
    text: str,
    default_case_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if not text:
        return []

    def _guess_case(chunk: str) -> Optional[str]:
        low = chunk.lower()
        for c in cases:
            if c["case_id"].lower() in low or (c["base_mpn"] and c["base_mpn"].lower() in low) or (c["ipn"] and c["ipn"].lower() in low):
                return c["case_id"]
        return default_case_id

    def _guess_plant(chunk: str) -> Optional[str]:
        m = re.search(r"\b(IN01|IN02|DE01|MX01|US01)\b", chunk, re.I)
        if m:
            return m.group(1).upper()
        if "pune" in chunk.lower():
            return "IN01"
        if "chennai" in chunk.lower():
            return "IN02"
        if "stuttgart" in chunk.lower():
            return "DE01"
        return None

    raw_chunks = [ln.strip() for ln in re.split(r"\r?\n+", text) if len(ln.strip()) > 12]
    proposals: List[Dict[str, Any]] = []

    for idx, chunk in enumerate(raw_chunks, start=1):
        low = chunk.lower()
        pcode = _guess_plant(chunk)
        cid = _guess_case(chunk)

        m_fail = re.search(r"(AOI|SPI|Solderability|Whisker|Reflow|Feeder).*?(\d+(?:\.\d+)?%|\bFAIL\b)", chunk, re.I)
        if m_fail and any(w in low for w in ("fail", "spike", "false call", "exceed", "reject", ">")):
            proposals.append(
                {
                    "temp_id": f"PROP-{idx}",
                    "event_type": "READING_FAIL",
                    "target_case_id": cid,
                    "plant_code": pcode,
                    "summary": f"Shop-floor reading FAIL: {chunk[:140]}",
                    "confidence": 0.90,
                    "verbatim_quote": chunk[:180],
                    "location": f"line {idx}",
                    "payload": {
                        "reading_id": "RD-4" if "aoi" in low else f"RD-{idx}",
                        "cat": m_fail.group(1).upper(),
                        "actual": m_fail.group(2),
                        "status": "FAIL",
                    },
                }
            )
            continue

        m_burn = re.search(r"(?:burn|usage|consumption)\s*(?:is|=|:)?\s*(\d[\d,]*)\s*(?:/\s*wk|pcs/wk|ea/wk)?", chunk, re.I)
        if m_burn:
            burn_val = float(m_burn.group(1).replace(",", ""))
            proposals.append(
                {
                    "temp_id": f"PROP-{idx}",
                    "event_type": "PLANT_SYNC",
                    "target_case_id": cid,
                    "plant_code": pcode,
                    "summary": f"Confirm {pcode or 'plant'} weekly burn = {int(burn_val):,}/wk",
                    "confidence": 0.89,
                    "verbatim_quote": chunk[:180],
                    "location": f"line {idx}",
                    "payload": {"weekly_burn": burn_val, "burn_status": "OK"},
                }
            )
            continue

        m_slip = re.search(r"(?:delay|slip|push|extend).*?\+?\s*(\d+(?:\.\d+)?)\s*(?:w|wk|wks|weeks?)", chunk, re.I)
        if m_slip:
            dw = float(m_slip.group(1))
            proposals.append(
                {
                    "temp_id": f"PROP-{idx}",
                    "event_type": "SCHEDULE_SLIP",
                    "target_case_id": cid,
                    "plant_code": pcode,
                    "summary": f"Schedule slip +{dw}w: {chunk[:130]}",
                    "confidence": 0.87,
                    "verbatim_quote": chunk[:180],
                    "location": f"line {idx}",
                    "payload": {"delta_weeks": dw},
                }
            )
            continue

        if any(w in low for w in ("ppap", "pfmea", "oem", "srea")) and any(w in low for w in ("reject", "mismatch", "hold", "fail")):
            proposals.append(
                {
                    "temp_id": f"PROP-{idx}",
                    "event_type": "EXTERNAL_REJECT",
                    "target_case_id": cid,
                    "plant_code": pcode,
                    "summary": f"External OEM Gate Rejection: {chunk[:130]}",
                    "confidence": 0.86,
                    "verbatim_quote": chunk[:180],
                    "location": f"line {idx}",
                    "payload": {"gate_id": "EXT-1", "body": "OEM Customer", "doc": "AIAG PPAP Level 3", "note": chunk[:180]},
                }
            )
            continue

        if any(w in low for w in ("consignment", "dc ", "date code", "cage", "pre-cutover")):
            proposals.append(
                {
                    "temp_id": f"PROP-{idx}",
                    "event_type": "REALITY_UPDATE",
                    "target_case_id": cid,
                    "plant_code": pcode,
                    "summary": f"CM / Stock Date-Code Confirmation: {chunk[:140]}",
                    "confidence": 0.83,
                    "verbatim_quote": chunk[:180],
                    "location": f"line {idx}",
                    "payload": {"note": chunk},
                }
            )

    return proposals


def _convert_llm_events(llm_events: List[_LLMProposedEvent], default_case_id: Optional[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for idx, ev in enumerate(llm_events, start=1):
        payload: Dict[str, Any] = {}
        if ev.delta_weeks is not None:
            payload["delta_weeks"] = ev.delta_weeks
        if ev.weekly_burn is not None:
            payload["weekly_burn"] = ev.weekly_burn
            payload["burn_status"] = "OK"
        if ev.event_type == "READING_FAIL":
            payload["reading_id"] = "RD-4" if (ev.reading_cat or "").upper() == "AOI" else f"RD-{idx}"
            payload["cat"] = ev.reading_cat or "Shop-Floor"
            payload["actual"] = ev.reading_actual or ev.summary
            payload["status"] = "FAIL"
        elif ev.event_type == "EXTERNAL_REJECT":
            payload["gate_id"] = "EXT-1"
            payload["body"] = "OEM Customer"
            payload["doc"] = "AIAG PPAP Level 3"
            payload["note"] = ev.summary
        else:
            payload["note"] = ev.summary

        out.append(
            {
                "temp_id": f"PROP-{idx}",
                "event_type": ev.event_type,
                "target_case_id": ev.target_case_id or default_case_id,
                "plant_code": ev.plant_code,
                "summary": ev.summary,
                "confidence": ev.confidence,
                "verbatim_quote": ev.verbatim_quote[:180],
                "location": ev.location,
                "payload": payload,
            }
        )
    return out


def split_multi_events(
    conn: sqlite3.Connection,
    text: str,
    filename: str,
    default_case_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Split multi-topic chats/transcripts into separate proposed ledger events."""
    cases = [dict(r) for r in conn.execute("SELECT case_id, base_mpn, raw_mpn, ipn, supplier FROM pcn_cases").fetchall()]
    llm_res = _llm_analyze_unstructured(text, filename, cases)
    if llm_res and llm_res.proposed_events:
        return _convert_llm_events(llm_res.proposed_events, default_case_id)
    return _regex_split_events(cases, text, default_case_id)


def resolve_entity_and_classify(
    conn: sqlite3.Connection,
    text: str,
    filename: str,
    extracted_fields: List[Dict[str, Any]],
) -> Tuple[str, str, Optional[str]]:
    """Match (Supplier, Base MPN, PCN ID) to classify NEW_PCN, AMENDMENT, EVIDENCE, or SILENT_ALERT."""
    field_map = {f["key"]: f["value"] for f in extracted_fields}
    pcn_id = (field_map.get("pcn_id") or "").upper()
    raw_mpn = (field_map.get("mpn") or "").upper()
    base_mpn = normalize_base_mpn(raw_mpn)
    low = f"{filename} {text}".lower()

    cases = [dict(r) for r in conn.execute("SELECT * FROM pcn_cases").fetchall()]
    matched_case: Optional[Dict[str, Any]] = None
    for c in cases:
        if pcn_id and c["case_id"].upper() == pcn_id:
            matched_case = c
            break
        if base_mpn and len(base_mpn) >= 5 and c["base_mpn"].upper() == base_mpn:
            matched_case = c
            break
        if c["case_id"].lower() in low or (c["base_mpn"] and c["base_mpn"].lower() in low) or (c["ipn"] and c["ipn"].lower() in low):
            matched_case = c
            break

    is_amendment = any(k in low for k in ("amendment", "rev ", "revised", "update #", "delay"))
    is_silent = any(k in low for k in ("nrnd_no_official_pcn", "silent nrnd", "silent_alert"))

    if matched_case:
        if is_amendment:
            return "AMENDMENT", "amend_pcn", matched_case["case_id"]
        return "EVIDENCE", "file_pcn", matched_case["case_id"]

    if is_silent:
        return "SILENT_ALERT", "new_pcn", None

    if any(k in low for k in ("pcn", "pdn", "eol", "nrnd", "ltb", "fab transfer", "assembly site", "change notice")):
        return "NEW_PCN", "new_pcn", None

    return "EVIDENCE", "file_pcn", cases[0]["case_id"] if cases else None


def ingest_to_inbox(
    conn: sqlite3.Connection,
    filename: str,
    mime_type: str,
    raw_bytes: bytes,
    source_channel: str,
) -> Dict[str, Any]:
    """Ingest file or pasted text into Inbox with SHA-256 deduplication and extraction."""
    sha = compute_sha256(raw_bytes)
    existing = conn.execute("SELECT * FROM inbox_items WHERE sha256 = ?", (sha,)).fetchone()
    if existing:
        d = dict(existing)
        d["duplicate"] = True
        d["extracted_fields"] = json.loads(d.pop("extracted_fields_json") or "[]")
        d["proposed_events"] = json.loads(d.pop("proposed_events_json") or "[]")
        return d

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    obj_id = f"INB-{uuid.uuid4().hex[:8].upper()}"
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    storage_path = os.path.join(UPLOAD_DIR, f"{obj_id}_{safe_name}")
    with open(storage_path, "wb") as f:
        f.write(raw_bytes)

    content_text = extract_text_from_bytes(filename, mime_type, raw_bytes)
    cases = [dict(r) for r in conn.execute("SELECT case_id, base_mpn, raw_mpn, ipn, supplier FROM pcn_cases").fetchall()]
    llm_res = _llm_analyze_unstructured(content_text, filename, cases)

    if llm_res and llm_res.fields:
        extracted = [
            {
                "key": f.key,
                "label": f.label,
                "value": f.value,
                "confidence": f.confidence,
                "needs_review": f.confidence < 0.85,
                "verbatim_quote": f.verbatim_quote[:160],
                "source_file": filename,
                "location": f.location,
            }
            for f in llm_res.fields
        ]
    else:
        extracted = _regex_extract_fields(content_text, filename)

    classification, suggested_action, suggested_case_id = resolve_entity_and_classify(
        conn, content_text, filename, extracted
    )
    if llm_res and llm_res.proposed_events:
        proposed_events = _convert_llm_events(llm_res.proposed_events, suggested_case_id)
    else:
        proposed_events = _regex_split_events(cases, content_text, suggested_case_id)

    conn.execute(
        """
        INSERT INTO inbox_items (
            object_id, sha256, filename, source_channel, mime_type, size_bytes,
            content_text, storage_path, status, classification, suggested_action,
            suggested_case_id, extracted_fields_json, proposed_events_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
        """,
        (
            obj_id,
            sha,
            filename,
            source_channel,
            mime_type or "text/plain",
            len(raw_bytes),
            content_text,
            storage_path,
            classification,
            suggested_action,
            suggested_case_id,
            json.dumps(extracted),
            json.dumps(proposed_events),
        ),
    )

    return {
        "object_id": obj_id,
        "sha256": sha,
        "filename": filename,
        "source_channel": source_channel,
        "mime_type": mime_type,
        "size_bytes": len(raw_bytes),
        "content_text": content_text,
        "status": "pending",
        "classification": classification,
        "suggested_action": suggested_action,
        "suggested_case_id": suggested_case_id,
        "extracted_fields": extracted,
        "proposed_events": proposed_events,
        "duplicate": False,
    }
