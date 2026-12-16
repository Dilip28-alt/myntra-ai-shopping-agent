"""
SQLAlchemy ORM models for `orders`, `order_items`, and `returns`.

Design notes:
- `order_items.price` captures the exact unit price at checkout time so future
  catalog price changes never alter historical invoices.
- `orders.delivered_at` records delivery completion time, which Day 2 uses to
  enforce the 15-day return policy.
- `returns.order_id` is UNIQUE so the database itself guarantees no duplicate
  return request can ever be created for the same order.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database import Base

if TYPE_CHECKING:
    from backend.app.models.customer import Customer
    from backend.app.models.product import Product

VALID_ORDER_STATUSES = (
    "PLACED",
    "CONFIRMED",
    "SHIPPED",
    "DELIVERED",
    "CANCELLED",
    "RETURNED",
)

VALID_RETURN_STATUSES = (
    "REQUESTED",
    "APPROVED",
    "PICKED_UP",
    "REFUNDED",
    "REJECTED",
)


class Order(Base):
    """Customer order header storing status, total, address, and timestamps."""

    __tablename__ = "orders"

    order_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.customer_id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="PLACED")
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    delivery_address: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Relationships
    customer: Mapped[Customer] = relationship(back_populates="orders")
    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
    )
    return_request: Mapped[ReturnRequest | None] = relationship(
        back_populates="order",
        uselist=False,
    )

    __table_args__ = (
        CheckConstraint("total >= 0", name="ck_orders_total_non_negative"),
        CheckConstraint(
            "status IN ('PLACED', 'CONFIRMED', 'SHIPPED', 'DELIVERED', 'CANCELLED', 'RETURNED')",
            name="ck_orders_valid_status",
        ),
        CheckConstraint(
            "delivered_at IS NULL OR delivered_at >= created_at",
            name="ck_orders_delivered_after_created",
        ),
        Index("idx_orders_customer_id", "customer_id"),
        Index("idx_orders_status", "status"),
        Index("idx_orders_created_at", "created_at"),
    )

    def __repr__(self) -> str:
        return (
            f"Order(order_id={self.order_id}, customer_id={self.customer_id}, "
            f"status={self.status!r}, total={self.total})"
        )


class OrderItem(Base):
    """Individual item line purchased within an order."""

    __tablename__ = "order_items"

    order_item_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.order_id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("products.product_id", ondelete="RESTRICT"),
        nullable=False,
    )
    size: Mapped[str] = mapped_column(String(20), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)

    # Relationships
    order: Mapped[Order] = relationship(back_populates="items")
    product: Mapped[Product] = relationship(back_populates="order_items")

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        CheckConstraint("price > 0", name="ck_order_items_price_positive"),
        Index("idx_order_items_order_id", "order_id"),
        Index("idx_order_items_product_id", "product_id"),
    )

    def __repr__(self) -> str:
        return (
            f"OrderItem(order_item_id={self.order_item_id}, order_id={self.order_id}, "
            f"product_id={self.product_id}, size={self.size!r}, qty={self.quantity})"
        )


class ReturnRequest(Base):
    """Return request associated with a delivered order (`returns` table)."""

    __tablename__ = "returns"

    return_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.order_id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="REQUESTED")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    # Relationships
    order: Mapped[Order] = relationship(back_populates="return_request")

    __table_args__ = (
        CheckConstraint(
            "status IN ('REQUESTED', 'APPROVED', 'PICKED_UP', 'REFUNDED', 'REJECTED')",
            name="ck_returns_valid_status",
        ),
        Index("idx_returns_status", "status"),
    )

    def __repr__(self) -> str:
        return (
            f"ReturnRequest(return_id={self.return_id}, order_id={self.order_id}, "
            f"status={self.status!r})"
        )
