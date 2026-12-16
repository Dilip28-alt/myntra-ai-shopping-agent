"""
Bonus Task 6: Weekly Store Report Service.

Computes 100% real per-store metrics from PostgreSQL:
1. Total customer chats (`chat_logs`)
2. Orders placed through AI conversations (`tool_execution_logs` place_order=SUCCESS, falling back to `chat_logs` tools_called)
3. Total returns (`returns`)
4. Top three return reasons (`returns.reason`)
5. Number of human support handoffs (`support_tickets`)
6. Estimated AI usage cost (`ai_usage_logs`, with clear reporting of any historical chat turns lacking token usage rows)

Supports:
- On-demand **"Send now"** from Admin Dashboard (`trigger_type='MANUAL'`)
- Automatic weekly scheduled delivery (`trigger_type='SCHEDULED'`), deduplicated per `(store_id, period_key)`!
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import secrets
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.models import (
    AIUsageLog,
    ChatLog,
    Customer,
    ReturnRequest,
    Store,
    SupportTicket,
    ToolExecutionLog,
    WeeklyStoreReport,
)
from backend.app.services.email_service import record_and_send_email
from backend.app.utils.email_templates import render_weekly_store_report_email
from backend.app.utils.exceptions import NotFoundError

logger = logging.getLogger(__name__)


class ReturnReasonCountOut(BaseModel):
    reason: str
    count: int


class WeeklyStoreMetricsOut(BaseModel):
    store_id: int
    store_name: str
    period_key: str
    period_start: datetime
    period_end: datetime
    total_chats: int
    ai_orders: int
    total_returns: int
    top_return_reasons: list[ReturnReasonCountOut] = Field(default_factory=list)
    human_handoffs: int
    total_ai_tokens: int
    estimated_ai_cost_usd: Decimal
    cost_note: str


class WeeklyStoreReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    report_id: int
    store_id: int
    period_key: str
    period_start: datetime
    period_end: datetime
    trigger_type: str
    recipient_email: str
    total_chats: int
    ai_orders: int
    total_returns: int
    top_return_reasons: list[ReturnReasonCountOut] = Field(default_factory=list)
    human_handoffs: int
    total_ai_tokens: int
    estimated_ai_cost_usd: Decimal
    delivery_status: str
    error_message: str | None = None
    sent_at: datetime | None = None
    created_at: datetime


def _iso_period_key(dt: datetime) -> str:
    iso_year, iso_week, _ = dt.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def compute_weekly_store_metrics(
    db: Session,
    *,
    store_id: int,
    days: int = 7,
    now_utc: datetime | None = None,
) -> WeeklyStoreMetricsOut:
    """Compute real 7-day operational and AI cost metrics strictly for `store_id`."""
    store = db.get(Store, store_id)
    if store is None:
        raise NotFoundError(f"Store #{store_id} was not found.")

    period_end = now_utc or datetime.now(timezone.utc)
    period_start = period_end - timedelta(days=max(1, int(days)))
    period_key = _iso_period_key(period_end)

    total_chats = (
        db.scalar(
            select(func.count(ChatLog.log_id)).where(
                ChatLog.store_id == store_id,
                ChatLog.created_at >= period_start,
                ChatLog.created_at <= period_end,
            )
        )
        or 0
    )

    ai_orders_from_tools = (
        db.scalar(
            select(func.count(ToolExecutionLog.exec_id)).where(
                ToolExecutionLog.store_id == store_id,
                ToolExecutionLog.tool_name == "place_order",
                ToolExecutionLog.execution_status == "SUCCESS",
                ToolExecutionLog.executed_at >= period_start,
                ToolExecutionLog.executed_at <= period_end,
            )
        )
        or 0
    )
    if ai_orders_from_tools > 0:
        ai_orders = int(ai_orders_from_tools)
    else:
        chat_tools = db.scalars(
            select(ChatLog.tools_called).where(
                ChatLog.store_id == store_id,
                ChatLog.created_at >= period_start,
                ChatLog.created_at <= period_end,
            )
        ).all()
        ai_orders = sum(
            1 for csv in chat_tools if "place_order" in [t.strip() for t in (csv or "").split(",")]
        )

    return_reasons_raw = db.scalars(
        select(ReturnRequest.reason).where(
            ReturnRequest.store_id == store_id,
            ReturnRequest.created_at >= period_start,
            ReturnRequest.created_at <= period_end,
        )
    ).all()
    total_returns = len(return_reasons_raw)
    reason_counts = Counter(r.strip() for r in return_reasons_raw if (r or "").strip())
    top_reasons = [
        ReturnReasonCountOut(reason=reason, count=count)
        for reason, count in reason_counts.most_common(3)
    ]

    human_handoffs = (
        db.scalar(
            select(func.count(SupportTicket.ticket_id)).where(
                SupportTicket.store_id == store_id,
                SupportTicket.created_at >= period_start,
                SupportTicket.created_at <= period_end,
            )
        )
        or 0
    )

    usage_count = (
        db.scalar(
            select(func.count(AIUsageLog.usage_id)).where(
                AIUsageLog.store_id == store_id,
                AIUsageLog.created_at >= period_start,
                AIUsageLog.created_at <= period_end,
            )
        )
        or 0
    )
    total_ai_tokens = (
        db.scalar(
            select(func.coalesce(func.sum(AIUsageLog.total_tokens), 0)).where(
                AIUsageLog.store_id == store_id,
                AIUsageLog.created_at >= period_start,
                AIUsageLog.created_at <= period_end,
            )
        )
        or 0
    )
    estimated_ai_cost = db.scalar(
        select(func.coalesce(func.sum(AIUsageLog.estimated_cost_usd), 0)).where(
            AIUsageLog.store_id == store_id,
            AIUsageLog.created_at >= period_start,
            AIUsageLog.created_at <= period_end,
        )
    ) or Decimal("0.00000000")

    if usage_count > 0:
        cost_note = (
            f"Computed from {usage_count} live Gemini token usage record(s) "
            "(Flash-Lite: $0.075/1M input, $0.30/1M output)."
        )
    elif total_chats > 0:
        cost_note = (
            "No Gemini token usage rows recorded for these historical chat turns; "
            "all live Gemini calls automatically log real token usage going forward."
        )
    else:
        cost_note = "No AI chat calls recorded in this reporting period ($0.00)."

    return WeeklyStoreMetricsOut(
        store_id=store.store_id,
        store_name=store.name,
        period_key=period_key,
        period_start=period_start,
        period_end=period_end,
        total_chats=int(total_chats),
        ai_orders=int(ai_orders),
        total_returns=int(total_returns),
        top_return_reasons=top_reasons,
        human_handoffs=int(human_handoffs),
        total_ai_tokens=int(total_ai_tokens),
        estimated_ai_cost_usd=Decimal(str(estimated_ai_cost)).quantize(Decimal("0.00000001")),
        cost_note=cost_note,
    )


def _serialize_report(row: WeeklyStoreReport) -> WeeklyStoreReportOut:
    try:
        parsed_reasons = json.loads(row.top_return_reasons_json or "[]")
    except Exception:
        parsed_reasons = []
    return WeeklyStoreReportOut(
        report_id=row.report_id,
        store_id=row.store_id,
        period_key=row.period_key,
        period_start=row.period_start,
        period_end=row.period_end,
        trigger_type=row.trigger_type,
        recipient_email=row.recipient_email,
        total_chats=row.total_chats,
        ai_orders=row.ai_orders,
        total_returns=row.total_returns,
        top_return_reasons=[
            ReturnReasonCountOut(reason=str(r.get("reason", "")), count=int(r.get("count", 0)))
            for r in parsed_reasons
            if isinstance(r, dict)
        ],
        human_handoffs=row.human_handoffs,
        total_ai_tokens=0,
        estimated_ai_cost_usd=Decimal(str(row.estimated_ai_cost_usd)),
        delivery_status=row.delivery_status,
        error_message=row.error_message,
        sent_at=row.created_at if row.delivery_status in ("SENT", "LOGGED") else None,
        created_at=row.created_at,
    )


def generate_and_send_weekly_report(
    db: Session,
    *,
    store_id: int,
    admin_user: Customer,
    trigger_type: str = "MANUAL",
    days: int = 7,
) -> WeeklyStoreReportOut:
    """
    Generate real weekly store metrics for `store_id`, email the HTML report to
    `admin_user.email`, and persist the history record in `weekly_store_reports`.

    For `trigger_type == "SCHEDULED"`, strictly prevents duplicate reports for the
    same `(store_id, period_key)` via unique constraint `(store_id, period_key)`.
    """
    norm_trigger = "SCHEDULED" if trigger_type.upper() == "SCHEDULED" else "MANUAL"
    metrics = compute_weekly_store_metrics(db, store_id=store_id, days=days)
    stored_period_key = (
        f"SCHEDULED-{metrics.period_key}"
        if norm_trigger == "SCHEDULED"
        else f"MANUAL-{metrics.period_key}-{secrets.token_hex(4)}"
    )

    if norm_trigger == "SCHEDULED":
        existing_sched = db.scalar(
            select(WeeklyStoreReport).where(
                WeeklyStoreReport.store_id == store_id,
                WeeklyStoreReport.period_key == stored_period_key,
                WeeklyStoreReport.trigger_type == "SCHEDULED",
                WeeklyStoreReport.delivery_status.in_(("SENT", "LOGGED")),
            )
        )
        if existing_sched is not None:
            return _serialize_report(existing_sched)

    reasons_dicts = [{"reason": r.reason, "count": r.count} for r in metrics.top_return_reasons]
    rendered = render_weekly_store_report_email(
        store_name=metrics.store_name,
        admin_name=admin_user.name,
        period_start=metrics.period_start,
        period_end=metrics.period_end,
        total_chats=metrics.total_chats,
        ai_orders=metrics.ai_orders,
        total_returns=metrics.total_returns,
        top_return_reasons=reasons_dicts,
        human_handoffs=metrics.human_handoffs,
        estimated_ai_cost_usd=metrics.estimated_ai_cost_usd,
        total_ai_tokens=metrics.total_ai_tokens,
        cost_note=metrics.cost_note,
    )

    idemp_key = (
        f"weekly_report:scheduled:{store_id}:{metrics.period_key}"
        if norm_trigger == "SCHEDULED"
        else None
    )

    notif = record_and_send_email(
        db,
        customer_id=admin_user.customer_id,
        store_id=store_id,
        recipient_email=admin_user.email,
        event_type="WEEKLY_STORE_REPORT",
        subject=rendered.subject,
        body=rendered.text_body,
        html_body=rendered.html_body,
        idempotency_key=idemp_key,
        commit=False,
    )

    report = WeeklyStoreReport(
        store_id=store_id,
        period_key=stored_period_key,
        period_start=metrics.period_start,
        period_end=metrics.period_end,
        trigger_type=norm_trigger,
        recipient_email=admin_user.email,
        total_chats=metrics.total_chats,
        ai_orders=metrics.ai_orders,
        total_returns=metrics.total_returns,
        top_return_reasons_json=json.dumps(reasons_dicts, ensure_ascii=False),
        human_handoffs=metrics.human_handoffs,
        estimated_ai_cost_usd=metrics.estimated_ai_cost_usd.quantize(Decimal("0.000001")),
        delivery_status=notif.delivery_status,
        notification_id=notif.notification_id,
        error_message=notif.error_message,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    out = _serialize_report(report)
    out.total_ai_tokens = metrics.total_ai_tokens
    return out


def list_weekly_store_reports(
    db: Session,
    *,
    store_id: int,
    limit: int = 20,
) -> list[WeeklyStoreReportOut]:
    rows = db.scalars(
        select(WeeklyStoreReport)
        .where(WeeklyStoreReport.store_id == store_id)
        .order_by(WeeklyStoreReport.created_at.desc(), WeeklyStoreReport.report_id.desc())
        .limit(limit)
    ).all()
    return [_serialize_report(r) for r in rows]


def run_scheduled_weekly_reports(db: Session, *, now_utc: datetime | None = None) -> dict[str, Any]:
    """
    Automatic weekly report dispatcher: iterates all active stores, finds the
    store owner / primary active ADMIN, and sends one SCHEDULED report per
    `(store_id, ISO-week)` without duplicates.
    """
    current = now_utc or datetime.now(timezone.utc)
    period_key = _iso_period_key(current)
    stores = db.scalars(select(Store).where(Store.is_active.is_(True))).all()

    sent = 0
    skipped = 0
    failed = 0
    for store in stores:
        sched_key = f"SCHEDULED-{period_key}"
        already = db.scalar(
            select(WeeklyStoreReport.report_id).where(
                WeeklyStoreReport.store_id == store.store_id,
                WeeklyStoreReport.period_key == sched_key,
                WeeklyStoreReport.trigger_type == "SCHEDULED",
                WeeklyStoreReport.delivery_status.in_(("SENT", "LOGGED")),
            )
        )
        if already is not None:
            skipped += 1
            continue

        owner = None
        if store.owner_email:
            owner = db.scalar(
                select(Customer)
                .where(
                    Customer.store_id == store.store_id,
                    func.lower(Customer.email) == store.owner_email.lower(),
                    Customer.role == "ADMIN",
                    Customer.is_active.is_(True),
                )
                .limit(1)
            )
        if owner is None:
            owner = db.scalar(
                select(Customer)
                .where(
                    Customer.store_id == store.store_id,
                    Customer.role == "ADMIN",
                    Customer.is_active.is_(True),
                )
                .order_by(Customer.customer_id.asc())
                .limit(1)
            )
        if owner is None:
            skipped += 1
            continue

        try:
            res = generate_and_send_weekly_report(
                db,
                store_id=store.store_id,
                admin_user=owner,
                trigger_type="SCHEDULED",
            )
            if res.delivery_status in ("SENT", "LOGGED"):
                sent += 1
            else:
                failed += 1
        except Exception:
            logger.exception("Scheduled weekly report failed for store #%s", store.store_id)
            db.rollback()
            failed += 1

    return {
        "period_key": period_key,
        "stores_checked": len(stores),
        "reports_sent": sent,
        "skipped": skipped,
        "failed": failed,
    }
