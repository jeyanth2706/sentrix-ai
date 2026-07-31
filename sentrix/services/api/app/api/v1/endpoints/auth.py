"""Authentication: registration, login, OTP, MFA, token rotation."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, status
from sqlalchemy import and_, select

from app.api.deps import CurrentUserDep, DbSession
from app.core.config import settings
from app.core.exceptions import Conflict, NotFound, Unauthenticated, ValidationFailed
from app.core.logging import get_logger
from app.core.permissions import ROLE_LABELS, permissions_for_roles
from app.core.security import (
    create_token,
    hash_password,
    new_id,
    verify_password,
)
from app.models.billing import Subscription
from app.models.enums import OrgStatus, PlanCode, SubscriptionStatus
from app.models.tenancy import Membership, Organization, RefreshToken, Site, User
from app.schemas.common import OkResponse
from app.schemas.tenancy import (
    CurrentUser,
    LoginRequest,
    OTPRequest,
    OTPVerify,
    PasswordChange,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)
from app.services.audit import AuditAction, AuditService

log = get_logger(__name__)
router = APIRouter()

# Dev-only OTP store. Production uses Redis with a TTL and per-number throttling.
_otp_store: dict[str, tuple[str, datetime, int]] = {}


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "org"
    return f"{base}-{secrets.token_hex(3)}"


async def _issue_tokens(
    db: DbSession,
    user: User,
    org_id: uuid.UUID | None,
    *,
    mfa: bool,
    request: Request | None = None,
) -> TokenPair:
    roles: list[str] = []
    site_scope = None
    gated = False
    if org_id:
        m = (
            await db.execute(
                select(Membership).where(
                    and_(
                        Membership.user_id == user.id,
                        Membership.org_id == org_id,
                        Membership.revoked_at.is_(None),
                    )
                )
            )
        ).scalar_one_or_none()
        if m:
            roles = [m.role_name]
            site_scope = m.site_scope
            gated = m.gated_allowed

    perms = permissions_for_roles(roles)
    access = create_token(
        str(user.id),
        "access",
        org_id=str(org_id) if org_id else None,
        roles=roles,
        scopes=sorted(perms),
        site_scope=site_scope,
        mfa=mfa,
        gated=gated,
    )
    raw_refresh = secrets.token_urlsafe(48)
    family = new_id()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hashlib.sha256(raw_refresh.encode()).hexdigest(),
            family_id=family,
            user_agent=(request.headers.get("user-agent") if request else None),
            ip_address=(request.client.host if request and request.client else None),
            expires_at=datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        )
    )
    await db.flush()
    return TokenPair(
        access_token=access,
        refresh_token=raw_refresh,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        mfa_required=user.mfa_enabled and not mfa,
    )


@router.post(
    "/register",
    response_model=TokenPair,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new organisation and its first user",
)
async def register(payload: RegisterRequest, db: DbSession, request: Request) -> TokenPair:
    """Creates the user, the organisation, an Owner membership, a default site
    and a Free-tier subscription — everything needed to start onboarding
    cameras immediately."""
    existing = (
        await db.execute(
            select(User).where(
                and_(
                    (User.email == payload.email) | (User.phone == payload.phone),
                    User.deleted_at.is_(None),
                )
            )
        )
    ).scalar_one_or_none()
    if existing:
        raise Conflict(
            "An account already exists with this email address or mobile number.",
            hints=["Sign in instead, or use the password-reset flow."],
        )

    user = User(
        email=payload.email,
        phone=payload.phone,
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
        preferred_language=payload.preferred_language,
    )
    db.add(user)
    await db.flush()

    org = Organization(
        legal_name=payload.organization_name,
        display_name=payload.organization_name,
        slug=_slugify(payload.organization_name),
        status=OrgStatus.TRIAL,
        vertical=payload.vertical,
        primary_language=payload.preferred_language,
        trial_ends_at=datetime.now(UTC) + timedelta(days=14),
    )
    db.add(org)
    await db.flush()

    db.add(
        Membership(
            user_id=user.id,
            org_id=org.id,
            role_name="owner",
            accepted_at=datetime.now(UTC),
            gated_allowed=False,
        )
    )

    site = Site(
        org_id=org.id,
        name=f"{payload.organization_name} — Main",
        vertical=payload.vertical,
        languages=[payload.preferred_language]
        + (["en"] if payload.preferred_language != "en" else []),
    )
    db.add(site)
    await db.flush()

    now = datetime.now(UTC)
    db.add(
        Subscription(
            org_id=org.id,
            site_id=site.id,
            plan_code=PlanCode.FREE,
            status=SubscriptionStatus.TRIALING,
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
            trial_ends_at=now + timedelta(days=14),
        )
    )

    await AuditService(db).record(
        AuditAction.ORG_CREATED,
        org_id=org.id,
        actor_id=user.id,
        resource_type="organization",
        resource_id=org.id,
        ip_address=request.client.host if request.client else None,
        meta={"organization": org.display_name, "vertical": payload.vertical},
    )
    log.info("org_registered", org=org.slug, user=str(user.id))
    return await _issue_tokens(db, user, org.id, mfa=False, request=request)


@router.post("/login", response_model=TokenPair, summary="Sign in with a password")
async def login(payload: LoginRequest, db: DbSession, request: Request) -> TokenPair:
    stmt = select(User).where(User.deleted_at.is_(None))
    stmt = stmt.where(User.email == payload.email if payload.email else User.phone == payload.phone)
    user = (await db.execute(stmt)).scalar_one_or_none()
    audit = AuditService(db)
    ip = request.client.host if request.client else None

    if not user or not user.password_hash:
        await audit.record(
            AuditAction.LOGIN_FAILED,
            actor_type="anonymous",
            ip_address=ip,
            meta={"identifier": payload.email or payload.phone, "reason": "no_such_user"},
        )
        await db.commit()
        raise Unauthenticated("Incorrect credentials.")

    if user.locked_until and user.locked_until > datetime.now(UTC):
        mins = int((user.locked_until - datetime.now(UTC)).total_seconds() / 60) + 1
        raise Unauthenticated(
            f"This account is temporarily locked after repeated failed attempts. "
            f"Try again in {mins} minute(s)."
        )

    if not verify_password(payload.password, user.password_hash):
        user.failed_attempts += 1
        attempts = user.failed_attempts
        if attempts >= settings.MAX_LOGIN_ATTEMPTS:
            user.locked_until = datetime.now(UTC) + timedelta(minutes=settings.LOCKOUT_MINUTES)
            user.failed_attempts = 0
        await audit.record(
            AuditAction.LOGIN_FAILED,
            actor_id=user.id,
            ip_address=ip,
            meta={"reason": "bad_password", "attempts": attempts},
        )
        # Commit before raising: the request-scoped session rolls back on an
        # exception, which would silently discard the counter and leave
        # brute-force protection inoperative.
        await db.commit()
        raise Unauthenticated("Incorrect credentials.")

    mfa_ok = True
    if user.mfa_enabled:
        if not payload.mfa_code:
            return TokenPair(access_token="", refresh_token="", expires_in=0, mfa_required=True)
        mfa_ok = _verify_totp(user.mfa_secret, payload.mfa_code)
        if not mfa_ok:
            raise Unauthenticated("Incorrect authentication code.")
        user.mfa_verified_at = datetime.now(UTC)

    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = datetime.now(UTC)

    membership = (
        await db.execute(
            select(Membership)
            .where(and_(Membership.user_id == user.id, Membership.revoked_at.is_(None)))
            .limit(1)
        )
    ).scalar_one_or_none()

    await audit.record(
        AuditAction.LOGIN_SUCCESS,
        org_id=membership.org_id if membership else None,
        actor_id=user.id,
        ip_address=ip,
        user_agent=request.headers.get("user-agent"),
        meta={"mfa": user.mfa_enabled},
    )
    return await _issue_tokens(
        db,
        user,
        membership.org_id if membership else None,
        mfa=mfa_ok and user.mfa_enabled,
        request=request,
    )


@router.post("/otp/request", response_model=OkResponse, summary="Request a login OTP")
async def request_otp(payload: OTPRequest, db: DbSession) -> OkResponse:
    """Mobile-first sign-in. In production the code is delivered through a
    DLT-registered template via MSG91 or Gupshup."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    _otp_store[payload.phone] = (code, datetime.now(UTC) + timedelta(minutes=5), 0)
    log.info("otp_issued", phone=payload.phone[-4:], provider=settings.SMS_PROVIDER)
    msg = "A 6-digit code has been sent to your mobile number."
    if settings.ENV == "local":
        msg += f" (development mode — code is {code})"
    return OkResponse(message=msg)


@router.post("/otp/verify", response_model=TokenPair, summary="Verify an OTP and sign in")
async def verify_otp(payload: OTPVerify, db: DbSession, request: Request) -> TokenPair:
    entry = _otp_store.get(payload.phone)
    if not entry:
        raise Unauthenticated("No code was requested for this number, or it has expired.")
    code, expires, attempts = entry
    if datetime.now(UTC) > expires:
        _otp_store.pop(payload.phone, None)
        raise Unauthenticated("That code has expired. Request a new one.")
    if attempts >= 3:
        _otp_store.pop(payload.phone, None)
        raise Unauthenticated("Too many incorrect attempts. Request a new code.")
    if payload.code != code:
        _otp_store[payload.phone] = (code, expires, attempts + 1)
        raise Unauthenticated("Incorrect code.")

    _otp_store.pop(payload.phone, None)
    user = (
        await db.execute(
            select(User).where(and_(User.phone == payload.phone, User.deleted_at.is_(None)))
        )
    ).scalar_one_or_none()
    if not user:
        raise NotFound("No account is registered with this mobile number.")

    user.last_login_at = datetime.now(UTC)
    membership = (
        await db.execute(
            select(Membership)
            .where(and_(Membership.user_id == user.id, Membership.revoked_at.is_(None)))
            .limit(1)
        )
    ).scalar_one_or_none()
    await AuditService(db).record(
        AuditAction.LOGIN_SUCCESS,
        org_id=membership.org_id if membership else None,
        actor_id=user.id,
        meta={"method": "otp"},
    )
    return await _issue_tokens(
        db, user, membership.org_id if membership else None, mfa=True, request=request
    )


@router.post("/refresh", response_model=TokenPair, summary="Rotate a refresh token")
async def refresh(payload: RefreshRequest, db: DbSession, request: Request) -> TokenPair:
    """Rotating refresh tokens with reuse detection: presenting a token that
    has already been used revokes the entire family, which is how stolen-token
    replay is caught."""
    digest = hashlib.sha256(payload.refresh_token.encode()).hexdigest()
    token = (
        await db.execute(select(RefreshToken).where(RefreshToken.token_hash == digest))
    ).scalar_one_or_none()
    if not token:
        raise Unauthenticated("Invalid refresh token.")

    if token.used_at or token.revoked_at:
        family = (
            (
                await db.execute(
                    select(RefreshToken).where(RefreshToken.family_id == token.family_id)
                )
            )
            .scalars()
            .all()
        )
        for t in family:
            t.revoked_at = datetime.now(UTC)
        await AuditService(db).record(
            AuditAction.TOKEN_REUSE_DETECTED,
            actor_id=token.user_id,
            meta={"family_id": str(token.family_id)},
        )
        raise Unauthenticated(
            "This refresh token has already been used. For your security every "
            "session in this family has been signed out."
        )

    if token.expires_at < datetime.now(UTC):
        raise Unauthenticated("Refresh token has expired. Please sign in again.")

    token.used_at = datetime.now(UTC)
    user = await db.get(User, token.user_id)
    if not user or user.deleted_at:
        raise Unauthenticated("User no longer exists.")

    membership = (
        await db.execute(
            select(Membership)
            .where(and_(Membership.user_id == user.id, Membership.revoked_at.is_(None)))
            .limit(1)
        )
    ).scalar_one_or_none()
    return await _issue_tokens(
        db,
        user,
        membership.org_id if membership else None,
        mfa=user.mfa_enabled,
        request=request,
    )


@router.post("/logout", response_model=OkResponse, summary="Sign out")
async def logout(payload: RefreshRequest, db: DbSession, user: CurrentUserDep) -> OkResponse:
    digest = hashlib.sha256(payload.refresh_token.encode()).hexdigest()
    token = (
        await db.execute(select(RefreshToken).where(RefreshToken.token_hash == digest))
    ).scalar_one_or_none()
    if token:
        token.revoked_at = datetime.now(UTC)
    await AuditService(db).record(AuditAction.LOGOUT, org_id=user.org_id, actor_id=user.id)
    return OkResponse(message="Signed out.")


@router.get("/me", response_model=CurrentUser, summary="Current identity and permissions")
async def me(user: CurrentUserDep) -> CurrentUser:
    return user


@router.get("/roles", summary="Available roles and their permissions")
async def roles() -> dict[str, object]:
    from app.core.permissions import ROLE_PERMISSIONS

    return {
        "roles": [
            {
                "name": name,
                "label": ROLE_LABELS.get(name, name),
                "permission_count": len(perms),
                "permissions": sorted(perms),
            }
            for name, perms in ROLE_PERMISSIONS.items()
        ]
    }


@router.post("/password", response_model=OkResponse, summary="Change password")
async def change_password(
    payload: PasswordChange, db: DbSession, user: CurrentUserDep
) -> OkResponse:
    db_user = await db.get(User, user.id)
    if not db_user or not db_user.password_hash:
        raise NotFound("User not found.")
    if not verify_password(payload.current_password, db_user.password_hash):
        raise Unauthenticated("Your current password is incorrect.")
    db_user.password_hash = hash_password(payload.new_password)

    # Invalidate every existing session on password change.
    for t in (
        (
            await db.execute(
                select(RefreshToken).where(
                    and_(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
                )
            )
        )
        .scalars()
        .all()
    ):
        t.revoked_at = datetime.now(UTC)

    await AuditService(db).record(
        AuditAction.PASSWORD_CHANGED, org_id=user.org_id, actor_id=user.id
    )
    return OkResponse(message="Password updated. All other sessions have been signed out.")


@router.post("/mfa/enable", summary="Begin MFA enrolment")
async def enable_mfa(db: DbSession, user: CurrentUserDep) -> dict[str, str]:
    import base64

    db_user = await db.get(User, user.id)
    if not db_user:
        raise NotFound("User not found.")
    secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    db_user.mfa_secret = secret
    label = f"SentriX%20AI:{db_user.email or db_user.phone}"
    return {
        "secret": secret,
        "otpauth_url": f"otpauth://totp/{label}?secret={secret}&issuer=Gridvane%20AI%20Solutions",
        "message": (
            "Scan this in your authenticator app, then confirm with a code at /auth/mfa/confirm."
        ),
    }


@router.post("/mfa/confirm", response_model=OkResponse, summary="Confirm MFA enrolment")
async def confirm_mfa(code: str, db: DbSession, user: CurrentUserDep) -> OkResponse:
    db_user = await db.get(User, user.id)
    if not db_user or not db_user.mfa_secret:
        raise ValidationFailed("Start enrolment at /auth/mfa/enable first.")
    if not _verify_totp(db_user.mfa_secret, code):
        raise Unauthenticated("Incorrect authentication code.")
    db_user.mfa_enabled = True
    db_user.mfa_verified_at = datetime.now(UTC)
    await AuditService(db).record(AuditAction.MFA_ENABLED, org_id=user.org_id, actor_id=user.id)
    return OkResponse(message="Multi-factor authentication is now active.")


def _verify_totp(secret: str | None, code: str, window: int = 1) -> bool:
    """RFC 6238 TOTP, SHA-1, 6 digits, 30s step."""
    if not secret or not code:
        return False
    import base64
    import hmac
    import struct
    import time as _time

    try:
        padded = secret + "=" * (-len(secret) % 8)
        key = base64.b32decode(padded, casefold=True)
    except Exception:
        return False

    counter = int(_time.time()) // 30
    for drift in range(-window, window + 1):
        msg = struct.pack(">Q", counter + drift)
        digest = hmac.new(key, msg, hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
        if f"{value % 1_000_000:06d}" == code.strip():
            return True
    return False
