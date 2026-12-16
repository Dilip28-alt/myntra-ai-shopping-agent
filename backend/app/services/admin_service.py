"""
Day 6 Admin Operations, Chat Monitoring, Analytics, and Human Support Handoff Service.

Capabilities:
- Order management across all customers (list + update status with automated
  Day 5 shipping/delivery email notifications).
- Return tracking & status progression (`REQUESTED` -> `APPROVED` -> `PICKED_UP` -> `REFUNDED` / `REJECTED`).
- Persistent AI chat monitoring (`chat_logs`) & KPI analytics summary.
- Human support handoff queue (`support_tickets`) with creation, assignment, and resolution.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import re
import uuid
from typing import Any

logger = logging.getLogger(__name__)

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from backend.app.models import (
    VALID_ESCALATION_REASONS,
    VALID_ORDER_STATUSES,
    VALID_RETURN_STATUSES,
    VALID_TICKET_PRIORITIES,
    VALID_TICKET_STATUSES,
    AIUsageLog,
    ChatLog,
    ChatMessage,
    ChatSession,
    Customer,
    EmailNotification,
    Order,
    OrderItem,
    ReturnRequest,
    SupportTicket,
    ToolExecutionLog,
)
from backend.app.schemas.chat import ChatMessageOut, ChatSessionHistoryOut
from backend.app.services.email_service import (
    EmailNotificationOut,
    record_and_send_email,
    send_shipping_update_email,
)
from backend.app.utils.exceptions import AccessDeniedError, NotFoundError, ValidationError
from backend.app.utils.security import mask_pii


class AdminOrderItemOut(BaseModel):
    product_id: int
    product_name: str
    brand: str
    size: str
    quantity: int
    price: Decimal
    line_total: Decimal


class AdminOrderOut(BaseModel):
    order_id: int
    customer_id: int
    customer_name: str
    customer_email: str
    status: str
    total: Decimal
    delivery_address: str
    item_count: int
    items: list[AdminOrderItemOut] = Field(default_factory=list)
    created_at: datetime
    delivered_at: datetime | None = None


class AdminReturnOut(BaseModel):
    return_id: int
    order_id: int
    customer_id: int
    customer_name: str
    customer_email: str
    order_total: Decimal
    reason: str
    status: str
    created_at: datetime


class ChatLogOut(BaseModel):
    log_id: int
    customer_id: int
    customer_name: str
    session_id: str
    user_message: str
    ai_reply: str
    tools_called: list[str]
    escalated_to_human: bool
    created_at: datetime


class SupportTicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ticket_id: int
    customer_id: int
    customer_name: str = ""
    customer_email: str = ""
    order_id: int | None = None
    session_id: str | None = None
    issue_summary: str
    conversation_summary: str | None = None
    escalated_reason: str = "CUSTOMER_REQUEST"
    priority: str
    status: str
    assigned_agent: str | None = None
    resolution_notes: str | None = None
    message_count: int = 0
    created_at: datetime
    updated_at: datetime


class SupportTicketDetailOut(BaseModel):
    ticket: SupportTicketOut
    messages: list[ChatMessageOut] = Field(default_factory=list)


class AdminTicketReplyRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    resolve_ticket: bool = False


class AdminTicketReplyOut(BaseModel):
    ticket: SupportTicketOut
    reply_message: ChatMessageOut


class AdminAnalyticsOut(BaseModel):
    total_orders: int
    total_revenue: Decimal
    orders_by_status: dict[str, int]
    total_returns: int
    open_returns: int
    total_chat_turns: int
    escalated_chats: int
    open_support_tickets: int
    total_emails_sent: int
    total_tool_calls: int = 0
    total_ai_tokens: int = 0
    total_ai_cost_usd: Decimal = Decimal("0.00000000")
    top_tools_called: list[dict[str, Any]]


class ToolExecutionLogOut(BaseModel):
    exec_id: int
    customer_id: int
    customer_name: str
    session_id: str | None = None
    tool_name: str
    tool_input_json: str
    tool_output_json: str
    execution_status: str
    duration_ms: int
    executed_at: datetime


class DailyAnalyticsRowOut(BaseModel):
    date: str
    chats_count: int = 0
    orders_count: int = 0
    ai_orders_count: int = 0
    returns_count: int = 0
    handoffs_count: int = 0
    tool_calls_count: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    ai_cost_usd: Decimal = Decimal("0.00000000")


class DailyAnalyticsReportOut(BaseModel):
    days: int
    pricing_note: str
    total_ai_tokens: int
    total_ai_cost_usd: Decimal
    daily: list[DailyAnalyticsRowOut] = Field(default_factory=list)


class CreateSupportHandoffRequest(BaseModel):
    issue_summary: str = Field(..., min_length=5, max_length=1000)
    order_id: int | None = Field(default=None, gt=0)
    session_id: str | None = Field(default=None, max_length=100)
    priority: str = Field(default="MEDIUM")
    escalated_reason: str = Field(default="MANUAL_BUTTON")


class UpdateOrderStatusRequest(BaseModel):
    status: str = Field(..., min_length=3, max_length=30)


class UpdateReturnStatusRequest(BaseModel):
    status: str = Field(..., min_length=3, max_length=30)


class UpdateSupportTicketRequest(BaseModel):
    status: str | None = None
    assigned_agent: str | None = Field(default=None, max_length=120)
    resolution_notes: str | None = Field(default=None, max_length=1000)


_ORDER_MENTION_RE = re.compile(r"(?:order\s*#?|#)(\d+)\b", re.IGNORECASE)


def _customer_store_id(db: Session, customer_id: int) -> int:
    cust = db.get(Customer, customer_id)
    return int(cust.store_id) if cust is not None else 1


def ensure_chat_session(
    db: Session,
    *,
    customer_id: int,
    session_id: str | None = None,
    status: str = "ACTIVE",
) -> ChatSession:
    """Create or fetch a persistent ChatSession strictly owned by `customer_id`."""
    sid = (session_id or "").strip() or uuid.uuid4().hex
    existing = db.get(ChatSession, sid)
    if existing is not None:
        if existing.customer_id != customer_id:
            # Never reuse another customer's session ID
            sid = uuid.uuid4().hex
            existing = None
        else:
            existing.updated_at = datetime.now(timezone.utc)
            return existing

    chat_session = ChatSession(
        session_id=sid,
        store_id=_customer_store_id(db, customer_id),
        customer_id=customer_id,
        status=status,
    )
    db.add(chat_session)
    db.flush()
    return chat_session


def append_chat_message(
    db: Session,
    *,
    customer_id: int,
    session_id: str,
    sender_role: str,
    message_text: str,
    sender_name: str | None = None,
    ticket_id: int | None = None,
    commit: bool = True,
) -> ChatMessage:
    """Persist a single CUSTOMER, AI, or HUMAN_AGENT message into PostgreSQL."""
    chat_session = ensure_chat_session(db, customer_id=customer_id, session_id=session_id)
    msg = ChatMessage(
        store_id=chat_session.store_id,
        session_id=chat_session.session_id,
        customer_id=customer_id,
        ticket_id=ticket_id,
        sender_role=sender_role,
        sender_name=sender_name,
        message_text=message_text,
    )
    db.add(msg)
    chat_session.updated_at = datetime.now(timezone.utc)
    if commit:
        db.commit()
        db.refresh(msg)
    else:
        db.flush()
    return msg


def build_conversation_summary(
    db: Session,
    *,
    customer_id: int,
    session_id: str | None,
    fallback_issue: str,
    order_id: int | None = None,
) -> str:
    """
    Generate a concise, human-friendly summary of the customer's chat so support
    agents immediately see the context when opening a ticket from the queue.
    """
    customer_msgs: list[str] = []
    ai_msgs: list[str] = []

    if session_id:
        rows = db.scalars(
            select(ChatMessage)
            .where(
                ChatMessage.customer_id == customer_id,
                ChatMessage.session_id == session_id,
            )
            .order_by(ChatMessage.created_at.asc(), ChatMessage.message_id.asc())
            .limit(20)
        ).all()
        for row in rows:
            cleaned = mask_pii(row.message_text.strip())
            if row.sender_role == "CUSTOMER":
                customer_msgs.append(cleaned)
            elif row.sender_role == "AI":
                ai_msgs.append(cleaned)

        # Fallback to ChatLog rows if no ChatMessage rows exist yet (legacy tests/sessions)
        if not customer_msgs:
            log_rows = db.scalars(
                select(ChatLog)
                .where(
                    ChatLog.customer_id == customer_id,
                    ChatLog.session_id == session_id,
                )
                .order_by(ChatLog.created_at.asc(), ChatLog.log_id.asc())
                .limit(10)
            ).all()
            for lr in log_rows:
                customer_msgs.append(mask_pii(lr.user_message.strip()))
                ai_msgs.append(mask_pii(lr.ai_reply.strip()))

    if not customer_msgs:
        return mask_pii(fallback_issue.strip())

    # Detect any order IDs referenced in the conversation
    mentioned_orders: list[str] = []
    if order_id:
        mentioned_orders.append(f"#{order_id}")
    for text in customer_msgs:
        for match in _ORDER_MENTION_RE.findall(text):
            tag = f"#{match}"
            if tag not in mentioned_orders:
                mentioned_orders.append(tag)

    recent_asks = [m[:140] + ("..." if len(m) > 140 else "") for m in customer_msgs[-3:]]
    parts = [f"Chat turns: {len(customer_msgs)} customer message(s)."]
    if mentioned_orders:
        parts.append(f"Orders referenced: {', '.join(mentioned_orders[:4])}.")
    parts.append(f"Recent customer messages: {' | '.join(recent_asks)}")
    if ai_msgs:
        last_ai = ai_msgs[-1][:140] + ("..." if len(ai_msgs[-1]) > 140 else "")
        parts.append(f"Last AI response: {last_ai}")
    return " ".join(parts)


# Transparent per-1M-token USD pricing used to calculate actual AI cost from Gemini usage_metadata
# (Gemini Flash-Lite tier: $0.075 / 1M input tokens, $0.30 / 1M output tokens;
#  standard Gemini Flash tier: $0.15 / 1M input tokens, $0.60 / 1M output tokens)
_FLASH_LITE_INPUT_PER_1M = Decimal("0.075")
_FLASH_LITE_OUTPUT_PER_1M = Decimal("0.30")
_FLASH_INPUT_PER_1M = Decimal("0.15")
_FLASH_OUTPUT_PER_1M = Decimal("0.60")
_ONE_MILLION = Decimal("1000000")


def calculate_ai_cost_usd(model_name: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
    """Calculate actual USD cost from real Gemini token counts."""
    lower = (model_name or "").lower()
    if "lite" in lower:
        in_rate, out_rate = _FLASH_LITE_INPUT_PER_1M, _FLASH_LITE_OUTPUT_PER_1M
    else:
        in_rate, out_rate = _FLASH_INPUT_PER_1M, _FLASH_OUTPUT_PER_1M
    cost = (Decimal(max(0, prompt_tokens)) * in_rate + Decimal(max(0, completion_tokens)) * out_rate) / _ONE_MILLION
    return cost.quantize(Decimal("0.00000001"))


def log_tool_execution(
    db: Session,
    *,
    customer_id: int,
    session_id: str | None,
    tool_name: str,
    tool_input: dict[str, Any] | None,
    tool_output: dict[str, Any] | None,
    success: bool,
    duration_ms: int = 0,
) -> None:
    """Persist a PII-masked JSON audit record for a single AI tool invocation."""
    input_str = mask_pii(json.dumps(tool_input or {}, default=str, ensure_ascii=False))[:2000]
    output_str = mask_pii(json.dumps(tool_output or {}, default=str, ensure_ascii=False))[:4000]
    row = ToolExecutionLog(
        store_id=_customer_store_id(db, customer_id),
        customer_id=customer_id,
        session_id=session_id,
        tool_name=tool_name[:80],
        tool_input_json=input_str,
        tool_output_json=output_str,
        execution_status="SUCCESS" if success else "ERROR",
        duration_ms=max(0, int(duration_ms)),
    )
    db.add(row)
    db.commit()


def log_ai_usage(
    db: Session,
    *,
    customer_id: int,
    session_id: str | None,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> None:
    """Persist real Gemini token usage and computed USD cost for daily cost analytics."""
    p_tok = max(0, int(prompt_tokens))
    c_tok = max(0, int(completion_tokens))
    t_tok = p_tok + c_tok
    cost = calculate_ai_cost_usd(model_name, p_tok, c_tok)
    row = AIUsageLog(
        store_id=_customer_store_id(db, customer_id),
        customer_id=customer_id,
        session_id=session_id,
        model_name=(model_name or "gemini-3.5-flash-lite")[:80],
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        total_tokens=t_tok,
        estimated_cost_usd=cost,
    )
    db.add(row)
    db.commit()


def log_chat_turn(
    db: Session,
    *,
    customer_id: int,
    session_id: str,
    user_message: str,
    ai_reply: str,
    tool_calls_made: list[str],
    escalated_to_human: bool = False,
) -> None:
    """Persist a PII-masked AI chat turn in PostgreSQL for Admin Chat Monitoring & Analytics."""
    entry = ChatLog(
        store_id=_customer_store_id(db, customer_id),
        customer_id=customer_id,
        session_id=session_id,
        user_message=mask_pii(user_message),
        ai_reply=mask_pii(ai_reply),
        tools_called=",".join(tool_calls_made),
        escalated_to_human=escalated_to_human,
    )
    db.add(entry)
    db.commit()


def _serialize_ticket(
    db: Session,
    ticket: SupportTicket,
    *,
    customer_name: str = "",
    customer_email: str = "",
) -> SupportTicketOut:
    msg_count = 0
    if ticket.session_id:
        msg_count = (
            db.scalar(
                select(func.count(ChatMessage.message_id)).where(
                    ChatMessage.session_id == ticket.session_id
                )
            )
            or 0
        )
    return SupportTicketOut(
        ticket_id=ticket.ticket_id,
        customer_id=ticket.customer_id,
        customer_name=customer_name,
        customer_email=customer_email,
        order_id=ticket.order_id,
        session_id=ticket.session_id,
        issue_summary=ticket.issue_summary,
        conversation_summary=ticket.conversation_summary or ticket.issue_summary,
        escalated_reason=ticket.escalated_reason or "CUSTOMER_REQUEST",
        priority=ticket.priority,
        status=ticket.status,
        assigned_agent=ticket.assigned_agent,
        resolution_notes=ticket.resolution_notes,
        message_count=msg_count,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
    )


def create_support_ticket_service(
    db: Session,
    *,
    customer_id: int,
    issue_summary: str,
    order_id: int | None = None,
    session_id: str | None = None,
    priority: str = "MEDIUM",
    escalated_reason: str = "CUSTOMER_REQUEST",
) -> SupportTicketOut:
    """Create a human support handoff ticket with an auto-generated chat summary."""
    clean_issue = issue_summary.strip()
    if len(clean_issue) < 5:
        raise ValidationError("Please describe your issue in at least 5 characters.")

    norm_priority = priority.strip().upper()
    if norm_priority not in VALID_TICKET_PRIORITIES:
        norm_priority = "MEDIUM"

    norm_reason = (escalated_reason or "CUSTOMER_REQUEST").strip().upper()
    if norm_reason not in VALID_ESCALATION_REASONS:
        norm_reason = "CUSTOMER_REQUEST"

    customer = db.get(Customer, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    if order_id is not None:
        order = db.get(Order, order_id)
        if order is None:
            raise NotFoundError(f"Order #{order_id} was not found.")
        if order.customer_id != customer_id:
            raise AccessDeniedError("You cannot open a support ticket for another customer's order.")

    # Ensure a persistent ChatSession exists so human agents can reply directly into the customer's chat
    chat_session = ensure_chat_session(
        db,
        customer_id=customer_id,
        session_id=session_id,
        status="ESCALATED",
    )
    chat_session.status = "ESCALATED"
    resolved_session_id = chat_session.session_id

    conversation_summary = build_conversation_summary(
        db,
        customer_id=customer_id,
        session_id=resolved_session_id,
        fallback_issue=clean_issue,
        order_id=order_id,
    )

    ticket = SupportTicket(
        store_id=customer.store_id,
        customer_id=customer_id,
        order_id=order_id,
        session_id=resolved_session_id,
        issue_summary=clean_issue,
        conversation_summary=conversation_summary,
        escalated_reason=norm_reason,
        priority=norm_priority,
        status="OPEN",
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)

    try:
        from backend.app.utils.email_templates import render_support_handoff_email

        rendered = render_support_handoff_email(
            customer=customer,
            ticket_id=ticket.ticket_id,
            priority=ticket.priority,
            issue_summary=ticket.issue_summary,
        )
        record_and_send_email(
            db,
            customer_id=customer.customer_id,
            recipient_email=customer.email,
            event_type="SUPPORT_HANDOFF",
            subject=rendered.subject,
            body=rendered.text_body,
            html_body=rendered.html_body,
            order_id=order_id,
            idempotency_key=f"support_handoff:{ticket.ticket_id}",
            commit=True,
        )
    except Exception:
        logger.exception("Support ticket #%s created, but email notification failed.", ticket.ticket_id)
        db.rollback()

    return _serialize_ticket(
        db,
        ticket,
        customer_name=customer.name,
        customer_email=customer.email,
    )


def _serialize_admin_order(o: Order) -> AdminOrderOut:
    items_out = [
        AdminOrderItemOut(
            product_id=i.product_id,
            product_name=i.product.name if i.product else f"Product #{i.product_id}",
            brand=i.product.brand if i.product else "Myntra",
            size=i.size,
            quantity=i.quantity,
            price=Decimal(i.price),
            line_total=Decimal(i.price) * i.quantity,
        )
        for i in o.items
    ]
    return AdminOrderOut(
        order_id=o.order_id,
        customer_id=o.customer_id,
        customer_name=o.customer.name if o.customer else f"Customer #{o.customer_id}",
        customer_email=o.customer.email if o.customer else "",
        status=o.status,
        total=Decimal(o.total),
        delivery_address=o.delivery_address,
        item_count=sum(i.quantity for i in o.items),
        items=items_out,
        created_at=o.created_at,
        delivered_at=o.delivered_at,
    )


def list_admin_orders(
    db: Session,
    *,
    store_id: int | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[AdminOrderOut]:
    stmt = (
        select(Order)
        .options(
            selectinload(Order.customer),
            selectinload(Order.items).selectinload(OrderItem.product),
        )
        .order_by(Order.created_at.desc(), Order.order_id.desc())
        .limit(limit)
    )
    if store_id is not None:
        stmt = stmt.where(Order.store_id == store_id)
    if status:
        stmt = stmt.where(Order.status == status.strip().upper())

    orders = db.scalars(stmt).all()
    return [_serialize_admin_order(o) for o in orders]


def admin_update_order_status(
    db: Session,
    *,
    order_id: int,
    new_status: str,
    store_id: int | None = None,
) -> AdminOrderOut:
    """
    Update an order's lifecycle status and trigger shipping/delivery emails ONLY
    when the order genuinely transitions INTO `SHIPPED` or `DELIVERED`.
    """
    norm = new_status.strip().upper()
    if norm not in VALID_ORDER_STATUSES:
        raise ValidationError(f"Invalid order status '{new_status}'. Allowed: {', '.join(VALID_ORDER_STATUSES)}")

    stmt = (
        select(Order)
        .options(
            selectinload(Order.customer),
            selectinload(Order.items).selectinload(OrderItem.product),
        )
        .where(Order.order_id == order_id)
    )
    if store_id is not None:
        stmt = stmt.where(Order.store_id == store_id)
    order = db.scalar(stmt)
    if order is None:
        raise NotFoundError(f"Order #{order_id} was not found.")

    previous_status = order.status
    order.status = norm
    if norm == "DELIVERED" and order.delivered_at is None:
        order.delivered_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(order)

    # Phase 3 & 4: Only send shipping/delivery/cancellation email on an actual transition,
    # isolated after commit so an email failure never breaks admin order management.
    if previous_status != norm and order.customer is not None:
        if norm in ("SHIPPED", "DELIVERED"):
            try:
                send_shipping_update_email(db, order=order, customer=order.customer)
            except Exception:
                logger.exception(
                    "Order #%s status updated to %s, but shipping/delivery email failed.",
                    order.order_id,
                    norm,
                )
                db.rollback()
        elif norm == "CANCELLED":
            try:
                from backend.app.services.email_service import send_order_cancelled_email

                send_order_cancelled_email(db, order=order, customer=order.customer)
            except Exception:
                logger.exception(
                    "Order #%s status updated to CANCELLED, but cancellation email failed.",
                    order.order_id,
                )
                db.rollback()

    return _serialize_admin_order(order)


def list_admin_returns(
    db: Session,
    *,
    store_id: int | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[AdminReturnOut]:
    stmt = (
        select(ReturnRequest)
        .options(selectinload(ReturnRequest.order).selectinload(Order.customer))
        .order_by(ReturnRequest.created_at.desc(), ReturnRequest.return_id.desc())
        .limit(limit)
    )
    if store_id is not None:
        stmt = stmt.where(ReturnRequest.store_id == store_id)
    if status:
        stmt = stmt.where(ReturnRequest.status == status.strip().upper())

    returns = db.scalars(stmt).all()
    results: list[AdminReturnOut] = []
    for r in returns:
        order = r.order
        cust = order.customer if order else None
        results.append(
            AdminReturnOut(
                return_id=r.return_id,
                order_id=r.order_id,
                customer_id=order.customer_id if order else 0,
                customer_name=cust.name if cust else "Unknown",
                customer_email=cust.email if cust else "",
                order_total=Decimal(order.total) if order else Decimal("0.00"),
                reason=r.reason,
                status=r.status,
                created_at=r.created_at,
            )
        )
    return results


def admin_update_return_status(
    db: Session,
    *,
    return_id: int,
    new_status: str,
    store_id: int | None = None,
) -> AdminReturnOut:
    norm = new_status.strip().upper()
    if norm not in VALID_RETURN_STATUSES:
        raise ValidationError(f"Invalid return status '{new_status}'. Allowed: {', '.join(VALID_RETURN_STATUSES)}")

    stmt = (
        select(ReturnRequest)
        .options(selectinload(ReturnRequest.order).selectinload(Order.customer))
        .where(ReturnRequest.return_id == return_id)
    )
    if store_id is not None:
        stmt = stmt.where(ReturnRequest.store_id == store_id)
    ret = db.scalar(stmt)
    if ret is None:
        raise NotFoundError(f"Return #{return_id} was not found.")

    ret.status = norm
    if norm == "REFUNDED" and ret.order is not None:
        ret.order.status = "RETURNED"

    db.commit()
    db.refresh(ret)

    order = ret.order
    cust = order.customer if order else None
    return AdminReturnOut(
        return_id=ret.return_id,
        order_id=ret.order_id,
        customer_id=order.customer_id if order else 0,
        customer_name=cust.name if cust else "Unknown",
        customer_email=cust.email if cust else "",
        order_total=Decimal(order.total) if order else Decimal("0.00"),
        reason=ret.reason,
        status=ret.status,
        created_at=ret.created_at,
    )


def list_admin_chat_logs(
    db: Session,
    *,
    store_id: int | None = None,
    limit: int = 50,
) -> list[ChatLogOut]:
    stmt = (
        select(ChatLog, Customer.name)
        .join(Customer, ChatLog.customer_id == Customer.customer_id)
        .order_by(ChatLog.created_at.desc(), ChatLog.log_id.desc())
        .limit(limit)
    )
    if store_id is not None:
        stmt = stmt.where(ChatLog.store_id == store_id)
    rows = db.execute(stmt).all()

    return [
        ChatLogOut(
            log_id=log.log_id,
            customer_id=log.customer_id,
            customer_name=name,
            session_id=log.session_id,
            user_message=mask_pii(log.user_message),
            ai_reply=mask_pii(log.ai_reply),
            tools_called=[t for t in log.tools_called.split(",") if t],
            escalated_to_human=log.escalated_to_human,
            created_at=log.created_at,
        )
        for log, name in rows
    ]


def list_admin_support_tickets(
    db: Session,
    *,
    store_id: int | None = None,
    status: str | None = None,
) -> list[SupportTicketOut]:
    stmt = (
        select(SupportTicket, Customer.name, Customer.email)
        .join(Customer, SupportTicket.customer_id == Customer.customer_id)
        .order_by(SupportTicket.created_at.desc(), SupportTicket.ticket_id.desc())
    )
    if store_id is not None:
        stmt = stmt.where(SupportTicket.store_id == store_id)
    if status:
        stmt = stmt.where(SupportTicket.status == status.strip().upper())

    rows = db.execute(stmt).all()
    return [
        _serialize_ticket(db, t, customer_name=name, customer_email=email)
        for t, name, email in rows
    ]


def get_admin_support_ticket_detail(
    db: Session,
    *,
    ticket_id: int,
    store_id: int | None = None,
) -> SupportTicketDetailOut:
    """Return a support ticket with its short conversation summary and full chat history."""
    ticket = db.get(SupportTicket, ticket_id)
    if ticket is None or (store_id is not None and ticket.store_id != store_id):
        raise NotFoundError(f"Support ticket #{ticket_id} was not found.")

    cust = db.get(Customer, ticket.customer_id)
    messages: list[ChatMessageOut] = []
    if ticket.session_id:
        rows = db.scalars(
            select(ChatMessage)
            .where(ChatMessage.session_id == ticket.session_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.message_id.asc())
        ).all()
        messages = [
            ChatMessageOut(
                message_id=m.message_id,
                session_id=m.session_id,
                customer_id=m.customer_id,
                ticket_id=m.ticket_id,
                sender_role=m.sender_role,
                sender_name=m.sender_name,
                message_text=mask_pii(m.message_text) if m.sender_role != "HUMAN_AGENT" else m.message_text,
                created_at=m.created_at,
            )
            for m in rows
        ]

    return SupportTicketDetailOut(
        ticket=_serialize_ticket(
            db,
            ticket,
            customer_name=cust.name if cust else "",
            customer_email=cust.email if cust else "",
        ),
        messages=messages,
    )


def admin_reply_to_support_ticket(
    db: Session,
    *,
    ticket_id: int,
    admin_user: Customer,
    message: str,
    resolve_ticket: bool = False,
) -> AdminTicketReplyOut:
    """
    Send a live human support agent reply from the Admin Dashboard directly into
    the customer's persistent chat session so the customer sees it in their chat UI.
    """
    clean_message = message.strip()
    if not clean_message:
        raise ValidationError("Reply message cannot be empty.")

    ticket = db.get(SupportTicket, ticket_id)
    if ticket is None or ticket.store_id != admin_user.store_id:
        raise NotFoundError(f"Support ticket #{ticket_id} was not found.")

    chat_session = ensure_chat_session(
        db,
        customer_id=ticket.customer_id,
        session_id=ticket.session_id,
        status="RESOLVED" if resolve_ticket else "ESCALATED",
    )
    ticket.session_id = chat_session.session_id

    reply_msg = append_chat_message(
        db,
        customer_id=ticket.customer_id,
        session_id=chat_session.session_id,
        sender_role="HUMAN_AGENT",
        sender_name=f"{admin_user.name} (Human Support)",
        message_text=clean_message,
        ticket_id=ticket.ticket_id,
        commit=False,
    )

    if not ticket.assigned_agent:
        ticket.assigned_agent = admin_user.name
    if resolve_ticket:
        ticket.status = "RESOLVED"
        chat_session.status = "RESOLVED"
    elif ticket.status == "OPEN":
        ticket.status = "IN_PROGRESS"
    ticket.updated_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(ticket)
    db.refresh(reply_msg)

    cust = db.get(Customer, ticket.customer_id)
    return AdminTicketReplyOut(
        ticket=_serialize_ticket(
            db,
            ticket,
            customer_name=cust.name if cust else "",
            customer_email=cust.email if cust else "",
        ),
        reply_message=ChatMessageOut.model_validate(reply_msg),
    )


def get_customer_session_history(
    db: Session,
    *,
    customer_id: int,
    session_id: str | None = None,
) -> ChatSessionHistoryOut | None:
    """
    Return the authenticated customer's persistent chat history (including live
    HUMAN_AGENT replies) while strictly preventing cross-customer access.
    """
    if session_id:
        chat_session = db.get(ChatSession, session_id)
        if chat_session is None:
            raise NotFoundError(f"Chat session '{session_id}' was not found.")
        if chat_session.customer_id != customer_id:
            raise AccessDeniedError("You do not have permission to view this chat session.")
    else:
        chat_session = db.scalar(
            select(ChatSession)
            .where(ChatSession.customer_id == customer_id)
            .order_by(ChatSession.updated_at.desc())
            .limit(1)
        )
        if chat_session is None:
            return None

    rows = db.scalars(
        select(ChatMessage)
        .where(
            ChatMessage.session_id == chat_session.session_id,
            ChatMessage.customer_id == customer_id,
        )
        .order_by(ChatMessage.created_at.asc(), ChatMessage.message_id.asc())
    ).all()

    latest_ticket = db.scalar(
        select(SupportTicket)
        .where(
            SupportTicket.customer_id == customer_id,
            SupportTicket.session_id == chat_session.session_id,
        )
        .order_by(SupportTicket.created_at.desc(), SupportTicket.ticket_id.desc())
        .limit(1)
    )
    active_ticket_dict = None
    if latest_ticket is not None:
        active_ticket_dict = {
            "ticket_id": latest_ticket.ticket_id,
            "status": latest_ticket.status,
            "priority": latest_ticket.priority,
            "assigned_agent": latest_ticket.assigned_agent,
            "issue_summary": latest_ticket.issue_summary,
            "conversation_summary": latest_ticket.conversation_summary,
            "updated_at": latest_ticket.updated_at.isoformat() if latest_ticket.updated_at else None,
        }

    return ChatSessionHistoryOut(
        session_id=chat_session.session_id,
        status=chat_session.status,
        messages=[ChatMessageOut.model_validate(m) for m in rows],
        active_ticket=active_ticket_dict,
    )


def admin_update_support_ticket(
    db: Session,
    *,
    ticket_id: int,
    store_id: int | None = None,
    status: str | None = None,
    assigned_agent: str | None = None,
    resolution_notes: str | None = None,
) -> SupportTicketOut:
    ticket = db.get(SupportTicket, ticket_id)
    if ticket is None or (store_id is not None and ticket.store_id != store_id):
        raise NotFoundError(f"Support ticket #{ticket_id} was not found.")

    if status is not None:
        norm = status.strip().upper()
        if norm not in VALID_TICKET_STATUSES:
            raise ValidationError(f"Invalid ticket status '{status}'. Allowed: {', '.join(VALID_TICKET_STATUSES)}")
        ticket.status = norm
        if ticket.session_id:
            sess = db.get(ChatSession, ticket.session_id)
            if sess is not None:
                sess.status = "RESOLVED" if norm == "RESOLVED" else "ESCALATED"

    if assigned_agent is not None:
        ticket.assigned_agent = assigned_agent.strip() or None

    if resolution_notes is not None:
        ticket.resolution_notes = resolution_notes.strip() or None

    ticket.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(ticket)

    cust = db.get(Customer, ticket.customer_id)
    return _serialize_ticket(
        db,
        ticket,
        customer_name=cust.name if cust else "",
        customer_email=cust.email if cust else "",
    )


def get_admin_analytics(db: Session, *, store_id: int | None = None) -> AdminAnalyticsOut:
    """Compute live operational & AI analytics strictly scoped to `store_id`."""
    def _opt(stmt, model):
        return stmt.where(model.store_id == store_id) if store_id is not None else stmt

    total_orders = db.scalar(_opt(select(func.count(Order.order_id)), Order)) or 0
    total_revenue = db.scalar(
        _opt(select(func.coalesce(func.sum(Order.total), 0)).where(Order.status != "CANCELLED"), Order)
    ) or Decimal("0.00")

    status_rows = db.execute(
        _opt(select(Order.status, func.count(Order.order_id)), Order).group_by(Order.status)
    ).all()
    orders_by_status = {status: count for status, count in status_rows}

    total_returns = db.scalar(_opt(select(func.count(ReturnRequest.return_id)), ReturnRequest)) or 0
    open_returns = (
        db.scalar(
            _opt(
                select(func.count(ReturnRequest.return_id)).where(
                    ReturnRequest.status.in_(("REQUESTED", "APPROVED", "PICKED_UP"))
                ),
                ReturnRequest,
            )
        )
        or 0
    )

    total_chat_turns = db.scalar(_opt(select(func.count(ChatLog.log_id)), ChatLog)) or 0
    escalated_chats = (
        db.scalar(_opt(select(func.count(ChatLog.log_id)).where(ChatLog.escalated_to_human.is_(True)), ChatLog))
        or 0
    )
    open_tickets = (
        db.scalar(
            _opt(
                select(func.count(SupportTicket.ticket_id)).where(
                    SupportTicket.status.in_(("OPEN", "IN_PROGRESS"))
                ),
                SupportTicket,
            )
        )
        or 0
    )
    total_emails = db.scalar(_opt(select(func.count(EmailNotification.notification_id)), EmailNotification)) or 0
    total_tool_calls = db.scalar(_opt(select(func.count(ToolExecutionLog.exec_id)), ToolExecutionLog)) or 0
    total_ai_tokens = db.scalar(_opt(select(func.coalesce(func.sum(AIUsageLog.total_tokens), 0)), AIUsageLog)) or 0
    total_ai_cost_usd = db.scalar(
        _opt(select(func.coalesce(func.sum(AIUsageLog.estimated_cost_usd), 0)), AIUsageLog)
    ) or Decimal("0.00000000")

    tool_counter: Counter[str] = Counter()
    for tool_csv in db.scalars(_opt(select(ChatLog.tools_called), ChatLog)).all():
        for name in (tool_csv or "").split(","):
            if name.strip():
                tool_counter[name.strip()] += 1
    if not tool_counter:
        for t_name in db.scalars(_opt(select(ToolExecutionLog.tool_name), ToolExecutionLog)).all():
            if t_name:
                tool_counter[t_name] += 1

    top_tools = [{"tool": k, "count": v} for k, v in tool_counter.most_common(8)]

    return AdminAnalyticsOut(
        total_orders=total_orders,
        total_revenue=Decimal(str(total_revenue)),
        orders_by_status=orders_by_status,
        total_returns=total_returns,
        open_returns=open_returns,
        total_chat_turns=total_chat_turns,
        escalated_chats=escalated_chats,
        open_support_tickets=open_tickets,
        total_emails_sent=total_emails,
        total_tool_calls=total_tool_calls,
        total_ai_tokens=int(total_ai_tokens),
        total_ai_cost_usd=Decimal(str(total_ai_cost_usd)),
        top_tools_called=top_tools,
    )


def list_admin_tool_logs(
    db: Session,
    *,
    store_id: int | None = None,
    tool_name: str | None = None,
    limit: int = 100,
) -> list[ToolExecutionLogOut]:
    """List detailed PII-masked AI tool executions (tool name, JSON input/output, status, timestamp)."""
    stmt = (
        select(ToolExecutionLog, Customer.name)
        .join(Customer, ToolExecutionLog.customer_id == Customer.customer_id)
        .order_by(ToolExecutionLog.executed_at.desc(), ToolExecutionLog.exec_id.desc())
        .limit(limit)
    )
    if store_id is not None:
        stmt = stmt.where(ToolExecutionLog.store_id == store_id)
    if tool_name and tool_name.strip():
        stmt = stmt.where(ToolExecutionLog.tool_name == tool_name.strip())

    rows = db.execute(stmt).all()
    return [
        ToolExecutionLogOut(
            exec_id=row.exec_id,
            customer_id=row.customer_id,
            customer_name=name,
            session_id=row.session_id,
            tool_name=row.tool_name,
            tool_input_json=mask_pii(row.tool_input_json),
            tool_output_json=mask_pii(row.tool_output_json),
            execution_status=row.execution_status,
            duration_ms=row.duration_ms,
            executed_at=row.executed_at,
        )
        for row, name in rows
    ]


def get_admin_daily_analytics(
    db: Session,
    *,
    store_id: int | None = None,
    days: int = 14,
) -> DailyAnalyticsReportOut:
    """
    Compute real per-day operational & AI cost metrics over the last `days` calendar days (UTC)
    strictly scoped to `store_id`.
    """
    def _opt(stmt, model):
        return stmt.where(model.store_id == store_id) if store_id is not None else stmt

    clamped_days = max(1, min(int(days), 90))
    now_utc = datetime.now(timezone.utc)
    start_dt = (now_utc - timedelta(days=clamped_days - 1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    day_map: dict[str, dict[str, Any]] = {}
    for offset in range(clamped_days):
        d_str = (start_dt + timedelta(days=offset)).strftime("%Y-%m-%d")
        day_map[d_str] = {
            "date": d_str,
            "chats_count": 0,
            "orders_count": 0,
            "ai_orders_count": 0,
            "returns_count": 0,
            "handoffs_count": 0,
            "tool_calls_count": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "ai_cost_usd": Decimal("0.00000000"),
        }

    def _day_key(dt: datetime | None) -> str | None:
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        key = dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
        return key if key in day_map else None

    for dt in db.scalars(_opt(select(ChatLog.created_at).where(ChatLog.created_at >= start_dt), ChatLog)).all():
        k = _day_key(dt)
        if k:
            day_map[k]["chats_count"] += 1

    for dt in db.scalars(_opt(select(Order.created_at).where(Order.created_at >= start_dt), Order)).all():
        k = _day_key(dt)
        if k:
            day_map[k]["orders_count"] += 1

    for dt in db.scalars(
        _opt(select(ReturnRequest.created_at).where(ReturnRequest.created_at >= start_dt), ReturnRequest)
    ).all():
        k = _day_key(dt)
        if k:
            day_map[k]["returns_count"] += 1

    for dt in db.scalars(
        _opt(select(SupportTicket.created_at).where(SupportTicket.created_at >= start_dt), SupportTicket)
    ).all():
        k = _day_key(dt)
        if k:
            day_map[k]["handoffs_count"] += 1

    tool_rows = db.execute(
        _opt(
            select(
                ToolExecutionLog.executed_at,
                ToolExecutionLog.tool_name,
                ToolExecutionLog.execution_status,
            ).where(ToolExecutionLog.executed_at >= start_dt),
            ToolExecutionLog,
        )
    ).all()
    for dt, t_name, t_status in tool_rows:
        k = _day_key(dt)
        if k:
            day_map[k]["tool_calls_count"] += 1
            if t_name == "place_order" and t_status == "SUCCESS":
                day_map[k]["ai_orders_count"] += 1

    total_tokens_sum = 0
    total_cost_sum = Decimal("0.00000000")
    usage_rows = db.execute(
        _opt(
            select(
                AIUsageLog.created_at,
                AIUsageLog.prompt_tokens,
                AIUsageLog.completion_tokens,
                AIUsageLog.total_tokens,
                AIUsageLog.estimated_cost_usd,
            ).where(AIUsageLog.created_at >= start_dt),
            AIUsageLog,
        )
    ).all()
    for dt, p_tok, c_tok, t_tok, cost in usage_rows:
        k = _day_key(dt)
        cost_dec = Decimal(str(cost or 0))
        if k:
            day_map[k]["prompt_tokens"] += int(p_tok or 0)
            day_map[k]["completion_tokens"] += int(c_tok or 0)
            day_map[k]["total_tokens"] += int(t_tok or 0)
            day_map[k]["ai_cost_usd"] += cost_dec
        total_tokens_sum += int(t_tok or 0)
        total_cost_sum += cost_dec

    ordered_rows = [
        DailyAnalyticsRowOut(**day_map[k]) for k in sorted(day_map.keys(), reverse=True)
    ]
    return DailyAnalyticsReportOut(
        days=clamped_days,
        pricing_note="Calculated from actual Gemini usage_metadata tokens (Flash-Lite: $0.075/1M input, $0.30/1M output).",
        total_ai_tokens=total_tokens_sum,
        total_ai_cost_usd=total_cost_sum.quantize(Decimal("0.00000001")),
        daily=ordered_rows,
    )


def list_all_notifications_admin(
    db: Session,
    *,
    store_id: int | None = None,
    limit: int = 50,
) -> list[EmailNotificationOut]:
    stmt = (
        select(EmailNotification)
        .order_by(EmailNotification.created_at.desc(), EmailNotification.notification_id.desc())
        .limit(limit)
    )
    if store_id is not None:
        stmt = stmt.where(EmailNotification.store_id == store_id)
    rows = db.scalars(stmt).all()
    return [EmailNotificationOut.model_validate(r) for r in rows]
