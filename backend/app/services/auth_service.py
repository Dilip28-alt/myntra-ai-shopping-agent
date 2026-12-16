"""
Phase 2 & Phase 8 Multi-Store Authentication & Store Invitation Service.

Handles:
- Create a New Store (`register_new_store_service`): creates a brand-new `stores` record
  with a unique `store_id`, creates the store owner `ADMIN` bound strictly to that new
  `store_id`, and logs them into their dedicated store dashboard.
- Join Existing Store (`register_admin_service`): validates a hashed backend invitation
  code under `FOR UPDATE` row lock and binds the new `ADMIN` strictly to `invite.store_id`
  (never falling back to Store #1 or any hardcoded `store_id`).
- Customer registration (`register_customer_service`): binds customer to the selected
  active store (`store_id`) with bcrypt password hashing.
- Customer & Admin login (`login_user_service`): bcrypt verification + role enforcement +
  server-side `auth_sessions` JWT issuance carrying `store_id`.
- Secure logout (`logout_session_service`) and store-scoped admin invitation management.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import AdminInvitationCode, AuthSession, Customer, Store
from backend.app.schemas.auth import (
    AdminRegisterRequest,
    AuthTokenResponse,
    AuthUserOut,
    CreatedInvitationOut,
    CustomerRegisterRequest,
    InvitationCodeOut,
    LoginRequest,
    LogoutResponse,
    StoreOut,
    StoreRegisterRequest,
)
from backend.app.utils.exceptions import (
    AccessDeniedError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from backend.app.utils.security import (
    create_access_token,
    generate_invite_code,
    hash_invite_code,
    hash_password,
    verify_password,
)


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _generate_unique_store_slug(db: Session, store_name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", store_name.strip().lower()).strip("-") or "store"
    base = base[:140]
    candidate = base
    for _ in range(10):
        exists = db.scalar(select(Store.store_id).where(Store.slug == candidate))
        if exists is None:
            return candidate
        candidate = f"{base}-{secrets.token_hex(3)}"
    return f"{base}-{secrets.token_hex(6)}"


def build_auth_user_out(db: Session, user: Customer) -> AuthUserOut:
    """Serialize an authenticated user along with their server-verified store name."""
    store = db.get(Store, user.store_id)
    store_name = store.name if store is not None else f"Store #{user.store_id}"
    return AuthUserOut(
        customer_id=user.customer_id,
        store_id=user.store_id,
        store_name=store_name,
        name=user.name,
        email=user.email,
        phone=user.phone,
        city=user.city,
        delivery_address=user.delivery_address,
        role=user.role,
        is_active=user.is_active,
    )


def _issue_session_token(db: Session, user: Customer) -> AuthTokenResponse:
    """Create a signed JWT carrying `store_id` and persist its `jti` in `auth_sessions`."""
    token, jti, expires_at = create_access_token(
        user_id=user.customer_id,
        role=user.role,
        email=user.email,
        store_id=user.store_id,
    )
    session_row = AuthSession(
        jti=jti,
        user_id=user.customer_id,
        role=user.role,
        expires_at=expires_at,
    )
    db.add(session_row)
    db.commit()
    return AuthTokenResponse(
        access_token=token,
        token_type="bearer",
        expires_at=expires_at,
        user=build_auth_user_out(db, user),
    )


def _serialize_invite(inv: AdminInvitationCode) -> InvitationCodeOut:
    now = datetime.now(timezone.utc)
    expired = inv.expires_at is not None and now > inv.expires_at
    active = inv.revoked_at is None and (not expired) and inv.uses_count < inv.max_uses
    return InvitationCodeOut(
        invite_id=inv.invite_id,
        store_id=inv.store_id,
        code_prefix=inv.code_prefix,
        label=inv.label,
        max_uses=inv.max_uses,
        uses_count=inv.uses_count,
        expires_at=inv.expires_at,
        revoked_at=inv.revoked_at,
        created_at=inv.created_at,
        is_active=active,
    )


def list_public_stores_service(db: Session) -> list[StoreOut]:
    """List active stores so customers can select which store they are joining."""
    rows = db.scalars(
        select(Store).where(Store.is_active.is_(True)).order_by(Store.store_id.asc())
    ).all()
    return [StoreOut.model_validate(r) for r in rows]


def register_new_store_service(db: Session, payload: StoreRegisterRequest) -> AuthTokenResponse:
    """
    Create a brand-new independent store + owner ADMIN account bound strictly to the
    newly generated `store_id`. Never reuses an existing store or hardcoded `store_id`.
    """
    email = _normalize_email(str(payload.email))
    existing = db.scalar(select(Customer).where(func.lower(Customer.email) == email))
    if existing is not None:
        raise ConflictError("An account with this email address already exists. Please log in instead.")

    clean_store_name = payload.store_name.strip()
    if len(clean_store_name) < 2:
        raise ValidationError("Store name must be at least 2 characters long.")

    slug = _generate_unique_store_slug(db, clean_store_name)
    new_store = Store(
        name=clean_store_name,
        slug=slug,
        owner_email=email,
        is_active=True,
    )
    db.add(new_store)
    db.flush()  # Generates unique new_store.store_id

    admin_user = Customer(
        store_id=new_store.store_id,
        name=payload.name.strip(),
        email=email,
        phone=(payload.phone or "+91-9000000000").strip(),
        city="Bengaluru",
        delivery_address=f"{clean_store_name} HQ",
        password_hash=hash_password(payload.password),
        role="ADMIN",
        is_active=True,
    )
    db.add(admin_user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("An account with this email address already exists.") from exc

    return _issue_session_token(db, admin_user)


def register_customer_service(db: Session, payload: CustomerRegisterRequest) -> AuthTokenResponse:
    """Register a new CUSTOMER account bound to an active store and return a live session."""
    email = _normalize_email(str(payload.email))
    existing = db.scalar(select(Customer).where(func.lower(Customer.email) == email))
    if existing is not None:
        raise ConflictError("An account with this email address already exists. Please log in instead.")

    target_store_id = payload.store_id if payload.store_id is not None else 1
    store = db.get(Store, target_store_id)
    if store is None or not store.is_active:
        raise NotFoundError(f"Store #{target_store_id} was not found or is inactive.")

    city = payload.city.strip() or "Bengaluru"
    address = payload.delivery_address.strip() or f"{city}, India"

    customer = Customer(
        store_id=store.store_id,
        name=payload.name.strip(),
        email=email,
        phone=payload.phone.strip(),
        city=city,
        delivery_address=address,
        password_hash=hash_password(payload.password),
        role="CUSTOMER",
        is_active=True,
    )
    db.add(customer)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("An account with this email address already exists.") from exc

    return _issue_session_token(db, customer)


def register_admin_service(db: Session, payload: AdminRegisterRequest) -> AuthTokenResponse:
    """
    Join an EXISTING store as an ADMIN strictly using a valid backend invitation code.

    Locks the `admin_invitation_codes` row (`FOR UPDATE`) and associates the new admin
    strictly with `invite.store_id` (never hardcoded and never falling back to Store #1).
    """
    email = _normalize_email(str(payload.email))
    existing = db.scalar(select(Customer).where(func.lower(Customer.email) == email))
    if existing is not None:
        raise ConflictError("An account with this email address already exists.")

    code_hash = hash_invite_code(payload.invitation_code)
    invite = db.scalar(
        select(AdminInvitationCode)
        .where(AdminInvitationCode.code_hash == code_hash)
        .with_for_update()
    )

    now = datetime.now(timezone.utc)
    if invite is None:
        raise AccessDeniedError("Invalid admin invitation code.")
    if invite.revoked_at is not None:
        raise AccessDeniedError("This admin invitation code has been revoked.")
    if invite.expires_at is not None and now > invite.expires_at:
        raise AccessDeniedError("This admin invitation code has expired.")
    if invite.uses_count >= invite.max_uses:
        raise AccessDeniedError("This admin invitation code has already reached its usage limit.")

    target_store = db.get(Store, invite.store_id)
    if target_store is None or not target_store.is_active:
        raise AccessDeniedError("The store associated with this invitation code is no longer active.")

    admin_user = Customer(
        store_id=target_store.store_id,
        name=payload.name.strip(),
        email=email,
        phone=payload.phone.strip(),
        city="Bengaluru",
        delivery_address=f"{target_store.name} Admin HQ",
        password_hash=hash_password(payload.password),
        role="ADMIN",
        is_active=True,
    )
    db.add(admin_user)
    invite.uses_count += 1
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("An account with this email address already exists.") from exc

    return _issue_session_token(db, admin_user)


def login_user_service(db: Session, payload: LoginRequest, *, expected_role: str) -> AuthTokenResponse:
    """Authenticate an existing CUSTOMER or ADMIN account with bcrypt password verification."""
    email = _normalize_email(str(payload.email))
    user = db.scalar(select(Customer).where(func.lower(Customer.email) == email))

    if user is None or not verify_password(payload.password, user.password_hash):
        raise AuthenticationError("Invalid email address or password.")
    if not user.is_active:
        raise AccessDeniedError("This account has been deactivated.")
    if user.role != expected_role:
        if expected_role == "ADMIN":
            raise AccessDeniedError("This account does not have administrator privileges. Please use Customer Login.")
        raise AccessDeniedError("Administrator accounts must sign in using Admin Login.")

    store = db.get(Store, user.store_id)
    if store is None or not store.is_active:
        raise AccessDeniedError("Your store is currently inactive.")

    return _issue_session_token(db, user)


def logout_session_service(db: Session, *, jti: str) -> LogoutResponse:
    """Immediately revoke the current JWT session in PostgreSQL."""
    session_row = db.scalar(select(AuthSession).where(AuthSession.jti == jti))
    if session_row is not None and session_row.revoked_at is None:
        session_row.revoked_at = datetime.now(timezone.utc)
        db.commit()
    return LogoutResponse(logged_out=True, message="You have been securely logged out.")


def create_admin_invitation_service(
    db: Session,
    *,
    created_by_id: int | None,
    store_id: int | None = None,
    label: str = "Admin Invitation",
    max_uses: int = 1,
    expires_in_days: int | None = 7,
    custom_raw_code: str | None = None,
) -> CreatedInvitationOut:
    """Create a hashed, revocable admin invitation code strictly scoped to `store_id`."""
    resolved_store_id = store_id
    if resolved_store_id is None and created_by_id is not None:
        creator = db.get(Customer, created_by_id)
        if creator is not None:
            resolved_store_id = creator.store_id
    if resolved_store_id is None:
        resolved_store_id = 1

    store = db.get(Store, resolved_store_id)
    if store is None or not store.is_active:
        raise NotFoundError(f"Store #{resolved_store_id} was not found or is inactive.")

    raw_code = (custom_raw_code.strip().upper() if custom_raw_code else generate_invite_code())
    if len(raw_code) < 6:
        raise ValidationError("Invitation code must be at least 6 characters long.")

    code_hash = hash_invite_code(raw_code)
    existing = db.scalar(select(AdminInvitationCode).where(AdminInvitationCode.code_hash == code_hash))
    if existing is not None:
        raise ConflictError("That invitation code already exists.")

    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=expires_in_days)
        if expires_in_days is not None
        else None
    )
    invite = AdminInvitationCode(
        store_id=store.store_id,
        code_hash=code_hash,
        code_prefix=raw_code[:12],
        label=label.strip() or "Admin Invitation",
        created_by_id=created_by_id,
        max_uses=max_uses,
        uses_count=0,
        expires_at=expires_at,
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)

    return CreatedInvitationOut(
        invitation=_serialize_invite(invite),
        raw_code=raw_code,
    )


def list_admin_invitations_service(db: Session, *, store_id: int | None = None) -> list[InvitationCodeOut]:
    stmt = select(AdminInvitationCode)
    if store_id is not None:
        stmt = stmt.where(AdminInvitationCode.store_id == store_id)
    rows = db.scalars(stmt.order_by(AdminInvitationCode.created_at.desc())).all()
    return [_serialize_invite(r) for r in rows]


def revoke_admin_invitation_service(
    db: Session,
    *,
    invite_id: int,
    store_id: int | None = None,
) -> InvitationCodeOut:
    invite = db.get(AdminInvitationCode, invite_id)
    if invite is None or (store_id is not None and invite.store_id != store_id):
        raise NotFoundError(f"Admin invitation #{invite_id} was not found.")
    if invite.revoked_at is None:
        invite.revoked_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(invite)
    return _serialize_invite(invite)
