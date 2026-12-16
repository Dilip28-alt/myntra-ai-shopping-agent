"""
PostgreSQL repository for `products` and `product_variants`.

Handles:
- Flexible natural-language-friendly filtering (case-insensitive, singular/plural
  category normalization like "shirt" -> "Shirts").
- Live per-size stock checks.
- Row-level locking (`SELECT ... FOR UPDATE`) for concurrency-safe checkout.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from backend.app.models import Product, ProductVariant

CATEGORY_ALIASES: dict[str, str] = {
    "shirt": "Shirts",
    "shirts": "Shirts",
    "formal shirt": "Shirts",
    "formal shirts": "Shirts",
    "casual shirt": "Shirts",
    "casual shirts": "Shirts",
    "tshirt": "T-Shirts",
    "tshirts": "T-Shirts",
    "t-shirt": "T-Shirts",
    "t-shirts": "T-Shirts",
    "tee": "T-Shirts",
    "tees": "T-Shirts",
    "polo": "T-Shirts",
    "jean": "Jeans",
    "jeans": "Jeans",
    "denim": "Jeans",
    "shoe": "Shoes",
    "shoes": "Shoes",
    "sneaker": "Shoes",
    "sneakers": "Shoes",
    "footwear": "Shoes",
    "dress": "Dresses",
    "dresses": "Dresses",
    "gown": "Dresses",
    "accessory": "Accessories",
    "accessories": "Accessories",
    "watch": "Accessories",
    "bag": "Accessories",
    "belt": "Accessories",
    "sunglasses": "Accessories",
}


def normalize_category(category: str | None) -> str | None:
    """Normalize common user/AI phrasing to the canonical PostgreSQL category name."""
    if not category:
        return None
    cleaned = category.strip().lower()
    return CATEGORY_ALIASES.get(cleaned, category.strip())


def search_products_in_db(
    db: Session,
    *,
    category: str | None = None,
    colour: str | None = None,
    size: str | None = None,
    max_price: Decimal | float | None = None,
    brand: str | None = None,
    keyword: str | None = None,
    store_id: int | None = None,
    limit: int = 20,
) -> list[Product]:
    """
    Search PostgreSQL for products matching the requested filters with actual stock.

    When `size` is specified, only products with `stock > 0` in that exact size
    (case-insensitive match) are returned.
    When `size` is omitted, only products that have at least one variant with
    `stock > 0` are returned.
    """
    stmt = (
        select(Product)
        .options(selectinload(Product.variants))
        .join(ProductVariant, Product.product_id == ProductVariant.product_id)
        .where(ProductVariant.stock > 0)
    )
    if store_id is not None:
        stmt = stmt.where(Product.store_id == store_id)

    norm_category = normalize_category(category)
    if norm_category:
        stmt = stmt.where(func.lower(Product.category) == norm_category.lower())

    if colour:
        stmt = stmt.where(func.lower(Product.colour).contains(colour.strip().lower()))

    if size:
        stmt = stmt.where(func.lower(ProductVariant.size) == size.strip().lower())

    if max_price is not None:
        stmt = stmt.where(Product.price <= Decimal(str(max_price)))

    if brand:
        stmt = stmt.where(func.lower(Product.brand).contains(brand.strip().lower()))

    if keyword:
        kw = keyword.strip().lower()
        stmt = stmt.where(
            func.lower(Product.name).contains(kw)
            | func.lower(Product.description).contains(kw)
            | func.lower(Product.brand).contains(kw)
        )

    stmt = stmt.distinct().order_by(Product.price.asc(), Product.product_id.asc()).limit(limit)
    return list(db.scalars(stmt).all())


def get_product_by_id(db: Session, product_id: int, *, store_id: int | None = None) -> Product | None:
    """Fetch a single product along with all its size variants (optionally scoped by store_id)."""
    stmt = (
        select(Product)
        .options(selectinload(Product.variants))
        .where(Product.product_id == product_id)
    )
    if store_id is not None:
        stmt = stmt.where(Product.store_id == store_id)
    return db.scalar(stmt)


def get_variant(db: Session, product_id: int, size: str) -> ProductVariant | None:
    """Fetch a single product_variant by `(product_id, size)` (case-insensitive size)."""
    stmt = select(ProductVariant).where(
        ProductVariant.product_id == product_id,
        func.lower(ProductVariant.size) == size.strip().lower(),
    )
    return db.scalar(stmt)


def get_variant_for_update(db: Session, product_id: int, size: str) -> ProductVariant | None:
    """
    Fetch a `product_variants` row with a PostgreSQL row-level exclusive lock
    (`SELECT ... FOR UPDATE`) and `populate_existing=True`.

    Why BOTH `with_for_update()` AND `populate_existing=True` are critical:
    - `with_for_update()` makes PostgreSQL serialize concurrent transactions trying
      to buy the same size variant.
    - `populate_existing=True` forces SQLAlchemy to overwrite any earlier in-memory
      copy of the variant in the session identity map with the freshly locked row
      from PostgreSQL.
    """
    stmt = (
        select(ProductVariant)
        .where(
            ProductVariant.product_id == product_id,
            func.lower(ProductVariant.size) == size.strip().lower(),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return db.scalar(stmt)


def atomic_deduct_variant_stock(db: Session, variant_id: int, quantity: int) -> int | None:
    """
    Atomically decrement stock inside PostgreSQL ONLY IF `stock >= quantity`.

    SQL equivalent:
        UPDATE product_variants
        SET stock = stock - :quantity
        WHERE variant_id = :variant_id AND stock >= :quantity
        RETURNING stock

    Returns the new stock count if successful, or `None` if insufficient stock.
    This guarantees overselling and negative stock are impossible even under
    heavy concurrency.
    """
    stmt = (
        update(ProductVariant)
        .where(
            ProductVariant.variant_id == variant_id,
            ProductVariant.stock >= quantity,
        )
        .values(stock=ProductVariant.stock - quantity)
        .returning(ProductVariant.stock)
    )
    return db.scalar(stmt)


def atomic_restore_variant_stock(db: Session, variant_id: int, quantity: int) -> int | None:
    """Atomically restore stock inside PostgreSQL when an eligible order is cancelled."""
    stmt = (
        update(ProductVariant)
        .where(ProductVariant.variant_id == variant_id)
        .values(stock=ProductVariant.stock + quantity)
        .returning(ProductVariant.stock)
    )
    return db.scalar(stmt)
