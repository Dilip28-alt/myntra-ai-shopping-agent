"""
Phase 2 Strict JWT + Server-Side Session Authentication Dependencies.

Security Guarantees:
- Automatic login as Aarav Sharma (`DEFAULT_DEV_CUSTOMER_ID = 1`) has been REMOVED.
- Insecure reliance on `X-Customer-Id` headers has been REMOVED.
- Every protected route requires a valid `Authorization: Bearer <jwt>` token.
- Each token's `jti` is verified against PostgreSQL `auth_sessions` (enforcing
  instant server-side revocation on logout and expiration).
- Role-based authorization (`CUSTOMER` vs `ADMIN`) is strictly enforced on the backend.
- Customer ID is ALWAYS derived from the verified token — NEVER from request bodies
  or AI tool arguments.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Depends, Header
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models import AuthSession, Customer
from backend.app.tools.shopping_tools import ToolContext
from backend.app.utils.exceptions import AccessDeniedError, AuthenticationError
from backend.app.utils.security import decode_access_token


def extract_bearer_token(authorization: str | None = Header(default=None, alias="Authorization")) -> str:
    """Extract JWT token from `Authorization: Bearer <token>` header."""
    if not authorization:
        raise AuthenticationError("Authentication required. Please log in to continue.")
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthenticationError("Invalid Authorization header format. Expected 'Bearer <token>'.")
    return parts[1].strip()


def get_current_session_and_user(
    token: str = Depends(extract_bearer_token),
    db: Session = Depends(get_db),
) -> tuple[AuthSession, Customer]:
    """Verify JWT signature, expiry, PostgreSQL session revocation status, and active user."""
    payload = decode_access_token(token)
    jti = str(payload["jti"])
    user_id = int(payload["sub"])

    session_row = db.scalar(select(AuthSession).where(AuthSession.jti == jti))
    if session_row is None:
        raise AuthenticationError("Session not found. Please log in again.")
    if session_row.revoked_at is not None:
        raise AuthenticationError("Session has been logged out. Please log in again.")

    now = datetime.now(timezone.utc)
    expires_at = session_row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if now > expires_at:
        raise AuthenticationError("Session has expired. Please log in again.")

    user = db.get(Customer, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Authenticated user account is no longer active.")

    return session_row, user


def get_current_user(
    session_and_user: tuple[AuthSession, Customer] = Depends(get_current_session_and_user),
) -> Customer:
    """Return any authenticated user (`CUSTOMER` or `ADMIN`)."""
    _, user = session_and_user
    return user


def get_current_customer(
    session_and_user: tuple[AuthSession, Customer] = Depends(get_current_session_and_user),
) -> Customer:
    """Require an authenticated `CUSTOMER` account for customer shopping routes."""
    _, user = session_and_user
    if user.role != "CUSTOMER":
        raise AccessDeniedError("Customer account required for shopping actions.")
    return user


def require_admin_user(
    session_and_user: tuple[AuthSession, Customer] = Depends(get_current_session_and_user),
) -> Customer:
    """Require an authenticated `ADMIN` account for all `/api/admin/*` endpoints."""
    _, user = session_and_user
    if user.role != "ADMIN":
        raise AccessDeniedError("Administrator privileges are required to access this resource.")
    return user


def get_optional_current_user(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
) -> Customer | None:
    """Return the authenticated user if a valid Bearer token is provided, else None."""
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return None
    try:
        payload = decode_access_token(parts[1].strip())
        jti = str(payload["jti"])
        user_id = int(payload["sub"])
        session_row = db.scalar(select(AuthSession).where(AuthSession.jti == jti))
        if session_row is None or session_row.revoked_at is not None:
            return None
        now = datetime.now(timezone.utc)
        expires_at = session_row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if now > expires_at:
            return None
        user = db.get(Customer, user_id)
        if user is None or not user.is_active:
            return None
        return user
    except Exception:
        return None


def get_tool_context(
    db: Session = Depends(get_db),
    current_customer: Customer = Depends(get_current_customer),
) -> ToolContext:
    """Build a trusted `ToolContext` bound strictly to the authenticated customer's JWT session & store."""
    return ToolContext(
        db=db,
        customer_id=current_customer.customer_id,
        store_id=current_customer.store_id,
    )
