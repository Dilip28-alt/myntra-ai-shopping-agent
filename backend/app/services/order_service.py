"""
Order checkout, confirmation, tracking, and return services.

Key Architectural Guarantees (Explained for Project Review):
1. Explicit Backend-Verified Order Confirmation:
   - `initiate_checkout_service()` snapshots the customer's cart into `pending_checkouts`
     with `status='PENDING'` and `customer_confirmed_at=NULL`.
   - `confirm_checkout_service()` is ONLY triggered by an explicit authenticated customer
     action, marking `status='CONFIRMED'` and recording `customer_confirmed_at`.
   - `place_order_service()` checks PostgreSQL for an unexpired, cart-matching `CONFIRMED`
     record. Calling `place_order` directly without prior backend confirmation ALWAYS fails
     — even if an AI attempts to pass a fake confirmation flag.

2. Concurrency-Safe Stock Deduction (No Overselling / No Negative Stock):
   - Inside one PostgreSQL transaction, `place_order_service()` sorts cart items by
     `(product_id, size)` (prevents deadlocks) and locks each `product_variants` row
     using `SELECT ... FOR UPDATE`.
   - If two customers try to buy the last remaining unit simultaneously, PostgreSQL
     serializes them: Customer A succeeds (`stock: 1 -> 0`), Customer B sees `stock == 0`
     and fails cleanly with `InsufficientStockError`.

3. Strict Ownership & 15-Day Return Policy:
   - `track_order_service()` and `start_return_service()` verify `order.customer_id == customer_id`.
   - `start_return_service()` enforces: delivered status, <= 15 days since `delivered_at`,
     and no existing return request (also backed by `UNIQUE(order_id)` in PostgreSQL).
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

logger = logging.getLogger(__name__)

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import Order, OrderItem, PendingCheckout, ReturnRequest
from backend.app.repositories.cart_repo import clear_cart_items, get_cart_by_customer, touch_cart_updated_at
from backend.app.repositories.order_repo import (
    get_customer_by_id,
    get_order_by_id,
    get_orders_by_customer,
    get_pending_checkout_by_customer,
    get_return_by_order_id,
)
from backend.app.repositories.product_repo import (
    atomic_deduct_variant_stock,
    atomic_restore_variant_stock,
    get_variant,
    get_variant_for_update,
)
from backend.app.schemas.shopping import (
    CartOut,
    CheckoutCancelledOut,
    CheckoutSummaryOut,
    MyOrdersOut,
    OrderItemOut,
    OrderOut,
    OrderTrackingOut,
    ReturnEligibilityOut,
    ReturnOut,
    TrackingStepOut,
)
from backend.app.services.cart_service import view_cart_service
from backend.app.utils.exceptions import (
    AccessDeniedError,
    EmptyCartError,
    InsufficientStockError,
    NotFoundError,
    OrderConfirmationRequiredError,
    ReturnNotEligibleError,
    ValidationError,
)

CHECKOUT_EXPIRY_MINUTES = 15
RETURN_WINDOW_DAYS = 15


def _compute_cart_snapshot_hash(cart_out: CartOut) -> str:
    """
    Create a deterministic SHA-256 fingerprint of the cart contents and official DB prices.
    If the cart changes between confirmation and order placement, the hash mismatches
    and the customer is asked to re-confirm.
    """
    canonical = [
        {
            "product_id": item.product_id,
            "size": item.size,
            "quantity": item.quantity,
            "unit_price": str(item.unit_price),
        }
        for item in sorted(cart_out.items, key=lambda i: (i.product_id, i.size))
    ]
    payload = json.dumps(canonical, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _serialize_order(order: Order) -> OrderOut:
    items_out = [
        OrderItemOut(
            order_item_id=oi.order_item_id,
            product_id=oi.product_id,
            product_name=oi.product.name if oi.product else f"Product #{oi.product_id}",
            brand=oi.product.brand if oi.product else "Unknown",
            colour=oi.product.colour if oi.product else "Unknown",
            size=oi.size,
            quantity=oi.quantity,
            price=Decimal(oi.price),
            line_total=Decimal(oi.price) * oi.quantity,
        )
        for oi in order.items
    ]

    return_out = None
    if order.return_request is not None:
        return_out = ReturnOut(
            return_id=order.return_request.return_id,
            order_id=order.return_request.order_id,
            reason=order.return_request.reason,
            status=order.return_request.status,
            created_at=order.return_request.created_at,
        )

    return OrderOut(
        order_id=order.order_id,
        customer_id=order.customer_id,
        status=order.status,
        total=Decimal(order.total),
        delivery_address=order.delivery_address,
        created_at=order.created_at,
        delivered_at=order.delivered_at,
        items=items_out,
        return_request=return_out,
    )


def initiate_checkout_service(db: Session, customer_id: int) -> CheckoutSummaryOut:
    """
    Step 1 of Checkout: Validate cart & stock, create a PENDING checkout state,
    and return an order summary awaiting explicit customer confirmation.
    """
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    cart_out = view_cart_service(db, customer_id)
    if not cart_out.items:
        raise EmptyCartError("Your shopping cart is empty. Add products before checking out.")

    # Pre-check live stock before creating the pending checkout
    for item in cart_out.items:
        variant = get_variant(db, item.product_id, item.size)
        if variant is None or variant.stock < item.quantity:
            available = variant.stock if variant else 0
            raise InsufficientStockError(
                f"Only {available} unit(s) available for '{item.name}' (size {item.size}), "
                f"but your cart has {item.quantity}."
            )

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=CHECKOUT_EXPIRY_MINUTES)
    snapshot_hash = _compute_cart_snapshot_hash(cart_out)
    token = secrets.token_urlsafe(24)

    pending = get_pending_checkout_by_customer(db, customer_id, for_update=True)
    if pending is None:
        pending = PendingCheckout(
            store_id=customer.store_id,
            customer_id=customer_id,
            confirmation_token=token,
            cart_snapshot_hash=snapshot_hash,
            expected_total=cart_out.total,
            status="PENDING",
            customer_confirmed_at=None,
            created_at=now,
            expires_at=expires_at,
        )
        db.add(pending)
    else:
        pending.confirmation_token = token
        pending.cart_snapshot_hash = snapshot_hash
        pending.expected_total = cart_out.total
        pending.status = "PENDING"
        pending.customer_confirmed_at = None
        pending.created_at = now
        pending.expires_at = expires_at

    db.commit()
    db.refresh(pending)

    return CheckoutSummaryOut(
        checkout_id=pending.checkout_id,
        confirmation_token=pending.confirmation_token,
        status=pending.status,
        customer_id=customer_id,
        delivery_address=customer.delivery_address,
        expected_total=Decimal(pending.expected_total),
        expires_at=pending.expires_at,
        customer_confirmed_at=pending.customer_confirmed_at,
        items=cart_out.items,
        message=(
            f"Order summary ready for ₹{pending.expected_total:.2f}. "
            "Please explicitly confirm this checkout before your order is placed."
        ),
    )


def get_pending_checkout_service(db: Session, customer_id: int) -> CheckoutSummaryOut | None:
    """Inspect the authenticated customer's active pending/confirmed checkout, if any."""
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    pending = get_pending_checkout_by_customer(db, customer_id)
    if pending is None or pending.status not in ("PENDING", "CONFIRMED"):
        return None

    now = datetime.now(timezone.utc)
    if now > pending.expires_at:
        pending.status = "EXPIRED"
        db.commit()
        return None

    cart_out = view_cart_service(db, customer_id)
    return CheckoutSummaryOut(
        checkout_id=pending.checkout_id,
        confirmation_token=pending.confirmation_token,
        status=pending.status,
        customer_id=customer_id,
        delivery_address=customer.delivery_address,
        expected_total=Decimal(pending.expected_total),
        expires_at=pending.expires_at,
        customer_confirmed_at=pending.customer_confirmed_at,
        items=cart_out.items,
        message="Active checkout state retrieved.",
    )


def confirm_checkout_service(
    db: Session,
    *,
    customer_id: int,
    confirmation_token: str,
) -> CheckoutSummaryOut:
    """
    Step 2 of Checkout: Authenticated customer explicitly approves the pending checkout.

    This action MUST come from the authenticated customer (UI confirmation button or
    backend-verified customer approval message), never from an unverified AI flag.
    """
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    pending = get_pending_checkout_by_customer(db, customer_id, for_update=True)
    if pending is None or pending.status != "PENDING":
        raise OrderConfirmationRequiredError(
            "No pending checkout found to confirm. Please review your order summary first."
        )

    now = datetime.now(timezone.utc)
    if now > pending.expires_at:
        pending.status = "EXPIRED"
        db.commit()
        raise OrderConfirmationRequiredError(
            "Your checkout confirmation has expired. Please start checkout again."
        )

    if not secrets.compare_digest(pending.confirmation_token, confirmation_token.strip()):
        raise AccessDeniedError("Invalid checkout confirmation token.")

    cart_out = view_cart_service(db, customer_id)
    if not cart_out.items:
        pending.status = "CANCELLED"
        db.commit()
        raise EmptyCartError("Your cart is empty. Cannot confirm checkout.")

    current_hash = _compute_cart_snapshot_hash(cart_out)
    if current_hash != pending.cart_snapshot_hash:
        pending.status = "CANCELLED"
        db.commit()
        raise OrderConfirmationRequiredError(
            "Your cart changed since checkout started. Please review the updated summary and confirm again."
        )

    pending.status = "CONFIRMED"
    pending.customer_confirmed_at = now
    db.commit()
    db.refresh(pending)

    return CheckoutSummaryOut(
        checkout_id=pending.checkout_id,
        confirmation_token=pending.confirmation_token,
        status=pending.status,
        customer_id=customer_id,
        delivery_address=customer.delivery_address,
        expected_total=Decimal(pending.expected_total),
        expires_at=pending.expires_at,
        customer_confirmed_at=pending.customer_confirmed_at,
        items=cart_out.items,
        message="Checkout confirmed by customer. Ready to place order.",
    )


def place_order_service(db: Session, customer_id: int) -> OrderOut:
    """
    Step 3 of Checkout: Atomically validate confirmation, lock stock rows,
    deduct inventory, create order + order_items, and clear the cart.

    Refuses execution unless the backend `pending_checkouts` table confirms that
    the authenticated customer explicitly approved this exact cart snapshot.
    """
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    try:
        # 1. Verify backend confirmation state under row lock
        pending = get_pending_checkout_by_customer(db, customer_id, for_update=True)
        now = datetime.now(timezone.utc)

        if (
            pending is None
            or pending.status != "CONFIRMED"
            or pending.customer_confirmed_at is None
        ):
            raise OrderConfirmationRequiredError(
                "Explicit customer confirmation is required before placing an order. "
                "Please review your order summary and confirm your purchase first."
            )

        if now > pending.expires_at:
            pending.status = "EXPIRED"
            db.commit()
            raise OrderConfirmationRequiredError(
                "Your order confirmation expired. Please review your cart and confirm again."
            )

        # 2. Load cart & verify it still matches the confirmed snapshot
        cart = get_cart_by_customer(db, customer_id)
        if cart is None or not cart.items:
            raise EmptyCartError("Your shopping cart is empty.")

        cart_out = view_cart_service(db, customer_id)
        current_hash = _compute_cart_snapshot_hash(cart_out)
        if current_hash != pending.cart_snapshot_hash:
            pending.status = "CANCELLED"
            db.commit()
            raise OrderConfirmationRequiredError(
                "Cart contents changed after confirmation. Please re-confirm your order."
            )

        # 3. Lock all needed product_variants rows in deterministic order to avoid deadlocks
        sorted_items = sorted(cart.items, key=lambda ci: (ci.product_id, ci.size.lower()))
        locked_variants = []
        for item in sorted_items:
            variant = get_variant_for_update(db, item.product_id, item.size)
            if variant is None:
                raise NotFoundError(
                    f"Product {item.product_id} (size {item.size}) is no longer available."
                )
            if variant.stock < item.quantity:
                raise InsufficientStockError(
                    f"Sorry, '{item.product.name}' (size {variant.size}) only has "
                    f"{variant.stock} unit(s) left in stock (requested: {item.quantity})."
                )
            locked_variants.append((item, variant))

        # 4. Atomically deduct stock inside PostgreSQL (WHERE stock >= quantity)
        #    and calculate official order total strictly from DB prices
        official_total = Decimal("0.00")
        for item, variant in locked_variants:
            new_stock = atomic_deduct_variant_stock(db, variant.variant_id, item.quantity)
            if new_stock is None or new_stock < 0:
                raise InsufficientStockError(
                    f"Sorry, '{item.product.name}' (size {variant.size}) does not have "
                    f"enough stock left to fulfill quantity {item.quantity}."
                )
            official_total += Decimal(item.product.price) * item.quantity

        # 5. Create Order & OrderItems
        order = Order(
            store_id=customer.store_id,
            customer_id=customer_id,
            status="CONFIRMED",
            total=official_total,
            delivery_address=customer.delivery_address,
            created_at=now,
            delivered_at=None,
        )
        db.add(order)
        db.flush()  # Populate order.order_id

        for item, variant in locked_variants:
            db.add(
                OrderItem(
                    order_id=order.order_id,
                    product_id=item.product_id,
                    size=variant.size,
                    quantity=item.quantity,
                    price=Decimal(item.product.price),
                )
            )

        # 6. Clear cart & mark pending checkout completed
        clear_cart_items(db, cart.cart_id)
        touch_cart_updated_at(cart)
        pending.status = "COMPLETED"

        db.commit()
    except Exception:
        db.rollback()
        raise

    created_order = get_order_by_id(db, order.order_id)
    assert created_order is not None

    # Phase 3: Send order confirmation strictly AFTER commit with failure isolation.
    # An email provider outage must NEVER fail or roll back an already-placed order!
    try:
        from backend.app.services.email_service import send_order_confirmation_email

        send_order_confirmation_email(db, created_order, customer)
    except Exception:
        logger.exception(
            "Order #%s committed successfully, but sending confirmation email failed.",
            created_order.order_id,
        )
        db.rollback()

    return _serialize_order(created_order)


def track_order_service(db: Session, *, customer_id: int, order_id: int) -> OrderOut:
    """Return full order status ONLY if the order belongs to the authenticated customer."""
    if order_id <= 0:
        raise ValidationError("order_id must be a positive integer.")

    order = get_order_by_id(db, order_id)
    if order is None:
        raise NotFoundError(f"Order #{order_id} was not found.")

    if order.customer_id != customer_id:
        raise AccessDeniedError("You do not have permission to access this order.")

    return _serialize_order(order)


def get_my_orders_service(db: Session, customer_id: int) -> MyOrdersOut:
    """Return only the authenticated customer's orders."""
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    orders = get_orders_by_customer(db, customer_id)
    return MyOrdersOut(
        customer_id=customer_id,
        total_orders=len(orders),
        orders=[_serialize_order(o) for o in orders],
    )


def start_return_service(
    db: Session,
    *,
    customer_id: int,
    order_id: int,
    reason: str,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> ReturnOut:
    """
    Create a return request after enforcing ALL business rules:
    1. Order belongs to the authenticated customer.
    2. No duplicate return request exists for this order.
    3. Order has been delivered (`status == 'DELIVERED'` and `delivered_at` is set).
    4. Delivery date is within 15 days.
    """
    if order_id <= 0:
        raise ValidationError("order_id must be a positive integer.")

    clean_reason = reason.strip() if reason else ""
    if len(clean_reason) < 5:
        raise ValidationError("Please provide a return reason of at least 5 characters.")

    order = get_order_by_id(db, order_id)
    if order is None:
        raise NotFoundError(f"Order #{order_id} was not found.")

    # Rule 1: Ownership check
    if order.customer_id != customer_id:
        raise AccessDeniedError("You do not have permission to request a return for this order.")

    # Rule 2: No duplicate return request
    existing_return = get_return_by_order_id(db, order_id)
    if existing_return is not None:
        raise ReturnNotEligibleError(
            f"A return request (#{existing_return.return_id}) already exists for Order #{order_id}."
        )

    # Rule 3: Order must have been delivered
    if order.status != "DELIVERED" or order.delivered_at is None:
        raise ReturnNotEligibleError(
            f"Order #{order_id} cannot be returned because its current status is '{order.status}'. "
            "Only delivered orders are eligible for returns."
        )

    # Rule 4: Delivery date must be within 15 days
    now = datetime.now(timezone.utc)
    delivered_at = order.delivered_at
    if delivered_at.tzinfo is None:
        delivered_at = delivered_at.replace(tzinfo=timezone.utc)

    days_since_delivery = (now - delivered_at).total_seconds() / 86400.0
    if days_since_delivery > RETURN_WINDOW_DAYS:
        raise ReturnNotEligibleError(
            f"Order #{order_id} was delivered {int(days_since_delivery)} days ago, "
            f"which exceeds the {RETURN_WINDOW_DAYS}-day return window."
        )

    ret = ReturnRequest(
        store_id=order.store_id,
        order_id=order.order_id,
        reason=clean_reason,
        status="REQUESTED",
    )
    db.add(ret)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ReturnNotEligibleError(
            f"A return request already exists for Order #{order_id}."
        ) from exc

    db.refresh(ret)

    # Phase 3: Send return confirmation email strictly AFTER commit with failure isolation
    customer = get_customer_by_id(db, customer_id)
    if customer is not None:
        try:
            from backend.app.services.email_service import send_return_confirmation_email

            send_return_confirmation_email(
                db,
                order=order,
                customer=customer,
                ret=ret,
                in_reply_to=in_reply_to,
                references=references,
            )
        except Exception:
            logger.exception(
                "Return #%s committed successfully, but sending confirmation email failed.",
                ret.return_id,
            )
            db.rollback()

    return ReturnOut(
        return_id=ret.return_id,
        order_id=ret.order_id,
        reason=ret.reason,
        status=ret.status,
        created_at=ret.created_at,
    )


def cancel_pending_checkout_service(db: Session, customer_id: int) -> CheckoutCancelledOut:
    """Explicitly cancel an active pending/confirmed checkout for the authenticated customer."""
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    pending = get_pending_checkout_by_customer(db, customer_id, for_update=True)
    if pending is None or pending.status not in ("PENDING", "CONFIRMED"):
        return CheckoutCancelledOut(
            cancelled=False,
            message="There is no active pending checkout to cancel.",
        )

    pending.status = "CANCELLED"
    pending.customer_confirmed_at = None
    db.commit()
    return CheckoutCancelledOut(
        cancelled=True,
        message="Your pending checkout has been cancelled. Your cart items are still saved.",
    )


def cancel_order_service(db: Session, *, customer_id: int, order_id: int) -> OrderOut:
    """
    Cancel an order owned by the authenticated customer and atomically restore stock.

    Business rules:
    - Order must belong to the authenticated customer.
    - Only orders in `PLACED` or `CONFIRMED` status can be cancelled.
    - Shipped, delivered, returned, or already cancelled orders cannot be cancelled.
    - Restores `product_variants.stock` atomically inside the same DB transaction.
    """
    if order_id <= 0:
        raise ValidationError("order_id must be a positive integer.")

    order = get_order_by_id(db, order_id)
    if order is None:
        raise NotFoundError(f"Order #{order_id} was not found.")
    if order.customer_id != customer_id:
        raise AccessDeniedError("You do not have permission to cancel this order.")

    if order.status not in ("PLACED", "CONFIRMED"):
        raise ValidationError(
            f"Order #{order_id} cannot be cancelled because its status is '{order.status}'. "
            "Only PLACED or CONFIRMED orders can be cancelled before shipping."
        )

    try:
        sorted_items = sorted(order.items, key=lambda oi: (oi.product_id, oi.size.lower()))
        for item in sorted_items:
            variant = get_variant_for_update(db, item.product_id, item.size)
            if variant is not None:
                atomic_restore_variant_stock(db, variant.variant_id, item.quantity)

        order.status = "CANCELLED"
        db.commit()
    except Exception:
        db.rollback()
        raise

    refreshed = get_order_by_id(db, order.order_id)
    assert refreshed is not None

    # Phase 4: Send automated Order Cancellation email strictly AFTER commit
    customer = get_customer_by_id(db, customer_id)
    if customer is not None:
        try:
            from backend.app.services.email_service import send_order_cancelled_email

            send_order_cancelled_email(db, order=refreshed, customer=customer)
        except Exception:
            logger.exception(
                "Order #%s cancelled successfully, but cancellation email failed.",
                refreshed.order_id,
            )
            db.rollback()

    return _serialize_order(refreshed)


def evaluate_return_eligibility(order: Order) -> ReturnEligibilityOut:
    """
    Compute exact return eligibility details for an order without mutating state.
    Shared by both `check_return_eligibility_service` and `get_order_tracking_service`.
    """
    existing_return_out = None
    if order.return_request is not None:
        existing_return_out = ReturnOut(
            return_id=order.return_request.return_id,
            order_id=order.return_request.order_id,
            reason=order.return_request.reason,
            status=order.return_request.status,
            created_at=order.return_request.created_at,
        )
        return ReturnEligibilityOut(
            order_id=order.order_id,
            eligible=False,
            reason=(
                f"A return request (#{order.return_request.return_id}, status: "
                f"{order.return_request.status}) already exists for this order."
            ),
            return_window_days=RETURN_WINDOW_DAYS,
            existing_return=existing_return_out,
        )

    if order.status != "DELIVERED" or order.delivered_at is None:
        return ReturnEligibilityOut(
            order_id=order.order_id,
            eligible=False,
            reason=(
                f"Order status is '{order.status}'. Only delivered orders are eligible for returns."
            ),
            return_window_days=RETURN_WINDOW_DAYS,
        )

    now = datetime.now(timezone.utc)
    delivered_at = order.delivered_at
    if delivered_at.tzinfo is None:
        delivered_at = delivered_at.replace(tzinfo=timezone.utc)

    elapsed_days = (now - delivered_at).total_seconds() / 86400.0
    days_since = max(0, int(elapsed_days))

    if elapsed_days > RETURN_WINDOW_DAYS:
        return ReturnEligibilityOut(
            order_id=order.order_id,
            eligible=False,
            reason=(
                f"Delivered {days_since} day(s) ago, which exceeds the "
                f"{RETURN_WINDOW_DAYS}-day return policy window."
            ),
            return_window_days=RETURN_WINDOW_DAYS,
            days_since_delivery=days_since,
            days_remaining=0,
        )

    remaining = max(0, RETURN_WINDOW_DAYS - days_since)
    return ReturnEligibilityOut(
        order_id=order.order_id,
        eligible=True,
        reason=(
            f"Eligible for return — delivered {days_since} day(s) ago "
            f"({remaining} day(s) remaining in the {RETURN_WINDOW_DAYS}-day return window)."
        ),
        return_window_days=RETURN_WINDOW_DAYS,
        days_since_delivery=days_since,
        days_remaining=remaining,
    )


def check_return_eligibility_service(
    db: Session,
    *,
    customer_id: int,
    order_id: int,
) -> ReturnEligibilityOut:
    """Return exact return eligibility details ONLY if the order belongs to the customer."""
    if order_id <= 0:
        raise ValidationError("order_id must be a positive integer.")

    order = get_order_by_id(db, order_id)
    if order is None:
        raise NotFoundError(f"Order #{order_id} was not found.")
    if order.customer_id != customer_id:
        raise AccessDeniedError("You do not have permission to view this order.")

    return evaluate_return_eligibility(order)


def _build_order_timeline(status: str) -> list[TrackingStepOut]:
    """Build a visual step-by-step order lifecycle timeline for UI & AI responses."""
    standard_steps = [
        ("PLACED", "Order Placed"),
        ("CONFIRMED", "Order Confirmed"),
        ("SHIPPED", "Shipped"),
        ("DELIVERED", "Delivered"),
    ]

    if status == "CANCELLED":
        return [
            TrackingStepOut(step="PLACED", label="Order Placed", completed=True, current=False),
            TrackingStepOut(step="CANCELLED", label="Order Cancelled", completed=True, current=True),
        ]

    if status == "RETURNED":
        return [
            TrackingStepOut(step=code, label=label, completed=True, current=False)
            for code, label in standard_steps
        ] + [
            TrackingStepOut(step="RETURNED", label="Returned", completed=True, current=True)
        ]

    order_rank = {"PLACED": 0, "CONFIRMED": 1, "SHIPPED": 2, "DELIVERED": 3}
    current_idx = order_rank.get(status, 0)
    return [
        TrackingStepOut(
            step=code,
            label=label,
            completed=idx <= current_idx,
            current=idx == current_idx,
        )
        for idx, (code, label) in enumerate(standard_steps)
    ]


def get_order_tracking_service(
    db: Session,
    *,
    customer_id: int,
    order_id: int,
) -> OrderTrackingOut:
    """Return full order tracking timeline, cancellation status, and return eligibility."""
    if order_id <= 0:
        raise ValidationError("order_id must be a positive integer.")

    order = get_order_by_id(db, order_id)
    if order is None:
        raise NotFoundError(f"Order #{order_id} was not found.")
    if order.customer_id != customer_id:
        raise AccessDeniedError("You do not have permission to access this order.")

    serialized = _serialize_order(order)
    estimated_delivery = None
    if order.status in ("PLACED", "CONFIRMED", "SHIPPED"):
        estimated_delivery = order.created_at + timedelta(days=4)

    return OrderTrackingOut(
        order_id=serialized.order_id,
        customer_id=serialized.customer_id,
        status=serialized.status,
        total=serialized.total,
        delivery_address=serialized.delivery_address,
        created_at=serialized.created_at,
        delivered_at=serialized.delivered_at,
        estimated_delivery=estimated_delivery,
        can_cancel=order.status in ("PLACED", "CONFIRMED"),
        timeline=_build_order_timeline(order.status),
        return_eligibility=evaluate_return_eligibility(order),
        items=serialized.items,
        return_request=serialized.return_request,
    )
