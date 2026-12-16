"""
SQLAlchemy ORM model for `pending_checkouts`.

Why this table exists (Security Design):
- An AI agent must NEVER be trusted to self-confirm an order (e.g., passing
  `confirmed=True` on its own).
- Instead, checkout happens in two verified backend stages:
  1. `initiate_checkout` creates a `PENDING` checkout record with a snapshot
     hash of the customer's cart and official database total.
  2. An explicit authenticated customer confirmation action transitions that
     record to `CONFIRMED` and sets `customer_confirmed_at`.
  3. `place_order` checks PostgreSQL for an unexpired, cart-matching `CONFIRMED`
     record owned by the authenticated customer before touching stock or
     creating the order.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base

VALID_CHECKOUT_STATUSES = (
    "PENDING",
    "CONFIRMED",
    "COMPLETED",
    "CANCELLED",
    "EXPIRED",
)


class PendingCheckout(Base):
    """Backend-enforced checkout confirmation state per customer."""

    __tablename__ = "pending_checkouts"

    checkout_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    confirmation_token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    cart_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_total: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    customer_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("expected_total >= 0", name="ck_pending_checkouts_total_non_negative"),
        CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'COMPLETED', 'CANCELLED', 'EXPIRED')",
            name="ck_pending_checkouts_valid_status",
        ),
        Index("idx_pending_checkouts_status", "status"),
    )

    def __repr__(self) -> str:
        return (
            f"PendingCheckout(checkout_id={self.checkout_id}, customer_id={self.customer_id}, "
            f"status={self.status!r}, expected_total={self.expected_total})"
        )
