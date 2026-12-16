"""
Phase 3 & Phase 4 Multi-Customer Outbound & Two-Step Inbound Email Return Service.

Key Guarantees:
1. NEVER hardcodes any customer email address — every email is sent strictly to the
   registered `customer.email` fetched from PostgreSQL for that customer/order.
2. Outbound providers (`EMAIL_MODE=resend | smtp | log`):
   - `resend`: Real HTML + text delivery via Resend REST API (`httpx`).
   - `smtp`: Real TLS multipart HTML + text delivery via SMTP (e.g. Gmail SMTP).
   - `log` (default in tests): Offline audit logging (`is_simulated=True`).
3. Automated Outbound Events:
   - `ORDER_CONFIRMATION` (when order is placed)
   - `ORDER_CANCELLED` (when order is cancelled by customer or admin)
   - `SHIPPING_UPDATE` / `DELIVERY_UPDATE` (on actual transition to SHIPPED / DELIVERED)
   - `RETURN_REASON_PROMPT` (Step 1 of email return: asks customer for their return reason)
   - `RETURN_CONFIRMATION` / `RETURN_REJECTED` (Step 2 of email return or chat return)
4. Two-Step Inbound `RETURN` Reply Workflow (Requirement C.2):
   - Verified HMAC-SHA256 webhook signature (`POST /api/emails/inbound-webhook`) AND
     live Gmail IMAP reply sync (`imap_reply_watcher.py`).
   - `inbound_email_events` prevents duplicate webhook/IMAP processing.
   - Cryptographic order correlation tag (`MYN-<order_id>-<sig>`) + sender email match +
     backend ownership check (never trusts sender email alone!).
   - Step 1: Customer replies `RETURN` -> verify delivered & <=15 days -> create
     `AWAITING_REASON` conversation -> email customer asking for their return reason.
   - Step 2: Customer replies with reason -> re-validate -> create `ReturnRequest` ->
     mark `COMPLETED` -> email Return Confirmation!
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import smtplib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.config import get_settings
from backend.app.models import (
    Customer,
    EmailNotification,
    EmailReturnConversation,
    InboundEmailEvent,
    Order,
    OrderItem,
    ReturnRequest,
)
from backend.app.utils.email_templates import (
    build_order_correlation_tag,
    extract_correlation_tag,
    render_order_cancelled_email,
    render_order_confirmation_email,
    render_return_confirmation_email,
    render_return_reason_prompt_email,
    render_return_rejected_email,
    render_shipping_or_delivery_email,
    verify_order_correlation_tag,
)
from backend.app.utils.exceptions import (
    AccessDeniedError,
    AuthenticationError,
    NotFoundError,
    ShoppingAppError,
    ValidationError,
)

logger = logging.getLogger(__name__)

ORDER_ID_PATTERN = re.compile(r"order\s*(?:id|no\.?|number|#)?\s*[:#-]?\s*(\d+)", re.IGNORECASE)
RETURN_INTENT_ONLY_PATTERN = re.compile(
    r"^\s*(?:please\s+)?(?:start\s+(?:a\s+)?)?return(?:\s+(?:my\s+|this\s+)?order(?:\s*#?\d+)?)?[.!\s]*$",
    re.IGNORECASE,
)
RETURN_KEYWORD_PATTERN = re.compile(r"\breturn\b", re.IGNORECASE)
QUOTED_REPLY_SPLIT_PATTERNS = (
    re.compile(r"\r?\n\s*On\s+.+?wrote:\s*", re.IGNORECASE | re.DOTALL),
    re.compile(r"\r?\n\s*-{2,}\s*Original Message\s*-{2,}", re.IGNORECASE),
    re.compile(r"\r?\n\s*From:\s+.+", re.IGNORECASE),
)
RESEND_API_ENDPOINT = "https://api.resend.com/emails"
BREVO_API_ENDPOINT = "https://api.brevo.com/v3/smtp/email"
_DISALLOWED_SANDBOX_SENDERS = frozenset({"onboarding@resend.dev"})
_INVALID_REASON_FILLERS = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "yes",
        "yeah",
        "yep",
        "no",
        "ok",
        "okay",
        "please",
        "thanks",
        "thank you",
        "confirm",
        "confirmed",
        "return",
        "refund",
        "test",
    }
)
RETURN_CONVERSATION_EXPIRY_HOURS = 48


class EmailNotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    notification_id: int
    customer_id: int
    order_id: int | None = None
    event_type: str
    recipient_email: str
    subject: str
    body: str
    html_body: str | None = None
    delivery_status: str
    provider: str = "log"
    provider_message_id: str | None = None
    in_reply_to_message_id: str | None = None
    references_header: str | None = None
    reply_to_address: str | None = None
    correlation_tag: str | None = None
    is_simulated: bool = True
    error_message: str | None = None
    retry_count: int = 0
    idempotency_key: str | None = None
    sent_at: Any = None
    created_at: Any


class InboundReturnEmailRequest(BaseModel):
    sender_email: str = Field(..., min_length=5, max_length=255)
    subject: str = Field(..., min_length=3, max_length=255)
    body: str = Field(..., min_length=1, max_length=4000)


class InboundWebhookPayload(BaseModel):
    event_id: str | None = Field(default=None, max_length=160)
    message_id: str | None = Field(default=None, max_length=255)
    in_reply_to: str | None = Field(default=None, alias="in-reply-to", max_length=255)
    references: str | None = Field(default=None, max_length=2000)
    sender_email: str | None = Field(default=None, max_length=255)
    from_email: str | None = Field(default=None, alias="from", max_length=255)
    to_address: str | None = Field(default=None, alias="to", max_length=255)
    subject: str = Field(..., min_length=1, max_length=500)
    body: str | None = Field(default=None, max_length=8000)
    text: str | None = Field(default=None, max_length=8000)

    model_config = ConfigDict(populate_by_name=True)


class InboundReturnEmailResult(BaseModel):
    accepted: bool
    order_id: int | None = None
    return_id: int | None = None
    conversation_id: int | None = None
    status: str
    message: str
    reply_notification: EmailNotificationOut | None = None


class EmailReturnConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversation_id: int
    customer_id: int
    order_id: int
    correlation_tag: str
    thread_root_message_id: str | None = None
    last_message_id: str | None = None
    references_chain: str | None = None
    state: str
    return_id: int | None = None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class DeliveryAttemptResult:
    provider: str
    delivery_status: str
    is_simulated: bool
    provider_message_id: str | None = None
    error_message: str | None = None
    sent_at: datetime | None = None


def strip_quoted_reply_text(raw_body: str) -> str:
    """
    Extract ONLY the customer's fresh reply text, stripping Gmail/Outlook quoted
    history (`On ... wrote:`, `> quoted lines`, signatures).
    """
    text = (raw_body or "").replace("\r\n", "\n")
    for pattern in QUOTED_REPLY_SPLIT_PATTERNS:
        text = pattern.split(text, maxsplit=1)[0]
    fresh_lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith(">")
    ]
    return "\n".join(fresh_lines).strip()


def verify_inbound_webhook_signature(raw_body: bytes, signature_header: str | None) -> None:
    """
    Verify HMAC-SHA256 webhook signature using `INBOUND_EMAIL_WEBHOOK_SECRET`.
    Rejects missing, unconfigured, or tampered signatures with HTTP 401.
    """
    secret = get_settings().inbound_email_webhook_secret
    if not secret:
        raise AuthenticationError(
            "Inbound email webhook secret is not configured on the server (set INBOUND_EMAIL_WEBHOOK_SECRET)."
        )
    if not signature_header or not signature_header.strip():
        raise AuthenticationError("Missing inbound webhook signature header.")

    provided = signature_header.strip()
    if provided.lower().startswith("sha256="):
        provided = provided[7:].strip()

    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided.lower(), expected.lower()):
        raise AuthenticationError("Invalid inbound webhook signature.")


def _normalize_message_id(raw: str | None) -> str | None:
    """Normalize an RFC-5322 Message-ID into `<id@host>` format if present."""
    stripped = (raw or "").strip()
    if not stripped:
        return None
    cleaned = stripped.splitlines()[0].strip()
    if not cleaned:
        return None
    if not cleaned.startswith("<"):
        cleaned = f"<{cleaned}"
    if not cleaned.endswith(">"):
        cleaned = f"{cleaned}>"
    return cleaned[:255]


def _extract_message_ids(raw_header: str | None) -> list[str]:
    """Extract ordered, deduplicated RFC-5322 Message-IDs from an In-Reply-To or References header."""
    if not raw_header:
        return []
    seen: list[str] = []
    for token in re.findall(r"<[^<>\s]+>", raw_header):
        norm = token.strip()
        if norm and norm not in seen:
            seen.append(norm)
    if not seen:
        single = _normalize_message_id(raw_header)
        if single:
            seen.append(single)
    return seen


def _build_references_chain(*items: str | None) -> str | None:
    """Combine existing References and new Message-IDs into a clean space-separated RFC-5322 header."""
    ordered: list[str] = []
    for item in items:
        for msg_id in _extract_message_ids(item):
            if msg_id not in ordered:
                ordered.append(msg_id)
    if not ordered:
        return None
    # Cap length safely while keeping root + most recent thread ancestors
    if len(ordered) > 12:
        ordered = [ordered[0], *ordered[-11:]]
    return " ".join(ordered)


def is_valid_return_reason(reason_text: str) -> bool:
    """
    Validate that a customer's return reason is meaningful (not empty, not just
    `RETURN`, not punctuation/digits only, and not a generic greeting/filler).
    """
    cleaned = re.sub(r"\s+", " ", (reason_text or "").strip())
    if len(cleaned) < 5:
        return False
    if RETURN_INTENT_ONLY_PATTERN.match(cleaned):
        return False
    normalized_words = re.sub(r"[^a-z0-9\s]", "", cleaned.lower()).strip()
    if not normalized_words or normalized_words in _INVALID_REASON_FILLERS:
        return False
    alpha_chars = sum(1 for ch in cleaned if ch.isalpha())
    if alpha_chars < 5:
        return False
    return True


def _sanitize_smtp_error(exc: Exception, smtp_password: str) -> str:
    """Ensure SMTP passwords or credentials are never leaked in error logs or DB records."""
    msg = str(exc)
    if smtp_password:
        msg = msg.replace(smtp_password, "[REDACTED]")
    return msg[:500]


def _deliver_via_resend(
    *,
    recipient: str,
    subject: str,
    text_body: str,
    html_body: str | None,
    reply_to: str | None,
    correlation_tag: str | None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> DeliveryAttemptResult:
    """Send an email through Resend HTTPS API using a verified custom sender domain only."""
    settings = get_settings()
    if not settings.resend_api_key:
        return DeliveryAttemptResult(
            provider="resend",
            delivery_status="FAILED",
            is_simulated=False,
            error_message="RESEND_API_KEY is not configured in .env.",
        )

    configured_from = (settings.email_from or settings.smtp_from_email or "").strip()
    _, parsed_from = parseaddr(configured_from)
    if not parsed_from or parsed_from.lower() in _DISALLOWED_SANDBOX_SENDERS:
        return DeliveryAttemptResult(
            provider="resend",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=(
                "Sandbox sender onboarding@resend.dev is disabled for customer emails. "
                "Configure EMAIL_MODE=smtp with Gmail SMTP (SMTP_USER/SMTP_PASSWORD) or a verified custom domain."
            ),
        )

    headers: dict[str, str] = {}
    if correlation_tag:
        headers["X-Myntra-Order-Ref"] = correlation_tag
    if in_reply_to:
        headers["In-Reply-To"] = in_reply_to
    if references:
        headers["References"] = references

    payload: dict[str, Any] = {
        "from": configured_from,
        "to": [recipient],
        "subject": subject,
        "text": text_body,
    }
    if html_body:
        payload["html"] = html_body
    if reply_to:
        payload["reply_to"] = reply_to
    if headers:
        payload["headers"] = headers

    try:
        response = httpx.post(
            RESEND_API_ENDPOINT,
            headers={
                "Authorization": f"Bearer {settings.resend_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15.0,
        )
        if 200 <= response.status_code < 300:
            data = response.json() if response.content else {}
            return DeliveryAttemptResult(
                provider="resend",
                delivery_status="SENT",
                is_simulated=False,
                provider_message_id=str(data.get("id") or ""),
                sent_at=datetime.now(timezone.utc),
            )
        err_detail = response.text[:500]
        logger.warning("Resend delivery failed (%s) for %s: %s", response.status_code, recipient, err_detail)
        return DeliveryAttemptResult(
            provider="resend",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"Resend HTTP {response.status_code}: {err_detail}",
        )
    except Exception as exc:
        logger.warning("Resend network error for %s: %s", recipient, exc)
        return DeliveryAttemptResult(
            provider="resend",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"Resend exception: {exc}",
        )


def _deliver_via_brevo(
    *,
    recipient: str,
    subject: str,
    text_body: str,
    html_body: str | None,
    reply_to: str | None,
    correlation_tag: str | None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> DeliveryAttemptResult:
    """
    Send a real email through the Brevo Transactional HTTPS API (port 443).
    Works on Render Free Tier AND supports sending to ANY customer email address
    using a single verified Gmail sender (no custom domain required).
    """
    settings = get_settings()
    if not settings.brevo_api_key:
        return DeliveryAttemptResult(
            provider="brevo",
            delivery_status="FAILED",
            is_simulated=False,
            error_message="BREVO_API_KEY is not configured.",
        )

    configured_from = settings.email_from or settings.smtp_user or settings.smtp_from_email
    sender_name, sender_email = parseaddr(configured_from)
    sender_email = (sender_email or settings.smtp_user or "").strip()
    sender_name = (sender_name or "Myntra AI Shopping").strip()
    if not sender_email or sender_email.lower().endswith(".local"):
        return DeliveryAttemptResult(
            provider="brevo",
            delivery_status="FAILED",
            is_simulated=False,
            error_message="EMAIL_FROM (or SMTP_USER) must be a verified sender email in Brevo.",
        )

    payload: dict[str, Any] = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [{"email": recipient}],
        "subject": subject,
        "textContent": text_body,
    }
    if html_body:
        payload["htmlContent"] = html_body
    if reply_to:
        _, reply_email = parseaddr(reply_to)
        if reply_email:
            payload["replyTo"] = {"email": reply_email}
    headers: dict[str, str] = {}
    if correlation_tag:
        headers["X-Myntra-Order-Ref"] = correlation_tag
    if in_reply_to:
        norm_reply = _normalize_message_id(in_reply_to)
        if norm_reply:
            headers["In-Reply-To"] = norm_reply
    if references:
        clean_refs = _build_references_chain(references)
        if clean_refs:
            headers["References"] = clean_refs
    if headers:
        payload["headers"] = headers

    try:
        response = httpx.post(
            BREVO_API_ENDPOINT,
            headers={
                "api-key": settings.brevo_api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json=payload,
            timeout=15.0,
        )
        if 200 <= response.status_code < 300:
            data = response.json() if response.content else {}
            return DeliveryAttemptResult(
                provider="brevo",
                delivery_status="SENT",
                is_simulated=False,
                provider_message_id=str(data.get("messageId") or ""),
                sent_at=datetime.now(timezone.utc),
            )
        err_detail = response.text[:500]
        logger.warning("Brevo delivery failed (%s) for %s: %s", response.status_code, recipient, err_detail)
        return DeliveryAttemptResult(
            provider="brevo",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"Brevo HTTP {response.status_code}: {err_detail}",
        )
    except Exception as exc:
        logger.warning("Brevo network error for %s: %s", recipient, exc)
        return DeliveryAttemptResult(
            provider="brevo",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"Brevo exception: {exc}",
        )


def _deliver_via_gmail_relay(
    *,
    recipient: str,
    subject: str,
    text_body: str,
    html_body: str | None,
    reply_to: str | None,
    correlation_tag: str | None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> DeliveryAttemptResult:
    """
    Send a real email over HTTPS (port 443) via a private Google Apps Script Gmail relay.
    Works on Render Free Tier (where SMTP ports 25/465/587 are blocked) while sending
    directly from the store's real Gmail account with genuine Google SPF/DKIM/DMARC.
    """
    settings = get_settings()
    missing: list[str] = []
    if not settings.gmail_relay_url:
        missing.append("GMAIL_RELAY_URL")
    if not settings.gmail_relay_secret:
        missing.append("GMAIL_RELAY_SECRET")
    if missing:
        return DeliveryAttemptResult(
            provider="gmail_relay",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"Missing Gmail relay configuration: {', '.join(missing)}.",
        )

    sender_name, _ = parseaddr(settings.email_from or "")
    payload: dict[str, Any] = {
        "secret": settings.gmail_relay_secret,
        "to": recipient,
        "subject": subject,
        "text": text_body,
        "html": html_body or "",
        "sender_name": (sender_name or "Myntra AI Shopping").strip(),
        "reply_to": reply_to or settings.smtp_user or "",
        "correlation_tag": correlation_tag or "",
        "in_reply_to": in_reply_to or "",
        "references": references or "",
    }

    try:
        response = httpx.post(
            settings.gmail_relay_url,
            json=payload,
            follow_redirects=True,
            timeout=25.0,
        )
        if 200 <= response.status_code < 300:
            data = response.json() if response.content else {}
            if data.get("ok"):
                return DeliveryAttemptResult(
                    provider="gmail_relay",
                    delivery_status="SENT",
                    is_simulated=False,
                    provider_message_id=str(data.get("id") or make_msgid(domain="gmail.com")),
                    sent_at=datetime.now(timezone.utc),
                )
            err_msg = str(data.get("error") or response.text[:300])
            return DeliveryAttemptResult(
                provider="gmail_relay",
                delivery_status="FAILED",
                is_simulated=False,
                error_message=f"Gmail relay rejected request: {err_msg}",
            )
        return DeliveryAttemptResult(
            provider="gmail_relay",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"Gmail relay HTTP {response.status_code}: {response.text[:300]}",
        )
    except Exception as exc:
        safe_err = _sanitize_smtp_error(exc, settings.gmail_relay_secret)
        logger.warning("Gmail relay error for %s: %s", recipient, safe_err)
        return DeliveryAttemptResult(
            provider="gmail_relay",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"Gmail relay exception: {safe_err}",
        )


def _deliver_via_smtp(
    *,
    recipient: str,
    subject: str,
    text_body: str,
    html_body: str | None,
    reply_to: str | None,
    correlation_tag: str | None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> DeliveryAttemptResult:
    """
    Send a real TLS multipart HTML + plain-text email via Gmail / SMTP.
    Preserves RFC-5322 email threading via Message-ID, In-Reply-To, and References.
    Never logs SMTP_PASSWORD or raw credentials.
    """
    settings = get_settings()
    missing_vars: list[str] = []
    if not settings.smtp_host:
        missing_vars.append("SMTP_HOST")
    if not settings.smtp_port:
        missing_vars.append("SMTP_PORT")
    if not settings.smtp_user:
        missing_vars.append("SMTP_USER")
    if not settings.smtp_password:
        missing_vars.append("SMTP_PASSWORD")

    sender_header = (settings.email_from or settings.smtp_from_email or settings.smtp_user or "").strip()
    _, parsed_sender = parseaddr(sender_header)
    if parsed_sender.lower() in _DISALLOWED_SANDBOX_SENDERS:
        return DeliveryAttemptResult(
            provider="smtp",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=(
                "EMAIL_FROM cannot use onboarding@resend.dev. Set EMAIL_FROM to your configured Gmail SMTP sender."
            ),
        )
    if settings.smtp_user and (not parsed_sender or parsed_sender.lower().endswith(".local")):
        sender_header = f"Myntra AI Shopping <{settings.smtp_user}>"
        parsed_sender = settings.smtp_user
    if not parsed_sender or parsed_sender.lower().endswith(".local"):
        missing_vars.append("EMAIL_FROM")

    if missing_vars:
        return DeliveryAttemptResult(
            provider="smtp",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=(
                f"Missing required Gmail SMTP configuration: {', '.join(missing_vars)}. "
                "Configure EMAIL_MODE=smtp, SMTP_HOST=smtp.gmail.com, SMTP_PORT=587, "
                "SMTP_USER, SMTP_PASSWORD (Gmail App Password), and EMAIL_FROM in .env."
            ),
        )

    msg = EmailMessage()
    sender_domain = parsed_sender.rsplit("@", 1)[-1] if "@" in parsed_sender else "myntra-ai.app"
    msg_id = make_msgid(domain=sender_domain)
    msg["Message-ID"] = msg_id
    msg["From"] = sender_header
    msg["To"] = recipient
    msg["Subject"] = subject
    if reply_to:
        msg["Reply-To"] = reply_to
    elif parsed_sender:
        msg["Reply-To"] = parsed_sender
    if in_reply_to:
        norm_reply = _normalize_message_id(in_reply_to)
        if norm_reply:
            msg["In-Reply-To"] = norm_reply
    if references:
        clean_refs = _build_references_chain(references)
        if clean_refs:
            msg["References"] = clean_refs
    if correlation_tag:
        msg["X-Myntra-Order-Ref"] = correlation_tag

    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        logger.info("SMTP email delivered to %s (Message-ID=%s)", recipient, msg_id)
        return DeliveryAttemptResult(
            provider="smtp",
            delivery_status="SENT",
            is_simulated=False,
            provider_message_id=msg_id,
            sent_at=datetime.now(timezone.utc),
        )
    except smtplib.SMTPAuthenticationError as exc:
        safe_err = _sanitize_smtp_error(exc, settings.smtp_password)
        logger.warning("SMTP authentication failed for %s: %s", recipient, safe_err)
        return DeliveryAttemptResult(
            provider="smtp",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=(
                f"SMTP authentication failed (verify SMTP_USER and Gmail App Password in SMTP_PASSWORD): {safe_err}"
            ),
        )
    except Exception as exc:
        safe_err = _sanitize_smtp_error(exc, settings.smtp_password)
        logger.warning("SMTP delivery failed for %s: %s", recipient, safe_err)
        return DeliveryAttemptResult(
            provider="smtp",
            delivery_status="FAILED",
            is_simulated=False,
            error_message=f"SMTP error: {safe_err}",
        )


def _dispatch_email(
    *,
    recipient: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
    reply_to: str | None = None,
    correlation_tag: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> DeliveryAttemptResult:
    """Dispatch email through the configured provider (`smtp`, `resend`, `brevo`, or `log`)."""
    settings = get_settings()
    mode = (settings.email_mode or "log").strip().lower()

    if mode == "smtp":
        return _deliver_via_smtp(
            recipient=recipient,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            reply_to=reply_to,
            correlation_tag=correlation_tag,
            in_reply_to=in_reply_to,
            references=references,
        )
    if mode == "resend":
        return _deliver_via_resend(
            recipient=recipient,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            reply_to=reply_to,
            correlation_tag=correlation_tag,
            in_reply_to=in_reply_to,
            references=references,
        )
    if mode == "gmail_relay":
        return _deliver_via_gmail_relay(
            recipient=recipient,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            reply_to=reply_to,
            correlation_tag=correlation_tag,
            in_reply_to=in_reply_to,
            references=references,
        )
    if mode == "brevo":
        return _deliver_via_brevo(
            recipient=recipient,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            reply_to=reply_to,
            correlation_tag=correlation_tag,
            in_reply_to=in_reply_to,
            references=references,
        )

    return DeliveryAttemptResult(
        provider="log",
        delivery_status="LOGGED",
        is_simulated=True,
        provider_message_id=make_msgid(domain="myntra-ai.local"),
        error_message=None,
        sent_at=None,
    )


def record_and_send_email(
    db: Session,
    *,
    customer_id: int,
    recipient_email: str,
    event_type: str,
    subject: str,
    body: str,
    html_body: str | None = None,
    order_id: int | None = None,
    store_id: int | None = None,
    reply_to_address: str | None = None,
    correlation_tag: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    idempotency_key: str | None = None,
    commit: bool = True,
) -> EmailNotificationOut:
    """Create a durable audit record, prevent duplicate sends, attempt delivery, and persist outcome."""
    clean_recipient = recipient_email.strip()
    if not clean_recipient or "@" not in clean_recipient:
        raise ValidationError(f"Invalid recipient email address: '{recipient_email}'.")

    if idempotency_key:
        existing = db.scalar(
            select(EmailNotification).where(EmailNotification.idempotency_key == idempotency_key)
        )
        if existing is not None:
            logger.info(
                "Skipping duplicate email for idempotency_key=%s (notification_id=%s, status=%s)",
                idempotency_key,
                existing.notification_id,
                existing.delivery_status,
            )
            return EmailNotificationOut.model_validate(existing)

    resolved_store_id = store_id
    if resolved_store_id is None:
        cust_row = db.get(Customer, customer_id)
        resolved_store_id = cust_row.store_id if cust_row is not None else 1

    settings = get_settings()
    active_provider = (
        settings.email_mode
        if settings.email_mode in ("resend", "brevo", "gmail_relay", "smtp", "log")
        else "log"
    )
    norm_in_reply_to = _normalize_message_id(in_reply_to)
    norm_references = _build_references_chain(references, norm_in_reply_to)

    notif = EmailNotification(
        store_id=resolved_store_id,
        customer_id=customer_id,
        order_id=order_id,
        event_type=event_type,
        recipient_email=clean_recipient,
        subject=subject,
        body=body,
        html_body=html_body,
        delivery_status="PENDING",
        provider=active_provider,
        in_reply_to_message_id=norm_in_reply_to,
        references_header=norm_references,
        reply_to_address=reply_to_address,
        correlation_tag=correlation_tag,
        is_simulated=(active_provider == "log"),
        retry_count=0,
        idempotency_key=idempotency_key,
    )
    db.add(notif)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = db.scalar(
                select(EmailNotification).where(EmailNotification.idempotency_key == idempotency_key)
            )
            if existing is not None:
                return EmailNotificationOut.model_validate(existing)
        raise

    attempt = _dispatch_email(
        recipient=clean_recipient,
        subject=subject,
        text_body=body,
        html_body=html_body,
        reply_to=reply_to_address,
        correlation_tag=correlation_tag,
        in_reply_to=norm_in_reply_to,
        references=norm_references,
    )
    notif.provider = attempt.provider
    notif.delivery_status = attempt.delivery_status
    notif.is_simulated = attempt.is_simulated
    notif.provider_message_id = attempt.provider_message_id
    notif.error_message = attempt.error_message
    notif.sent_at = attempt.sent_at

    if commit:
        db.commit()
        db.refresh(notif)
    else:
        db.flush()
    return EmailNotificationOut.model_validate(notif)


def retry_email_notification_service(
    db: Session,
    *,
    notification_id: int,
    store_id: int | None = None,
) -> EmailNotificationOut:
    """Safely retry a FAILED (or simulated LOGGED) email notification without duplicating SENT emails."""
    notif = db.get(EmailNotification, notification_id)
    if notif is None or (store_id is not None and notif.store_id != store_id):
        raise NotFoundError(f"Email notification #{notification_id} was not found.")

    if notif.delivery_status == "SENT" and not notif.is_simulated:
        raise ValidationError(
            f"Email notification #{notification_id} was already delivered (SENT) and cannot be duplicated."
        )

    attempt = _dispatch_email(
        recipient=notif.recipient_email,
        subject=notif.subject,
        text_body=notif.body,
        html_body=notif.html_body,
        reply_to=notif.reply_to_address,
        correlation_tag=notif.correlation_tag,
        in_reply_to=notif.in_reply_to_message_id,
        references=notif.references_header,
    )
    notif.retry_count = (notif.retry_count or 0) + 1
    notif.provider = attempt.provider
    notif.delivery_status = attempt.delivery_status
    notif.is_simulated = attempt.is_simulated
    notif.provider_message_id = attempt.provider_message_id
    notif.error_message = attempt.error_message
    notif.sent_at = attempt.sent_at

    db.commit()
    db.refresh(notif)
    return EmailNotificationOut.model_validate(notif)


def send_order_confirmation_email(db: Session, order: Order, customer: Customer) -> EmailNotificationOut:
    """Send automated Order Confirmation email strictly to the order owner's registered email."""
    rendered = render_order_confirmation_email(order, customer)
    return record_and_send_email(
        db,
        customer_id=customer.customer_id,
        recipient_email=customer.email,
        event_type="ORDER_CONFIRMATION",
        subject=rendered.subject,
        body=rendered.text_body,
        html_body=rendered.html_body,
        order_id=order.order_id,
        reply_to_address=rendered.reply_to,
        correlation_tag=rendered.correlation_tag,
        idempotency_key=f"order_confirmation:{order.order_id}",
        commit=True,
    )


def send_order_cancelled_email(db: Session, order: Order, customer: Customer) -> EmailNotificationOut:
    """Send automated Order Cancellation email strictly to the order owner's registered email."""
    rendered = render_order_cancelled_email(order, customer)
    return record_and_send_email(
        db,
        customer_id=customer.customer_id,
        recipient_email=customer.email,
        event_type="ORDER_CANCELLED",
        subject=rendered.subject,
        body=rendered.text_body,
        html_body=rendered.html_body,
        order_id=order.order_id,
        correlation_tag=rendered.correlation_tag,
        idempotency_key=f"order_cancelled:{order.order_id}",
        commit=True,
    )


def send_shipping_update_email(
    db: Session,
    *,
    order: Order,
    customer: Customer,
    carrier: str = "Myntra Express",
    tracking_code: str | None = None,
) -> EmailNotificationOut:
    """Send automated Shipping or Delivery Update email strictly to the order owner's registered email."""
    event_type = "DELIVERY_UPDATE" if order.status == "DELIVERED" else "SHIPPING_UPDATE"
    idempotency_key = (
        f"delivery_update:{order.order_id}"
        if order.status == "DELIVERED"
        else f"shipping_update:{order.order_id}"
    )
    rendered = render_shipping_or_delivery_email(
        order,
        customer,
        carrier=carrier,
        tracking_code=tracking_code,
    )
    return record_and_send_email(
        db,
        customer_id=customer.customer_id,
        recipient_email=customer.email,
        event_type=event_type,
        subject=rendered.subject,
        body=rendered.text_body,
        html_body=rendered.html_body,
        order_id=order.order_id,
        reply_to_address=rendered.reply_to,
        correlation_tag=rendered.correlation_tag,
        idempotency_key=idempotency_key,
        commit=True,
    )


def send_return_reason_prompt_email(
    db: Session,
    *,
    order: Order,
    customer: Customer,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> EmailNotificationOut:
    """Send Step 1 prompt asking the customer to reply with their return reason (threaded)."""
    rendered = render_return_reason_prompt_email(order, customer)
    return record_and_send_email(
        db,
        customer_id=customer.customer_id,
        recipient_email=customer.email,
        event_type="RETURN_REASON_PROMPT",
        subject=rendered.subject,
        body=rendered.text_body,
        html_body=rendered.html_body,
        order_id=order.order_id,
        reply_to_address=rendered.reply_to,
        correlation_tag=rendered.correlation_tag,
        in_reply_to=in_reply_to,
        references=references,
        commit=True,
    )


def send_return_confirmation_email(
    db: Session,
    *,
    order: Order,
    customer: Customer,
    ret: ReturnRequest,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> EmailNotificationOut:
    """Send automated Return Confirmation email after return request creation (threaded)."""
    rendered = render_return_confirmation_email(order, customer, ret)
    return record_and_send_email(
        db,
        customer_id=customer.customer_id,
        recipient_email=customer.email,
        event_type="RETURN_CONFIRMATION",
        subject=rendered.subject,
        body=rendered.text_body,
        html_body=rendered.html_body,
        order_id=order.order_id,
        reply_to_address=rendered.reply_to,
        correlation_tag=rendered.correlation_tag,
        in_reply_to=in_reply_to,
        references=references,
        idempotency_key=f"return_confirmation:{ret.return_id}",
        commit=True,
    )


def list_customer_notifications(db: Session, customer_id: int) -> list[EmailNotificationOut]:
    """List automated email notifications strictly belonging to the authenticated customer."""
    stmt = (
        select(EmailNotification)
        .where(EmailNotification.customer_id == customer_id)
        .order_by(EmailNotification.created_at.desc(), EmailNotification.notification_id.desc())
        .limit(50)
    )
    rows = db.scalars(stmt).all()
    return [EmailNotificationOut.model_validate(r) for r in rows]


def list_admin_return_conversations(
    db: Session,
    *,
    store_id: int | None = None,
    limit: int = 50,
) -> list[EmailReturnConversationOut]:
    """List recent two-step email return conversations for admin visibility (store-scoped)."""
    stmt = (
        select(EmailReturnConversation)
        .order_by(EmailReturnConversation.updated_at.desc(), EmailReturnConversation.conversation_id.desc())
        .limit(limit)
    )
    if store_id is not None:
        stmt = stmt.where(EmailReturnConversation.store_id == store_id)
    rows = db.scalars(stmt).all()
    return [EmailReturnConversationOut.model_validate(r) for r in rows]


def _load_order_with_relations(db: Session, order_id: int) -> Order | None:
    return db.scalar(
        select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.return_request),
        )
        .where(Order.order_id == order_id)
    )


def process_two_step_inbound_email(
    db: Session,
    *,
    provider_event_id: str,
    sender_email: str,
    subject: str,
    body: str,
    to_address: str | None = None,
    source: str = "webhook",
    require_signed_tag: bool = True,
    message_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> InboundReturnEmailResult:
    """
    Phase 4/7 Two-Step Inbound Email Return Workflow (Requirement 1):

    Step 1: Customer replies `RETURN` to their order/delivery email:
      - Verifies duplicate event protection (`inbound_email_events.provider_event_id`).
      - Verifies customer account (`customers.email`), RFC-5322 email thread headers
        (`In-Reply-To` / `References`), and signed correlation tag `MYN-<order_id>-<hmac>`.
      - Validates order ownership, DELIVERED status, 15-day return window, and no duplicate return.
      - If eligible: creates `EmailReturnConversation(state='AWAITING_REASON')` and sends
        a threaded email (`In-Reply-To` + `References`) asking the customer for their return reason.
      - If ineligible: sends polite policy explanation email (`RETURN_REJECTED`).

    Step 2: Customer replies to that email with their reason:
      - Correlates to the active `AWAITING_REASON` conversation (by thread headers or order tag).
      - Rejects invalid/empty/filler reasons and re-prompts in the same thread without creating a return.
      - Re-validates ownership, 15-day rule, and duplicate return protection.
      - Creates the `ReturnRequest` in PostgreSQL, marks conversation `COMPLETED`,
        and sends the threaded `RETURN_CONFIRMATION` email!
    """
    from backend.app.services.order_service import evaluate_return_eligibility, start_return_service

    clean_event_id = (provider_event_id or "").strip() or f"evt-{secrets.token_hex(12)}"
    _, parsed_addr = parseaddr(sender_email or "")
    clean_email = (parsed_addr or sender_email or "").strip().lower()
    fresh_reply = strip_quoted_reply_text(body)
    inbound_msg_id = _normalize_message_id(message_id or (provider_event_id if "@" in (provider_event_id or "") else None))
    norm_in_reply_to = _normalize_message_id(in_reply_to)
    inbound_refs_chain = _build_references_chain(references, norm_in_reply_to, inbound_msg_id)

    # 1. Duplicate webhook / IMAP event protection
    existing_evt = db.scalar(
        select(InboundEmailEvent).where(InboundEmailEvent.provider_event_id == clean_event_id)
    )
    if existing_evt is not None:
        return InboundReturnEmailResult(
            accepted=False,
            order_id=existing_evt.order_id,
            status="DUPLICATE",
            message=f"Inbound email event '{clean_event_id}' was already processed.",
        )

    event_row = InboundEmailEvent(
        provider_event_id=clean_event_id,
        source=source,
        sender_email=clean_email or "unknown",
        to_address=to_address,
        subject=(subject or "")[:500],
        body=body or "",
        in_reply_to_message_id=norm_in_reply_to,
        references_header=inbound_refs_chain,
        processing_status="PROCESSING",
    )
    db.add(event_row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return InboundReturnEmailResult(
            accepted=False,
            status="DUPLICATE",
            message=f"Inbound email event '{clean_event_id}' was already processed.",
        )

    def _finish_event(status: str, *, order_id: int | None = None, tag: str | None = None) -> None:
        event_row.processing_status = status
        if order_id is not None:
            event_row.order_id = order_id
        if tag is not None:
            event_row.correlation_tag = tag
        db.commit()

    # 2. Authenticate customer strictly from PostgreSQL `customers.email`
    customer = db.scalar(select(Customer).where(func.lower(Customer.email) == clean_email))
    if customer is None:
        _finish_event("IGNORED")
        return InboundReturnEmailResult(
            accepted=False,
            status="IGNORED",
            message=f"No registered customer account matches email '{clean_email}'.",
        )

    # 3. Extract & cryptographically verify signed correlation tag (`MYN-<order_id>-<sig>`)
    #    OR match RFC-5322 thread headers (`In-Reply-To` / `References`) for this customer
    combined_header_body = f"{to_address or ''}\n{subject or ''}\n{body or ''}"
    extracted_tag = extract_correlation_tag(combined_header_body)
    order_id: int | None = None
    verified_tag: str | None = None
    thread_ids_to_check = _extract_message_ids(f"{norm_in_reply_to or ''} {references or ''}")

    if extracted_tag is not None:
        tag_order_id, raw_tag = extracted_tag
        tag_valid = verify_order_correlation_tag(raw_tag, tag_order_id, customer.customer_id)
        if not tag_valid:
            recorded_match = db.scalar(
                select(EmailNotification.notification_id).where(
                    EmailNotification.order_id == tag_order_id,
                    EmailNotification.customer_id == customer.customer_id,
                    func.lower(EmailNotification.correlation_tag) == raw_tag.lower(),
                )
            )
            tag_valid = recorded_match is not None
        if not tag_valid:
            _finish_event("REJECTED", tag=raw_tag)
            rendered = render_return_rejected_email(
                customer=customer,
                order_id=tag_order_id,
                reason_message="You do not have permission to request a return for this order reference.",
            )
            reply_notif = record_and_send_email(
                db,
                customer_id=customer.customer_id,
                recipient_email=customer.email,
                event_type="RETURN_REJECTED",
                subject=rendered.subject,
                body=rendered.text_body,
                html_body=rendered.html_body,
                order_id=None,
                in_reply_to=inbound_msg_id,
                references=inbound_refs_chain,
                commit=True,
            )
            return InboundReturnEmailResult(
                accepted=False,
                order_id=tag_order_id,
                status="REJECTED",
                message="Invalid or unauthorized order correlation reference.",
                reply_notification=reply_notif,
            )
        order_id = tag_order_id
        verified_tag = raw_tag
    else:
        # 3b. Thread-header lookup (`In-Reply-To` / `References`) scoped strictly to this customer
        if thread_ids_to_check:
            matched_conv = db.scalar(
                select(EmailReturnConversation)
                .where(
                    EmailReturnConversation.customer_id == customer.customer_id,
                    (
                        EmailReturnConversation.last_message_id.in_(thread_ids_to_check)
                        | EmailReturnConversation.thread_root_message_id.in_(thread_ids_to_check)
                    ),
                )
                .order_by(EmailReturnConversation.conversation_id.desc())
                .limit(1)
            )
            if matched_conv is not None:
                order_id = matched_conv.order_id
                verified_tag = matched_conv.correlation_tag
            else:
                matched_notif = db.scalar(
                    select(EmailNotification)
                    .where(
                        EmailNotification.customer_id == customer.customer_id,
                        EmailNotification.order_id.is_not(None),
                        EmailNotification.provider_message_id.in_(thread_ids_to_check),
                    )
                    .order_by(EmailNotification.notification_id.desc())
                    .limit(1)
                )
                if matched_notif is not None and matched_notif.order_id is not None:
                    order_id = matched_notif.order_id
                    verified_tag = matched_notif.correlation_tag or build_order_correlation_tag(
                        matched_notif.order_id, customer.customer_id
                    )

        # 3c. Fallback: Order # pattern or single active AWAITING_REASON conversation
        if order_id is None:
            id_match = ORDER_ID_PATTERN.search(f"{subject}\n{body}")
            if id_match:
                candidate_order_id = int(id_match.group(1))
                if require_signed_tag:
                    active_conv = db.scalar(
                        select(EmailReturnConversation)
                        .where(
                            EmailReturnConversation.customer_id == customer.customer_id,
                            EmailReturnConversation.order_id == candidate_order_id,
                            EmailReturnConversation.state == "AWAITING_REASON",
                        )
                        .limit(1)
                    )
                    if active_conv is None:
                        _finish_event("REJECTED")
                        return InboundReturnEmailResult(
                            accepted=False,
                            order_id=candidate_order_id,
                            status="REJECTED",
                            message="Missing verified order correlation reference ([Ref: MYN-...]). Please reply directly to your order email.",
                        )
                    order_id = candidate_order_id
                    verified_tag = active_conv.correlation_tag
                else:
                    order_id = candidate_order_id
                    verified_tag = build_order_correlation_tag(candidate_order_id, customer.customer_id)
            else:
                active_convs = db.scalars(
                    select(EmailReturnConversation)
                    .where(
                        EmailReturnConversation.customer_id == customer.customer_id,
                        EmailReturnConversation.state == "AWAITING_REASON",
                    )
                    .order_by(EmailReturnConversation.updated_at.desc())
                    .limit(2)
                ).all()
                if len(active_convs) == 1:
                    order_id = active_convs[0].order_id
                    verified_tag = active_convs[0].correlation_tag

    if order_id is None:
        _finish_event("IGNORED")
        return InboundReturnEmailResult(
            accepted=False,
            status="IGNORED",
            message="Could not identify an order reference in this email.",
        )

    order = _load_order_with_relations(db, order_id)
    if order is None:
        _finish_event("REJECTED", tag=verified_tag)
        return InboundReturnEmailResult(
            accepted=False,
            order_id=order_id,
            status="REJECTED",
            message=f"Order #{order_id} was not found.",
        )

    # Strict backend ownership enforcement
    if order.customer_id != customer.customer_id:
        _finish_event("REJECTED", tag=verified_tag)
        rendered = render_return_rejected_email(
            customer=customer,
            order_id=order_id,
            reason_message="You do not have permission to request a return for this order.",
        )
        reply_notif = record_and_send_email(
            db,
            customer_id=customer.customer_id,
            recipient_email=customer.email,
            event_type="RETURN_REJECTED",
            subject=rendered.subject,
            body=rendered.text_body,
            html_body=rendered.html_body,
            order_id=None,
            commit=True,
        )
        return InboundReturnEmailResult(
            accepted=False,
            order_id=order_id,
            status="REJECTED",
            message="You do not have permission to request a return for this order.",
            reply_notification=reply_notif,
        )

    now = datetime.now(timezone.utc)
    active_conv = db.scalar(
        select(EmailReturnConversation)
        .where(
            EmailReturnConversation.customer_id == customer.customer_id,
            EmailReturnConversation.order_id == order.order_id,
            EmailReturnConversation.state == "AWAITING_REASON",
        )
        .order_by(EmailReturnConversation.conversation_id.desc())
        .limit(1)
    )
    if active_conv is not None:
        exp = active_conv.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if now > exp:
            active_conv.state = "EXPIRED"
            db.flush()
            active_conv = None

    # ==========================================================================
    # STEP 2: Customer already received the reason prompt and replied with reason
    # ==========================================================================
    if active_conv is not None:
        reply_in_reply_to = inbound_msg_id or active_conv.last_message_id or active_conv.thread_root_message_id
        reply_references = _build_references_chain(
            active_conv.references_chain,
            active_conv.thread_root_message_id,
            active_conv.last_message_id,
            inbound_refs_chain,
            inbound_msg_id,
        )

        if not is_valid_return_reason(fresh_reply):
            # Customer replied "RETURN" again, empty text, or invalid filler -> gently re-prompt in same thread
            _finish_event("AWAITING_REASON", order_id=order.order_id, tag=verified_tag)
            prompt_notif = send_return_reason_prompt_email(
                db,
                order=order,
                customer=customer,
                in_reply_to=reply_in_reply_to,
                references=reply_references,
            )
            if prompt_notif.provider_message_id:
                active_conv.last_message_id = prompt_notif.provider_message_id
                active_conv.references_chain = _build_references_chain(
                    reply_references, prompt_notif.provider_message_id
                )
                active_conv.updated_at = datetime.now(timezone.utc)
                db.commit()
            return InboundReturnEmailResult(
                accepted=True,
                order_id=order.order_id,
                conversation_id=active_conv.conversation_id,
                status="AWAITING_REASON",
                message=(
                    f"Still awaiting a valid return reason for Order #{order.order_id}. "
                    "Re-prompted customer in the same email thread without creating a return."
                ),
                reply_notification=prompt_notif,
            )

        try:
            ret = start_return_service(
                db,
                customer_id=customer.customer_id,
                order_id=order.order_id,
                reason=fresh_reply[:1000],
                in_reply_to=reply_in_reply_to,
                references=reply_references,
            )
            conf_notif = db.scalar(
                select(EmailNotification)
                .where(
                    EmailNotification.customer_id == customer.customer_id,
                    EmailNotification.order_id == order.order_id,
                    EmailNotification.event_type == "RETURN_CONFIRMATION",
                )
                .order_by(EmailNotification.notification_id.desc())
                .limit(1)
            )
            active_conv.state = "COMPLETED"
            active_conv.return_id = ret.return_id
            if conf_notif is not None and conf_notif.provider_message_id:
                active_conv.last_message_id = conf_notif.provider_message_id
                active_conv.references_chain = _build_references_chain(
                    reply_references, conf_notif.provider_message_id
                )
            active_conv.updated_at = datetime.now(timezone.utc)
            _finish_event("RETURN_CREATED", order_id=order.order_id, tag=verified_tag)

            return InboundReturnEmailResult(
                accepted=True,
                order_id=order.order_id,
                return_id=ret.return_id,
                conversation_id=active_conv.conversation_id,
                status="RETURN_CREATED",
                message=f"Return request #{ret.return_id} confirmed for Order #{order.order_id}.",
                reply_notification=EmailNotificationOut.model_validate(conf_notif) if conf_notif else None,
            )
        except ShoppingAppError as exc:
            active_conv.state = "REJECTED"
            active_conv.updated_at = datetime.now(timezone.utc)
            _finish_event("REJECTED", order_id=order.order_id, tag=verified_tag)
            rendered = render_return_rejected_email(
                customer=customer,
                order_id=order.order_id,
                reason_message=exc.message,
            )
            rej_notif = record_and_send_email(
                db,
                customer_id=customer.customer_id,
                recipient_email=customer.email,
                event_type="RETURN_REJECTED",
                subject=rendered.subject,
                body=rendered.text_body,
                html_body=rendered.html_body,
                order_id=order.order_id,
                in_reply_to=reply_in_reply_to,
                references=reply_references,
                commit=True,
            )
            return InboundReturnEmailResult(
                accepted=False,
                order_id=order.order_id,
                conversation_id=active_conv.conversation_id,
                status="REJECTED",
                message=exc.message,
                reply_notification=rej_notif,
            )

    # ==========================================================================
    # STEP 1: Customer replied `RETURN` to their order/delivery email
    # ==========================================================================
    if not RETURN_KEYWORD_PATTERN.search(fresh_reply) and not RETURN_KEYWORD_PATTERN.search(subject or ""):
        _finish_event("IGNORED", order_id=order.order_id, tag=verified_tag)
        return InboundReturnEmailResult(
            accepted=False,
            order_id=order.order_id,
            status="IGNORED",
            message="Email did not contain a RETURN request.",
        )

    # Locate original order/delivery notification Message-ID to anchor the email thread
    origin_notif = db.scalar(
        select(EmailNotification)
        .where(
            EmailNotification.customer_id == customer.customer_id,
            EmailNotification.order_id == order.order_id,
            EmailNotification.event_type.in_(("ORDER_CONFIRMATION", "DELIVERY_UPDATE", "SHIPPING_UPDATE")),
            EmailNotification.provider_message_id.is_not(None),
        )
        .order_by(EmailNotification.notification_id.desc())
        .limit(1)
    )
    origin_msg_id = _normalize_message_id(origin_notif.provider_message_id) if origin_notif else None
    step1_in_reply_to = inbound_msg_id or norm_in_reply_to or origin_msg_id
    step1_references = _build_references_chain(origin_msg_id, inbound_refs_chain, inbound_msg_id)

    eligibility = evaluate_return_eligibility(order)
    if not eligibility.eligible:
        _finish_event("REJECTED", order_id=order.order_id, tag=verified_tag)
        rendered = render_return_rejected_email(
            customer=customer,
            order_id=order.order_id,
            reason_message=eligibility.reason,
        )
        rej_notif = record_and_send_email(
            db,
            customer_id=customer.customer_id,
            recipient_email=customer.email,
            event_type="RETURN_REJECTED",
            subject=rendered.subject,
            body=rendered.text_body,
            html_body=rendered.html_body,
            order_id=order.order_id,
            in_reply_to=step1_in_reply_to,
            references=step1_references,
            commit=True,
        )
        return InboundReturnEmailResult(
            accepted=False,
            order_id=order.order_id,
            status="REJECTED",
            message=eligibility.reason,
            reply_notification=rej_notif,
        )

    # Eligible! Create AWAITING_REASON conversation and email the customer asking for their reason!
    conv = EmailReturnConversation(
        store_id=order.store_id,
        customer_id=customer.customer_id,
        order_id=order.order_id,
        correlation_tag=verified_tag or build_order_correlation_tag(order.order_id, customer.customer_id),
        thread_root_message_id=origin_msg_id or norm_in_reply_to or inbound_msg_id,
        last_message_id=inbound_msg_id or origin_msg_id,
        references_chain=step1_references,
        state="AWAITING_REASON",
        expires_at=now + timedelta(hours=RETURN_CONVERSATION_EXPIRY_HOURS),
    )
    db.add(conv)
    db.flush()
    _finish_event("AWAITING_REASON", order_id=order.order_id, tag=conv.correlation_tag)

    prompt_notif = send_return_reason_prompt_email(
        db,
        order=order,
        customer=customer,
        in_reply_to=step1_in_reply_to,
        references=step1_references,
    )
    if prompt_notif.provider_message_id:
        conv.last_message_id = prompt_notif.provider_message_id
        conv.references_chain = _build_references_chain(step1_references, prompt_notif.provider_message_id)
        conv.updated_at = datetime.now(timezone.utc)
        db.commit()
    return InboundReturnEmailResult(
        accepted=True,
        order_id=order.order_id,
        conversation_id=conv.conversation_id,
        status="AWAITING_REASON",
        message=(
            f"Return request initiated for Order #{order.order_id}. "
            f"Sent email to {customer.email} asking for the return reason."
        ),
        reply_notification=prompt_notif,
    )


def process_inbound_return_email(
    db: Session,
    *,
    sender_email: str,
    subject: str,
    body: str,
) -> InboundReturnEmailResult:
    """
    Process an automated email-based return request via `/api/emails/inbound-return`:
    - If customer replies simply `RETURN` (or has an active `AWAITING_REASON` thread),
      executes the full Phase 4 two-step email workflow (ask for reason -> confirm).
    - If body already provides a full return reason directly (legacy Day 5 single-step
      format), creates the return and sends Return Confirmation.
    """
    from backend.app.services.order_service import start_return_service

    _, parsed_addr = parseaddr(sender_email or "")
    clean_email = (parsed_addr or sender_email or "").strip().lower()
    customer = db.scalar(select(Customer).where(func.lower(Customer.email) == clean_email))
    if customer is None:
        raise NotFoundError(f"No registered customer account matches email '{sender_email}'.")

    match = ORDER_ID_PATTERN.search(f"{subject}\n{body}")
    extracted_tag = extract_correlation_tag(f"{subject}\n{body}")
    order_id = extracted_tag[0] if extracted_tag else (int(match.group(1)) if match else None)
    if order_id is None:
        raise ValidationError(
            "Could not find an order number in the email. Please include e.g. 'Order #12' in the subject or body."
        )

    fresh_reply = strip_quoted_reply_text(body)
    has_active_conv = (
        db.scalar(
            select(EmailReturnConversation)
            .where(
                EmailReturnConversation.customer_id == customer.customer_id,
                EmailReturnConversation.order_id == order_id,
                EmailReturnConversation.state == "AWAITING_REASON",
            )
            .limit(1)
        )
        is not None
    )

    if has_active_conv or RETURN_INTENT_ONLY_PATTERN.match(fresh_reply):
        return process_two_step_inbound_email(
            db,
            provider_event_id=f"manual-{secrets.token_hex(10)}",
            sender_email=clean_email,
            subject=subject,
            body=body,
            source="webhook",
            require_signed_tag=False,
        )

    reason = fresh_reply or body.strip()
    try:
        ret = start_return_service(
            db,
            customer_id=customer.customer_id,
            order_id=order_id,
            reason=reason,
        )
        latest = db.scalar(
            select(EmailNotification)
            .where(
                EmailNotification.customer_id == customer.customer_id,
                EmailNotification.order_id == order_id,
                EmailNotification.event_type == "RETURN_CONFIRMATION",
            )
            .order_by(EmailNotification.notification_id.desc())
            .limit(1)
        )
        return InboundReturnEmailResult(
            accepted=True,
            order_id=order_id,
            return_id=ret.return_id,
            status=ret.status,
            message=f"Return request #{ret.return_id} created for Order #{order_id}.",
            reply_notification=EmailNotificationOut.model_validate(latest) if latest else None,
        )
    except ShoppingAppError as exc:
        rendered = render_return_rejected_email(
            customer=customer,
            order_id=order_id,
            reason_message=exc.message,
        )
        reply = record_and_send_email(
            db,
            customer_id=customer.customer_id,
            recipient_email=customer.email,
            event_type="RETURN_REJECTED",
            subject=rendered.subject,
            body=rendered.text_body,
            html_body=rendered.html_body,
            order_id=order_id if exc.error_code != "ACCESS_DENIED" else None,
            commit=True,
        )
        return InboundReturnEmailResult(
            accepted=False,
            order_id=order_id,
            return_id=None,
            status="REJECTED",
            message=exc.message,
            reply_notification=reply,
        )
