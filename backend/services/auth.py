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

from backend.db import get_conn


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
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=JWT_EXPIRE_HOURS)).timestamp()),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Dict[str, Any]:
    return jwt.decode(token, _jwt_secret(), algorithms=[JWT_ALGORITHM])


def get_auth_status() -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        count = int(row["cnt"]) if row else 0
    return {
        "has_users": count > 0,
        "signup_mode": "invite_only" if count > 0 else "bootstrap",
    }


def create_invite(role: str, created_by: str) -> Dict[str, Any]:
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role. Must be one of: {', '.join(VALID_ROLES)}")
    code = f"DL-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO invites (invite_code, role, created_by) VALUES (?, ?, ?)",
            (code, role, created_by),
        )
    return {"invite_code": code, "role": role, "created_by": created_by}


def list_invites() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT invite_code, role, created_by, used_by, used_at, created_at FROM invites ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
    return [dict(r) for r in rows]


def submit_access_request(name: str, email: str, company: str, notes: str = "") -> Dict[str, Any]:
    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email:
        raise ValueError("Valid work email is required")
    if not name.strip() or not company.strip():
        raise ValueError("Name and company/workspace are required")
    rid = f"REQ-{uuid.uuid4().hex[:8].upper()}"
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO access_requests (request_id, name, email, company, notes) VALUES (?, ?, ?, ?, ?)",
            (rid, name.strip(), clean_email, company.strip(), notes.strip()),
        )
    return {"request_id": rid, "email": clean_email, "company": company.strip(), "status": "pending"}


def list_access_requests() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT request_id, name, email, company, notes, status, invite_code, created_at FROM access_requests ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
    return [dict(r) for r in rows]


def approve_access_request(request_id: str, approved_by: str, role: str = "CCB Admin") -> Dict[str, Any]:
    inv = create_invite(role, approved_by)
    with get_conn() as conn:
        row = conn.execute("SELECT email, company FROM access_requests WHERE request_id = ?", (request_id,)).fetchone()
        if not row:
            raise ValueError("Access request not found")
        conn.execute(
            "UPDATE access_requests SET status = 'approved', invite_code = ? WHERE request_id = ?",
            (inv["invite_code"], request_id),
        )
    return {"request_id": request_id, "email": row["email"], "company": row["company"], "invite_code": inv["invite_code"], "role": role}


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

    with get_conn() as conn:
        existing = conn.execute("SELECT 1 FROM users WHERE email = ?", (clean_email,)).fetchone()
        if existing:
            raise ValueError("An account with this email already exists")

        user_count_row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        user_count = int(user_count_row["cnt"]) if user_count_row else 0

        if user_count == 0:
            assigned_role = role if role in VALID_ROLES else "CCB Admin"
        else:
            code = (invite_code or "").strip().upper()
            if not code:
                raise PermissionError("Public signup is disabled. An invite code from a CCB Admin is required.")
            inv = conn.execute(
                "SELECT invite_code, role, used_by FROM invites WHERE invite_code = ?",
                (code,),
            ).fetchone()
            if not inv or inv["used_by"] is not None:
                raise PermissionError("Invalid or already-used invite code.")
            assigned_role = inv["role"]
            conn.execute(
                "UPDATE invites SET used_by = ?, used_at = ? WHERE invite_code = ?",
                (clean_email, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), code),
            )

        conn.execute(
            "INSERT INTO users (user_id, email, name, password_hash, role) VALUES (?, ?, ?, ?, ?)",
            (uid, clean_email, clean_name, pw_hash, assigned_role),
        )
    user = {"user_id": uid, "email": clean_email, "name": clean_name, "role": assigned_role}
    return {"token": create_access_token(user), "user": user}


def signin_user(email: str, password: str) -> Dict[str, Any]:
    clean_email = email.strip().lower()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (clean_email,)).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        raise PermissionError("Invalid email or password")
    user = {
        "user_id": row["user_id"],
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
    }
    return {"token": create_access_token(user), "user": user}
