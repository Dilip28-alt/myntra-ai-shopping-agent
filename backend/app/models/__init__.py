"""
Central export of all SQLAlchemy ORM models.

Importing `backend.app.models` ensures every table definition is registered
with `Base.metadata` before calling `Base.metadata.create_all(...)`.
"""

from backend.app.models.auth import AdminInvitationCode, AuthSession
from backend.app.models.cart import Cart, CartItem
from backend.app.models.customer import VALID_USER_ROLES, Customer
from backend.app.models.notification import (
    VALID_DELIVERY_STATUSES,
    VALID_EMAIL_EVENTS,
    VALID_EMAIL_PROVIDERS,
    VALID_RETURN_CONV_STATES,
    EmailNotification,
    EmailReturnConversation,
    InboundEmailEvent,
)
from backend.app.models.order import (
    VALID_ORDER_STATUSES,
    VALID_RETURN_STATUSES,
    Order,
    OrderItem,
    ReturnRequest,
)
from backend.app.models.pending_checkout import VALID_CHECKOUT_STATUSES, PendingCheckout
from backend.app.models.product import VALID_CATEGORIES, Product, ProductVariant
from backend.app.models.store import (
    VALID_REMINDER_STATUSES,
    VALID_REPORT_TRIGGERS,
    VALID_SUBSCRIPTION_STATUSES,
    AbandonedCartReminder,
    BackInStockSubscription,
    Store,
    WeeklyStoreReport,
)
from backend.app.models.support import (
    VALID_CHAT_SESSION_STATUSES,
    VALID_ESCALATION_REASONS,
    VALID_MESSAGE_SENDER_ROLES,
    VALID_TICKET_PRIORITIES,
    VALID_TICKET_STATUSES,
    AIUsageLog,
    ChatLog,
    ChatMessage,
    ChatSession,
    SupportTicket,
    ToolExecutionLog,
)

__all__ = [
    "Store",
    "BackInStockSubscription",
    "AbandonedCartReminder",
    "WeeklyStoreReport",
    "Product",
    "ProductVariant",
    "Customer",
    "Cart",
    "CartItem",
    "Order",
    "OrderItem",
    "ReturnRequest",
    "PendingCheckout",
    "EmailNotification",
    "InboundEmailEvent",
    "EmailReturnConversation",
    "ChatLog",
    "ChatSession",
    "ChatMessage",
    "SupportTicket",
    "ToolExecutionLog",
    "AIUsageLog",
    "AdminInvitationCode",
    "AuthSession",
    "VALID_USER_ROLES",
    "VALID_CATEGORIES",
    "VALID_ORDER_STATUSES",
    "VALID_RETURN_STATUSES",
    "VALID_CHECKOUT_STATUSES",
    "VALID_EMAIL_EVENTS",
    "VALID_DELIVERY_STATUSES",
    "VALID_EMAIL_PROVIDERS",
    "VALID_RETURN_CONV_STATES",
    "VALID_TICKET_PRIORITIES",
    "VALID_TICKET_STATUSES",
    "VALID_CHAT_SESSION_STATUSES",
    "VALID_MESSAGE_SENDER_ROLES",
    "VALID_ESCALATION_REASONS",
]
