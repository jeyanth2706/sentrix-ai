"""Auth, organisation, site and user schemas."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import EmailStr, Field, field_validator, model_validator

from app.core.config import settings
from app.core.security import password_strength_errors
from app.schemas.common import (
    GeoPoint,
    HealthScore,
    IndianAddress,
    SentrixModel,
    validate_gstin,
    validate_indian_phone,
    validate_pan,
)


# ------------------------------------------------------------------- auth
class LoginRequest(SentrixModel):
    email: EmailStr | None = None
    phone: str | None = None
    password: str
    mfa_code: str | None = Field(default=None, pattern=r"^\d{6}$")

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return validate_indian_phone(v)

    @model_validator(mode="after")
    def _identifier_required(self) -> LoginRequest:
        if not self.email and not self.phone:
            raise ValueError("Provide either an email address or a mobile number.")
        return self


class OTPRequest(SentrixModel):
    phone: str

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return validate_indian_phone(v) or v


class OTPVerify(SentrixModel):
    phone: str
    code: str = Field(pattern=r"^\d{6}$")

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return validate_indian_phone(v) or v


class TokenPair(SentrixModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Access token lifetime, seconds")
    mfa_required: bool = False


class RefreshRequest(SentrixModel):
    refresh_token: str


class RegisterRequest(SentrixModel):
    full_name: str = Field(min_length=2, max_length=255)
    email: EmailStr
    phone: str
    password: str
    organization_name: str = Field(min_length=2, max_length=255)
    vertical: str | None = None
    preferred_language: str = Field(default="en", max_length=2)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return validate_indian_phone(v) or v

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        if errs := password_strength_errors(v):
            raise ValueError(" ".join(errs))
        return v

    @field_validator("preferred_language")
    @classmethod
    def _lang(cls, v: str) -> str:
        if v not in settings.SUPPORTED_LANGUAGES:
            raise ValueError(
                f"Unsupported language '{v}'. Supported: {', '.join(settings.SUPPORTED_LANGUAGES)}"
            )
        return v


class PasswordChange(SentrixModel):
    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _strength(cls, v: str) -> str:
        if errs := password_strength_errors(v):
            raise ValueError(" ".join(errs))
        return v


# -------------------------------------------------------------------- user
class UserBase(SentrixModel):
    full_name: str = Field(min_length=2, max_length=255)
    email: EmailStr | None = None
    phone: str | None = None
    preferred_language: str = "en"

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return validate_indian_phone(v)


class UserCreate(UserBase):
    role_name: str = "viewer"
    site_scope: list[uuid.UUID] | None = None
    password: str | None = None


class UserUpdate(SentrixModel):
    full_name: str | None = None
    preferred_language: str | None = None
    avatar_url: str | None = None


class UserOut(UserBase):
    id: uuid.UUID
    mfa_enabled: bool = False
    is_platform_admin: bool = False
    last_login_at: datetime | None = None
    created_at: datetime


class MembershipOut(SentrixModel):
    id: uuid.UUID
    user_id: uuid.UUID
    org_id: uuid.UUID
    role_name: str
    site_scope: list[str] | None = None
    camera_deny: list[str] = Field(default_factory=list)
    gated_allowed: bool = False
    accepted_at: datetime | None = None
    expires_at: datetime | None = None


class CurrentUser(SentrixModel):
    """Resolved identity for the active request."""

    id: uuid.UUID
    full_name: str
    email: str | None = None
    phone: str | None = None
    org_id: uuid.UUID | None = None
    org_name: str | None = None
    partner_id: uuid.UUID | None = None
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    site_scope: list[str] | None = None
    camera_deny: list[str] = Field(default_factory=list)
    preferred_language: str = "en"
    mfa: bool = False
    gated_allowed: bool = False
    is_platform_admin: bool = False


# ------------------------------------------------------------ organisation
class OrganizationBase(SentrixModel):
    legal_name: str = Field(min_length=2, max_length=255)
    display_name: str = Field(min_length=2, max_length=255)
    vertical: str | None = None
    gstin: str | None = None
    pan: str | None = None
    billing_address: IndianAddress | None = None
    primary_language: str = "en"
    timezone: str = settings.DEFAULT_TIMEZONE

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        return validate_gstin(v)

    @field_validator("pan")
    @classmethod
    def _pan(cls, v: str | None) -> str | None:
        return validate_pan(v)


class OrganizationCreate(OrganizationBase):
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9-]{3,64}$")


class OrganizationUpdate(SentrixModel):
    display_name: str | None = None
    vertical: str | None = None
    gstin: str | None = None
    billing_address: IndianAddress | None = None
    primary_language: str | None = None
    dpo_name: str | None = None
    dpo_email: EmailStr | None = None
    grievance_contact: str | None = None
    training_optin: bool | None = Field(
        default=None,
        description="Consent for customer video to be used in model training. "
        "Off by default, revocable at any time.",
    )

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        return validate_gstin(v)


class OrganizationOut(OrganizationBase):
    id: uuid.UUID
    slug: str
    status: str
    partner_id: uuid.UUID | None = None
    data_region: str
    allow_cross_border: bool
    training_optin: bool
    dpo_name: str | None = None
    dpo_email: str | None = None
    trial_ends_at: datetime | None = None
    created_at: datetime


# -------------------------------------------------------------------- site
class SiteCounts(SentrixModel):
    devices: int = 0
    channels_connected: int = 0
    channels_ai: int = Field(
        default=0, description="Cameras with at least one Skill enabled. Primary billing meter."
    )


class SiteComplianceSummary(SentrixModel):
    notice_generated: bool = False
    retention_days: int = settings.DEFAULT_RETENTION_DAYS_CLIP
    dpia_required: bool = False
    dpia_complete: bool = False
    gated_skills_enabled: int = 0


class SiteBase(SentrixModel):
    name: str = Field(min_length=2, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    vertical: str | None = None
    deployment_mode: str = "M2"
    address: IndianAddress | None = None
    geo: GeoPoint | None = None
    timezone: str = settings.DEFAULT_TIMEZONE
    languages: list[str] = Field(default_factory=lambda: ["en"])

    @field_validator("languages")
    @classmethod
    def _langs(cls, v: list[str]) -> list[str]:
        bad = [x for x in v if x not in settings.SUPPORTED_LANGUAGES]
        if bad:
            raise ValueError(f"Unsupported language(s): {', '.join(bad)}")
        return v or ["en"]


class SiteCreate(SiteBase):
    site_group_id: uuid.UUID | None = None


class SiteUpdate(SentrixModel):
    name: str | None = None
    code: str | None = None
    vertical: str | None = None
    address: IndianAddress | None = None
    geo: GeoPoint | None = None
    languages: list[str] | None = None
    floorplan_url: str | None = None


class SiteOut(SiteBase):
    id: uuid.UUID
    org_id: uuid.UUID
    site_group_id: uuid.UUID | None = None
    counts: SiteCounts = Field(default_factory=SiteCounts)
    health: HealthScore | None = None
    compliance: SiteComplianceSummary | None = None
    floorplan_url: str | None = None
    commissioned_at: datetime | None = None
    created_at: datetime


class SiteGroupCreate(SentrixModel):
    name: str = Field(min_length=2, max_length=255)
    parent_id: uuid.UUID | None = None


class SiteGroupOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    parent_id: uuid.UUID | None = None
    name: str
    path: str | None = None
    site_count: int = 0


# ------------------------------------------------------------------ apikey
class ApiKeyCreate(SentrixModel):
    name: str = Field(min_length=2, max_length=128)
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None


class ApiKeyOut(SentrixModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    scopes: list[str]
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="Full key. Shown exactly once — store it now.")
