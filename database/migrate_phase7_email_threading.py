"""
Phase 7 Non-Destructive PostgreSQL Migration: Email Conversation Threading Columns.

Adds RFC-5322 email threading columns (`In-Reply-To` and `References`) so Gmail SMTP
return conversations stay cleanly threaded in the same email thread across:
  Order Confirmation / Delivery -> Customer `RETURN` -> Reason Prompt -> Return Confirmation

Safe to re-run multiple times (`ADD COLUMN IF NOT EXISTS`).

Usage:
    python database/migrate_phase7_email_threading.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.database import get_engine


MIGRATION_STATEMENTS = [
    # 1. Track In-Reply-To & References headers on outbound email_notifications
    """
    ALTER TABLE email_notifications
        ADD COLUMN IF NOT EXISTS in_reply_to_message_id VARCHAR(255),
        ADD COLUMN IF NOT EXISTS references_header TEXT;
    """,
    # 2. Track In-Reply-To & References headers on inbound_email_events
    """
    ALTER TABLE inbound_email_events
        ADD COLUMN IF NOT EXISTS in_reply_to_message_id VARCHAR(255),
        ADD COLUMN IF NOT EXISTS references_header TEXT;
    """,
    # 3. Track email thread Message-IDs on email_return_conversations
    """
    ALTER TABLE email_return_conversations
        ADD COLUMN IF NOT EXISTS thread_root_message_id VARCHAR(255),
        ADD COLUMN IF NOT EXISTS last_message_id VARCHAR(255),
        ADD COLUMN IF NOT EXISTS references_chain TEXT;
    """,
    # 4. Allow 'brevo' and 'gmail_relay' alongside 'log', 'smtp', 'resend' in provider check constraint
    """
    ALTER TABLE email_notifications
        DROP CONSTRAINT IF EXISTS ck_email_notifications_valid_provider;
    """,
    """
    ALTER TABLE email_notifications
        ADD CONSTRAINT ck_email_notifications_valid_provider
        CHECK (provider IN ('log', 'smtp', 'resend', 'brevo', 'gmail_relay'));
    """,
    # 5. Indexes for fast thread lookup
    """
    CREATE INDEX IF NOT EXISTS idx_email_notifications_provider_msg_id
        ON email_notifications (provider_message_id);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_email_return_conv_last_msg_id
        ON email_return_conversations (last_message_id);
    """,
]


def migrate_phase7_email_threading() -> None:
    engine = get_engine()
    with engine.begin() as conn:
        for stmt in MIGRATION_STATEMENTS:
            conn.execute(text(stmt))
    print("[ok] Phase 7 email threading migration applied successfully.")


if __name__ == "__main__":
    migrate_phase7_email_threading()
