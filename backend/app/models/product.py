"""
SQLAlchemy ORM models for `products` and `product_variants`.

Why we separate `products` and `product_variants`:
- A single product (e.g., "Black Slim Fit Formal Shirt") has one name, brand,
  price, and colour, but it comes in multiple sizes (38, 40, 42, 44).
- Each size has its own independent stock quantity.
- Storing size + stock in `product_variants` with `UNIQUE (product_id, size)`
  and `CHECK (stock >= 0)` guarantees accurate per-size inventory control.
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
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database import Base

if TYPE_CHECKING:
    from backend.app.models.cart import CartItem
    from backend.app.models.order import OrderItem

VALID_CATEGORIES = (
    "Shirts",
    "T-Shirts",
    "Jeans",
    "Shoes",
    "Dresses",
    "Accessories",
)


class Product(Base):
    """Master catalog table for Myntra fashion products."""

    __tablename__ = "products"

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stores.store_id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        server_default="1",
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    brand: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    colour: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    # Relationships
    variants: Mapped[list[ProductVariant]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="ProductVariant.size",
    )
    cart_items: Mapped[list[CartItem]] = relationship(back_populates="product")
    order_items: Mapped[list[OrderItem]] = relationship(back_populates="product")

    __table_args__ = (
        CheckConstraint("price > 0", name="ck_products_price_positive"),
        CheckConstraint(
            "category IN ('Shirts', 'T-Shirts', 'Jeans', 'Shoes', 'Dresses', 'Accessories')",
            name="ck_products_valid_category",
        ),
        Index("idx_products_category", "category"),
        Index("idx_products_colour", "colour"),
        Index("idx_products_brand", "brand"),
        Index("idx_products_price", "price"),
        Index("idx_products_category_colour_price", "category", "colour", "price"),
    )

    def __repr__(self) -> str:
        return (
            f"Product(product_id={self.product_id}, brand={self.brand!r}, "
            f"name={self.name!r}, price={self.price})"
        )


class ProductVariant(Base):
    """Per-size inventory table for every product."""

    __tablename__ = "product_variants"

    variant_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("products.product_id", ondelete="CASCADE"),
        nullable=False,
    )
    size: Mapped[str] = mapped_column(String(20), nullable=False)
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Relationships
    product: Mapped[Product] = relationship(back_populates="variants")

    __table_args__ = (
        UniqueConstraint("product_id", "size", name="uq_product_variants_product_size"),
        CheckConstraint("stock >= 0", name="ck_product_variants_stock_non_negative"),
        Index("idx_product_variants_product_id", "product_id"),
        Index("idx_product_variants_size", "size"),
    )

    def __repr__(self) -> str:
        return (
            f"ProductVariant(variant_id={self.variant_id}, product_id={self.product_id}, "
            f"size={self.size!r}, stock={self.stock})"
        )
