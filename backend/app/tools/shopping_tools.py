"""
The 8 Reusable Myntra Shopping Tools (plus `prepare_checkout` summary helper).

Security Architecture (Important for Project Review):
1. `ToolContext` carries `(db, customer_id)` directly from the authenticated FastAPI
   request context — NEVER from AI tool arguments.
2. None of these tool functions accept `customer_id`, `price`, `discount`, `stock`,
   or an AI-generated `confirmed` flag.
3. `execute_tool()` strictly validates allowed argument names and rejects any attempt
   by an AI model or prompt injection to pass forbidden fields like `customer_id`
   or `price`.
4. All tools return JSON-serializable Python dictionaries built directly from live
   PostgreSQL rows so both unit tests and Gemini tool-calling (Day 3) can consume
   them cleanly.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.app.services.cart_service import (
    add_to_cart_service,
    clear_cart_service,
    remove_from_cart_service,
    update_cart_item_quantity_service,
    validate_cart_stock_service,
    view_cart_service,
)
from backend.app.services.order_service import (
    cancel_order_service,
    cancel_pending_checkout_service,
    check_return_eligibility_service,
    get_my_orders_service,
    get_order_tracking_service,
    initiate_checkout_service,
    place_order_service,
    start_return_service,
)
from backend.app.services.product_service import get_product_service, search_products_service
from backend.app.utils.exceptions import ShoppingAppError, ValidationError


@dataclass(frozen=True)
class ToolContext:
    """Trusted backend execution context injected into every shopping tool."""

    db: Session
    customer_id: int
    session_id: str | None = None
    store_id: int | None = None


def _resolve_store_id(ctx: ToolContext) -> int:
    """Derive the customer's authoritative store_id from backend context / PostgreSQL."""
    if ctx.store_id is not None:
        return int(ctx.store_id)
    from backend.app.models import Customer

    cust = ctx.db.get(Customer, ctx.customer_id)
    return int(cust.store_id) if cust is not None else 1


# ==============================================================================
# 1. search_products
# ==============================================================================
def search_products(
    ctx: ToolContext,
    *,
    category: str | None = None,
    colour: str | None = None,
    size: str | None = None,
    max_price: float | None = None,
    brand: str | None = None,
    keyword: str | None = None,
) -> dict[str, Any]:
    """Search real PostgreSQL products matching filters with actual live stock (tenant-isolated)."""
    result = search_products_service(
        ctx.db,
        category=category,
        colour=colour,
        size=size,
        max_price=max_price,
        brand=brand,
        keyword=keyword,
        store_id=_resolve_store_id(ctx),
    )
    return result.model_dump(mode="json")


# ==============================================================================
# 2. get_product
# ==============================================================================
def get_product(ctx: ToolContext, *, product_id: int) -> dict[str, Any]:
    """Return full product details and per-size stock from PostgreSQL (tenant-isolated)."""
    result = get_product_service(ctx.db, product_id=product_id, store_id=_resolve_store_id(ctx))
    return result.model_dump(mode="json")


# ==============================================================================
# 3. add_to_cart
# ==============================================================================
def add_to_cart(
    ctx: ToolContext,
    *,
    product_id: int,
    size: str,
    quantity: int = 1,
) -> dict[str, Any]:
    """Add an item to the authenticated customer's cart after validating stock."""
    result = add_to_cart_service(
        ctx.db,
        customer_id=ctx.customer_id,
        product_id=product_id,
        size=size,
        quantity=quantity,
    )
    return result.model_dump(mode="json")


# ==============================================================================
# 4. view_cart
# ==============================================================================
def view_cart(ctx: ToolContext) -> dict[str, Any]:
    """Return the authenticated customer's cart with totals from official DB prices."""
    result = view_cart_service(ctx.db, customer_id=ctx.customer_id)
    return result.model_dump(mode="json")


# ==============================================================================
# Helper: prepare_checkout (creates PENDING checkout summary awaiting approval)
# ==============================================================================
def prepare_checkout(ctx: ToolContext) -> dict[str, Any]:
    """
    Create a backend `PENDING` checkout state and return the order summary
    so the customer can review items, official total, and address before confirming.
    """
    result = initiate_checkout_service(ctx.db, customer_id=ctx.customer_id)
    return result.model_dump(mode="json")


# ==============================================================================
# 5. place_order
# ==============================================================================
def place_order(ctx: ToolContext) -> dict[str, Any]:
    """
    Place an order from the authenticated customer's cart.

    SECURITY:
    - Takes NO `confirmed` parameter — never trusts an AI-generated confirmation flag.
    - Succeeds ONLY if the backend `pending_checkouts` table contains an unexpired,
      cart-matching checkout explicitly confirmed by the authenticated customer.
    - Locks inventory rows (`SELECT ... FOR UPDATE`) to prevent negative stock and
      concurrent overselling of the last piece.
    """
    result = place_order_service(ctx.db, customer_id=ctx.customer_id)
    return result.model_dump(mode="json")


# ==============================================================================
# 6. track_order (Day 4: includes live timeline & return eligibility)
# ==============================================================================
def track_order(ctx: ToolContext, *, order_id: int) -> dict[str, Any]:
    """Return order status, tracking timeline, and return eligibility ONLY if owned by customer."""
    result = get_order_tracking_service(ctx.db, customer_id=ctx.customer_id, order_id=order_id)
    return result.model_dump(mode="json")


# ==============================================================================
# 7. start_return
# ==============================================================================
def start_return(ctx: ToolContext, *, order_id: int, reason: str) -> dict[str, Any]:
    """
    Initiate a return request after enforcing ownership, delivered status,
    15-day delivery window, and no-duplicate rules.
    """
    result = start_return_service(
        ctx.db,
        customer_id=ctx.customer_id,
        order_id=order_id,
        reason=reason,
    )
    return result.model_dump(mode="json")


# ==============================================================================
# 8. get_my_orders
# ==============================================================================
def get_my_orders(ctx: ToolContext) -> dict[str, Any]:
    """Return ONLY the authenticated customer's orders."""
    result = get_my_orders_service(ctx.db, customer_id=ctx.customer_id)
    return result.model_dump(mode="json")


# ==============================================================================
# Day 4 Order Management Tools (Cart edits, Stock Validation, Cancel, Eligibility)
# ==============================================================================
def update_cart_item(ctx: ToolContext, *, cart_item_id: int, quantity: int) -> dict[str, Any]:
    """Update item quantity in the authenticated customer's cart with live stock validation."""
    result = update_cart_item_quantity_service(
        ctx.db,
        customer_id=ctx.customer_id,
        cart_item_id=cart_item_id,
        quantity=quantity,
    )
    return result.model_dump(mode="json")


def remove_from_cart(ctx: ToolContext, *, cart_item_id: int) -> dict[str, Any]:
    """Remove an item from the authenticated customer's cart."""
    result = remove_from_cart_service(
        ctx.db,
        customer_id=ctx.customer_id,
        cart_item_id=cart_item_id,
    )
    return result.model_dump(mode="json")


def clear_cart(ctx: ToolContext) -> dict[str, Any]:
    """Clear all items from the authenticated customer's cart."""
    result = clear_cart_service(ctx.db, customer_id=ctx.customer_id)
    return result.model_dump(mode="json")


def validate_cart_stock(ctx: ToolContext) -> dict[str, Any]:
    """Validate every item in the customer's cart against live PostgreSQL stock."""
    result = validate_cart_stock_service(ctx.db, customer_id=ctx.customer_id)
    return result.model_dump(mode="json")


def cancel_checkout(ctx: ToolContext) -> dict[str, Any]:
    """Cancel an active pending checkout without deleting cart items."""
    result = cancel_pending_checkout_service(ctx.db, customer_id=ctx.customer_id)
    return result.model_dump(mode="json")


def cancel_order(ctx: ToolContext, *, order_id: int) -> dict[str, Any]:
    """Cancel a PLACED/CONFIRMED order owned by the customer and restore stock."""
    result = cancel_order_service(ctx.db, customer_id=ctx.customer_id, order_id=order_id)
    return result.model_dump(mode="json")


def check_return_eligibility(ctx: ToolContext, *, order_id: int) -> dict[str, Any]:
    """Check whether an order owned by the customer is eligible for return (15-day rule)."""
    result = check_return_eligibility_service(
        ctx.db,
        customer_id=ctx.customer_id,
        order_id=order_id,
    )
    return result.model_dump(mode="json")


def request_human_support(
    ctx: ToolContext,
    *,
    issue_summary: str,
    order_id: int | None = None,
    priority: str = "MEDIUM",
) -> dict[str, Any]:
    """Escalate an authenticated customer's issue to the human support handoff queue."""
    from backend.app.services.admin_service import create_support_ticket_service

    result = create_support_ticket_service(
        ctx.db,
        customer_id=ctx.customer_id,
        issue_summary=issue_summary,
        order_id=order_id,
        session_id=ctx.session_id,
        priority=priority,
        escalated_reason="CUSTOMER_REQUEST",
    )
    return result.model_dump(mode="json")


# ==============================================================================
# Bonus Task 3: Personalized Size Help (Authenticated Customer History Only)
# ==============================================================================
def get_size_recommendation(
    ctx: ToolContext,
    *,
    category: str | None = None,
) -> dict[str, Any]:
    """Recommend a size using ONLY the authenticated customer's real order & return history."""
    from backend.app.services.size_help_service import get_personalized_size_recommendation

    return get_personalized_size_recommendation(
        ctx.db,
        customer_id=ctx.customer_id,
        store_id=_resolve_store_id(ctx),
        category=category,
    )


# ==============================================================================
# Bonus Task 4: Back-in-Stock Notifications (Out-of-Stock Size Alert)
# ==============================================================================
def subscribe_back_in_stock(
    ctx: ToolContext,
    *,
    product_id: int,
    size: str,
) -> dict[str, Any]:
    """Subscribe the authenticated customer's registered email to a back-in-stock alert."""
    from backend.app.services.stock_alert_service import subscribe_back_in_stock_service

    return subscribe_back_in_stock_service(
        ctx.db,
        customer_id=ctx.customer_id,
        store_id=_resolve_store_id(ctx),
        product_id=product_id,
        size=size,
    )


# Registry mapping tool names to backend functions (used by Gemini AI agent & Day 5 MCP)
TOOL_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "search_products": search_products,
    "get_product": get_product,
    "add_to_cart": add_to_cart,
    "view_cart": view_cart,
    "update_cart_item": update_cart_item,
    "remove_from_cart": remove_from_cart,
    "clear_cart": clear_cart,
    "validate_cart_stock": validate_cart_stock,
    "prepare_checkout": prepare_checkout,
    "cancel_checkout": cancel_checkout,
    "place_order": place_order,
    "track_order": track_order,
    "cancel_order": cancel_order,
    "check_return_eligibility": check_return_eligibility,
    "start_return": start_return,
    "get_my_orders": get_my_orders,
    "request_human_support": request_human_support,
    "get_size_recommendation": get_size_recommendation,
    "subscribe_back_in_stock": subscribe_back_in_stock,
}

# Arguments that must NEVER be accepted from external/AI tool calls
FORBIDDEN_TOOL_ARGS = {"customer_id", "store_id", "price", "unit_price", "discount", "stock", "confirmed"}


def execute_tool(
    ctx: ToolContext,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Safely dispatch a named tool call with strict parameter validation.

    Returns a structured envelope:
        {"ok": True, "tool": tool_name, "data": ...}
    or on business/validation errors:
        {"ok": False, "tool": tool_name, "error_code": ..., "error": ...}
    """
    args = dict(arguments or {})

    if tool_name not in TOOL_REGISTRY:
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": "UNKNOWN_TOOL",
            "error": f"Tool '{tool_name}' is not supported.",
        }

    # Explicitly block forbidden security-sensitive arguments
    forbidden_passed = FORBIDDEN_TOOL_ARGS.intersection(args.keys())
    if forbidden_passed:
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": "FORBIDDEN_ARGUMENT",
            "error": (
                f"Forbidden argument(s) rejected: {', '.join(sorted(forbidden_passed))}. "
                "Identity, prices, stock, and confirmation are controlled exclusively by the backend."
            ),
        }

    tool_fn = TOOL_REGISTRY[tool_name]
    allowed_params = set(inspect.signature(tool_fn).parameters.keys()) - {"ctx"}
    unexpected = set(args.keys()) - allowed_params
    if unexpected:
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": "INVALID_ARGUMENT",
            "error": f"Unexpected argument(s): {', '.join(sorted(unexpected))}.",
        }

    try:
        data = tool_fn(ctx, **args)
        return {"ok": True, "tool": tool_name, "data": data}
    except ShoppingAppError as exc:
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": exc.error_code,
            "error": exc.message,
        }
    except (TypeError, ValueError) as exc:
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": ValidationError.error_code,
            "error": f"Invalid arguments for '{tool_name}': {exc}",
        }
