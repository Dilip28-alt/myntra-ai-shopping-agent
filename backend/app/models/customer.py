"""
SQLAlchemy ORM model for `customers`.

Each customer has a unique email address, a single persistent shopping cart
(1-to-1 relationship), and zero or more orders (1-to-many relationship).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database import Base

if TYPE_CHECKING:
    from backend.app.models.cart import Cart
    from backend.app.models.order import Order

VALID_USER_ROLES = ("CUSTOMER", "ADMIN")


class Customer(Base):
    """Registered Myntra user account (`CUSTOMER` or `ADMIN`)."""

    __tablename__ = "customers"

    customer_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    city: Mapped[str] = mapped_column(String(100), nullable=False, default="Bengaluru")
    delivery_address: Mapped[str] = mapped_column(Text, nullable=False, default="")
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="CUSTOMER", server_default="CUSTOMER")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    # Relationships
    cart: Mapped[Cart | None] = relationship(
        back_populates="customer",
        uselist=False,
        cascade="all, delete-orphan",
    )
    orders: Mapped[list[Order]] = relationship(
        back_populates="customer",
        order_by="Order.created_at.desc()",
    )

    __table_args__ = (
        CheckConstraint("role IN ('CUSTOMER', 'ADMIN')", name="ck_customers_valid_role"),
        Index("idx_customers_city", "city"),
        Index("idx_customers_role", "role"),
    )

    def __repr__(self) -> str:
        return (
            f"Customer(customer_id={self.customer_id}, name={self.name!r}, "
            f"email={self.email!r}, role={self.role!r})"
        )
