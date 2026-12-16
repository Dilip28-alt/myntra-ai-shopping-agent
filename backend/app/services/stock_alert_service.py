"""
Bonus Task 4: Back-in-Stock Notifications & Store-Scoped Admin Inventory Service.

Guarantees:
- Subscriptions strictly bound to `(store_id, customer_id, product_id, variant_id)`
  and use ONLY the customer's registered email from PostgreSQL.
- Multiple customers can subscribe to the same out-of-stock variant.
- When an admin restocks a variant from 0 -> >0 in that store, each ACTIVE subscriber
  receives AT MOST ONE back-in-stock email (`idempotency_key = f"back_in_stock:{sub_id}"`).
- Email failures are recorded safely without crashing the stock update or sending duplicates.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from backend.app.models import (
    VALID_CATEGORIES,
    BackInStockSubscription,
    Customer,
    Product,
    ProductVariant,
    Store,
)
from backend.app.services.email_service import record_and_send_email
from backend.app.utils.email_templates import render_back_in_stock_email
from backend.app.utils.exceptions import NotFoundError, ValidationError

logger = logging.getLogger(__name__)


class AdminVariantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    variant_id: int
    size: str
    stock: int
    active_stock_alerts: int = 0


class AdminProductOut(BaseModel):
    product_id: int
    store_id: int
    name: str
    brand: str
    category: str
    colour: str
    price: Decimal
    description: str
    variants: list[AdminVariantOut] = Field(default_factory=list)


class AdminCreateVariantInput(BaseModel):
    size: str = Field(..., min_length=1, max_length=20)
    stock: int = Field(default=10, ge=0, le=10000)


class AdminCreateProductRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=160)
    brand: str = Field(..., min_length=1, max_length=80)
    category: str = Field(..., min_length=2, max_length=60)
    colour: str = Field(..., min_length=2, max_length=40)
    price: Decimal = Field(..., gt=0, le=1000000)
    description: str = Field(default="", max_length=2000)
    variants: list[AdminCreateVariantInput] = Field(..., min_length=1)


class AdminUpdateStockRequest(BaseModel):
    stock: int = Field(..., ge=0, le=10000)


class AdminUpdateStockResult(BaseModel):
    product_id: int
    variant_id: int
    size: str
    previous_stock: int
    new_stock: int
    notifications_triggered: int
    notifications_sent: int
    notifications_failed: int


class BackInStockSubscriptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    subscription_id: int
    store_id: int
    customer_id: int
    product_id: int
    variant_id: int
    size: str
    customer_email: str
    status: str
    notified_at: datetime | None = None
    created_at: datetime


def subscribe_back_in_stock_service(
    db: Session,
    *,
    customer_id: int,
    store_id: int,
    product_id: int,
    size: str,
) -> dict[str, Any]:
    """
    Subscribe the authenticated customer to a one-time back-in-stock email alert
    for an out-of-stock product size in their store.
    """
    customer = db.get(Customer, customer_id)
    if customer is None or customer.store_id != store_id:
        raise NotFoundError("Authenticated customer account not found for this store.")

    product = db.scalar(
        select(Product)
        .options(selectinload(Product.variants))
        .where(Product.product_id == product_id, Product.store_id == store_id)
    )
    if product is None:
        raise NotFoundError(f"Product #{product_id} was not found in your store.")

    norm_size = (size or "").strip()
    if not norm_size:
        raise ValidationError("Please specify a size to subscribe for back-in-stock notifications.")

    variant = next(
        (v for v in product.variants if v.size.strip().lower() == norm_size.lower()),
        None,
    )
    if variant is None:
        avail = ", ".join(v.size for v in product.variants)
        raise ValidationError(
            f"Size '{norm_size}' does not exist for {product.brand} {product.name}. Available sizes: {avail}."
        )

    if variant.stock > 0:
        return {
            "subscribed": False,
            "already_in_stock": True,
            "product_id": product.product_id,
            "product_name": f"{product.brand} {product.name}",
            "variant_id": variant.variant_id,
            "size": variant.size,
            "available_stock": variant.stock,
            "message": (
                f"{product.brand} {product.name} in size {variant.size} is already in stock "
                f"({variant.stock} available)! You can add it directly to your cart."
            ),
        }

    existing = db.scalar(
        select(BackInStockSubscription).where(
            BackInStockSubscription.store_id == store_id,
            BackInStockSubscription.customer_id == customer_id,
            BackInStockSubscription.variant_id == variant.variant_id,
            BackInStockSubscription.status == "ACTIVE",
        )
    )
    if existing is not None:
        return {
            "subscribed": True,
            "already_subscribed": True,
            "subscription_id": existing.subscription_id,
            "product_id": product.product_id,
            "product_name": f"{product.brand} {product.name}",
            "variant_id": variant.variant_id,
            "size": variant.size,
            "customer_email": existing.customer_email,
            "status": existing.status,
            "message": (
                f"You are already subscribed for back-in-stock alerts for {product.brand} {product.name} "
                f"(Size {variant.size}). We'll email {existing.customer_email} as soon as it is restocked."
            ),
        }

    sub = BackInStockSubscription(
        store_id=store_id,
        customer_id=customer_id,
        product_id=product.product_id,
        variant_id=variant.variant_id,
        size=variant.size,
        customer_email=customer.email,
        status="ACTIVE",
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)

    return {
        "subscribed": True,
        "already_subscribed": False,
        "subscription_id": sub.subscription_id,
        "product_id": product.product_id,
        "product_name": f"{product.brand} {product.name}",
        "variant_id": variant.variant_id,
        "size": variant.size,
        "customer_email": sub.customer_email,
        "status": sub.status,
        "message": (
            f"Done! You're subscribed for a back-in-stock alert for {product.brand} {product.name} "
            f"(Size {variant.size}). We will email your registered address ({sub.customer_email}) "
            "the moment stock becomes available."
        ),
    }


def _notify_back_in_stock_subscribers(
    db: Session,
    *,
    store_id: int,
    product: Product,
    variant: ProductVariant,
) -> tuple[int, int, int]:
    """
    Send ONE back-in-stock email to each ACTIVE subscriber for `(store_id, variant_id)`.
    Returns `(triggered_count, sent_or_logged_count, failed_count)`.
    """
    subscribers = db.scalars(
        select(BackInStockSubscription)
        .where(
            BackInStockSubscription.store_id == store_id,
            BackInStockSubscription.variant_id == variant.variant_id,
            BackInStockSubscription.status == "ACTIVE",
        )
        .order_by(BackInStockSubscription.subscription_id.asc())
    ).all()

    if not subscribers:
        return 0, 0, 0

    store = db.get(Store, store_id)
    store_name = store.name if store else f"Store #{store_id}"

    sent_count = 0
    failed_count = 0
    for sub in subscribers:
        cust = db.get(Customer, sub.customer_id)
        recipient_email = (cust.email if cust else sub.customer_email).strip()
        customer_name = cust.name if cust else "Customer"
        try:
            rendered = render_back_in_stock_email(
                customer_name=customer_name,
                store_name=store_name,
                product_name=product.name,
                brand=product.brand,
                colour=product.colour,
                size=variant.size,
                price=Decimal(product.price),
                available_stock=variant.stock,
            )
            notif = record_and_send_email(
                db,
                customer_id=sub.customer_id,
                store_id=store_id,
                recipient_email=recipient_email,
                event_type="BACK_IN_STOCK",
                subject=rendered.subject,
                body=rendered.text_body,
                html_body=rendered.html_body,
                idempotency_key=f"back_in_stock:{sub.subscription_id}",
                commit=False,
            )
            sub.notification_id = notif.notification_id
            if notif.delivery_status in ("SENT", "LOGGED"):
                sub.status = "NOTIFIED"
                sub.notified_at = datetime.now(timezone.utc)
                sub.error_message = None
                sent_count += 1
            else:
                sub.status = "FAILED"
                sub.error_message = (notif.error_message or "Email delivery failed")[:500]
                failed_count += 1
            db.commit()
        except Exception as exc:
            logger.exception("Back-in-stock notification failed for subscription #%s", sub.subscription_id)
            db.rollback()
            sub_reloaded = db.get(BackInStockSubscription, sub.subscription_id)
            if sub_reloaded is not None:
                sub_reloaded.status = "FAILED"
                sub_reloaded.error_message = str(exc)[:500]
                db.commit()
            failed_count += 1

    return len(subscribers), sent_count, failed_count


def admin_list_products_service(db: Session, *, store_id: int) -> list[AdminProductOut]:
    """List all products & variant stocks strictly belonging to `store_id`."""
    products = db.scalars(
        select(Product)
        .options(selectinload(Product.variants))
        .where(Product.store_id == store_id)
        .order_by(Product.product_id.desc())
    ).all()

    alert_counts = dict(
        db.execute(
            select(BackInStockSubscription.variant_id, func.count(BackInStockSubscription.subscription_id))
            .where(
                BackInStockSubscription.store_id == store_id,
                BackInStockSubscription.status == "ACTIVE",
            )
            .group_by(BackInStockSubscription.variant_id)
        ).all()
    )

    out: list[AdminProductOut] = []
    for p in products:
        out.append(
            AdminProductOut(
                product_id=p.product_id,
                store_id=p.store_id,
                name=p.name,
                brand=p.brand,
                category=p.category,
                colour=p.colour,
                price=Decimal(p.price),
                description=p.description,
                variants=[
                    AdminVariantOut(
                        variant_id=v.variant_id,
                        size=v.size,
                        stock=v.stock,
                        active_stock_alerts=int(alert_counts.get(v.variant_id, 0)),
                    )
                    for v in sorted(p.variants, key=lambda x: x.variant_id)
                ],
            )
        )
    return out


def admin_create_product_service(
    db: Session,
    *,
    store_id: int,
    payload: AdminCreateProductRequest,
) -> AdminProductOut:
    """Create a new product + size variants strictly inside `store_id`."""
    cat_map = {c.lower(): c for c in VALID_CATEGORIES}
    norm_category = cat_map.get(payload.category.strip().lower())
    if norm_category is None:
        raise ValidationError(
            f"Invalid category '{payload.category}'. Allowed categories: {', '.join(VALID_CATEGORIES)}."
        )

    seen_sizes: set[str] = set()
    for v in payload.variants:
        norm = v.size.strip().upper()
        if norm in seen_sizes:
            raise ValidationError(f"Duplicate size '{v.size}' in variants.")
        seen_sizes.add(norm)

    product = Product(
        store_id=store_id,
        name=payload.name.strip(),
        brand=payload.brand.strip(),
        category=norm_category,
        colour=payload.colour.strip(),
        price=payload.price,
        description=payload.description.strip() or f"{payload.brand.strip()} {payload.name.strip()}",
    )
    db.add(product)
    db.flush()

    variants: list[ProductVariant] = []
    for v in payload.variants:
        pv = ProductVariant(
            product_id=product.product_id,
            size=v.size.strip(),
            stock=v.stock,
        )
        db.add(pv)
        variants.append(pv)

    db.commit()
    db.refresh(product)
    return AdminProductOut(
        product_id=product.product_id,
        store_id=product.store_id,
        name=product.name,
        brand=product.brand,
        category=product.category,
        colour=product.colour,
        price=Decimal(product.price),
        description=product.description,
        variants=[
            AdminVariantOut(variant_id=v.variant_id, size=v.size, stock=v.stock, active_stock_alerts=0)
            for v in variants
        ],
    )


def admin_update_variant_stock_service(
    db: Session,
    *,
    store_id: int,
    product_id: int,
    variant_id: int,
    new_stock: int,
) -> AdminUpdateStockResult:
    """
    Update a variant's stock strictly inside `store_id`.
    When stock transitions from `0` to `>0`, automatically notifies all ACTIVE
    back-in-stock subscribers for that `(store_id, variant_id)`.
    """
    if new_stock < 0:
        raise ValidationError("Stock cannot be negative.")

    product = db.scalar(
        select(Product)
        .options(selectinload(Product.variants))
        .where(Product.product_id == product_id, Product.store_id == store_id)
    )
    if product is None:
        raise NotFoundError(f"Product #{product_id} was not found in your store.")

    variant = next((v for v in product.variants if v.variant_id == variant_id), None)
    if variant is None:
        raise NotFoundError(f"Variant #{variant_id} was not found on product #{product_id}.")

    previous_stock = variant.stock
    variant.stock = new_stock
    db.commit()
    db.refresh(variant)

    triggered, sent, failed = (0, 0, 0)
    if previous_stock == 0 and new_stock > 0:
        triggered, sent, failed = _notify_back_in_stock_subscribers(
            db,
            store_id=store_id,
            product=product,
            variant=variant,
        )

    return AdminUpdateStockResult(
        product_id=product.product_id,
        variant_id=variant.variant_id,
        size=variant.size,
        previous_stock=previous_stock,
        new_stock=variant.stock,
        notifications_triggered=triggered,
        notifications_sent=sent,
        notifications_failed=failed,
    )


def list_admin_stock_alerts_service(db: Session, *, store_id: int) -> list[BackInStockSubscriptionOut]:
    rows = db.scalars(
        select(BackInStockSubscription)
        .where(BackInStockSubscription.store_id == store_id)
        .order_by(BackInStockSubscription.created_at.desc(), BackInStockSubscription.subscription_id.desc())
        .limit(100)
    ).all()
    return [BackInStockSubscriptionOut.model_validate(r) for r in rows]
