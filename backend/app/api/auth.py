"""
Phase 2 & Phase 8 Multi-Store Authentication API Router.

Provides five distinct authentication flows plus public store listing, logout & profile:
- GET  /api/stores                 (list active stores for customer registration)
- POST /api/auth/store/register    (Create a New Store + Owner ADMIN with unique store_id)
- POST /api/auth/admin/register    (Join an Existing Store using a valid invitation code)
- POST /api/auth/admin/login       (Log in as an existing Store ADMIN)
- POST /api/auth/customer/register (Register a new CUSTOMER for a selected store)
- POST /api/auth/customer/login    (Log in as an existing CUSTOMER)
- POST /api/auth/logout            (Revoke server-side JWT session)
- GET  /api/auth/me & GET /api/me
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.app.api.dependencies import get_current_session_and_user, get_current_user
from backend.app.database import get_db
from backend.app.models import AuthSession, Customer
from backend.app.schemas.auth import (
    AdminRegisterRequest,
    AuthTokenResponse,
    AuthUserOut,
    CustomerRegisterRequest,
    LoginRequest,
    LogoutResponse,
    StoreOut,
    StoreRegisterRequest,
)
from backend.app.schemas.shopping import CustomerOut
from backend.app.services.auth_service import (
    build_auth_user_out,
    list_public_stores_service,
    login_user_service,
    logout_session_service,
    register_admin_service,
    register_customer_service,
    register_new_store_service,
)

router = APIRouter(prefix="/api", tags=["Authentication"])


@router.get(
    "/stores",
    response_model=list[StoreOut],
    summary="List active stores available for customer registration",
)
def list_stores_endpoint(db: Session = Depends(get_db)) -> list[StoreOut]:
    return list_public_stores_service(db)


@router.post(
    "/auth/store/register",
    response_model=AuthTokenResponse,
    status_code=201,
    summary="Create a brand-new independent store and owner ADMIN account",
)
def register_new_store_endpoint(
    payload: StoreRegisterRequest,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    return register_new_store_service(db, payload)


@router.post(
    "/auth/customer/register",
    response_model=AuthTokenResponse,
    status_code=201,
    summary="Register a new CUSTOMER account for a store",
)
def register_customer_endpoint(
    payload: CustomerRegisterRequest,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    return register_customer_service(db, payload)


@router.post(
    "/auth/customer/login",
    response_model=AuthTokenResponse,
    summary="Log in as an existing CUSTOMER",
)
def login_customer_endpoint(
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    return login_user_service(db, payload, expected_role="CUSTOMER")


@router.post(
    "/auth/admin/register",
    response_model=AuthTokenResponse,
    status_code=201,
    summary="Join an existing store as an ADMIN using a valid backend invitation code",
)
def register_admin_endpoint(
    payload: AdminRegisterRequest,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    return register_admin_service(db, payload)


@router.post(
    "/auth/admin/login",
    response_model=AuthTokenResponse,
    summary="Log in as an existing Store ADMIN",
)
def login_admin_endpoint(
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    return login_user_service(db, payload, expected_role="ADMIN")


@router.post(
    "/auth/logout",
    response_model=LogoutResponse,
    summary="Securely revoke the current authentication session",
)
def logout_endpoint(
    session_and_user: tuple[AuthSession, Customer] = Depends(get_current_session_and_user),
    db: Session = Depends(get_db),
) -> LogoutResponse:
    session_row, _ = session_and_user
    return logout_session_service(db, jti=session_row.jti)


@router.get("/auth/me", response_model=AuthUserOut, summary="Get currently authenticated user with store info")
def get_auth_me(
    current_user: Customer = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AuthUserOut:
    return build_auth_user_out(db, current_user)


@router.get("/me", response_model=CustomerOut, summary="Get currently authenticated profile")
def get_me(current_user: Customer = Depends(get_current_user)) -> CustomerOut:
    return CustomerOut.model_validate(current_user)
