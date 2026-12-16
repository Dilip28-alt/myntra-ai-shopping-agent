"""
Shopping cart service.

Security & Integrity Guarantees:
- Every cart operation uses `customer_id` from the authenticated backend context.
- Prices are ALWAYS read from PostgreSQL `products.price` (never from request payloads).
- Stock is ALWAYS validated against live `product_variants.stock`.
- Modifying a cart automatically cancels any stale `PendingCheckout` so the customer
  must review and explicitly confirm the updated cart before placing an order.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from backend.app.models import Cart, CartItem
from backend.app.repositories.cart_repo import (
    clear_cart_items,
    get_cart_by_customer,
    get_cart_item,
    get_or_create_cart,
    touch_cart_updated_at,
)
from backend.app.repositories.order_repo import (
    get_customer_by_id,
    get_pending_checkout_by_customer,
)
from backend.app.repositories.product_repo import get_product_by_id, get_variant
from backend.app.schemas.shopping import (
    CartItemOut,
    CartOut,
    CartStockValidationOut,
    StockValidationIssue,
)
from backend.app.utils.exceptions import (
    AccessDeniedError,
    InsufficientStockError,
    NotFoundError,
    ValidationError,
)


def _invalidate_pending_checkout(db: Session, customer_id: int) -> None:
    """Cancel any existing pending/confirmed checkout when cart contents change."""
    pending = get_pending_checkout_by_customer(db, customer_id)
    if pending is not None and pending.status in ("PENDING", "CONFIRMED"):
        pending.status = "CANCELLED"
        pending.customer_confirmed_at = None


def _build_cart_out(customer_id: int, cart: Cart | None) -> CartOut:
    """Build a CartOut response calculating totals strictly from database prices."""
    if cart is None or not cart.items:
        return CartOut(
            cart_id=cart.cart_id if cart else None,
            customer_id=customer_id,
            item_count=0,
            total_quantity=0,
            total=Decimal("0.00"),
            items=[],
        )

    cart_items_out: list[CartItemOut] = []
    grand_total = Decimal("0.00")
    total_qty = 0

    for item in sorted(cart.items, key=lambda ci: ci.cart_item_id):
        product = item.product
        variant_stock = 0
        for variant in product.variants:
            if variant.size.lower() == item.size.lower():
                variant_stock = variant.stock
                break

        unit_price = Decimal(product.price)
        line_total = unit_price * item.quantity
        grand_total += line_total
        total_qty += item.quantity

        cart_items_out.append(
            CartItemOut(
                cart_item_id=item.cart_item_id,
                product_id=product.product_id,
                name=product.name,
                brand=product.brand,
                colour=product.colour,
                size=item.size,
                quantity=item.quantity,
                unit_price=unit_price,
                line_total=line_total,
                available_stock=variant_stock,
                image_url=product.image_url,
            )
        )

    return CartOut(
        cart_id=cart.cart_id,
        customer_id=customer_id,
        item_count=len(cart_items_out),
        total_quantity=total_qty,
        total=grand_total,
        items=cart_items_out,
    )


def view_cart_service(db: Session, customer_id: int) -> CartOut:
    """Return the authenticated customer's cart calculated from database prices."""
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    cart = get_cart_by_customer(db, customer_id)
    return _build_cart_out(customer_id, cart)


def add_to_cart_service(
    db: Session,
    *,
    customer_id: int,
    product_id: int,
    size: str,
    quantity: int = 1,
) -> CartOut:
    """Add a product + size to the authenticated customer's cart after validating stock."""
    if quantity <= 0:
        raise ValidationError("Quantity must be at least 1.")
    if quantity > 10:
        raise ValidationError("You can add at most 10 units of an item at a time.")
    if not size or not size.strip():
        raise ValidationError("Size is required to add an item to your cart.")

    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    product = get_product_by_id(db, product_id, store_id=customer.store_id)
    if product is None:
        raise NotFoundError(f"Product {product_id} was not found.")

    variant = get_variant(db, product_id, size)
    if variant is None:
        available = [v.size for v in product.variants if v.stock > 0]
        raise NotFoundError(
            f"Size '{size}' is not available for '{product.name}'. "
            f"Available in-stock sizes: {', '.join(available) if available else 'None'}."
        )

    cart = get_or_create_cart(db, customer_id, store_id=customer.store_id)
    existing_item = get_cart_item(db, cart.cart_id, product_id, variant.size)
    new_quantity = quantity + (existing_item.quantity if existing_item else 0)

    if new_quantity > variant.stock:
        raise InsufficientStockError(
            f"Only {variant.stock} unit(s) of '{product.name}' (size {variant.size}) "
            f"are currently in stock (requested total: {new_quantity})."
        )

    if existing_item is not None:
        existing_item.quantity = new_quantity
    else:
        db.add(
            CartItem(
                cart_id=cart.cart_id,
                product_id=product_id,
                size=variant.size,  # Canonical size casing from DB
                quantity=quantity,
            )
        )

    touch_cart_updated_at(cart)
    _invalidate_pending_checkout(db, customer_id)
    db.commit()

    refreshed_cart = get_cart_by_customer(db, customer_id)
    return _build_cart_out(customer_id, refreshed_cart)


def remove_from_cart_service(db: Session, *, customer_id: int, cart_item_id: int) -> CartOut:
    """Remove a specific cart item after verifying it belongs to the authenticated customer."""
    cart = get_cart_by_customer(db, customer_id)
    if cart is None:
        raise NotFoundError("Your cart is currently empty.")

    target = next((item for item in cart.items if item.cart_item_id == cart_item_id), None)
    if target is None:
        # Check if it belongs to someone else vs missing
        other_item = db.get(CartItem, cart_item_id)
        if other_item is not None:
            raise AccessDeniedError("You do not have permission to modify this cart item.")
        raise NotFoundError(f"Cart item {cart_item_id} was not found.")

    db.delete(target)
    touch_cart_updated_at(cart)
    _invalidate_pending_checkout(db, customer_id)
    db.commit()

    refreshed_cart = get_cart_by_customer(db, customer_id)
    return _build_cart_out(customer_id, refreshed_cart)


def update_cart_item_quantity_service(
    db: Session,
    *,
    customer_id: int,
    cart_item_id: int,
    quantity: int,
) -> CartOut:
    """
    Update quantity for an existing cart item owned by the authenticated customer.

    Validates:
    - Quantity is between 1 and 10.
    - Cart item belongs to the authenticated customer.
    - New quantity does not exceed live PostgreSQL `product_variants.stock`.
    - Invalidates any stale `PendingCheckout` since cart contents changed.
    """
    if quantity <= 0:
        raise ValidationError("Quantity must be at least 1. Remove the item instead to delete it.")
    if quantity > 10:
        raise ValidationError("Maximum 10 units per item are allowed in a single order.")

    cart = get_cart_by_customer(db, customer_id)
    if cart is None:
        raise NotFoundError("Your cart is currently empty.")

    target = next((item for item in cart.items if item.cart_item_id == cart_item_id), None)
    if target is None:
        other_item = db.get(CartItem, cart_item_id)
        if other_item is not None:
            raise AccessDeniedError("You do not have permission to modify this cart item.")
        raise NotFoundError(f"Cart item {cart_item_id} was not found.")

    variant = get_variant(db, target.product_id, target.size)
    if variant is None or variant.stock < quantity:
        available = variant.stock if variant else 0
        product_name = target.product.name if target.product else f"Product #{target.product_id}"
        raise InsufficientStockError(
            f"Only {available} unit(s) of '{product_name}' (size {target.size}) "
            f"are currently in stock (requested: {quantity})."
        )

    target.quantity = quantity
    touch_cart_updated_at(cart)
    _invalidate_pending_checkout(db, customer_id)
    db.commit()

    refreshed_cart = get_cart_by_customer(db, customer_id)
    return _build_cart_out(customer_id, refreshed_cart)


def clear_cart_service(db: Session, *, customer_id: int) -> CartOut:
    """Remove all items from the authenticated customer's cart and cancel pending checkouts."""
    customer = get_customer_by_id(db, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer {customer_id} not found.")

    cart = get_cart_by_customer(db, customer_id)
    if cart is not None:
        clear_cart_items(db, cart.cart_id)
        touch_cart_updated_at(cart)
    _invalidate_pending_checkout(db, customer_id)
    db.commit()

    refreshed_cart = get_cart_by_customer(db, customer_id)
    return _build_cart_out(customer_id, refreshed_cart)


def validate_cart_stock_service(db: Session, customer_id: int) -> CartStockValidationOut:
    """
    Validate every item in the authenticated customer's cart against LIVE PostgreSQL stock.

    Useful right before checkout and in the React Shopping Bag so customers immediately
    see if another shopper bought the last piece while the item was sitting in their cart.
    """
    cart_out = view_cart_service(db, customer_id)
    issues: list[StockValidationIssue] = []

    for item in cart_out.items:
        variant = get_variant(db, item.product_id, item.size)
        live_stock = variant.stock if variant is not None else 0
        if live_stock < item.quantity:
            if live_stock == 0:
                msg = f"'{item.name}' (size {item.size}) is now out of stock."
            else:
                msg = (
                    f"Only {live_stock} unit(s) of '{item.name}' (size {item.size}) "
                    f"remain in stock (your bag has {item.quantity})."
                )
            issues.append(
                StockValidationIssue(
                    cart_item_id=item.cart_item_id,
                    product_id=item.product_id,
                    product_name=item.name,
                    size=item.size,
                    requested_quantity=item.quantity,
                    available_stock=live_stock,
                    message=msg,
                )
            )

    return CartStockValidationOut(
        customer_id=customer_id,
        is_valid=len(issues) == 0,
        item_count=len(cart_out.items),
        issues=issues,
    )
