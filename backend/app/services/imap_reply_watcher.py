"""
Phase 4 Live Gmail IMAP Reply Watcher (Requirement C.2 Live Inbox Integration).

Why this exists:
- When running locally with Gmail SMTP (`EMAIL_MODE=smtp`, `SMTP_HOST=smtp.gmail.com`),
  customers can literally open Gmail, click **Reply** on their Order / Delivery email,
  type `RETURN`, receive our automated email asking for their reason, and reply with
  their reason — ZERO ngrok or paid inbound domain required!
- Uses Python's built-in `imaplib.IMAP4_SSL("imap.gmail.com", 993)` with the exact
  same `SMTP_USER` and `SMTP_PASSWORD` (Google App Password) already configured in `.env`.
- Every processed email is deduplicated in PostgreSQL `inbound_email_events` using
  its `Message-ID` header so the same reply is NEVER processed twice.
"""

from __future__ import annotations

import email
from email.header import decode_header
from email.message import Message
import imaplib
import logging
import os
import threading
import time
from typing import Any

from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.database import create_session
from backend.app.services.email_service import process_two_step_inbound_email

logger = logging.getLogger(__name__)

_watcher_thread: threading.Thread | None = None
_watcher_stop = threading.Event()


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts = decode_header(raw)
    decoded: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(str(chunk))
    return "".join(decoded).strip()


def _extract_plain_text_body(msg: Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            content_type = (part.get_content_type() or "").lower()
            disposition = str(part.get("Content-Disposition") or "").lower()
            if content_type == "text/plain" and "attachment" not in disposition:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if not payload:
        return ""
    charset = msg.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="replace")


def _resolve_imap_host() -> str:
    settings = get_settings()
    if "gmail" in (settings.smtp_host or "").lower() or (settings.smtp_user or "").lower().endswith("@gmail.com"):
        return "imap.gmail.com"
    return (settings.smtp_host or "").strip()


def sync_gmail_inbound_replies(db: Session, *, max_messages: int = 15) -> dict[str, Any]:
    """
    Poll Gmail INBOX via IMAP SSL for recent customer replies (`Re:` / `[Ref: MYN-...]` / `Order #`)
    and feed them into the Phase 4 two-step return workflow.
    Works with `EMAIL_MODE=smtp`, `resend`, or `brevo` as long as `SMTP_USER` and `SMTP_PASSWORD`
    are configured (IMAP port 993 is open even on Render Free Tier).
    """
    settings = get_settings()
    if settings.email_mode not in ("smtp", "resend", "brevo", "gmail_relay") or not settings.smtp_user or not settings.smtp_password:
        return {
            "synced": False,
            "checked": 0,
            "processed": 0,
            "results": [],
            "detail": "Gmail IMAP sync requires SMTP_USER and SMTP_PASSWORD with EMAIL_MODE=smtp, resend, or brevo.",
        }

    imap_host = _resolve_imap_host()
    if not imap_host:
        return {"synced": False, "checked": 0, "processed": 0, "results": [], "detail": "No IMAP host configured."}

    checked = 0
    processed_results: list[dict[str, Any]] = []

    try:
        with imaplib.IMAP4_SSL(imap_host, 993, timeout=15) as mail:
            mail.login(settings.smtp_user, settings.smtp_password)
            mail.select("INBOX")
            status, data = mail.search(None, "ALL")
            if status != "OK" or not data or not data[0]:
                return {"synced": True, "checked": 0, "processed": 0, "results": [], "detail": "Inbox is empty."}

            msg_ids = data[0].split()[-max_messages:]
            for uid in msg_ids:
                checked += 1
                fetch_status, msg_data = mail.fetch(uid, "(BODY.PEEK[])")
                if fetch_status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue

                raw_bytes = msg_data[0][1]
                parsed = email.message_from_bytes(raw_bytes)

                # Skip our own automated outbound emails (they carry X-Myntra-Order-Ref AND no 'Re:' prefix)
                subject = _decode_mime_header(parsed.get("Subject"))
                from_header = _decode_mime_header(parsed.get("From"))
                to_header = _decode_mime_header(parsed.get("To"))
                message_id = (parsed.get("Message-ID") or f"imap-{uid.decode()}").strip()
                in_reply_to_hdr = _decode_mime_header(parsed.get("In-Reply-To")) or None
                references_hdr = _decode_mime_header(parsed.get("References")) or None
                auto_header = parsed.get("X-Myntra-Order-Ref")

                is_reply_subject = subject.lower().startswith("re:") or subject.lower().startswith("fwd:")
                if auto_header and not is_reply_subject:
                    continue
                if not is_reply_subject and not in_reply_to_hdr:
                    # Only treat explicit replies to order emails as inbound return messages
                    continue

                body = _extract_plain_text_body(parsed)
                if "MYN-" not in subject and "order" not in subject.lower() and "return" not in body.lower() and not in_reply_to_hdr:
                    continue

                result = process_two_step_inbound_email(
                    db,
                    provider_event_id=message_id,
                    sender_email=from_header,
                    to_address=to_header,
                    subject=subject,
                    body=body,
                    source="imap",
                    require_signed_tag=False,
                    message_id=message_id,
                    in_reply_to=in_reply_to_hdr,
                    references=references_hdr,
                )
                if result.status in ("AWAITING_REASON", "RETURN_CREATED", "REJECTED", "DUPLICATE"):
                    # Mark processed customer reply as Seen so it's not scanned repeatedly
                    mail.store(uid, "+FLAGS", "\\Seen")
                if result.status in ("AWAITING_REASON", "RETURN_CREATED", "REJECTED"):
                    processed_results.append(
                        {
                            "order_id": result.order_id,
                            "status": result.status,
                            "return_id": result.return_id,
                            "message": result.message,
                        }
                    )

        return {
            "synced": True,
            "checked": checked,
            "processed": len(processed_results),
            "results": processed_results,
            "detail": f"Checked {checked} unread email(s); processed {len(processed_results)} return reply(s).",
        }
    except Exception as exc:
        logger.warning("Gmail IMAP reply sync skipped due to error: %s", exc)
        return {
            "synced": False,
            "checked": checked,
            "processed": len(processed_results),
            "results": processed_results,
            "detail": f"IMAP sync error: {exc}",
        }


def _imap_background_loop(interval_seconds: int = 20) -> None:
    logger.info("Started background Gmail IMAP reply watcher (polling every %ss).", interval_seconds)
    while not _watcher_stop.is_set():
        try:
            with create_session() as db:
                summary = sync_gmail_inbound_replies(db)
                if summary.get("processed"):
                    logger.info("IMAP watcher processed replies: %s", summary["results"])
        except Exception as exc:
            logger.debug("IMAP watcher tick failed: %s", exc)
        _watcher_stop.wait(interval_seconds)


def start_imap_watcher_if_configured() -> None:
    """Start the background Gmail IMAP listener once when Gmail credentials are configured."""
    global _watcher_thread
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    settings = get_settings()
    if (
        settings.email_mode not in ("smtp", "resend", "brevo", "gmail_relay")
        or not _resolve_imap_host()
        or not settings.smtp_user
        or not settings.smtp_password
    ):
        return
    if _watcher_thread is not None and _watcher_thread.is_alive():
        return
    _watcher_stop.clear()
    _watcher_thread = threading.Thread(
        target=_imap_background_loop,
        kwargs={"interval_seconds": 20},
        name="gmail-imap-return-watcher",
        daemon=True,
    )
    _watcher_thread.start()


def stop_imap_watcher() -> None:
    _watcher_stop.set()
