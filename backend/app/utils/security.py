"""
Phase 2 Security Utilities — Password Hashing (bcrypt), Signed JWT Sessions,
Invitation Code Hashing, and PII Masking helpers.

Security Design Notes:
- Passwords are hashed with `bcrypt` (unique salt per password, slow adaptive KDF).
- JWT tokens are signed using HS256 with `JWT_SECRET_KEY` from `.env` and include
  a unique `jti` stored in PostgreSQL `auth_sessions` so logout immediately
  revokes tokens server-side.
- Admin invitation codes are hashed with SHA-256 before storage in PostgreSQL;
  raw invitation codes are NEVER stored in plain text or exposed in frontend code.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
from jose import JWTError, jwt

from backend.app.config import get_settings
from backend.app.utils.exceptions import AuthenticationError

JWT_ALGORITHM = "HS256"

# PII masking patterns (Requirement F.3: hide emails & phone numbers in chat/tool logs)
_EMAIL_MASK_RE = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
# Matches 10-digit Indian/international phone numbers with optional country code, spaces, dashes, or parens
_PHONE_MASK_RE = re.compile(
    r"(?<!\d)(\+?\d{1,3}[-\s]?)?(?:\(\d{3}\)[-\s]?\d{3}[-\s]?|\d{3}[-\s]?\d{3}[-\s]?|\d{5}[-\s]?\d{1})(\d{4})(?!\d)"
)


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using bcrypt with a fresh random salt."""
    salt = bcrypt.gensalt(rounds=12)
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, password_hash: str | None) -> bool:
    """Verify a plaintext password against a stored bcrypt hash in constant time."""
    if not password_hash or not plain_password:
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def generate_invite_code() -> str:
    """Generate a high-entropy, human-readable admin invitation code."""
    token = secrets.token_hex(8).upper()
    return f"MYN-ADM-{token[:4]}-{token[4:8]}-{token[8:12]}-{token[12:16]}"


def hash_invite_code(raw_code: str) -> str:
    """Deterministically hash a normalized invitation code with SHA-256."""
    normalized = raw_code.strip().upper()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    user_id: int,
    role: str,
    email: str,
    store_id: int = 1,
    jti: str | None = None,
    expires_minutes: int | None = None,
) -> tuple[str, str, datetime]:
    """
    Create a signed JWT access token and return `(encoded_token, jti, expires_at)`.
    """
    settings = get_settings()
    token_jti = jti or secrets.token_urlsafe(24)
    ttl = expires_minutes if expires_minutes is not None else settings.jwt_expire_minutes
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=ttl)

    payload: dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "email": email,
        "store_id": int(store_id),
        "jti": token_jti,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    encoded = jwt.encode(payload, settings.jwt_secret_key, algorithm=JWT_ALGORITHM)
    return encoded, token_jti, expires_at


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and verify a signed JWT access token."""
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[JWT_ALGORITHM])
    except JWTError as exc:
        raise AuthenticationError("Invalid or expired authentication token.") from exc

    if not payload.get("sub") or not payload.get("jti") or not payload.get("role"):
        raise AuthenticationError("Malformed authentication token.")
    return payload


def mask_pii(text: str) -> str:
    """Mask email addresses and phone numbers in text logs (e.g. a***@gmail.com, ******3201)."""
    if not text:
        return text
    masked = _EMAIL_MASK_RE.sub(r"\1***\2", text)
    masked = _PHONE_MASK_RE.sub(lambda m: f"{m.group(1) or ''}******{m.group(2)}", masked)
    return masked
