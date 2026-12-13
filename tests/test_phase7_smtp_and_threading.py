"""
Phase 7 Verification Tests:
1. Requirement 1: Complete Email-Based Return Workflow with RFC-5322 `In-Reply-To` & `References`
   threading, invalid-reason rejection, duplicate `RETURN` protection, and cross-customer isolation.
2. Requirement 2: Real Gmail SMTP provider rules (TLS, auth, missing-credential diagnostics,
   no secret leakage, `onboarding@resend.dev` disabled, retry without duplicate notification rows).
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch

from sqlalchemy import select

from backend.app.database import create_session
from backend.app.models import (
    Customer,
    EmailNotification,
    EmailReturnConversation,
    InboundEmailEvent,
    Order,
    OrderItem,
    Product,
    ProductVariant,
    ReturnRequest,
)
from backend.app.services.email_service import (
    _deliver_via_resend,
    _deliver_via_smtp,
    is_valid_return_reason,
    process_two_step_inbound_email,
    record_and_send_email,
    retry_email_notification_service,
    send_order_confirmation_email,
)
from backend.app.utils.security import hash_password


def _make_customer(db, prefix: str) -> Customer:
    uid = secrets.token_hex(4)
    c = Customer(
        name=f"Phase7 {prefix} {uid}",
        email=f"phase7.{prefix}.{uid}@example.com",
        phone="+91-9876543210",
        city="Bengaluru",
        delivery_address="42 MG Road, Bengaluru",
        password_hash=hash_password("TestPass123!"),
        role="CUSTOMER",
        is_active=True,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


def _make_delivered_order(db, customer: Customer, days_ago: int = 2) -> Order:
    variant = db.scalar(select(ProductVariant).where(ProductVariant.stock > 0).limit(1))
    assert variant is not None
    product = db.get(Product, variant.product_id)
    assert product is not None

    delivered_ts = datetime.now(timezone.utc) - timedelta(days=days_ago)
    order = Order(
        customer_id=customer.customer_id,
        total=Decimal(str(product.price)),
        status="DELIVERED",
        delivery_address=customer.delivery_address,
        created_at=delivered_ts - timedelta(days=2),
        delivered_at=delivered_ts,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderItem(
            order_id=order.order_id,
            product_id=product.product_id,
            size=variant.size,
            quantity=1,
            price=Decimal(str(product.price)),
        )
    )
    db.commit()
    db.refresh(order)
    return order


def _cleanup(db, customer_ids: list[int], event_ids: list[str]) -> None:
    for eid in event_ids:
        row = db.scalar(select(InboundEmailEvent).where(InboundEmailEvent.provider_event_id == eid))
        if row is not None:
            db.delete(row)
    for cid in customer_ids:
        for order in db.scalars(select(Order).where(Order.customer_id == cid)).all():
            ret = db.scalar(select(ReturnRequest).where(ReturnRequest.order_id == order.order_id))
            if ret is not None:
                db.delete(ret)
            db.delete(order)
        db.flush()
        c = db.get(Customer, cid)
        if c is not None:
            db.delete(c)
    db.commit()


def test_onboarding_resend_sender_is_blocked(monkeypatch) -> None:
    """Requirement 2: onboarding@resend.dev must never be used for customer-facing outgoing emails."""
    monkeypatch.setenv("EMAIL_MODE", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_dummy")
    monkeypatch.setenv("EMAIL_FROM", "Myntra AI <onboarding@resend.dev>")

    res = _deliver_via_resend(
        recipient="customer@example.com",
        subject="Order Confirmed",
        text_body="Hello",
        html_body="<p>Hello</p>",
        reply_to=None,
        correlation_tag="MYN-1-abc123def456",
    )
    assert res.delivery_status == "FAILED"
    assert "onboarding@resend.dev" in (res.error_message or "")


def test_smtp_missing_credentials_and_no_secret_leak(monkeypatch) -> None:
    """Requirement 2: Missing SMTP env vars report exact names; auth errors redact password."""
    monkeypatch.setenv("EMAIL_MODE", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "")
    monkeypatch.setenv("SMTP_PASSWORD", "")
    monkeypatch.setenv("EMAIL_FROM", "")

    missing = _deliver_via_smtp(
        recipient="buyer@example.com",
        subject="Test",
        text_body="Hello",
        html_body=None,
        reply_to=None,
        correlation_tag=None,
    )
    assert missing.delivery_status == "FAILED"
    assert "SMTP_USER" in (missing.error_message or "")
    assert "SMTP_PASSWORD" in (missing.error_message or "")

    # Now test SMTP TLS + threading headers + credential redaction on error
    secret_pw = "super-secret-app-password-xyz"
    monkeypatch.setenv("SMTP_USER", "store.demo@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", secret_pw)
    monkeypatch.setenv("EMAIL_FROM", "store.demo@gmail.com")

    sent_messages = []
    mock_server = MagicMock()
    mock_server.__enter__.return_value = mock_server
    mock_server.send_message.side_effect = lambda m: sent_messages.append(m)

    with patch("backend.app.services.email_service.smtplib.SMTP", return_value=mock_server):
        ok = _deliver_via_smtp(
            recipient="buyer@example.com",
            subject="Re: Order #42",
            text_body="Please share your reason.",
            html_body="<p>Please share your reason.</p>",
            reply_to="store.demo@gmail.com",
            correlation_tag="MYN-42-123456abcdef",
            in_reply_to="<root-msg@gmail.com>",
            references="<root-msg@gmail.com> <cust-reply@gmail.com>",
        )

    assert ok.delivery_status == "SENT"
    mock_server.starttls.assert_called_once()
    mock_server.login.assert_called_once_with("store.demo@gmail.com", secret_pw)
    assert len(sent_messages) == 1
    em = sent_messages[0]
    assert em["In-Reply-To"] == "<root-msg@gmail.com>"
    assert "<root-msg@gmail.com>" in em["References"]
    assert "<cust-reply@gmail.com>" in em["References"]
    assert em["Message-ID"].endswith("@gmail.com>")

    # Verify password is NEVER leaked if SMTP throws an exception containing it
    mock_server.login.side_effect = RuntimeError(f"Bad auth for {secret_pw}")
    with patch("backend.app.services.email_service.smtplib.SMTP", return_value=mock_server):
        err = _deliver_via_smtp(
            recipient="buyer@example.com",
            subject="Test",
            text_body="Hello",
            html_body=None,
            reply_to=None,
            correlation_tag=None,
        )
    assert err.delivery_status == "FAILED"
    assert secret_pw not in (err.error_message or "")
    assert "[REDACTED]" in (err.error_message or "")


def test_reason_validation_rules() -> None:
    """Requirement 1: Reject empty, filler, punctuation-only, or RETURN-only reasons."""
    assert not is_valid_return_reason("")
    assert not is_valid_return_reason("ok")
    assert not is_valid_return_reason("?????")
    assert not is_valid_return_reason("123456")
    assert not is_valid_return_reason("hello")
    assert not is_valid_return_reason("RETURN")
    assert is_valid_return_reason("The T-shirt size is too small.")
    assert is_valid_return_reason("Received wrong colour item")


def test_complete_threaded_return_workflow_and_retry_safety(monkeypatch) -> None:
    """
    Requirement 1 & 2 end-to-end:
    - Order confirmation creates root Message-ID
    - Customer replies RETURN -> asks for reason in same thread (In-Reply-To + References)
    - Duplicate RETURN (different Message-ID) re-prompts without creating duplicate conversation/return
    - Invalid reason ("?????") re-prompts without creating return
    - Valid reason (even with edited subject, matched via In-Reply-To) creates ReturnRequest + threaded confirmation
    - Retrying a FAILED notification updates in-place with zero duplicate EmailNotification rows
    """
    monkeypatch.setenv("EMAIL_MODE", "log")
    event_ids: list[str] = []
    customer_ids: list[int] = []

    with create_session() as db:
        try:
            cust = _make_customer(db, "thread")
            customer_ids.append(cust.customer_id)
            order = _make_delivered_order(db, cust, days_ago=3)

            # 1. Send Order Confirmation -> produces root Message-ID
            conf_email = send_order_confirmation_email(db, order=order, customer=cust)
            root_msg_id = conf_email.provider_message_id
            assert root_msg_id is not None

            # 2. Customer replies RETURN to that exact email thread
            e1 = f"phase7-step1-{secrets.token_hex(4)}@gmail.com"
            event_ids.append(e1)
            r1 = process_two_step_inbound_email(
                db,
                provider_event_id=e1,
                sender_email=cust.email,
                subject=f"Re: {conf_email.subject}",
                body="RETURN",
                source="imap",
                require_signed_tag=False,
                message_id=f"<{e1}>",
                in_reply_to=root_msg_id,
                references=root_msg_id,
            )
            assert r1.accepted is True
            assert r1.status == "AWAITING_REASON"
            assert r1.return_id is None
            assert r1.reply_notification is not None
            assert r1.reply_notification.in_reply_to_message_id == f"<{e1}>"
            assert root_msg_id in (r1.reply_notification.references_header or "")

            prompt_msg_id = r1.reply_notification.provider_message_id
            assert prompt_msg_id is not None

            # 3. Duplicate RETURN with different Message-ID must NOT create second conversation or return
            e_dup = f"phase7-dup-{secrets.token_hex(4)}@gmail.com"
            event_ids.append(e_dup)
            r_dup = process_two_step_inbound_email(
                db,
                provider_event_id=e_dup,
                sender_email=cust.email,
                subject=f"Re: {conf_email.subject}",
                body="RETURN",
                source="imap",
                require_signed_tag=False,
                message_id=f"<{e_dup}>",
                in_reply_to=prompt_msg_id,
                references=f"{root_msg_id} <{e1}> {prompt_msg_id}",
            )
            assert r_dup.status == "AWAITING_REASON"
            assert r_dup.conversation_id == r1.conversation_id
            assert r_dup.return_id is None
            assert db.scalar(select(ReturnRequest).where(ReturnRequest.order_id == order.order_id)) is None

            # 4. Invalid reason ("?????") must be rejected without creating return
            e_bad = f"phase7-bad-{secrets.token_hex(4)}@gmail.com"
            event_ids.append(e_bad)
            r_bad = process_two_step_inbound_email(
                db,
                provider_event_id=e_bad,
                sender_email=cust.email,
                subject="Re: edited subject without tag",
                body="?????",
                source="imap",
                require_signed_tag=False,
                message_id=f"<{e_bad}>",
                in_reply_to=r_dup.reply_notification.provider_message_id,
                references=f"{root_msg_id} {r_dup.reply_notification.provider_message_id}",
            )
            assert r_bad.status == "AWAITING_REASON"
            assert r_bad.return_id is None
            assert db.scalar(select(ReturnRequest).where(ReturnRequest.order_id == order.order_id)) is None

            # 5. Valid reason with edited subject (matched strictly by In-Reply-To!) creates ReturnRequest
            e2 = f"phase7-step2-{secrets.token_hex(4)}@gmail.com"
            event_ids.append(e2)
            r2 = process_two_step_inbound_email(
                db,
                provider_event_id=e2,
                sender_email=cust.email,
                subject="Re: My size feedback",
                body="The T-shirt size is too small.",
                source="imap",
                require_signed_tag=False,
                message_id=f"<{e2}>",
                in_reply_to=r_bad.reply_notification.provider_message_id,
                references=f"{root_msg_id} {r_bad.reply_notification.provider_message_id}",
            )
            assert r2.accepted is True
            assert r2.status == "RETURN_CREATED"
            assert r2.return_id is not None
            assert r2.reply_notification is not None
            assert r2.reply_notification.event_type == "RETURN_CONFIRMATION"
            assert r2.reply_notification.in_reply_to_message_id == f"<{e2}>"
            assert root_msg_id in (r2.reply_notification.references_header or "")

            conv_count = len(
                db.scalars(
                    select(EmailReturnConversation).where(EmailReturnConversation.order_id == order.order_id)
                ).all()
            )
            assert conv_count == 1

            # 6. Retry safety: FAILED notification retried in-place never duplicates DB rows
            monkeypatch.setenv("EMAIL_MODE", "smtp")
            monkeypatch.setenv("SMTP_USER", "")
            monkeypatch.setenv("SMTP_PASSWORD", "")
            failed_notif = record_and_send_email(
                db,
                customer_id=cust.customer_id,
                recipient_email=cust.email,
                event_type="SHIPPING_UPDATE",
                subject=f"Shipping Update #{order.order_id}",
                body="Shipped",
                order_id=order.order_id,
                idempotency_key=f"phase7_retry_test:{order.order_id}",
                commit=True,
            )
            assert failed_notif.delivery_status == "FAILED"

            monkeypatch.setenv("EMAIL_MODE", "log")
            retried = retry_email_notification_service(db, notification_id=failed_notif.notification_id)
            assert retried.notification_id == failed_notif.notification_id
            assert retried.retry_count == 1
            same_key_rows = db.scalars(
                select(EmailNotification).where(
                    EmailNotification.idempotency_key == f"phase7_retry_test:{order.order_id}"
                )
            ).all()
            assert len(same_key_rows) == 1
        finally:
            _cleanup(db, customer_ids, event_ids)
