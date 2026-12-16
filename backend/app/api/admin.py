"""
Admin Dashboard & Customer Human Support Handoff API routers.

Security (Upgraded in Phase 2):
- Every `/api/admin/*` route requires an authenticated `ADMIN` user via
  `Depends(require_admin_user)` (signed JWT + active PostgreSQL session + `role == 'ADMIN'`).
- Ordinary `CUSTOMER` accounts receive HTTP `403 ACCESS_DENIED` on all admin routes.
- Customer support handoff (`POST /api/support/handoff`) requires an authenticated
  `CUSTOMER` session (`Depends(get_current_customer)`).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from backend.app.api.dependencies import get_current_customer, require_admin_user
from backend.app.database import get_db
from backend.app.models import Customer
from backend.app.schemas.auth import (
    CreatedInvitationOut,
    CreateInvitationRequest,
    InvitationCodeOut,
)
from backend.app.services.admin_service import (
    AdminAnalyticsOut,
    AdminOrderOut,
    AdminReturnOut,
    AdminTicketReplyOut,
    AdminTicketReplyRequest,
    ChatLogOut,
    CreateSupportHandoffRequest,
    DailyAnalyticsReportOut,
    SupportTicketDetailOut,
    SupportTicketOut,
    ToolExecutionLogOut,
    UpdateOrderStatusRequest,
    UpdateReturnStatusRequest,
    UpdateSupportTicketRequest,
    admin_reply_to_support_ticket,
    admin_update_order_status,
    admin_update_return_status,
    admin_update_support_ticket,
    create_support_ticket_service,
    get_admin_analytics,
    get_admin_daily_analytics,
    get_admin_support_ticket_detail,
    list_admin_chat_logs,
    list_admin_orders,
    list_admin_returns,
    list_admin_support_tickets,
    list_admin_tool_logs,
    list_all_notifications_admin,
)
from backend.app.services.auth_service import (
    create_admin_invitation_service,
    list_admin_invitations_service,
    revoke_admin_invitation_service,
)
from backend.app.services.email_service import (
    EmailNotificationOut,
    EmailReturnConversationOut,
    list_admin_return_conversations,
    retry_email_notification_service,
)
from backend.app.services.abandoned_cart_service import process_abandoned_cart_reminders
from backend.app.services.imap_reply_watcher import sync_gmail_inbound_replies
from backend.app.services.stock_alert_service import (
    AdminCreateProductRequest,
    AdminProductOut,
    AdminUpdateStockRequest,
    AdminUpdateStockResult,
    BackInStockSubscriptionOut,
    admin_create_product_service,
    admin_list_products_service,
    admin_update_variant_stock_service,
    list_admin_stock_alerts_service,
)
from backend.app.services.weekly_report_service import (
    WeeklyStoreMetricsOut,
    WeeklyStoreReportOut,
    compute_weekly_store_metrics,
    generate_and_send_weekly_report,
    list_weekly_store_reports,
)

admin_router = APIRouter(prefix="/api/admin", tags=["Admin Dashboard"])
support_router = APIRouter(prefix="/api/support", tags=["Human Support Handoff"])


@support_router.post(
    "/handoff",
    response_model=SupportTicketOut,
    summary="Escalate a customer issue to the human support queue",
)
def customer_support_handoff(
    payload: CreateSupportHandoffRequest,
    db: Session = Depends(get_db),
    current_customer: Customer = Depends(get_current_customer),
) -> SupportTicketOut:
    return create_support_ticket_service(
        db,
        customer_id=current_customer.customer_id,
        issue_summary=payload.issue_summary,
        order_id=payload.order_id,
        session_id=payload.session_id,
        priority=payload.priority,
        escalated_reason=payload.escalated_reason,
    )


@admin_router.get(
    "/analytics",
    response_model=AdminAnalyticsOut,
    summary="Get live operational & AI analytics (scoped to authenticated admin's store)",
)
def admin_analytics_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> AdminAnalyticsOut:
    return get_admin_analytics(db, store_id=current_admin.store_id)


@admin_router.get(
    "/analytics/daily",
    response_model=DailyAnalyticsReportOut,
    summary="Get daily breakdown of chats, orders, returns, handoffs, and actual Gemini AI cost",
)
def admin_daily_analytics_endpoint(
    days: int = Query(default=14, ge=1, le=90),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> DailyAnalyticsReportOut:
    return get_admin_daily_analytics(db, store_id=current_admin.store_id, days=days)


@admin_router.get(
    "/tool-logs",
    response_model=list[ToolExecutionLogOut],
    summary="Inspect detailed PII-masked AI tool execution logs (input JSON, output JSON, status, timestamp)",
)
def admin_tool_logs_endpoint(
    tool_name: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[ToolExecutionLogOut]:
    return list_admin_tool_logs(db, store_id=current_admin.store_id, tool_name=tool_name, limit=limit)


@admin_router.get(
    "/orders",
    response_model=list[AdminOrderOut],
    summary="List orders for the authenticated admin's store",
)
def admin_orders_endpoint(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[AdminOrderOut]:
    return list_admin_orders(db, store_id=current_admin.store_id, status=status)


@admin_router.patch(
    "/orders/{order_id}/status",
    response_model=AdminOrderOut,
    summary="Update order status (triggers shipping/delivery email notifications)",
)
def admin_update_order_status_endpoint(
    order_id: int,
    payload: UpdateOrderStatusRequest,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> AdminOrderOut:
    return admin_update_order_status(
        db,
        order_id=order_id,
        new_status=payload.status,
        store_id=current_admin.store_id,
    )


@admin_router.get(
    "/returns",
    response_model=list[AdminReturnOut],
    summary="List return requests for the authenticated admin's store",
)
def admin_returns_endpoint(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[AdminReturnOut]:
    return list_admin_returns(db, store_id=current_admin.store_id, status=status)


@admin_router.patch(
    "/returns/{return_id}/status",
    response_model=AdminReturnOut,
    summary="Advance return request status",
)
def admin_update_return_status_endpoint(
    return_id: int,
    payload: UpdateReturnStatusRequest,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> AdminReturnOut:
    return admin_update_return_status(
        db,
        return_id=return_id,
        new_status=payload.status,
        store_id=current_admin.store_id,
    )


@admin_router.get(
    "/chats",
    response_model=list[ChatLogOut],
    summary="Monitor AI shopping assistant conversations for the authenticated admin's store",
)
def admin_chats_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[ChatLogOut]:
    return list_admin_chat_logs(db, store_id=current_admin.store_id)


@admin_router.get(
    "/support-tickets",
    response_model=list[SupportTicketOut],
    summary="List human support handoff tickets for the authenticated admin's store",
)
def admin_support_tickets_endpoint(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[SupportTicketOut]:
    return list_admin_support_tickets(db, store_id=current_admin.store_id, status=status)


@admin_router.get(
    "/support-tickets/{ticket_id}",
    response_model=SupportTicketDetailOut,
    summary="Open a support ticket with its short chat summary and full conversation history",
)
def admin_support_ticket_detail_endpoint(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> SupportTicketDetailOut:
    return get_admin_support_ticket_detail(db, ticket_id=ticket_id, store_id=current_admin.store_id)


@admin_router.post(
    "/support-tickets/{ticket_id}/reply",
    response_model=AdminTicketReplyOut,
    summary="Reply to a customer directly from the Admin Support Queue into their live chat",
)
def admin_reply_support_ticket_endpoint(
    ticket_id: int,
    payload: AdminTicketReplyRequest,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> AdminTicketReplyOut:
    return admin_reply_to_support_ticket(
        db,
        ticket_id=ticket_id,
        admin_user=current_admin,
        message=payload.message,
        resolve_ticket=payload.resolve_ticket,
    )


@admin_router.patch(
    "/support-tickets/{ticket_id}",
    response_model=SupportTicketOut,
    summary="Assign agent or resolve a human support ticket",
)
def admin_update_support_ticket_endpoint(
    ticket_id: int,
    payload: UpdateSupportTicketRequest,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> SupportTicketOut:
    return admin_update_support_ticket(
        db,
        ticket_id=ticket_id,
        store_id=current_admin.store_id,
        status=payload.status,
        assigned_agent=payload.assigned_agent,
        resolution_notes=payload.resolution_notes,
    )


@admin_router.get(
    "/notifications",
    response_model=list[EmailNotificationOut],
    summary="Audit log of automated customer emails for the authenticated admin's store",
)
def admin_notifications_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[EmailNotificationOut]:
    return list_all_notifications_admin(db, store_id=current_admin.store_id)


@admin_router.post(
    "/notifications/{notification_id}/retry",
    response_model=EmailNotificationOut,
    summary="Safely retry a FAILED or simulated email notification",
)
def admin_retry_notification_endpoint(
    notification_id: int,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> EmailNotificationOut:
    return retry_email_notification_service(
        db,
        notification_id=notification_id,
        store_id=current_admin.store_id,
    )


@admin_router.post(
    "/emails/sync-inbox",
    summary="Poll Gmail inbox via IMAP for customer RETURN email replies immediately",
)
def admin_sync_gmail_inbox_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> dict:
    return sync_gmail_inbound_replies(db)


@admin_router.get(
    "/emails/return-conversations",
    response_model=list[EmailReturnConversationOut],
    summary="List active and completed two-step email return conversations",
)
def admin_return_conversations_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[EmailReturnConversationOut]:
    return list_admin_return_conversations(db, store_id=current_admin.store_id)


# ==============================================================================
# Admin Invitation Code Management (Authenticated ADMINs Only — Scoped to Store)
# ==============================================================================
@admin_router.get(
    "/invitations",
    response_model=list[InvitationCodeOut],
    summary="List admin invitation codes for the authenticated admin's store",
)
def list_invitations_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[InvitationCodeOut]:
    return list_admin_invitations_service(db, store_id=current_admin.store_id)


@admin_router.post(
    "/invitations",
    response_model=CreatedInvitationOut,
    status_code=201,
    summary="Generate a new revocable admin invitation code bound strictly to this store",
)
def create_invitation_endpoint(
    payload: CreateInvitationRequest,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> CreatedInvitationOut:
    return create_admin_invitation_service(
        db,
        created_by_id=current_admin.customer_id,
        store_id=current_admin.store_id,
        label=payload.label,
        max_uses=payload.max_uses,
        expires_in_days=payload.expires_in_days,
    )


@admin_router.post(
    "/invitations/{invite_id}/revoke",
    response_model=InvitationCodeOut,
    summary="Immediately revoke an admin invitation code for this store",
)
def revoke_invitation_endpoint(
    invite_id: int,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> InvitationCodeOut:
    return revoke_admin_invitation_service(
        db,
        invite_id=invite_id,
        store_id=current_admin.store_id,
    )


# ==============================================================================
# Store Inventory & Back-in-Stock Alerts (Bonus Task 4 + Multi-Store Catalog)
# ==============================================================================
@admin_router.get(
    "/products",
    response_model=list[AdminProductOut],
    summary="List products and variant stocks strictly belonging to the authenticated admin's store",
)
def admin_list_products_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[AdminProductOut]:
    return admin_list_products_service(db, store_id=current_admin.store_id)


@admin_router.post(
    "/products",
    response_model=AdminProductOut,
    status_code=201,
    summary="Add a new product to the authenticated admin's store",
)
def admin_create_product_endpoint(
    payload: AdminCreateProductRequest,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> AdminProductOut:
    return admin_create_product_service(db, store_id=current_admin.store_id, payload=payload)


@admin_router.patch(
    "/products/{product_id}/variants/{variant_id}/stock",
    response_model=AdminUpdateStockResult,
    summary="Update variant stock (triggers back-in-stock emails when stock transitions 0 -> >0)",
)
def admin_update_variant_stock_endpoint(
    product_id: int,
    variant_id: int,
    payload: AdminUpdateStockRequest,
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> AdminUpdateStockResult:
    return admin_update_variant_stock_service(
        db,
        store_id=current_admin.store_id,
        product_id=product_id,
        variant_id=variant_id,
        new_stock=payload.stock,
    )


@admin_router.get(
    "/stock-alerts",
    response_model=list[BackInStockSubscriptionOut],
    summary="List customer back-in-stock notification subscriptions for this store",
)
def admin_stock_alerts_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[BackInStockSubscriptionOut]:
    return list_admin_stock_alerts_service(db, store_id=current_admin.store_id)


# ==============================================================================
# Abandoned Cart Reminders (Bonus Task 5)
# ==============================================================================
@admin_router.post(
    "/abandoned-carts/run",
    summary="Run abandoned cart reminder scan immediately for this store",
)
def admin_run_abandoned_carts_endpoint(
    delay_minutes: int | None = Query(default=None, ge=0, le=10080),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> dict:
    return process_abandoned_cart_reminders(
        db,
        delay_minutes=delay_minutes,
        store_id=current_admin.store_id,
    )


# ==============================================================================
# Weekly Store Report (Bonus Task 6)
# ==============================================================================
@admin_router.get(
    "/weekly-report/preview",
    response_model=WeeklyStoreMetricsOut,
    summary="Preview real 7-day weekly store metrics strictly for this store",
)
def admin_weekly_report_preview_endpoint(
    days: int = Query(default=7, ge=1, le=90),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> WeeklyStoreMetricsOut:
    return compute_weekly_store_metrics(db, store_id=current_admin.store_id, days=days)


@admin_router.post(
    "/weekly-report/send-now",
    response_model=WeeklyStoreReportOut,
    summary="Generate and immediately email the weekly store report to the authenticated store admin",
)
def admin_weekly_report_send_now_endpoint(
    days: int = Query(default=7, ge=1, le=90),
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> WeeklyStoreReportOut:
    return generate_and_send_weekly_report(
        db,
        store_id=current_admin.store_id,
        admin_user=current_admin,
        trigger_type="MANUAL",
        days=days,
    )


@admin_router.get(
    "/weekly-report/history",
    response_model=list[WeeklyStoreReportOut],
    summary="List previously generated weekly store reports for this store",
)
def admin_weekly_report_history_endpoint(
    db: Session = Depends(get_db),
    current_admin: Customer = Depends(require_admin_user),
) -> list[WeeklyStoreReportOut]:
    return list_weekly_store_reports(db, store_id=current_admin.store_id)
