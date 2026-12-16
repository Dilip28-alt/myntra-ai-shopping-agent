"""
Bonus Task 3: Personalized Size Help Service.

Computes size recommendations strictly from the authenticated customer's own
PostgreSQL order + return history inside their assigned store.
- Never reads or exposes another customer's orders/returns.
- Never invents purchase history when insufficient data exists.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.models import Order, OrderItem, ReturnRequest

ALPHA_SIZES = ["XS", "S", "M", "L", "XL", "XXL"]
SHIRT_NUMERIC_SIZES = ["36", "38", "40", "42", "44", "46"]
JEANS_NUMERIC_SIZES = ["28", "30", "32", "34", "36", "38"]
SHOE_UK_SIZES = ["UK 5", "UK 6", "UK 7", "UK 8", "UK 9", "UK 10", "UK 11", "UK 12"]

TOO_TIGHT_PATTERNS = (
    re.compile(r"\b(?:too\s+)?tight\b", re.IGNORECASE),
    re.compile(r"\b(?:too\s+)?small\b", re.IGNORECASE),
    re.compile(r"\b(?:runs|ran)\s+small\b", re.IGNORECASE),
    re.compile(r"\bsnug\b", re.IGNORECASE),
    re.compile(r"\bnarrow\b", re.IGNORECASE),
    re.compile(r"\bshort\s+(?:in\s+)?(?:sleeves|length|fit)\b", re.IGNORECASE),
    re.compile(r"\bsize\s+(?:is\s+)?small\b", re.IGNORECASE),
    re.compile(r"\bdoesn'?t\s+fit\b.*\btight\b", re.IGNORECASE),
)

TOO_LOOSE_PATTERNS = (
    re.compile(r"\b(?:too\s+)?loose\b", re.IGNORECASE),
    re.compile(r"\b(?:too\s+)?big\b", re.IGNORECASE),
    re.compile(r"\b(?:too\s+)?large\b", re.IGNORECASE),
    re.compile(r"\boversized\b", re.IGNORECASE),
    re.compile(r"\bbaggy\b", re.IGNORECASE),
    re.compile(r"\b(?:runs|ran)\s+large\b", re.IGNORECASE),
    re.compile(r"\bsize\s+(?:is\s+)?(?:big|large)\b", re.IGNORECASE),
)


def _step_size(size_label: str, direction: int, category: str | None = None) -> str | None:
    """Move up (+1) or down (-1) one standard apparel/footwear size step."""
    clean = (size_label or "").strip().upper()
    if not clean:
        return None

    if clean in ALPHA_SIZES:
        idx = ALPHA_SIZES.index(clean)
        nxt = idx + direction
        if 0 <= nxt < len(ALPHA_SIZES):
            return ALPHA_SIZES[nxt]
        return None

    if clean.startswith("UK"):
        norm_uk = "UK " + clean.replace("UK", "").strip()
        if norm_uk in SHOE_UK_SIZES:
            idx = SHOE_UK_SIZES.index(norm_uk)
            nxt = idx + direction
            if 0 <= nxt < len(SHOE_UK_SIZES):
                return SHOE_UK_SIZES[nxt]
        return None

    if clean.isdigit():
        cat_lower = (category or "").lower()
        ladder = JEANS_NUMERIC_SIZES if "jean" in cat_lower or int(clean) <= 34 else SHIRT_NUMERIC_SIZES
        if clean in ladder:
            idx = ladder.index(clean)
            nxt = idx + direction
            if 0 <= nxt < len(ladder):
                return ladder[nxt]
        val = int(clean) + (2 * direction)
        if 24 <= val <= 52:
            return str(val)
    return None


def _classify_fit_feedback(reason: str) -> str | None:
    """Return 'TOO_TIGHT', 'TOO_LOOSE', or None if not a directional size issue."""
    text = (reason or "").strip()
    if not text:
        return None
    if any(p.search(text) for p in TOO_TIGHT_PATTERNS):
        return "TOO_TIGHT"
    if any(p.search(text) for p in TOO_LOOSE_PATTERNS):
        return "TOO_LOOSE"
    return None


def get_personalized_size_recommendation(
    db: Session,
    *,
    customer_id: int,
    store_id: int,
    category: str | None = None,
) -> dict[str, Any]:
    """
    Analyze ONLY the authenticated customer's own orders and return reasons in their store.
    Returns structured recommendation facts so the AI never guesses or fabricates history.
    """
    orders = db.scalars(
        select(Order)
        .options(selectinload(Order.items).selectinload(OrderItem.product))
        .where(
            Order.customer_id == customer_id,
            Order.store_id == store_id,
            Order.status != "CANCELLED",
        )
        .order_by(Order.created_at.desc(), Order.order_id.desc())
        .limit(30)
    ).all()

    order_ids = [o.order_id for o in orders]
    returns_by_order: dict[int, ReturnRequest] = {}
    if order_ids:
        ret_rows = db.scalars(
            select(ReturnRequest).where(
                ReturnRequest.order_id.in_(order_ids),
                ReturnRequest.store_id == store_id,
            )
        ).all()
        for rr in ret_rows:
            returns_by_order[rr.order_id] = rr

    cat_filter = (category or "").strip().lower()
    size_returns: list[dict[str, Any]] = []
    kept_purchases: list[dict[str, Any]] = []

    for order in orders:
        ret: ReturnRequest | None = returns_by_order.get(order.order_id)
        fit_signal = _classify_fit_feedback(ret.reason) if ret is not None else None

        for item in order.items:
            prod_cat = (item.product.category if item.product else "") or ""
            prod_name = (
                f"{item.product.brand} {item.product.name}".strip()
                if item.product
                else f"Product #{item.product_id}"
            )
            if cat_filter and cat_filter not in prod_cat.lower() and cat_filter not in prod_name.lower():
                continue

            entry = {
                "order_id": order.order_id,
                "product_name": prod_name,
                "category": prod_cat,
                "size": item.size,
                "order_status": order.status,
            }
            if ret is not None and fit_signal is not None:
                direction = 1 if fit_signal == "TOO_TIGHT" else -1
                suggested = _step_size(item.size, direction, prod_cat)
                size_returns.append(
                    {
                        **entry,
                        "return_id": ret.return_id,
                        "return_reason": ret.reason,
                        "fit_signal": fit_signal,
                        "recommended_size": suggested,
                    }
                )
            elif ret is None and order.status in ("DELIVERED", "CONFIRMED", "SHIPPED", "PLACED"):
                kept_purchases.append(entry)

    # Priority 1: Most recent size-related return (strongest personalized fit signal)
    if size_returns:
        latest = size_returns[0]
        rec_size = latest["recommended_size"]
        if latest["fit_signal"] == "TOO_TIGHT":
            if rec_size:
                advice = (
                    f"You previously returned size {latest['size']} ({latest['product_name']}, Order #{latest['order_id']}) "
                    f"because \"{latest['return_reason']}\". I recommend trying size {rec_size}."
                )
            else:
                advice = (
                    f"You previously returned size {latest['size']} ({latest['product_name']}, Order #{latest['order_id']}) "
                    f"because \"{latest['return_reason']}\". Since {latest['size']} is already at the top of the standard size range, "
                    "please check the size chart or share your measurements for the best fit."
                )
        else:
            if rec_size:
                advice = (
                    f"You previously returned size {latest['size']} ({latest['product_name']}, Order #{latest['order_id']}) "
                    f"because \"{latest['return_reason']}\". I recommend trying size {rec_size}."
                )
            else:
                advice = (
                    f"You previously returned size {latest['size']} ({latest['product_name']}, Order #{latest['order_id']}) "
                    f"because \"{latest['return_reason']}\". Since {latest['size']} is already at the smallest standard size, "
                    "please check the size chart or share your measurements."
                )

        return {
            "has_history": True,
            "recommendation_basis": "SIZE_RETURN_HISTORY",
            "category": category or latest["category"] or None,
            "previous_size": latest["size"],
            "return_reason": latest["return_reason"],
            "fit_signal": latest["fit_signal"],
            "recommended_size": rec_size,
            "message": advice,
            "size_returns_analyzed": size_returns[:5],
            "kept_purchases_analyzed": kept_purchases[:5],
        }

    # Priority 2: Customer has kept previous purchases with no size-fit return
    if kept_purchases:
        latest = kept_purchases[0]
        advice = (
            f"Based on your previous order #{latest['order_id']} ({latest['product_name']}), "
            f"you bought size {latest['size']} with no fit-related returns. Size {latest['size']} "
            "is likely a good starting point — or share your measurements / check the size chart if you prefer a different fit."
        )
        return {
            "has_history": True,
            "recommendation_basis": "KEPT_ORDER_HISTORY",
            "category": category or latest["category"] or None,
            "previous_size": latest["size"],
            "return_reason": None,
            "fit_signal": "KEPT",
            "recommended_size": latest["size"],
            "message": advice,
            "size_returns_analyzed": [],
            "kept_purchases_analyzed": kept_purchases[:5],
        }

    # Priority 3: Insufficient history — never invent history
    return {
        "has_history": False,
        "recommendation_basis": "NO_HISTORY",
        "category": category,
        "previous_size": None,
        "return_reason": None,
        "fit_signal": None,
        "recommended_size": None,
        "message": (
            "I don't see enough previous order or return history in your account to recommend a size yet. "
            "Please check the product size chart or share your chest/waist/shoe measurements and preferred fit (slim, regular, or relaxed), "
            "and I'll help you pick the best size!"
        ),
        "size_returns_analyzed": [],
        "kept_purchases_analyzed": [],
    }
