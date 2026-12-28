"""Production Authentication & Role-Based Access Control (JWT + Scrypt)."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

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


def signup_user(email: str, password: str, name: str, role: str) -> Dict[str, Any]:
    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email:
        raise ValueError("Valid email is required")
    if len(password or "") < 6:
        raise ValueError("Password must be at least 6 characters")
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role. Must be one of: {', '.join(VALID_ROLES)}")

    uid = f"USR-{uuid.uuid4().hex[:8].upper()}"
    pw_hash = hash_password(password)
    with get_conn() as conn:
        existing = conn.execute("SELECT 1 FROM users WHERE email = ?", (clean_email,)).fetchone()
        if existing:
            raise ValueError("An account with this email already exists")
        conn.execute(
            "INSERT INTO users (user_id, email, name, password_hash, role) VALUES (?, ?, ?, ?, ?)",
            (uid, clean_email, name.strip() or clean_email.split("@")[0], pw_hash, role),
        )
    user = {"user_id": uid, "email": clean_email, "name": name.strip() or clean_email.split("@")[0], "role": role}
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
