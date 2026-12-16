"""
SQLAlchemy ORM models for Email Automation:
1. `email_notifications` (Day 5 + Phase 3 + Phase 4 `ORDER_CANCELLED`)
2. `inbound_email_events` (Phase 4: Duplicate webhook / IMAP event idempotency & audit log)
3. `email_return_conversations` (Phase 4: Two-step RETURN -> ask reason -> confirm state machine)
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base

VALID_EMAIL_EVENTS = (
    "ORDER_CONFIRMATION",
    "ORDER_CANCELLED",
    "SHIPPING_UPDATE",
    "DELIVERY_UPDATE",
    "RETURN_REASON_PROMPT",
    "RETURN_CONFIRMATION",
    "RETURN_REJECTED",
    "SUPPORT_HANDOFF",
    "BACK_IN_STOCK",
    "ABANDONED_CART_REMINDER",
    "WEEKLY_STORE_REPORT",
)

VALID_DELIVERY_STATUSES = (
    "PENDING",
    "LOGGED",
    "SENT",
    "FAILED",
)

VALID_EMAIL_PROVIDERS = (
    "log",
    "smtp",
    "resend",
    "brevo",
    "gmail_relay",
)

VALID_RETURN_CONV_STATES = (
    "AWAITING_REASON",
    "COMPLETED",
    "REJECTED",
    "EXPIRED",
)


class EmailNotification(Base):
    """Persistent audit log of automated customer emails."""

    __tablename__ = "email_notifications"

    notification_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    )
    order_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("orders.order_id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    recipient_email: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    html_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    provider: Mapped[str] = mapped_column(String(20), nullable=False, default="log")
    provider_message_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    in_reply_to_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    references_header: Mapped[str | None] = mapped_column(Text, nullable=True)
    reply_to_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    correlation_tag: Mapped[str | None] = mapped_column(String(80), nullable=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('ORDER_CONFIRMATION', 'ORDER_CANCELLED', 'SHIPPING_UPDATE', "
            "'DELIVERY_UPDATE', 'RETURN_REASON_PROMPT', 'RETURN_CONFIRMATION', "
            "'RETURN_REJECTED', 'SUPPORT_HANDOFF', 'BACK_IN_STOCK', "
            "'ABANDONED_CART_REMINDER', 'WEEKLY_STORE_REPORT')",
            name="ck_email_notifications_valid_event",
        ),
        CheckConstraint(
            "delivery_status IN ('PENDING', 'LOGGED', 'SENT', 'FAILED')",
            name="ck_email_notifications_valid_status",
        ),
        CheckConstraint(
            "provider IN ('log', 'smtp', 'resend', 'brevo', 'gmail_relay')",
            name="ck_email_notifications_valid_provider",
        ),
        Index("idx_email_notifications_customer_id", "customer_id"),
        Index("idx_email_notifications_order_id", "order_id"),
        Index("idx_email_notifications_event_type", "event_type"),
        Index("idx_email_notifications_delivery_status", "delivery_status"),
    )

    def __repr__(self) -> str:
        return (
            f"EmailNotification(notification_id={self.notification_id}, "
            f"event_type={self.event_type!r}, provider={self.provider!r}, "
            f"status={self.delivery_status!r}, recipient={self.recipient_email!r})"
        )


class InboundEmailEvent(Base):
    """Audit & idempotency record for every processed inbound email (webhook or Gmail IMAP)."""

    __tablename__ = "inbound_email_events"

    event_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_event_id: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="webhook")
    sender_email: Mapped[str] = mapped_column(String(255), nullable=False)
    to_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    correlation_tag: Mapped[str | None] = mapped_column(String(80), nullable=True)
    in_reply_to_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    references_header: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("orders.order_id", ondelete="SET NULL"),
        nullable=True,
    )
    processing_status: Mapped[str] = mapped_column(String(30), nullable=False, default="PROCESSED")
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index("idx_inbound_email_events_sender", "sender_email"),
        Index("idx_inbound_email_events_order_id", "order_id"),
    )


class EmailReturnConversation(Base):
    """
    Two-step email return conversation state machine:
    - Step 1: Customer replies `RETURN` -> verified & eligible -> `AWAITING_REASON`,
      system emails customer asking for their return reason.
    - Step 2: Customer replies with reason -> re-validated -> `ReturnRequest` created ->
      `COMPLETED` + Return Confirmation email sent.
    """

    __tablename__ = "email_return_conversations"

    conversation_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    )
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.order_id", ondelete="CASCADE"),
        nullable=False,
    )
    correlation_tag: Mapped[str] = mapped_column(String(80), nullable=False)
    thread_root_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    references_chain: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String(30), nullable=False, default="AWAITING_REASON")
    return_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("returns.return_id", ondelete="SET NULL"),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "state IN ('AWAITING_REASON', 'COMPLETED', 'REJECTED', 'EXPIRED')",
            name="ck_email_return_conv_valid_state",
        ),
        Index("idx_email_return_conv_customer_order", "customer_id", "order_id"),
        Index("idx_email_return_conv_state", "state"),
    )
