"""
PostgreSQL repository for `carts` and `cart_items`.

All queries are strictly scoped to the authenticated `customer_id`.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from backend.app.models import Cart, CartItem, Product


def get_cart_by_customer(db: Session, customer_id: int) -> Cart | None:
    """
    Fetch the customer's cart along with its items and associated products.

    `populate_existing=True` ensures freshly inserted or deleted `cart_items`
    are always reflected immediately even with `expire_on_commit=False`.
    """
    stmt = (
        select(Cart)
        .options(selectinload(Cart.items).selectinload(CartItem.product).selectinload(Product.variants))
        .where(Cart.customer_id == customer_id)
        .execution_options(populate_existing=True)
    )
    return db.scalar(stmt)


def get_or_create_cart(db: Session, customer_id: int, *, store_id: int = 1) -> Cart:
    """Return the customer's cart, creating an empty cart bound to `store_id` if none exists yet."""
    cart = get_cart_by_customer(db, customer_id)
    if cart is None:
        cart = Cart(customer_id=customer_id, store_id=store_id)
        db.add(cart)
        db.flush()
    return cart


def get_cart_item(db: Session, cart_id: int, product_id: int, size: str) -> CartItem | None:
    """Find an existing item row in a cart for a specific product and size."""
    stmt = select(CartItem).where(
        CartItem.cart_id == cart_id,
        CartItem.product_id == product_id,
        func.lower(CartItem.size) == size.strip().lower(),
    )
    return db.scalar(stmt)


def touch_cart_updated_at(cart: Cart) -> None:
    """Update the cart's `updated_at` timestamp."""
    cart.updated_at = datetime.now(timezone.utc)


def clear_cart_items(db: Session, cart_id: int) -> None:
    """Delete all line items from a cart (called atomically after placing an order)."""
    db.execute(delete(CartItem).where(CartItem.cart_id == cart_id))
