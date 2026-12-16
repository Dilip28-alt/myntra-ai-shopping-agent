"""
Application configuration loaded strictly from environment variables.

Why this file exists:
- Keeps secrets (database passwords, API keys) completely out of Python source code.
- Automatically loads `.env` from the project root during local development.
- Normalizes PostgreSQL connection strings so both `postgresql://` (Supabase/Render style)
  and `postgresql+psycopg2://` work smoothly with SQLAlchemy.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

# Resolve the repository root: backend/app/config.py -> ../../..
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"

# Load `.env` if present (does NOT overwrite already-set OS environment variables)
load_dotenv(dotenv_path=ENV_FILE, override=False)


def normalize_database_url(raw_url: str) -> str:
    """
    Ensure SQLAlchemy uses the psycopg2 driver for PostgreSQL URLs, and upgrade
    Supabase Session Pooler (`pooler.supabase.com:5432`, capped at 15 clients)
    to Supavisor Transaction Pooler (`:6543`, 200+ concurrent clients).

    Examples:
        postgres://user:pass@host/db    -> postgresql+psycopg2://user:pass@host/db
        postgresql://user:pass@host/db  -> postgresql+psycopg2://user:pass@host/db
    """
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql+psycopg2://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://") :]

    if "pooler.supabase.com:5432/" in url:
        url = url.replace("pooler.supabase.com:5432/", "pooler.supabase.com:6543/")
    return url


@dataclass(frozen=True)
class Settings:
    """Immutable application settings read from environment variables."""

    database_url: str
    gemini_api_key: str
    gemini_model: str
    app_env: str
    log_level: str
    # Day 5 Email Automation settings (defaults safely to database log mode when SMTP is unset)
    email_mode: str = "log"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = "noreply@myntra-ai-demo.local"
    # Day 6 Admin access token (optional legacy fallback disabled once JWT ADMIN auth is active)
    admin_api_key: str = "dev-admin-key"
    # Phase 2 JWT Authentication settings
    jwt_secret_key: str = "change-me-in-production-use-random-48-byte-secret"
    jwt_expire_minutes: int = 1440
    # Phase 3/4 Outbound & Inbound Email settings
    resend_api_key: str = ""
    brevo_api_key: str = ""
    gmail_relay_url: str = ""
    gmail_relay_secret: str = ""
    email_from: str = "Myntra AI Shopping <noreply@myntra-ai-demo.local>"
    email_reply_to_domain: str = ""
    app_base_url: str = "http://localhost:5173"
    inbound_email_webhook_secret: str = ""
    # Bonus Task 5: Configurable abandoned cart reminder interval (default 2 minutes for live demo)
    abandoned_cart_minutes: int = 2
    abandoned_cart_poll_seconds: int = 30


def get_settings() -> Settings:
    """Load and validate current settings from the environment."""
    raw_db_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_db_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy `.env.example` to `.env` and "
            "configure your PostgreSQL connection string."
        )

    app_env = os.getenv("APP_ENV", "development").strip()
    jwt_secret = os.getenv("JWT_SECRET_KEY", "").strip()
    if not jwt_secret:
        if app_env.lower() == "production":
            raise RuntimeError("JWT_SECRET_KEY must be set in production.")
        jwt_secret = "dev-only-jwt-secret-set-JWT_SECRET_KEY-in-env"

    return Settings(
        database_url=normalize_database_url(raw_db_url),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        # Verified live Google Gemini model supporting function calling (see README.md)
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
        app_env=app_env,
        log_level=os.getenv("LOG_LEVEL", "INFO").strip(),
        email_mode=os.getenv("EMAIL_MODE", "log").strip().lower(),
        smtp_host=os.getenv("SMTP_HOST", "").strip(),
        smtp_port=int(os.getenv("SMTP_PORT", "587")),
        smtp_user=os.getenv("SMTP_USER", "").strip(),
        smtp_password=os.getenv("SMTP_PASSWORD", "").strip(),
        smtp_from_email=os.getenv("SMTP_FROM_EMAIL", "noreply@myntra-ai-demo.local").strip(),
        admin_api_key=os.getenv("ADMIN_API_KEY", "dev-admin-key").strip(),
        jwt_secret_key=jwt_secret,
        jwt_expire_minutes=int(os.getenv("JWT_EXPIRE_MINUTES", "1440")),
        resend_api_key=os.getenv("RESEND_API_KEY", "").strip(),
        brevo_api_key=os.getenv("BREVO_API_KEY", "").strip(),
        gmail_relay_url=os.getenv("GMAIL_RELAY_URL", "").strip(),
        gmail_relay_secret=os.getenv("GMAIL_RELAY_SECRET", "").strip(),
        email_from=os.getenv(
            "EMAIL_FROM",
            os.getenv("SMTP_FROM_EMAIL", "Myntra AI Shopping <noreply@myntra-ai-demo.local>"),
        ).strip(),
        email_reply_to_domain=os.getenv("EMAIL_REPLY_TO_DOMAIN", "").strip(),
        app_base_url=os.getenv("APP_BASE_URL", "http://localhost:5173").strip(),
        inbound_email_webhook_secret=os.getenv("INBOUND_EMAIL_WEBHOOK_SECRET", "").strip(),
        abandoned_cart_minutes=max(1, int(os.getenv("ABANDONED_CART_MINUTES", "2"))),
        abandoned_cart_poll_seconds=max(10, int(os.getenv("ABANDONED_CART_POLL_SECONDS", "30"))),
    )
