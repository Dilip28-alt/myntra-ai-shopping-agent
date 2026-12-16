"""
SQLAlchemy ORM models for `carts` and `cart_items`.

Design notes:
- `carts.customer_id` is UNIQUE so every customer has at most one active cart.
- `cart_items` has `UNIQUE (cart_id, product_id, size)` so adding the same item
  and size again increments `quantity` rather than creating duplicate rows.
- Prices are NOT stored in `cart_items`; cart totals are always calculated live
  from `products.price` in PostgreSQL so neither the AI nor frontend can tamper
  with prices.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database import Base

if TYPE_CHECKING:
    from backend.app.models.customer import Customer
    from backend.app.models.product import Product


class Cart(Base):
    """Persistent shopping cart owned by a single customer."""

    __tablename__ = "carts"

    cart_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    customer: Mapped[Customer] = relationship(back_populates="cart")
    items: Mapped[list[CartItem]] = relationship(
        back_populates="cart",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"Cart(cart_id={self.cart_id}, customer_id={self.customer_id})"


class CartItem(Base):
    """Single product + size line inside a customer's shopping cart."""

    __tablename__ = "cart_items"

    cart_item_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cart_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("carts.cart_id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("products.product_id", ondelete="CASCADE"),
        nullable=False,
    )
    size: Mapped[str] = mapped_column(String(20), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    # Relationships
    cart: Mapped[Cart] = relationship(back_populates="items")
    product: Mapped[Product] = relationship(back_populates="cart_items")

    __table_args__ = (
        UniqueConstraint("cart_id", "product_id", "size", name="uq_cart_items_cart_product_size"),
        CheckConstraint("quantity > 0", name="ck_cart_items_quantity_positive"),
        Index("idx_cart_items_cart_id", "cart_id"),
        Index("idx_cart_items_product_id", "product_id"),
    )

    def __repr__(self) -> str:
        return (
            f"CartItem(cart_item_id={self.cart_item_id}, cart_id={self.cart_id}, "
            f"product_id={self.product_id}, size={self.size!r}, quantity={self.quantity})"
        )
