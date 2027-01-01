"""FastAPI Production Backend for ChangeFlow — Folder-First PCN-to-Readiness Platform."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"), override=False)
load_dotenv(override=False)

from backend.db import get_conn, init_db, reset_current_workspace, set_current_workspace
from backend.mcp_server import handle_jsonrpc
from backend.services.ai_orchestrator import generate_inline_assist, handle_ai_command
from backend.services.auth import (
    VALID_ROLES,
    approve_access_request,
    create_invite,
    create_workspace_and_invite,
    decode_access_token,
    get_auth_status,
    list_access_requests,
    list_invites,
    signin_user,
    signup_user,
    submit_access_request,
)
from backend.services.background_jobs import (
    append_ai_message,
    create_ai_session,
    delete_ai_session,
    enqueue_background_job,
    get_ai_session_messages,
    get_background_job,
    list_ai_sessions,
    list_background_jobs,
)
from backend.services.copilot import answer_grounded_question
from backend.services.deterministic_math import calc_mes_breakpoint
from backend.services.doa_router import import_employees_table, list_employees, resolve_owner
from backend.services.ledger import append_event, project_case
from backend.services.multimodal_intake import (
    compute_sha256,
    extract_structured_fields,
    extract_text_from_bytes,
    ingest_to_inbox,
)
from backend.services.plant_normalizer import (
    ingest_plant_data,
    normalize_base_mpn,
    sync_plant_data_to_active_cases,
)
from backend.services.rule_engine import (
    ensure_default_rules,
    evaluate_event_rules,
    import_sla_rules_json,
    list_sla_rules,
    run_sla_sweep,
)


async def _periodic_sla_worker() -> None:
    interval = int(os.environ.get("CHANGEFLOW_SLA_INTERVAL_SEC", "300"))
    while True:
        await asyncio.sleep(interval)
        try:
            with get_conn() as conn:
                run_sla_sweep(conn)
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with get_conn() as conn:
        ensure_default_rules(conn)
    task = asyncio.create_task(_periodic_sla_worker())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="DeltaLedger Production API", version="1.0.0", lifespan=lifespan)

_cors_origins = [
    o.strip()
    for o in os.environ.get("CHANGEFLOW_CORS_ORIGINS", "*").split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
@app.get("/api/health")
def health_check() -> Dict[str, str]:
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}") from exc
    return {"status": "ok", "version": "1.0.0"}

FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")


@app.middleware("http")
async def workspace_context_middleware(request: Request, call_next):
    tok = set_current_workspace("WS-DEFAULT")
    try:
        return await call_next(request)
    finally:
        reset_current_workspace(tok)


async def get_actor(authorization: Optional[str] = Header(default=None)) -> Dict[str, str]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication required (Bearer token missing)")
    token = authorization.split(" ", 1)[1].strip()
    try:
        claims = decode_access_token(token)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired session token") from exc
    ws_id = claims.get("ws") or "WS-DEFAULT"
    set_current_workspace(ws_id)
    return {
        "role": claims["role"],
        "actor_id": claims["sub"],
        "email": claims["email"],
        "name": claims["name"],
        "workspace_id": ws_id,
        "workspace_name": claims.get("ws_name") or ws_id,
    }


def require_writer(actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, str]:
    if actor["role"] == "Read-Only Auditor":
        raise HTTPException(status_code=403, detail="Read-Only Auditor cannot perform mutations.")
    return actor


def require_admin(actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, str]:
    if actor["role"] != "CCB Admin":
        raise HTTPException(status_code=403, detail="CCB Admin role required.")
    return actor


def require_platform_admin(x_platform_admin_key: Optional[str] = Header(default=None)) -> str:
    expected = (os.environ.get("PLATFORM_ADMIN_KEY") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="PLATFORM_ADMIN_KEY is not configured on the server.")
    if not x_platform_admin_key or not hmac.compare_digest(x_platform_admin_key.strip(), expected):
        raise HTTPException(status_code=401, detail="Invalid Platform Admin Key.")
    return "platform-owner"


class SignupReq(BaseModel):
    email: str
    password: str
    name: str
    role: str = "CCB Admin"
    invite_code: Optional[str] = None


class SigninReq(BaseModel):
    email: str
    password: str


class CreateInviteReq(BaseModel):
    role: str = "SQE Quality"


class AccessRequestReq(BaseModel):
    name: str
    email: str
    company: str
    notes: str = ""


class CreateWorkspaceReq(BaseModel):
    name: str
    role: str = "CCB Admin"


@app.get("/api/auth/status")
def auth_status() -> Dict[str, Any]:
    return get_auth_status()


@app.post("/api/auth/signup")
def auth_signup(req: SignupReq) -> Dict[str, Any]:
    try:
        return signup_user(req.email, req.password, req.name, req.role, req.invite_code)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/auth/signin")
def auth_signin(req: SigninReq) -> Dict[str, Any]:
    try:
        return signin_user(req.email, req.password)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@app.get("/api/auth/me")
def auth_me(actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    return {
        "user": {
            "user_id": actor["actor_id"],
            "email": actor["email"],
            "name": actor["name"],
            "role": actor["role"],
            "workspace_id": actor["workspace_id"],
            "workspace_name": actor["workspace_name"],
        },
        "valid_roles": VALID_ROLES,
    }


@app.post("/api/auth/invites")
def auth_create_invite(req: CreateInviteReq, actor: Dict[str, str] = Depends(require_admin)) -> Dict[str, Any]:
    try:
        return create_invite(req.role, actor["email"], workspace_id=actor["workspace_id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/auth/invites")
def auth_list_invites(actor: Dict[str, str] = Depends(require_admin)) -> Dict[str, Any]:
    return {"invites": list_invites(workspace_id=actor["workspace_id"])}


@app.post("/api/access-requests")
def public_submit_access_request(req: AccessRequestReq) -> Dict[str, Any]:
    try:
        return submit_access_request(req.name, req.email, req.company, req.notes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/access-requests")
def platform_list_access_requests(_: str = Depends(require_platform_admin)) -> Dict[str, Any]:
    return {"requests": list_access_requests()}


@app.post("/api/access-requests/{request_id}/approve")
def platform_approve_access_request(
    request_id: str,
    req: CreateInviteReq,
    operator: str = Depends(require_platform_admin),
) -> Dict[str, Any]:
    try:
        return approve_access_request(request_id, operator, req.role)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/platform/workspaces")
def platform_create_workspace(
    req: CreateWorkspaceReq,
    operator: str = Depends(require_platform_admin),
) -> Dict[str, Any]:
    try:
        return create_workspace_and_invite(req.name, created_by=operator, role=req.role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------- REQUEST MODELS ----------
class PasteInboxReq(BaseModel):
    title: Optional[str] = None
    source_channel: str = "Email"
    content_text: str


class FileInboxReq(BaseModel):
    case_id: str


class ConfirmProposedEventReq(BaseModel):
    temp_id: str
    case_id: Optional[str] = None


class ParseNoticeReq(BaseModel):
    text: str
    filename: str = "pasted_notice.txt"


class CreateCaseReq(BaseModel):
    case_id: str
    supplier: str
    raw_mpn: str
    ipn: Optional[str] = None
    title: str
    route_class: str = "Route B — Qual Required"
    ack_deadline: Optional[str] = None
    ltb_cutoff: Optional[str] = None
    cutover_date: Optional[str] = None
    qual_weeks: float = 8.0
    oem_review_weeks: float = 4.0
    rev_exposed_usd: float = 0.0
    plant_code: Optional[str] = None
    raw_text: Optional[str] = None
    inbox_object_id: Optional[str] = None


class PasteNoteReq(BaseModel):
    title: Optional[str] = None
    source_channel: str = "WhatsApp Message"
    content_text: str


class LogEventReq(BaseModel):
    event_type: str = "REALITY_UPDATE"
    summary: str
    source_channel: str = "Email"
    plant_code: Optional[str] = None
    supersedes_event_id: Optional[str] = None
    payload: Dict[str, Any] = {}


class ReadingDecisionReq(BaseModel):
    status: str
    actual: Optional[str] = None


class ApprovalDecisionReq(BaseModel):
    decision: str
    draft: Optional[str] = None


class CreateTaskReq(BaseModel):
    title: str
    owner_id: Optional[str] = None
    role: Optional[str] = None
    plant_code: Optional[str] = None
    due: str = "TBD"
    priority: str = "Blocking"
    sla_hours: int = 48
    escalate_after_hours: int = 72


class ReassignTaskReq(BaseModel):
    owner_id: str


class CompleteTaskReq(BaseModel):
    done: bool = True


class CutoverGateReq(BaseModel):
    gate_active: Optional[bool] = None
    breakpoint_new_start: Optional[str] = None
    disposition: Optional[str] = None


class PlantTablePasteReq(BaseModel):
    table_name: str
    raw_text: str
    source_type: str = "Paste"


class PlantTableRowsUpdateReq(BaseModel):
    columns: List[str]
    rows: List[List[str]]


class PlaybookUpsertReq(BaseModel):
    plant_code: str
    name: str
    standard: str = ""
    pattern: str = ""
    notice_days: int = 90
    ncnr_cap_usd: float = 50000.0
    eo_writeoff_cap_usd: float = 10000.0
    requires_oem_psw: bool = False
    bans_bright_sn: bool = False
    locale_date_hint: str = "DMY"


class ImportTextReq(BaseModel):
    filename: str = "import.csv"
    raw_text: str


class CopilotAskReq(BaseModel):
    question: str
    case_id: Optional[str] = None


# ---------- WORKSPACE ----------
@app.get("/api/workspace")
def get_workspace(actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    with get_conn() as conn:
        case_rows = conn.execute("SELECT case_id FROM pcn_cases ORDER BY created_at DESC").fetchall()
        cases = [project_case(conn, r["case_id"]) for r in case_rows]
        cases = [c for c in cases if c is not None]

        inbox_rows = conn.execute("SELECT * FROM inbox_items WHERE status = 'pending' ORDER BY created_at DESC").fetchall()
        inbox = []
        for r in inbox_rows:
            d = dict(r)
            d["extracted_fields"] = json.loads(d.pop("extracted_fields_json") or "[]")
            d["proposed_events"] = json.loads(d.pop("proposed_events_json") or "[]")
            inbox.append(d)

        pd_rows = conn.execute("SELECT * FROM plant_data_tables ORDER BY last_synced_at DESC").fetchall()
        plant_tables = []
        for r in pd_rows:
            d = dict(r)
            d["columns"] = json.loads(d.pop("columns_json") or "[]")
            d["rows"] = json.loads(d.pop("rows_json") or "[]")
            d["anomalies"] = json.loads(d.pop("anomalies_json") or "[]")
            d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
            plant_tables.append(d)

        playbooks = [dict(r) for r in conn.execute("SELECT * FROM playbooks ORDER BY plant_code").fetchall()]
        employees = list_employees(conn)
        rules = list_sla_rules(conn)
        open_pos = [dict(r) for r in conn.execute("SELECT * FROM open_pos").fetchall()]
        bom_aml = [dict(r) for r in conn.execute("SELECT * FROM bom_aml").fetchall()]

        return {
            "inbox": inbox,
            "cases": cases,
            "plant_data_tables": plant_tables,
            "playbooks": playbooks,
            "employees": employees,
            "sla_rules": rules,
            "open_pos": open_pos,
            "bom_aml": bom_aml,
        }


# ---------- INBOX ----------
@app.post("/api/inbox/upload")
async def upload_inbox_file(
    file: UploadFile = File(...),
    source_channel: str = Form(default="File Upload"),
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    raw = await file.read()
    with get_conn() as conn:
        return ingest_to_inbox(conn, file.filename or "upload.bin", file.content_type or "application/octet-stream", raw, source_channel)


@app.post("/api/inbox/paste")
def paste_inbox_text(
    req: PasteInboxReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    fname = req.title or f"{req.source_channel.split()[0]}_{uuid.uuid4().hex[:5]}.txt"
    with get_conn() as conn:
        return ingest_to_inbox(conn, fname, "text/plain", req.content_text.encode("utf-8"), req.source_channel)


@app.post("/api/inbox/{object_id}/file")
def file_inbox_item(
    object_id: str,
    req: FileInboxReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        item = conn.execute("SELECT * FROM inbox_items WHERE object_id = ?", (object_id,)).fetchone()
        if not item:
            raise HTTPException(status_code=404, detail="Inbox item not found")
        case = conn.execute("SELECT * FROM pcn_cases WHERE case_id = ?", (req.case_id,)).fetchone()
        if not case:
            raise HTTPException(status_code=404, detail="Target PCN case not found")

        fid = f"FIL-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """
            INSERT INTO case_files (id, case_id, filename, file_type, size_bytes, sha256, source_channel, content_text, storage_path, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fid, req.case_id, item["filename"], item["mime_type"], item["size_bytes"],
                item["sha256"], item["source_channel"], item["content_text"], item["storage_path"],
                f"{item['source_channel']} · Filed from Inbox",
            ),
        )
        conn.execute("UPDATE inbox_items SET status = 'filed' WHERE object_id = ?", (object_id,))
        ev = append_event(
            conn,
            case_id=req.case_id,
            event_type="INPUT_ADDED",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel=item["source_channel"],
            source_object_id=object_id,
            ripple_summary=f"Filed {item['filename']} into Original Files.",
            payload={"file_id": fid, "filename": item["filename"]},
        )
        return {"filed": True, "event": ev}


@app.post("/api/inbox/{object_id}/confirm-event")
def confirm_inbox_proposed_event(
    object_id: str,
    req: ConfirmProposedEventReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        item = conn.execute("SELECT * FROM inbox_items WHERE object_id = ?", (object_id,)).fetchone()
        if not item:
            raise HTTPException(status_code=404, detail="Inbox item not found")
        props = json.loads(item["proposed_events_json"] or "[]")
        prop = next((p for p in props if p.get("temp_id") == req.temp_id), None)
        if not prop:
            raise HTTPException(status_code=404, detail="Proposed event not found")
        cid = req.case_id or prop.get("target_case_id")
        if not cid:
            raise HTTPException(status_code=400, detail="Target case_id is required")

        ev = append_event(
            conn,
            case_id=cid,
            event_type=prop["event_type"],
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel=item["source_channel"],
            source_object_id=object_id,
            plant_code=prop.get("plant_code"),
            ripple_summary=prop.get("summary", ""),
            payload={**prop.get("payload", {}), "verbatim_quote": prop.get("verbatim_quote")},
        )
        ripples = evaluate_event_rules(conn, cid, ev, actor["actor_id"], actor["role"])
        remaining = [p for p in props if p.get("temp_id") != req.temp_id]
        conn.execute(
            "UPDATE inbox_items SET proposed_events_json = ?, status = ? WHERE object_id = ?",
            (json.dumps(remaining), "pending" if remaining else "filed", object_id),
        )
        return {"committed": ev, "ripples": ripples, "remaining_proposals": len(remaining)}


@app.delete("/api/inbox/{object_id}")
def discard_inbox_item(
    object_id: str,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        conn.execute("UPDATE inbox_items SET status = 'discarded' WHERE object_id = ?", (object_id,))
        return {"discarded": True}


# ---------- PCN CASES ----------
@app.post("/api/cases/parse-text")
def parse_notice_text(req: ParseNoticeReq, actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    fields = extract_structured_fields(req.text, req.filename)
    return {"extracted_fields": fields}


@app.post("/api/cases")
def create_pcn_case(
    req: CreateCaseReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    cid = req.case_id.strip().upper()
    raw_mpn = req.raw_mpn.strip().upper()
    base_mpn = normalize_base_mpn(raw_mpn)
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM pcn_cases WHERE case_id = ?", (cid,)).fetchone():
            raise HTTPException(status_code=409, detail=f"Case {cid} already exists")

        # Lookup IPN & revenue exposure from BOM/AML if not supplied
        ipn = (req.ipn or "").strip().upper()
        rev_exposed = req.rev_exposed_usd
        bom_rows = conn.execute(
            "SELECT * FROM bom_aml WHERE base_mpn = ? OR raw_mpn = ? OR ipn = ?",
            (base_mpn, raw_mpn, ipn),
        ).fetchall()
        if bom_rows:
            if not ipn:
                ipn = bom_rows[0]["ipn"]
            if rev_exposed <= 0:
                rev_exposed = sum(float(r["annual_rev_usd"] or 0) for r in bom_rows)
        if not ipn:
            ipn = f"IPN-{uuid.uuid4().hex[:5].upper()}"

        folder_name = f"{cid}_{req.supplier.split()[0]}_{base_mpn[:10]}"
        severity = "critical" if req.route_class.startswith("Route C") else "warning"
        conn.execute(
            """
            INSERT INTO pcn_cases (
                case_id, folder_name, supplier, base_mpn, raw_mpn, ipn, title,
                route_class, status, severity, ack_deadline, ltb_cutoff, cutover_date,
                qual_weeks, oem_review_weeks, rev_exposed_usd, change_vectors_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cid, folder_name, req.supplier, base_mpn, raw_mpn, ipn, req.title,
                req.route_class, severity, req.ack_deadline, req.ltb_cutoff, req.cutover_date,
                req.qual_weeks, req.oem_review_weeks, rev_exposed, json.dumps([req.title]),
            ),
        )

        # Attach notice file if provided or from inbox
        if req.inbox_object_id:
            inb = conn.execute("SELECT * FROM inbox_items WHERE object_id = ?", (req.inbox_object_id,)).fetchone()
            if inb:
                conn.execute(
                    """
                    INSERT INTO case_files (id, case_id, filename, file_type, size_bytes, sha256, source_channel, content_text, storage_path, meta)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Supplier Notice · From Inbox')
                    """,
                    (f"FIL-{uuid.uuid4().hex[:8].upper()}", cid, inb["filename"], inb["mime_type"], inb["size_bytes"], inb["sha256"], inb["source_channel"], inb["content_text"], inb["storage_path"]),
                )
                conn.execute("UPDATE inbox_items SET status = 'filed' WHERE object_id = ?", (req.inbox_object_id,))
        elif req.raw_text:
            raw_b = req.raw_text.encode("utf-8")
            conn.execute(
                """
                INSERT INTO case_files (id, case_id, filename, file_type, size_bytes, sha256, source_channel, content_text, meta)
                VALUES (?, ?, ?, 'text/plain', ?, ?, 'PCN Creation', ?, 'Supplier Notice · Pasted')
                """,
                (f"FIL-{uuid.uuid4().hex[:8].upper()}", cid, f"{cid}_Notice.txt", len(raw_b), compute_sha256(raw_b), req.raw_text),
            )

        extracted = extract_structured_fields(req.raw_text or req.title, f"{cid}_Notice.txt")
        append_event(
            conn,
            case_id=cid,
            event_type="EXTRACTION",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="PCN Creation",
            plant_code=req.plant_code,
            ripple_summary="Initialized PCN folder, linked matching Plant Data/BOM, and applied Playbook defaults.",
            payload={
                "qual_weeks": req.qual_weeks,
                "oem_review_weeks": req.oem_review_weeks,
                "extracted_fields": extracted,
            },
        )

        # Spawn initial triage task via org directory router
        routed = resolve_owner(conn, req.plant_code, "SQE Quality")
        append_event(
            conn,
            case_id=cid,
            event_type="TASK_ASSIGN",
            actor_id="system",
            actor_role="System",
            source_channel="Playbook Triage",
            plant_code=req.plant_code,
            ripple_summary=f"Created initial triage task → {routed['owner_id']}. {routed['note']}",
            payload={
                "task_id": f"T-{uuid.uuid4().hex[:5].upper()}",
                "title": f"Verify supplier notice & technical change vectors for {cid}",
                "owner_id": routed["owner_id"],
                "delegated_from": routed["delegated_from"],
                "priority": "Blocking",
                "due": req.ack_deadline or "TBD",
                "sla_hours": 48,
                "escalate_after_hours": 72,
                "escalation_manager_id": routed["escalation_manager_id"],
            },
        )
        return project_case(conn, cid) or {"case_id": cid}


@app.get("/api/cases/{case_id}")
def get_case_detail(case_id: str, actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    with get_conn() as conn:
        proj = project_case(conn, case_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Case not found")
        return proj


@app.post("/api/cases/{case_id}/files")
async def add_case_file(
    case_id: str,
    file: Optional[UploadFile] = File(default=None),
    title: Optional[str] = Form(default=None),
    source_channel: str = Form(default="Original Files"),
    content_text: Optional[str] = Form(default=None),
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM pcn_cases WHERE case_id = ?", (case_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Case not found")
        if file is not None:
            raw = await file.read()
            fname = file.filename or "attachment"
            mime = file.content_type or "application/octet-stream"
            text = extract_text_from_bytes(fname, mime, raw)
        else:
            text = (content_text or "").strip()
            raw = text.encode("utf-8")
            fname = title or f"Note_{uuid.uuid4().hex[:5]}.txt"
            mime = "text/plain"

        fid = f"FIL-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """
            INSERT INTO case_files (id, case_id, filename, file_type, size_bytes, sha256, source_channel, content_text, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (fid, case_id, fname, mime, len(raw), compute_sha256(raw), source_channel, text, f"{source_channel} · Added"),
        )
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="INPUT_ADDED",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel=source_channel,
            source_object_id=fid,
            ripple_summary=f"Stored {fname} in Original Files.",
            payload={"file_id": fid, "filename": fname},
        )
        return {"file_id": fid, "event": ev}


@app.post("/api/cases/{case_id}/events")
def log_case_event(
    case_id: str,
    req: LogEventReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM pcn_cases WHERE case_id = ?", (case_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Case not found")
        ev = append_event(
            conn,
            case_id=case_id,
            event_type=req.event_type,
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel=req.source_channel,
            plant_code=req.plant_code,
            supersedes_event_id=req.supersedes_event_id,
            ripple_summary=req.summary,
            payload={**req.payload, "summary": req.summary},
        )
        ripples = evaluate_event_rules(conn, case_id, ev, actor["actor_id"], actor["role"])
        return {"event": ev, "ripples": ripples}


@app.post("/api/cases/{case_id}/readings/{reading_id}")
def decide_reading(
    case_id: str,
    reading_id: str,
    req: ReadingDecisionReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    st = req.status.upper()
    if st not in ("PASS", "FAIL", "PENDING"):
        raise HTTPException(status_code=400, detail="Invalid reading status")
    et = "READING_PASS" if st == "PASS" else "READING_FAIL" if st == "FAIL" else "READING_CREATED"
    with get_conn() as conn:
        proj = project_case(conn, case_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Case not found")
        rd = next((r for r in proj["readings"] if r["id"] == reading_id), None)
        cat = rd["cat"] if rd else reading_id
        ev = append_event(
            conn,
            case_id=case_id,
            event_type=et,
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Shop-Floor & Readings",
            ripple_summary=f"{cat} reading marked {st}.",
            payload={"reading_id": reading_id, "cat": cat, "status": st, "actual": req.actual or st},
        )
        ripples = evaluate_event_rules(conn, case_id, ev, actor["actor_id"], actor["role"])
        return {"event": ev, "ripples": ripples}


@app.post("/api/cases/{case_id}/approvals/{approval_id}/decide")
def decide_approval(
    case_id: str,
    approval_id: str,
    req: ApprovalDecisionReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="APPROVAL_DECISION",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Approvals & Tasks",
            ripple_summary=f"Approval {approval_id} marked {req.decision}.",
            payload={"approval_id": approval_id, "decision": req.decision, "draft": req.draft},
        )
        return {"event": ev}


@app.post("/api/cases/{case_id}/tasks")
def create_case_task(
    case_id: str,
    req: CreateTaskReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM pcn_cases WHERE case_id = ?", (case_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Case not found")
        owner_id = req.owner_id
        delegated_from = None
        esc_mgr = None
        if not owner_id:
            routed = resolve_owner(conn, req.plant_code, req.role or "SQE Quality")
            owner_id = routed["owner_id"]
            delegated_from = routed["delegated_from"]
            esc_mgr = routed["escalation_manager_id"]

        tid = f"T-{uuid.uuid4().hex[:5].upper()}"
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="TASK_ASSIGN",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Task Assignment",
            plant_code=req.plant_code,
            ripple_summary=f"Assigned '{req.title}' → {owner_id}.",
            payload={
                "task_id": tid,
                "title": req.title,
                "owner_id": owner_id,
                "delegated_from": delegated_from,
                "due": req.due,
                "priority": req.priority,
                "sla_hours": req.sla_hours,
                "escalate_after_hours": req.escalate_after_hours,
                "escalation_manager_id": esc_mgr,
            },
        )
        return {"task_id": tid, "event": ev}


@app.post("/api/cases/{case_id}/tasks/{task_id}/complete")
def complete_case_task(
    case_id: str,
    task_id: str,
    req: CompleteTaskReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="TASK_COMPLETE",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Tasks",
            ripple_summary=f"Task {task_id} {'completed and locked' if req.done else 'reopened'}.",
            payload={"task_id": task_id, "done": req.done},
        )
        return {"event": ev}


@app.post("/api/cases/{case_id}/tasks/{task_id}/reassign")
def reassign_case_task(
    case_id: str,
    task_id: str,
    req: ReassignTaskReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="TASK_REASSIGN",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Team & Pending",
            ripple_summary=f"Reassigned task {task_id} → {req.owner_id}.",
            payload={"task_id": task_id, "owner_id": req.owner_id},
        )
        return {"event": ev}


@app.post("/api/cases/{case_id}/tasks/{task_id}/nudge")
def nudge_case_task(
    case_id: str,
    task_id: str,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="NUDGE",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Team & Pending",
            ripple_summary=f"Sent SLA reminder for task {task_id}.",
            payload={"task_id": task_id},
        )
        return {"event": ev}


@app.post("/api/cases/{case_id}/plants/{plant_code}/cutover")
def update_cutover_gate(
    case_id: str,
    plant_code: str,
    req: CutoverGateReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    bp = calc_mes_breakpoint(req.breakpoint_new_start) if req.breakpoint_new_start else None
    with get_conn() as conn:
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="FLOOR_GATE",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Cutover & Audit",
            plant_code=plant_code.upper(),
            ripple_summary=f"Updated {plant_code.upper()} cutover gate" + (f" (breakpoint {bp['old_end']} → {bp['new_start']})" if bp else "."),
            payload={
                "gate_active": req.gate_active if req.gate_active is not None else True,
                "breakpoint_new_start": req.breakpoint_new_start,
                "disposition": req.disposition,
            },
        )
        return {"event": ev, "breakpoint": bp}


@app.post("/api/cases/{case_id}/archive")
def archive_case(
    case_id: str,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        conn.execute("UPDATE pcn_cases SET status = 'archived' WHERE case_id = ?", (case_id,))
        ev = append_event(
            conn,
            case_id=case_id,
            event_type="FACT_LOCKED",
            actor_id=actor["actor_id"],
            actor_role=actor["role"],
            source_channel="Cutover & Audit",
            ripple_summary="Moved PCN to Completed Archive.",
            payload={"archived": True},
        )
        return {"archived": True, "event": ev}


# ---------- PLANT DATA ----------
@app.post("/api/plant-data/upload")
async def upload_plant_data(
    file: Optional[UploadFile] = File(default=None),
    table_name: Optional[str] = Form(default=None),
    raw_text: Optional[str] = Form(default=None),
    source_type: str = Form(default="Upload"),
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    if file is not None:
        raw = (await file.read()).decode("utf-8", errors="replace")
        tname = table_name or file.filename or "Plant_Data.csv"
    else:
        raw = raw_text or ""
        tname = table_name or "Pasted_Plant_Data.csv"
    with get_conn() as conn:
        return ingest_plant_data(conn, tname, raw, source_type)


@app.post("/api/plant-data/paste")
def paste_plant_data(
    req: PlantTablePasteReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        return ingest_plant_data(conn, req.table_name, req.raw_text, req.source_type)


@app.put("/api/plant-data/{table_name}/rows")
def update_plant_data_rows(
    table_name: str,
    req: PlantTableRowsUpdateReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    import csv as _csv
    import io as _io

    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow(req.columns)
    for r in req.rows:
        w.writerow(r)
    with get_conn() as conn:
        return ingest_plant_data(conn, table_name, buf.getvalue(), "Inline Edit")


@app.post("/api/plant-data/sync")
def sync_plant_data(actor: Dict[str, str] = Depends(require_writer)) -> Dict[str, Any]:
    with get_conn() as conn:
        return sync_plant_data_to_active_cases(conn, actor["actor_id"], actor["role"])


# ---------- PLAYBOOKS, EMPLOYEES & SLA RULES ----------
@app.post("/api/playbooks")
def upsert_playbook(
    req: PlaybookUpsertReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    pcode = req.plant_code.strip().upper()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO playbooks (
                plant_code, name, standard, pattern, notice_days, ncnr_cap_usd,
                eo_writeoff_cap_usd, requires_oem_psw, bans_bright_sn, locale_date_hint, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            ON CONFLICT(plant_code) DO UPDATE SET
                name=excluded.name, standard=excluded.standard, pattern=excluded.pattern,
                notice_days=excluded.notice_days, ncnr_cap_usd=excluded.ncnr_cap_usd,
                eo_writeoff_cap_usd=excluded.eo_writeoff_cap_usd,
                requires_oem_psw=excluded.requires_oem_psw, bans_bright_sn=excluded.bans_bright_sn,
                locale_date_hint=excluded.locale_date_hint, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
            """,
            (
                pcode, req.name, req.standard, req.pattern, req.notice_days,
                req.ncnr_cap_usd, req.eo_writeoff_cap_usd, int(req.requires_oem_psw),
                int(req.bans_bright_sn), req.locale_date_hint,
            ),
        )
        return {"plant_code": pcode, "saved": True}


@app.post("/api/employees/import")
def import_employees(
    req: ImportTextReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        return import_employees_table(conn, req.raw_text, req.filename)


@app.post("/api/sla-rules/import")
def import_sla_rules(
    req: ImportTextReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    with get_conn() as conn:
        return import_sla_rules_json(conn, req.raw_text)


@app.post("/api/sla/sweep")
def trigger_sla_sweep(actor: Dict[str, str] = Depends(require_writer)) -> Dict[str, Any]:
    with get_conn() as conn:
        events = run_sla_sweep(conn)
        return {"events_emitted": len(events), "events": events}


# ---------- COPILOT, AI COMMAND CENTER & MCP ----------
@app.post("/api/copilot/ask")
def copilot_ask(req: CopilotAskReq, actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    with get_conn() as conn:
        return answer_grounded_question(conn, req.question, req.case_id)


class AiCommandReq(BaseModel):
    message: str
    case_id: Optional[str] = None
    current_view: Optional[str] = None
    data_file: Optional[str] = None
    session_id: Optional[str] = None


class CreateSessionReq(BaseModel):
    title: str = "New Conversation"


class EnqueueJobReq(BaseModel):
    job_type: str
    title: Optional[str] = None
    params: Dict[str, Any] = {}


class InlineAssistReq(BaseModel):
    kind: str
    payload: Dict[str, Any] = {}


@app.post("/api/ai/inline-assist")
def api_ai_inline_assist(
    req: InlineAssistReq,
    actor: Dict[str, str] = Depends(get_actor),
) -> Dict[str, Any]:
    return generate_inline_assist(req.kind, req.payload, role=actor["role"])


@app.post("/api/ai/command")
def ai_command(
    req: AiCommandReq,
    actor: Dict[str, str] = Depends(get_actor),
) -> Dict[str, Any]:
    sid = req.session_id or f"SES-{uuid.uuid4().hex[:8].upper()}"
    append_ai_message(sid, "user", req.message, actor_id=actor["actor_id"], role=actor["role"])
    res = handle_ai_command(
        req.message,
        case_id=req.case_id,
        current_view=req.current_view,
        data_file=req.data_file,
        role=actor["role"],
        actor_id=actor["actor_id"],
    )
    append_ai_message(
        sid,
        "ai",
        res.get("answer", ""),
        citations=res.get("citations", []),
        actions=res.get("actions", []),
        provider=res.get("provider", "adk"),
        actor_id=actor["actor_id"],
        role=actor["role"],
    )
    return {**res, "session_id": sid}


@app.get("/api/ai/sessions")
def api_list_ai_sessions(actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    return {"sessions": list_ai_sessions()}


@app.post("/api/ai/sessions")
def api_create_ai_session(
    req: CreateSessionReq,
    actor: Dict[str, str] = Depends(get_actor),
) -> Dict[str, Any]:
    return create_ai_session(actor_id=actor["actor_id"], role=actor["role"], title=req.title)


@app.get("/api/ai/sessions/{session_id}")
def api_get_ai_session(session_id: str, actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    data = get_ai_session_messages(session_id)
    if not data:
        raise HTTPException(status_code=404, detail="Session not found")
    return data


@app.delete("/api/ai/sessions/{session_id}")
def api_delete_ai_session(session_id: str, actor: Dict[str, str] = Depends(require_writer)) -> Dict[str, Any]:
    delete_ai_session(session_id)
    return {"deleted": True}


@app.get("/api/jobs")
def api_list_jobs(actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    return {"jobs": list_background_jobs()}


@app.post("/api/jobs", status_code=202)
def api_enqueue_job(
    req: EnqueueJobReq,
    actor: Dict[str, str] = Depends(require_writer),
) -> Dict[str, Any]:
    return enqueue_background_job(
        job_type=req.job_type,
        title=req.title,
        params=req.params,
        actor_id=actor["actor_id"],
        role=actor["role"],
    )


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str, actor: Dict[str, str] = Depends(get_actor)) -> Dict[str, Any]:
    job = get_background_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.post("/api/mcp")
def mcp_endpoint(
    payload: Dict[str, Any],
    actor: Dict[str, str] = Depends(get_actor),
) -> Dict[str, Any]:
    resp = handle_jsonrpc(payload, role=actor["role"], actor_id=actor["actor_id"])
    return resp or {"jsonrpc": "2.0", "result": {"ok": True}}


# ---------- FRONTEND SERVING ----------
if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/")
def serve_landing() -> FileResponse:
    return FileResponse(os.path.join(FRONTEND_DIR, "landing.html"))


@app.get("/app")
def serve_frontend() -> FileResponse:
    return FileResponse(os.path.join(FRONTEND_DIR, "index.html"))


@app.get("/platform")
def serve_platform_console() -> FileResponse:
    return FileResponse(os.path.join(FRONTEND_DIR, "platform.html"))


@app.get("/favicon.ico")
def serve_favicon() -> FileResponse:
    return FileResponse(os.path.join(FRONTEND_DIR, "favicon.svg"), media_type="image/svg+xml")
