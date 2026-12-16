"""
Pydantic v2 schemas for Phase 2 Authentication & Admin Invitation Codes.

Security notes:
- `CustomerRegisterRequest` intentionally has NO `role` field so a customer
  can never supply `role: "ADMIN"` to escalate privileges.
- `AdminRegisterRequest` strictly requires `invitation_code`, which is validated
  only against hashed records in PostgreSQL on the backend.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class StoreOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    store_id: int
    name: str
    slug: str
    is_active: bool = True
    created_at: datetime | None = None


class StoreRegisterRequest(BaseModel):
    """Create a brand-new independent store + owner ADMIN account."""

    store_name: str = Field(..., min_length=2, max_length=160, description="New store name")
    name: str = Field(..., min_length=2, max_length=120, description="Store owner full name")
    email: EmailStr = Field(..., description="Store admin email address")
    phone: str = Field(default="+91-9000000000", min_length=7, max_length=20, description="Phone number")
    password: str = Field(..., min_length=8, max_length=128, description="Password (min 8 characters)")
    confirm_password: str = Field(..., min_length=8, max_length=128)

    @model_validator(mode="after")
    def passwords_must_match(self) -> StoreRegisterRequest:
        if self.password != self.confirm_password:
            raise ValueError("Password and confirm password do not match.")
        return self


class CustomerRegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120, description="Full name")
    email: EmailStr = Field(..., description="Registered email address")
    phone: str = Field(..., min_length=7, max_length=20, description="Phone number")
    password: str = Field(..., min_length=8, max_length=128, description="Password (min 8 characters)")
    confirm_password: str = Field(..., min_length=8, max_length=128)
    city: str = Field(default="Bengaluru", min_length=2, max_length=100)
    delivery_address: str = Field(default="", max_length=500)
    store_id: int | None = Field(default=None, ge=1, description="Target store ID")

    @model_validator(mode="after")
    def passwords_must_match(self) -> CustomerRegisterRequest:
        if self.password != self.confirm_password:
            raise ValueError("Password and confirm password do not match.")
        return self


class AdminRegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120, description="Admin full name")
    email: EmailStr = Field(..., description="Admin email address")
    phone: str = Field(..., min_length=7, max_length=20, description="Phone number")
    password: str = Field(..., min_length=8, max_length=128, description="Password (min 8 characters)")
    confirm_password: str = Field(..., min_length=8, max_length=128)
    invitation_code: str = Field(..., min_length=6, max_length=120, description="Admin invitation code")

    @model_validator(mode="after")
    def passwords_must_match(self) -> AdminRegisterRequest:
        if self.password != self.confirm_password:
            raise ValueError("Password and confirm password do not match.")
        return self


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class AuthUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    customer_id: int
    store_id: int
    store_name: str = ""
    name: str
    email: str
    phone: str
    city: str
    delivery_address: str
    role: str
    is_active: bool = True


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: AuthUserOut


class LogoutResponse(BaseModel):
    logged_out: bool
    message: str


class CreateInvitationRequest(BaseModel):
    label: str = Field(default="Admin Invitation", min_length=2, max_length=120)
    max_uses: int = Field(default=1, ge=1, le=20)
    expires_in_days: int | None = Field(default=7, ge=1, le=90)


class InvitationCodeOut(BaseModel):
    invite_id: int
    store_id: int
    code_prefix: str
    label: str
    max_uses: int
    uses_count: int
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime
    is_active: bool


class CreatedInvitationOut(BaseModel):
    invitation: InvitationCodeOut
    raw_code: str
    warning: str = "Copy this invitation code now — it will not be shown again."
