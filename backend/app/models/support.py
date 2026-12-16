"""
SQLAlchemy ORM models for Chat Monitoring (`chat_logs`), Persistent Conversations
(`chat_sessions`, `chat_messages`), and Human Support Handoff (`support_tickets`).

Phase 5 Upgrade (Requirement D — Human Handoff):
- `chat_sessions`: Tracks every customer chat session and whether it is `ACTIVE`,
  `ESCALATED` to human support, or `RESOLVED`.
- `chat_messages`: Persists every message (`CUSTOMER`, `AI`, `HUMAN_AGENT`) in
  PostgreSQL so conversations survive restarts, admins can read full context when
  opening a ticket, and human replies appear live inside the customer's chat UI.
- `support_tickets`: Adds `conversation_summary` (short auto-generated summary of
  the chat) and `escalated_reason` (`CUSTOMER_REQUEST` | `AI_UNRESOLVED` | `MANUAL_BUTTON`).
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
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base

VALID_TICKET_PRIORITIES = ("LOW", "MEDIUM", "HIGH")
VALID_TICKET_STATUSES = ("OPEN", "IN_PROGRESS", "RESOLVED")
VALID_CHAT_SESSION_STATUSES = ("ACTIVE", "ESCALATED", "RESOLVED")
VALID_MESSAGE_SENDER_ROLES = ("CUSTOMER", "AI", "HUMAN_AGENT")
VALID_ESCALATION_REASONS = ("CUSTOMER_REQUEST", "AI_UNRESOLVED", "MANUAL_BUTTON")


class ChatLog(Base):
    """Persistent turn-level log of AI shopping assistant conversations for admin monitoring."""

    __tablename__ = "chat_logs"

    log_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    session_id: Mapped[str] = mapped_column(String(100), nullable=False)
    user_message: Mapped[str] = mapped_column(Text, nullable=False)
    ai_reply: Mapped[str] = mapped_column(Text, nullable=False)
    tools_called: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    escalated_to_human: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index("idx_chat_logs_customer_id", "customer_id"),
        Index("idx_chat_logs_session_id", "session_id"),
        Index("idx_chat_logs_created_at", "created_at"),
    )


class ChatSession(Base):
    """Persistent customer conversation session supporting live AI & Human Support handoff."""

    __tablename__ = "chat_sessions"

    session_id: Mapped[str] = mapped_column(String(100), primary_key=True)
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
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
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
            "status IN ('ACTIVE', 'ESCALATED', 'RESOLVED')",
            name="ck_chat_sessions_valid_status",
        ),
        Index("idx_chat_sessions_customer_id", "customer_id"),
        Index("idx_chat_sessions_updated_at", "updated_at"),
    )


class SupportTicket(Base):
    """Human support handoff queue for escalated customer issues."""

    __tablename__ = "support_tickets"

    ticket_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    session_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    issue_summary: Mapped[str] = mapped_column(Text, nullable=False)
    conversation_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    escalated_reason: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="CUSTOMER_REQUEST",
    )
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="MEDIUM")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN")
    assigned_agent: Mapped[str | None] = mapped_column(String(120), nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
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
            "priority IN ('LOW', 'MEDIUM', 'HIGH')",
            name="ck_support_tickets_valid_priority",
        ),
        CheckConstraint(
            "status IN ('OPEN', 'IN_PROGRESS', 'RESOLVED')",
            name="ck_support_tickets_valid_status",
        ),
        CheckConstraint(
            "escalated_reason IN ('CUSTOMER_REQUEST', 'AI_UNRESOLVED', 'MANUAL_BUTTON')",
            name="ck_support_tickets_valid_reason",
        ),
        Index("idx_support_tickets_status", "status"),
        Index("idx_support_tickets_customer_id", "customer_id"),
        Index("idx_support_tickets_session_id", "session_id"),
    )


class ChatMessage(Base):
    """Individual persistent message inside a customer chat session (CUSTOMER, AI, or HUMAN_AGENT)."""

    __tablename__ = "chat_messages"

    message_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    session_id: Mapped[str] = mapped_column(
        String(100),
        ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
    )
    ticket_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("support_tickets.ticket_id", ondelete="SET NULL"),
        nullable=True,
    )
    sender_role: Mapped[str] = mapped_column(String(20), nullable=False)
    sender_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    message_text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "sender_role IN ('CUSTOMER', 'AI', 'HUMAN_AGENT')",
            name="ck_chat_messages_valid_sender_role",
        ),
        Index("idx_chat_messages_session_id", "session_id"),
        Index("idx_chat_messages_customer_id", "customer_id"),
        Index("idx_chat_messages_ticket_id", "ticket_id"),
        Index("idx_chat_messages_created_at", "created_at"),
    )


class ToolExecutionLog(Base):
    """Phase 6 (Requirement E): Detailed PII-masked audit log of every AI tool call."""

    __tablename__ = "tool_execution_logs"

    exec_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    session_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    tool_input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    tool_output_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    execution_status: Mapped[str] = mapped_column(String(20), nullable=False, default="SUCCESS")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "execution_status IN ('SUCCESS', 'ERROR')",
            name="ck_tool_execution_logs_valid_status",
        ),
        Index("idx_tool_exec_logs_customer_id", "customer_id"),
        Index("idx_tool_exec_logs_tool_name", "tool_name"),
        Index("idx_tool_exec_logs_executed_at", "executed_at"),
    )


class AIUsageLog(Base):
    """Phase 6 (Requirement E): Actual Gemini token usage & calculated USD cost per turn."""

    __tablename__ = "ai_usage_logs"

    usage_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    session_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model_name: Mapped[str] = mapped_column(String(80), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 8),
        nullable=False,
        default=Decimal("0.00000000"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index("idx_ai_usage_logs_customer_id", "customer_id"),
        Index("idx_ai_usage_logs_created_at", "created_at"),
    )
