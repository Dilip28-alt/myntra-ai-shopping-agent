"""
Product catalog service.

Converts PostgreSQL ORM rows into validated Pydantic response objects with
real per-size stock counts. Never fabricates products, sizes, or prices.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from backend.app.models import Product
from backend.app.repositories.product_repo import (
    get_product_by_id,
    normalize_category,
    search_products_in_db,
)
from backend.app.schemas.shopping import (
    ProductDetailOut,
    ProductSearchItem,
    ProductSearchResponse,
    VariantOut,
)
from backend.app.utils.exceptions import NotFoundError, ValidationError


def _serialize_variants(product: Product) -> list[VariantOut]:
    return [
        VariantOut(
            variant_id=v.variant_id,
            size=v.size,
            stock=v.stock,
            in_stock=v.stock > 0,
        )
        for v in product.variants
    ]


def search_products_service(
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
) -> ProductSearchResponse:
    """Search PostgreSQL catalog and return only real products with live stock."""
    if max_price is not None and Decimal(str(max_price)) <= 0:
        raise ValidationError("max_price must be greater than 0.")

    norm_category = normalize_category(category)
    products = search_products_in_db(
        db,
        category=norm_category,
        colour=colour,
        size=size,
        max_price=max_price,
        brand=brand,
        keyword=keyword,
        store_id=store_id,
        limit=limit,
    )

    items = [
        ProductSearchItem(
            product_id=p.product_id,
            name=p.name,
            brand=p.brand,
            category=p.category,
            price=p.price,
            colour=p.colour,
            image_url=p.image_url,
            available_sizes=_serialize_variants(p),
        )
        for p in products
    ]

    return ProductSearchResponse(
        total_matches=len(items),
        filters_applied={
            "category": norm_category,
            "colour": colour.strip() if colour else None,
            "size": size.strip() if size else None,
            "max_price": float(max_price) if max_price is not None else None,
            "brand": brand.strip() if brand else None,
            "keyword": keyword.strip() if keyword else None,
        },
        products=items,
    )


def get_product_service(db: Session, product_id: int, *, store_id: int | None = None) -> ProductDetailOut:
    """Return full product details and per-size stock from PostgreSQL."""
    if product_id <= 0:
        raise ValidationError("product_id must be a positive integer.")

    product = get_product_by_id(db, product_id, store_id=store_id)
    if product is None:
        raise NotFoundError(f"Product with ID {product_id} was not found.")

    return ProductDetailOut(
        product_id=product.product_id,
        name=product.name,
        brand=product.brand,
        category=product.category,
        price=product.price,
        colour=product.colour,
        description=product.description,
        image_url=product.image_url,
        created_at=product.created_at,
        available_sizes=_serialize_variants(product),
    )
