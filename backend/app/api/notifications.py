"""Day 5 & Phase 4 Email Notification + Verified Two-Step Inbound Return Webhook endpoints."""

from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from backend.app.api.dependencies import get_current_customer
from backend.app.database import get_db
from backend.app.models import Customer
from backend.app.services.email_service import (
    EmailNotificationOut,
    InboundReturnEmailRequest,
    InboundReturnEmailResult,
    InboundWebhookPayload,
    list_customer_notifications,
    process_inbound_return_email,
    process_two_step_inbound_email,
    verify_inbound_webhook_signature,
)
from backend.app.utils.exceptions import ValidationError

router = APIRouter(prefix="/api", tags=["Email Automation"])


@router.get(
    "/notifications",
    response_model=list[EmailNotificationOut],
    summary="List automated email notifications for the authenticated customer",
)
def get_my_notifications(
    db: Session = Depends(get_db),
    current_customer: Customer = Depends(get_current_customer),
) -> list[EmailNotificationOut]:
    return list_customer_notifications(db, customer_id=current_customer.customer_id)


@router.post(
    "/emails/inbound-return",
    response_model=InboundReturnEmailResult,
    summary="Process an inbound customer return email (supports both 2-step RETURN and direct reason)",
)
def inbound_return_email_legacy(
    payload: InboundReturnEmailRequest,
    db: Session = Depends(get_db),
) -> InboundReturnEmailResult:
    return process_inbound_return_email(
        db,
        sender_email=payload.sender_email,
        subject=payload.subject,
        body=payload.body,
    )


@router.post(
    "/emails/inbound-webhook",
    response_model=InboundReturnEmailResult,
    summary="HMAC-SHA256 verified webhook for two-step inbound RETURN email replies",
)
async def inbound_email_webhook(
    request: Request,
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    x_myntra_signature: str | None = Header(default=None, alias="X-Myntra-Signature"),
    db: Session = Depends(get_db),
) -> InboundReturnEmailResult:
    """
    Production inbound email webhook:
    1. Verifies HMAC-SHA256 signature against `INBOUND_EMAIL_WEBHOOK_SECRET` (HTTP 401 if invalid).
    2. Prevents duplicate webhook processing via `inbound_email_events.provider_event_id`.
    3. Verifies signed order correlation tag (`MYN-<order_id>-<sig>`) + sender email match.
    4. Runs Step 1 (`RETURN` -> asks for reason by email) and Step 2 (reason -> creates return & confirms).
    """
    raw_body = await request.body()
    verify_inbound_webhook_signature(raw_body, x_webhook_signature or x_myntra_signature)

    try:
        parsed_json = json.loads(raw_body.decode("utf-8"))
        payload = InboundWebhookPayload.model_validate(parsed_json)
    except Exception as exc:
        raise ValidationError(f"Invalid inbound webhook JSON payload: {exc}") from exc

    sender = (payload.sender_email or payload.from_email or "").strip()
    body_text = payload.body if payload.body is not None else (payload.text or "")
    event_id = (payload.event_id or payload.message_id or "").strip() or f"wh-{secrets.token_hex(12)}"

    if not sender:
        raise ValidationError("Inbound webhook payload must include 'sender_email' or 'from'.")

    return process_two_step_inbound_email(
        db,
        provider_event_id=event_id,
        sender_email=sender,
        to_address=payload.to_address,
        subject=payload.subject,
        body=body_text,
        source="webhook",
        require_signed_tag=True,
        message_id=payload.message_id,
        in_reply_to=payload.in_reply_to,
        references=payload.references,
    )
