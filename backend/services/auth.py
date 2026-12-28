"""Production Authentication & Role-Based Access Control (JWT + Scrypt)."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import jwt

from backend.db import get_shared_conn, init_workspace_db


VALID_ROLES = [
    "CCB Admin",
    "SQE Quality",
    "Buyer / Planner",
    "SMT Process",
    "Finance Controller",
    "Read-Only Auditor",
]

_DEV_FALLBACK_SECRET = "deltaledger-dev-secret-change-in-prod"
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.environ.get("JWT_EXPIRE_HOURS", "72"))


def _jwt_secret() -> str:
    return os.environ.get("JWT_SECRET") or _DEV_FALLBACK_SECRET


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=16384, r=8, p=1)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, hex_dk = stored_hash.split("$", 1)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=16384, r=8, p=1)
        return hmac.compare_digest(dk.hex(), hex_dk)
    except Exception:
        return False


def create_access_token(user: Dict[str, Any]) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user["user_id"],
        "email": user["email"],
        "name": user["name"],
        "role": user["role"],
        "ws": user.get("workspace_id", "WS-DEFAULT"),
        "ws_name": user.get("workspace_name", "Default Workspace"),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=JWT_EXPIRE_HOURS)).timestamp()),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Dict[str, Any]:
    return jwt.decode(token, _jwt_secret(), algorithms=[JWT_ALGORITHM])


def get_auth_status() -> Dict[str, Any]:
    with get_shared_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        count = int(row["cnt"]) if row else 0
    return {
        "has_users": count > 0,
        "signup_mode": "invite_only",
    }


def create_workspace_and_invite(
    company_name: str,
    created_by: str = "platform-owner",
    role: str = "CCB Admin",
) -> Dict[str, Any]:
    clean_name = (company_name or "").strip()
    if not clean_name:
        raise ValueError("Workspace name is required")
    ws_id = f"WS-{uuid.uuid4().hex[:8].upper()}"
    with get_shared_conn() as conn:
        conn.execute("INSERT INTO workspaces (workspace_id, name) VALUES (?, ?)", (ws_id, clean_name))
    init_workspace_db(ws_id)
    inv = create_invite(role, created_by, workspace_id=ws_id)
    return {
        "workspace_id": ws_id,
        "workspace_name": clean_name,
        "invite_code": inv["invite_code"],
        "role": role,
    }


def create_invite(role: str, created_by: str, workspace_id: str = "WS-DEFAULT") -> Dict[str, Any]:
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role. Must be one of: {', '.join(VALID_ROLES)}")
    code = f"DL-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
    with get_shared_conn() as conn:
        conn.execute(
            "INSERT INTO invites (invite_code, role, workspace_id, created_by) VALUES (?, ?, ?, ?)",
            (code, role, workspace_id, created_by),
        )
    return {"invite_code": code, "role": role, "workspace_id": workspace_id, "created_by": created_by}


def list_invites(workspace_id: str = "WS-DEFAULT") -> List[Dict[str, Any]]:
    with get_shared_conn() as conn:
        rows = conn.execute(
            "SELECT invite_code, role, workspace_id, created_by, used_by, used_at, created_at FROM invites WHERE workspace_id = ? ORDER BY created_at DESC LIMIT 50",
            (workspace_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def submit_access_request(name: str, email: str, company: str, notes: str = "") -> Dict[str, Any]:
    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email:
        raise ValueError("Valid work email is required")
    if not name.strip() or not company.strip():
        raise ValueError("Name and company/workspace are required")
    rid = f"REQ-{uuid.uuid4().hex[:8].upper()}"
    with get_shared_conn() as conn:
        conn.execute(
            "INSERT INTO access_requests (request_id, name, email, company, notes) VALUES (?, ?, ?, ?, ?)",
            (rid, name.strip(), clean_email, company.strip(), notes.strip()),
        )
    return {"request_id": rid, "email": clean_email, "company": company.strip(), "status": "pending"}


def list_access_requests() -> List[Dict[str, Any]]:
    with get_shared_conn() as conn:
        rows = conn.execute(
            "SELECT request_id, name, email, company, notes, status, invite_code, created_at FROM access_requests ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
    return [dict(r) for r in rows]


def approve_access_request(request_id: str, approved_by: str = "platform-owner", role: str = "CCB Admin") -> Dict[str, Any]:
    with get_shared_conn() as conn:
        row = conn.execute("SELECT email, company, status, invite_code FROM access_requests WHERE request_id = ?", (request_id,)).fetchone()
        if not row:
            raise ValueError("Access request not found")
        if row["status"] == "approved" and row["invite_code"]:
            return {
                "request_id": request_id,
                "email": row["email"],
                "company": row["company"],
                "invite_code": row["invite_code"],
                "role": role,
            }
        ws_id = f"WS-{uuid.uuid4().hex[:8].upper()}"
        conn.execute("INSERT INTO workspaces (workspace_id, name) VALUES (?, ?)", (ws_id, row["company"]))
    init_workspace_db(ws_id)
    inv = create_invite(role, approved_by, workspace_id=ws_id)
    with get_shared_conn() as conn:
        conn.execute(
            "UPDATE access_requests SET status = 'approved', invite_code = ? WHERE request_id = ?",
            (inv["invite_code"], request_id),
        )
    return {
        "request_id": request_id,
        "email": row["email"],
        "company": row["company"],
        "workspace_id": ws_id,
        "invite_code": inv["invite_code"],
        "role": role,
    }


def signup_user(
    email: str,
    password: str,
    name: str,
    role: str = "CCB Admin",
    invite_code: Optional[str] = None,
) -> Dict[str, Any]:
    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email:
        raise ValueError("Valid email is required")
    if len(password or "") < 6:
        raise ValueError("Password must be at least 6 characters")

    uid = f"USR-{uuid.uuid4().hex[:8].upper()}"
    pw_hash = hash_password(password)
    clean_name = name.strip() or clean_email.split("@")[0]

    with get_shared_conn() as conn:
        existing = conn.execute("SELECT 1 FROM users WHERE email = ?", (clean_email,)).fetchone()
        if existing:
            raise ValueError("An account with this email already exists")

        code = (invite_code or "").strip().upper()
        if not code:
            raise PermissionError("Public signup is disabled. An invite code is required.")
        inv = conn.execute(
            "SELECT invite_code, role, workspace_id, used_by FROM invites WHERE invite_code = ?",
            (code,),
        ).fetchone()
        if not inv or inv["used_by"] is not None:
            raise PermissionError("Invalid or already-used invite code.")
        assigned_role = inv["role"]
        ws_id = inv["workspace_id"] or "WS-DEFAULT"
        ws_row = conn.execute("SELECT name FROM workspaces WHERE workspace_id = ?", (ws_id,)).fetchone()
        ws_name = ws_row["name"] if ws_row else ws_id
        conn.execute(
            "UPDATE invites SET used_by = ?, used_at = ? WHERE invite_code = ?",
            (clean_email, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), code),
        )

        conn.execute(
            "INSERT INTO users (user_id, email, name, password_hash, role, workspace_id) VALUES (?, ?, ?, ?, ?, ?)",
            (uid, clean_email, clean_name, pw_hash, assigned_role, ws_id),
        )
    init_workspace_db(ws_id)
    user = {
        "user_id": uid,
        "email": clean_email,
        "name": clean_name,
        "role": assigned_role,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
    }
    return {"token": create_access_token(user), "user": user}


def signin_user(email: str, password: str) -> Dict[str, Any]:
    clean_email = email.strip().lower()
    with get_shared_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (clean_email,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            raise PermissionError("Invalid email or password")
        ws_id = row["workspace_id"] if "workspace_id" in row.keys() and row["workspace_id"] else "WS-DEFAULT"
        ws_row = conn.execute("SELECT name FROM workspaces WHERE workspace_id = ?", (ws_id,)).fetchone()
        ws_name = ws_row["name"] if ws_row else ws_id
    user = {
        "user_id": row["user_id"],
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
        "workspace_id": ws_id,
        "workspace_name": ws_name,
    }
    return {"token": create_access_token(user), "user": user}
