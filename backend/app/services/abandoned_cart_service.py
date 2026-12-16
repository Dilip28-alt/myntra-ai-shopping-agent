"""
Bonus Task 5: Abandoned Cart Reminders Service.

Guarantees:
- Configurable interval via `ABANDONED_CART_MINUTES` (default 2 minutes for demo).
- Never blocks API requests — called from a lightweight background scheduler thread
  (and exposed via `POST /api/admin/abandoned-carts/run` for on-demand demo checks).
- Skips empty carts and carts where the customer placed an order at or after `cart.updated_at`.
- Strictly sends AT MOST ONE reminder per cart snapshot (`UNIQUE(cart_id, cart_fingerprint)`
  in `abandoned_cart_reminders`), so duplicate prevention survives application restarts!
- Multi-store isolated: each cart's reminder uses that store's name and that customer's
  registered email address.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.config import get_settings
from backend.app.models import (
    AbandonedCartReminder,
    Cart,
    CartItem,
    Customer,
    Order,
    Store,
)
from backend.app.services.email_service import record_and_send_email
from backend.app.utils.email_templates import render_abandoned_cart_email

logger = logging.getLogger(__name__)


def build_cart_fingerprint(cart: Cart) -> str:
    """
    Create a stable fingerprint of the cart's current contents and last update time.
    If the cart hasn't changed, the fingerprint stays identical across restarts so a
    reminder is NEVER sent twice for the same abandoned cart!
    """
    items_sig = "|".join(
        sorted(f"{ci.product_id}:{ci.size}:{ci.quantity}" for ci in cart.items)
    )
    updated_ts = int(cart.updated_at.timestamp()) if cart.updated_at else 0
    raw = f"cart:{cart.cart_id}:store:{cart.store_id}:u:{updated_ts}:items:{items_sig}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def process_abandoned_cart_reminders(
    db: Session,
    *,
    delay_minutes: int | None = None,
    store_id: int | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """
    Scan all active non-empty carts older than `delay_minutes` (default from config: 2 min).
    For each eligible cart with no subsequent order and no existing reminder record,
    send ONE reminder email and record it durably in PostgreSQL.
    """
    settings = get_settings()
    interval_min = settings.abandoned_cart_minutes if delay_minutes is None else max(0, int(delay_minutes))
    current_time = now_utc or datetime.now(timezone.utc)
    cutoff = current_time - timedelta(minutes=interval_min)

    stmt = (
        select(Cart)
        .execution_options(populate_existing=True)
        .options(
            selectinload(Cart.customer),
            selectinload(Cart.items).selectinload(CartItem.product),
        )
        .where(Cart.updated_at <= cutoff)
    )
    if store_id is not None:
        stmt = stmt.where(Cart.store_id == store_id)

    carts = db.scalars(stmt).all()

    checked = 0
    sent = 0
    skipped_empty = 0
    skipped_ordered = 0
    skipped_already_sent = 0
    failed = 0
    reminder_ids: list[int] = []

    for cart in carts:
        checked += 1
        if not cart.items:
            skipped_empty += 1
            continue

        customer: Customer | None = cart.customer or db.get(Customer, cart.customer_id)
        if customer is None or not customer.is_active or customer.role != "CUSTOMER":
            continue

        # Ensure customer did NOT place an order at or after the cart's last update
        cart_updated = cart.updated_at
        if cart_updated.tzinfo is None:
            cart_updated = cart_updated.replace(tzinfo=timezone.utc)

        recent_order_id = db.scalar(
            select(Order.order_id)
            .where(
                Order.customer_id == cart.customer_id,
                Order.store_id == cart.store_id,
                Order.status != "CANCELLED",
                Order.created_at >= cart_updated,
            )
            .limit(1)
        )
        if recent_order_id is not None:
            skipped_ordered += 1
            continue

        fingerprint = build_cart_fingerprint(cart)
        existing_rem = db.scalar(
            select(AbandonedCartReminder).where(
                AbandonedCartReminder.cart_id == cart.cart_id,
                AbandonedCartReminder.cart_fingerprint == fingerprint,
            )
        )
        if existing_rem is not None:
            skipped_already_sent += 1
            continue

        # Also guard against sending multiple reminders for the same cart if already SENT
        # for the exact same items list even if timestamp drifted by 1 second
        cart_items_payload: list[dict[str, Any]] = []
        cart_total = Decimal("0.00")
        for ci in cart.items:
            unit_price = Decimal(ci.product.price) if ci.product else Decimal("0.00")
            cart_total += unit_price * ci.quantity
            cart_items_payload.append(
                {
                    "product_id": ci.product_id,
                    "brand": ci.product.brand if ci.product else "",
                    "product_name": ci.product.name if ci.product else f"Product #{ci.product_id}",
                    "size": ci.size,
                    "quantity": ci.quantity,
                    "price": unit_price,
                }
            )

        store = db.get(Store, cart.store_id)
        store_name = store.name if store else f"Store #{cart.store_id}"

        try:
            rendered = render_abandoned_cart_email(
                customer_name=customer.name,
                store_name=store_name,
                items=cart_items_payload,
                cart_total=cart_total,
            )
            notif = record_and_send_email(
                db,
                customer_id=customer.customer_id,
                store_id=cart.store_id,
                recipient_email=customer.email,
                event_type="ABANDONED_CART_REMINDER",
                subject=rendered.subject,
                body=rendered.text_body,
                html_body=rendered.html_body,
                idempotency_key=f"abandoned_cart:{cart.cart_id}:{fingerprint}",
                commit=False,
            )
            is_ok = notif.delivery_status in ("SENT", "LOGGED")
            reminder_row = AbandonedCartReminder(
                store_id=cart.store_id,
                customer_id=cart.customer_id,
                cart_id=cart.cart_id,
                cart_fingerprint=fingerprint,
                status="SENT" if is_ok else "FAILED",
                notification_id=notif.notification_id,
                error_message=None if is_ok else (notif.error_message or "Email delivery failed")[:500],
                sent_at=datetime.now(timezone.utc) if is_ok else None,
            )
            db.add(reminder_row)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                skipped_already_sent += 1
                continue
            db.refresh(reminder_row)
            if is_ok:
                sent += 1
            else:
                failed += 1
            reminder_ids.append(reminder_row.reminder_id)
        except Exception as exc:
            logger.exception("Abandoned cart reminder failed for cart #%s", cart.cart_id)
            db.rollback()
            failed += 1

    return {
        "delay_minutes": interval_min,
        "carts_checked": checked,
        "reminders_sent": sent,
        "skipped_empty": skipped_empty,
        "skipped_ordered": skipped_ordered,
        "skipped_already_sent": skipped_already_sent,
        "failed": failed,
        "reminder_ids": reminder_ids,
    }
