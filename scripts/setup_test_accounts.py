"""
Requirement 6: Dedicated Test Customer & Test Store/Admin Account Setup Utility.

Creates or updates separate test accounts (never using personal credentials and
never hardcoding real passwords in source code or README):
  1. Test Customer (`role='CUSTOMER'`) — can login, search products, manage cart,
     place orders, track orders, and initiate returns.
  2. Test Store/Admin (`role='ADMIN'`) — can access Admin Dashboard, inspect orders,
     returns, support tickets, tool logs, and analytics.

Passwords are generated dynamically with `secrets` (or entered interactively) and
only bcrypt hashes are persisted in PostgreSQL.

Usage:
    # Auto-generate strong temporary passwords and print them once:
    python scripts/setup_test_accounts.py

    # Use a real second Gmail address for the test customer (for live email testing):
    python scripts/setup_test_accounts.py --customer-email your.second.gmail@gmail.com --admin-email store.admin.test@example.com

    # Reset passwords for existing test accounts:
    python scripts/setup_test_accounts.py --reset-passwords
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

from sqlalchemy import func, select

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.database import create_session
from backend.app.models import Customer
from backend.app.utils.security import hash_password, verify_password


def _generate_strong_temp_password() -> str:
    """Generate a high-entropy temporary password meeting strong complexity rules."""
    return f"MynTest!{secrets.token_urlsafe(10)}9"


def _upsert_account(
    db,
    *,
    name: str,
    email: str,
    phone: str,
    city: str,
    address: str,
    role: str,
    password: str | None,
    reset_password: bool,
) -> tuple[Customer, str | None, str]:
    clean_email = email.strip().lower()
    existing = db.scalar(select(Customer).where(func.lower(Customer.email) == clean_email))
    if existing is not None:
        existing.role = role
        existing.is_active = True
        if reset_password or not existing.password_hash:
            new_pw = password or _generate_strong_temp_password()
            existing.password_hash = hash_password(new_pw)
            db.commit()
            db.refresh(existing)
            assert verify_password(new_pw, existing.password_hash)
            return existing, new_pw, "UPDATED_PASSWORD"
        db.commit()
        db.refresh(existing)
        return existing, None, "ALREADY_EXISTS"

    new_pw = password or _generate_strong_temp_password()
    user = Customer(
        name=name.strip(),
        email=clean_email,
        phone=phone.strip(),
        city=city.strip(),
        delivery_address=address.strip(),
        password_hash=hash_password(new_pw),
        role=role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    assert verify_password(new_pw, user.password_hash)
    return user, new_pw, "CREATED"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bootstrap separate Test Customer and Test Store/Admin accounts."
    )
    parser.add_argument(
        "--customer-email",
        default="test.customer.myntra@example.com",
        help="Email for the dedicated test customer account (use your 2nd Gmail for live email tests).",
    )
    parser.add_argument("--customer-name", default="Test Shopper Demo")
    parser.add_argument("--customer-phone", default="+91-9000001111")
    parser.add_argument(
        "--customer-address",
        default="201 Indiranagar 100 Feet Road, Bengaluru, Karnataka 560038",
    )
    parser.add_argument("--customer-password", default=None)

    parser.add_argument(
        "--admin-email",
        default="test.storeadmin.myntra@example.com",
        help="Email for the dedicated test store/admin account.",
    )
    parser.add_argument("--admin-name", default="Store Admin Demo")
    parser.add_argument("--admin-phone", default="+91-9000002222")
    parser.add_argument("--admin-password", default=None)

    parser.add_argument(
        "--reset-passwords",
        action="store_true",
        help="Rotate temporary passwords if the test accounts already exist.",
    )
    args = parser.parse_args()

    with create_session() as db:
        cust, cust_pw, cust_state = _upsert_account(
            db,
            name=args.customer_name,
            email=args.customer_email,
            phone=args.customer_phone,
            city="Bengaluru",
            address=args.customer_address,
            role="CUSTOMER",
            password=args.customer_password,
            reset_password=args.reset_passwords,
        )
        admin, admin_pw, admin_state = _upsert_account(
            db,
            name=args.admin_name,
            email=args.admin_email,
            phone=args.admin_phone,
            city="Bengaluru",
            address="Myntra Store Operations HQ, Bengaluru",
            role="ADMIN",
            password=args.admin_password,
            reset_password=args.reset_passwords,
        )

    print("=" * 72)
    print("DEDICATED TEST ACCOUNTS READY (SEPARATE FROM PERSONAL ACCOUNTS)")
    print("=" * 72)
    print(
        f"[CUSTOMER] status={cust_state} | id={cust.customer_id} | store_id={cust.store_id} "
        f"| email={cust.email} | role={cust.role}"
    )
    if cust_pw:
        print(f"           temporary_password={cust_pw}")
    else:
        print("           password unchanged (re-run with --reset-passwords to rotate)")
    print("-" * 72)
    print(
        f"[ADMIN]    status={admin_state} | id={admin.customer_id} | store_id={admin.store_id} "
        f"| email={admin.email} | role={admin.role}"
    )
    if admin_pw:
        print(f"           temporary_password={admin_pw}")
    else:
        print("           password unchanged (re-run with --reset-passwords to rotate)")
    print("=" * 72)
    print("Keep these temporary credentials private and NEVER commit them to Git.")


if __name__ == "__main__":
    main()
