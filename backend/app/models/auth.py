"""
SQLAlchemy ORM models for Phase 2 Authentication Security:
1. `admin_invitation_codes` — Hashed, single- or multi-use revocable codes required
   for Admin Registration (never hardcoded in frontend JS).
2. `auth_sessions` — Server-side JWT session registry enabling instant token
   revocation on logout.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class AdminInvitationCode(Base):
    """Hashed invitation token required for registering a new ADMIN account."""

    __tablename__ = "admin_invitation_codes"

    invite_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    code_prefix: Mapped[str] = mapped_column(String(20), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False, default="Admin Invitation")
    created_by_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="SET NULL"),
        nullable=True,
    )
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    uses_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint("max_uses >= 1", name="ck_admin_invites_max_uses_positive"),
        CheckConstraint("uses_count >= 0 AND uses_count <= max_uses", name="ck_admin_invites_uses_bounds"),
        Index("idx_admin_invites_code_hash", "code_hash"),
    )


class AuthSession(Base):
    """Server-side session record linked to each issued JWT `jti` for secure logout."""

    __tablename__ = "auth_sessions"

    session_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    jti: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint("role IN ('CUSTOMER', 'ADMIN')", name="ck_auth_sessions_valid_role"),
        Index("idx_auth_sessions_jti", "jti"),
        Index("idx_auth_sessions_user_id", "user_id"),
    )
