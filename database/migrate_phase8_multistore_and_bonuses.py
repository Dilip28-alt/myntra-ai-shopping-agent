"""
Phase 8 Non-Destructive PostgreSQL Migration:
Multi-Store Tenant Isolation + Bonus Tasks 4, 5, and 6 Tables.

Guarantees:
- Preserves 100% of existing store records by creating Store #1 ("Myntra AI Flagship Store")
  and associating all existing rows with `store_id = 1`.
- Completely idempotent (`CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`).
- Never drops tables or deletes existing data.

Usage:
    python database/migrate_phase8_multistore_and_bonuses.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.database import get_engine

TENANT_TABLES = (
    "customers",
    "admin_invitation_codes",
    "products",
    "carts",
    "orders",
    "returns",
    "pending_checkouts",
    "email_notifications",
    "email_return_conversations",
    "chat_logs",
    "chat_sessions",
    "chat_messages",
    "support_tickets",
    "tool_execution_logs",
    "ai_usage_logs",
)


def migrate_phase8_multistore_and_bonuses() -> None:
    engine = get_engine()
    with engine.begin() as conn:
        # 1. Create `stores` table
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS stores (
                    store_id SERIAL PRIMARY KEY,
                    name VARCHAR(160) NOT NULL,
                    slug VARCHAR(180) NOT NULL UNIQUE,
                    owner_email VARCHAR(255),
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_stores_slug ON stores (slug);
                CREATE INDEX IF NOT EXISTS idx_stores_is_active ON stores (is_active);
                """
            )
        )

        # 2. Seed existing flagship Store #1 if not already present (preserves existing data)
        conn.execute(
            text(
                """
                INSERT INTO stores (store_id, name, slug, is_active)
                VALUES (1, 'Myntra AI Flagship Store', 'myntra-ai-flagship', TRUE)
                ON CONFLICT (store_id) DO NOTHING;
                """
            )
        )
        # Ensure SERIAL sequence is always >= MAX(store_id)
        conn.execute(
            text(
                """
                SELECT setval(
                    pg_get_serial_sequence('stores', 'store_id'),
                    COALESCE((SELECT MAX(store_id) FROM stores), 1),
                    TRUE
                );
                """
            )
        )

        # 3. Add `store_id` column + FK + index to every tenant-scoped table
        for table in TENANT_TABLES:
            conn.execute(
                text(
                    f"""
                    ALTER TABLE {table}
                        ADD COLUMN IF NOT EXISTS store_id INTEGER NOT NULL DEFAULT 1
                        REFERENCES stores(store_id) ON DELETE RESTRICT;
                    CREATE INDEX IF NOT EXISTS idx_{table}_store_id ON {table} (store_id);
                    """
                )
            )

        # 4. Update `email_notifications` event_type check constraint for bonus email events
        conn.execute(
            text(
                """
                ALTER TABLE email_notifications
                    DROP CONSTRAINT IF EXISTS ck_email_notifications_valid_event;
                ALTER TABLE email_notifications
                    ADD CONSTRAINT ck_email_notifications_valid_event
                    CHECK (
                        event_type IN (
                            'ORDER_CONFIRMATION',
                            'ORDER_CANCELLED',
                            'SHIPPING_UPDATE',
                            'DELIVERY_UPDATE',
                            'RETURN_REASON_PROMPT',
                            'RETURN_CONFIRMATION',
                            'RETURN_REJECTED',
                            'SUPPORT_HANDOFF',
                            'BACK_IN_STOCK',
                            'ABANDONED_CART_REMINDER',
                            'WEEKLY_STORE_REPORT'
                        )
                    );
                """
            )
        )

        # 5. Bonus Task 4: `back_in_stock_subscriptions`
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS back_in_stock_subscriptions (
                    subscription_id SERIAL PRIMARY KEY,
                    store_id INTEGER NOT NULL REFERENCES stores(store_id) ON DELETE CASCADE,
                    customer_id INTEGER NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
                    product_id INTEGER NOT NULL REFERENCES products(product_id) ON DELETE CASCADE,
                    variant_id INTEGER NOT NULL REFERENCES product_variants(variant_id) ON DELETE CASCADE,
                    size VARCHAR(20) NOT NULL,
                    customer_email VARCHAR(255) NOT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE'
                        CHECK (status IN ('ACTIVE', 'NOTIFIED', 'FAILED')),
                    notification_id INTEGER REFERENCES email_notifications(notification_id) ON DELETE SET NULL,
                    error_message TEXT,
                    notified_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_back_in_stock_store_variant_status
                    ON back_in_stock_subscriptions (store_id, variant_id, status);
                CREATE INDEX IF NOT EXISTS idx_back_in_stock_customer_id
                    ON back_in_stock_subscriptions (customer_id);
                """
            )
        )

        # 6. Bonus Task 5: `abandoned_cart_reminders`
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS abandoned_cart_reminders (
                    reminder_id SERIAL PRIMARY KEY,
                    store_id INTEGER NOT NULL REFERENCES stores(store_id) ON DELETE CASCADE,
                    cart_id INTEGER NOT NULL REFERENCES carts(cart_id) ON DELETE CASCADE,
                    customer_id INTEGER NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
                    cart_fingerprint VARCHAR(128) NOT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'SENT'
                        CHECK (status IN ('SENT', 'FAILED', 'SKIPPED')),
                    notification_id INTEGER REFERENCES email_notifications(notification_id) ON DELETE SET NULL,
                    error_message TEXT,
                    sent_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_abandoned_cart_reminder_fingerprint UNIQUE (cart_id, cart_fingerprint)
                );
                CREATE INDEX IF NOT EXISTS idx_abandoned_cart_store_id
                    ON abandoned_cart_reminders (store_id);
                CREATE INDEX IF NOT EXISTS idx_abandoned_cart_customer_id
                    ON abandoned_cart_reminders (customer_id);
                """
            )
        )

        # 7. Bonus Task 6: `weekly_store_reports`
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS weekly_store_reports (
                    report_id SERIAL PRIMARY KEY,
                    store_id INTEGER NOT NULL REFERENCES stores(store_id) ON DELETE CASCADE,
                    period_start TIMESTAMPTZ NOT NULL,
                    period_end TIMESTAMPTZ NOT NULL,
                    period_key VARCHAR(64) NOT NULL,
                    trigger_type VARCHAR(20) NOT NULL DEFAULT 'MANUAL'
                        CHECK (trigger_type IN ('SCHEDULED', 'MANUAL')),
                    recipient_email VARCHAR(255) NOT NULL,
                    total_chats INTEGER NOT NULL DEFAULT 0,
                    ai_orders INTEGER NOT NULL DEFAULT 0,
                    total_returns INTEGER NOT NULL DEFAULT 0,
                    top_return_reasons_json TEXT NOT NULL DEFAULT '[]',
                    human_handoffs INTEGER NOT NULL DEFAULT 0,
                    estimated_ai_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,
                    delivery_status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
                    notification_id INTEGER REFERENCES email_notifications(notification_id) ON DELETE SET NULL,
                    error_message TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_weekly_store_reports_store_period UNIQUE (store_id, period_key)
                );
                CREATE INDEX IF NOT EXISTS idx_weekly_store_reports_store_id
                    ON weekly_store_reports (store_id);
                CREATE INDEX IF NOT EXISTS idx_weekly_store_reports_created_at
                    ON weekly_store_reports (created_at);
                """
            )
        )

    print("[ok] Phase 8 multi-store & bonus tables migration applied cleanly (existing Store #1 preserved).")


if __name__ == "__main__":
    migrate_phase8_multistore_and_bonuses()
