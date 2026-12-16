"""
Phase 8 Multi-Tenant Store & Bonus Feature ORM Models:
1. `stores` — Independent store tenants (each store has its own admins, customers,
   products, carts, orders, returns, emails, support tickets, chat logs, and reports).
2. `back_in_stock_subscriptions` — Bonus Task 4: customer subscriptions for out-of-stock variants.
3. `abandoned_cart_reminders` — Bonus Task 5: persistent deduplication & audit log for cart reminders.
4. `weekly_store_reports` — Bonus Task 6: weekly store operational & AI cost report history.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base

VALID_SUBSCRIPTION_STATUSES = ("ACTIVE", "NOTIFIED", "FAILED")
VALID_REMINDER_STATUSES = ("SENT", "FAILED", "SKIPPED")
VALID_REPORT_TRIGGERS = ("SCHEDULED", "MANUAL")


class Store(Base):
    """Independent store tenant in the multi-store platform."""

    __tablename__ = "stores"

    store_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    slug: Mapped[str] = mapped_column(String(180), nullable=False, unique=True)
    owner_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index("idx_stores_slug", "slug"),
        Index("idx_stores_is_active", "is_active"),
    )

    def __repr__(self) -> str:
        return f"Store(store_id={self.store_id}, name={self.name!r}, slug={self.slug!r})"


class BackInStockSubscription(Base):
    """Bonus Task 4: Customer subscription for an unavailable product size variant."""

    __tablename__ = "back_in_stock_subscriptions"

    subscription_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="CASCADE"),
        nullable=False,
    )
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("products.product_id", ondelete="CASCADE"),
        nullable=False,
    )
    variant_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("product_variants.variant_id", ondelete="CASCADE"),
        nullable=False,
    )
    size: Mapped[str] = mapped_column(String(20), nullable=False)
    customer_email: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    notification_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("email_notifications.notification_id", ondelete="SET NULL"),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('ACTIVE', 'NOTIFIED', 'FAILED')",
            name="ck_back_in_stock_valid_status",
        ),
        Index("idx_back_in_stock_store_variant_status", "store_id", "variant_id", "status"),
        Index("idx_back_in_stock_customer_id", "customer_id"),
    )


class AbandonedCartReminder(Base):
    """Bonus Task 5: Persistent record preventing duplicate abandoned-cart reminder emails."""

    __tablename__ = "abandoned_cart_reminders"

    reminder_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="CASCADE"),
        nullable=False,
    )
    cart_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("carts.cart_id", ondelete="CASCADE"),
        nullable=False,
    )
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
    )
    cart_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="SENT")
    notification_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("email_notifications.notification_id", ondelete="SET NULL"),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint("cart_id", "cart_fingerprint", name="uq_abandoned_cart_reminder_fingerprint"),
        CheckConstraint(
            "status IN ('SENT', 'FAILED', 'SKIPPED')",
            name="ck_abandoned_cart_reminder_valid_status",
        ),
        Index("idx_abandoned_cart_store_id", "store_id"),
        Index("idx_abandoned_cart_customer_id", "customer_id"),
    )


class WeeklyStoreReport(Base):
    """Bonus Task 6: Store-scoped weekly performance & AI cost email report history."""

    __tablename__ = "weekly_store_reports"

    report_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="CASCADE"),
        nullable=False,
    )
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_key: Mapped[str] = mapped_column(String(64), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(20), nullable=False, default="MANUAL")
    recipient_email: Mapped[str] = mapped_column(String(255), nullable=False)
    total_chats: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ai_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_returns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top_return_reasons_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    human_handoffs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_ai_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False, default=Decimal("0"))
    delivery_status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    notification_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("email_notifications.notification_id", ondelete="SET NULL"),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint("store_id", "period_key", name="uq_weekly_store_reports_store_period"),
        CheckConstraint(
            "trigger_type IN ('SCHEDULED', 'MANUAL')",
            name="ck_weekly_store_reports_valid_trigger",
        ),
        Index("idx_weekly_store_reports_store_id", "store_id"),
        Index("idx_weekly_store_reports_created_at", "created_at"),
    )
