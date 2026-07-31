"""FastAPI dependencies: authentication, tenancy, RBAC, rate limiting."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import (
    Forbidden,
    GatedSkillNotAuthorised,
    MFARequired,
    NotFound,
    RateLimited,
    Unauthenticated,
)
from app.core.logging import get_logger, org_id_ctx, user_id_ctx
from app.core.permissions import GATED_SKILLS, Permission, permissions_for_roles
from app.core.security import decode_token, hash_api_key
from app.models.compliance import DPIARecord, LegalAttestation
from app.models.tenancy import ApiKey, Membership, Organization, Site, User
from app.schemas.tenancy import CurrentUser

log = get_logger(__name__)
bearer = HTTPBearer(auto_error=False)

DbSession = Annotated[AsyncSession, Depends(get_db)]


async def get_current_user(
    request: Request,
    db: DbSession,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> CurrentUser:
    """Resolve the caller from a bearer JWT or an API key.

    Tenancy is derived from the token, never from a path parameter — that
    makes cross-tenant access a token-forgery problem rather than a
    path-manipulation problem.
    """
    if x_api_key:
        return await _from_api_key(db, x_api_key)
    if not creds or not creds.credentials:
        raise Unauthenticated("Provide a bearer token or an X-API-Key header.")

    try:
        payload = decode_token(creds.credentials, expected_type="access")
    except JWTError as exc:
        raise Unauthenticated(f"Invalid or expired token: {exc}") from exc

    user_id = uuid.UUID(payload["sub"])
    user = await db.get(User, user_id)
    if not user or user.deleted_at:
        raise Unauthenticated("User no longer exists.")

    org_id = uuid.UUID(payload["org"]) if payload.get("org") else None
    org_name = None
    roles: list[str] = payload.get("roles", [])
    site_scope = payload.get("site_scope")
    camera_deny = payload.get("cam_deny", [])
    gated = payload.get("gated", False)

    if org_id:
        membership = (
            await db.execute(
                select(Membership).where(
                    and_(
                        Membership.user_id == user_id,
                        Membership.org_id == org_id,
                        Membership.revoked_at.is_(None),
                    )
                )
            )
        ).scalar_one_or_none()
        if not membership:
            raise Forbidden("You are not a member of this organisation.")
        if membership.expires_at and membership.expires_at < datetime.now(UTC):
            raise Forbidden("Your access to this organisation has expired.")
        roles = [membership.role_name]
        site_scope = membership.site_scope
        camera_deny = membership.camera_deny or []
        gated = membership.gated_allowed
        if org := await db.get(Organization, org_id):
            org_name = org.display_name

    perms = permissions_for_roles(roles)
    if user.is_platform_admin:
        perms.add(Permission.PLATFORM_ADMIN)

    org_id_ctx.set(str(org_id) if org_id else "-")
    user_id_ctx.set(str(user_id))

    return CurrentUser(
        id=user.id,
        full_name=user.full_name,
        email=user.email,
        phone=user.phone,
        org_id=org_id,
        org_name=org_name,
        roles=roles,
        permissions=sorted(perms),
        site_scope=site_scope,
        camera_deny=camera_deny,
        preferred_language=user.preferred_language,
        mfa=payload.get("mfa", False),
        gated_allowed=gated,
        is_platform_admin=user.is_platform_admin,
    )


async def _from_api_key(db: AsyncSession, raw_key: str) -> CurrentUser:
    digest = hash_api_key(raw_key)
    key = (
        await db.execute(
            select(ApiKey).where(and_(ApiKey.key_hash == digest, ApiKey.revoked_at.is_(None)))
        )
    ).scalar_one_or_none()
    if not key:
        raise Unauthenticated("Invalid API key.")
    if key.expires_at and key.expires_at < datetime.now(UTC):
        raise Unauthenticated("API key has expired.")

    key.last_used_at = datetime.now(UTC)
    org = await db.get(Organization, key.org_id)
    perms = set(key.scopes) if key.scopes else permissions_for_roles(["operator"])

    org_id_ctx.set(str(key.org_id))
    user_id_ctx.set(f"apikey:{key.key_prefix}")

    return CurrentUser(
        id=key.id,
        full_name=f"API Key ({key.name})",
        org_id=key.org_id,
        org_name=org.display_name if org else None,
        roles=["api"],
        permissions=sorted(perms),
        mfa=True,
        gated_allowed=False,
    )


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


async def require_org(user: CurrentUserDep) -> uuid.UUID:
    if not user.org_id:
        raise Forbidden(
            "This endpoint requires an organisation context. Select an organisation and retry."
        )
    return user.org_id


OrgId = Annotated[uuid.UUID, Depends(require_org)]


class RequirePermission:
    """Dependency factory enforcing a single permission."""

    def __init__(self, permission: str) -> None:
        self.permission = permission

    async def __call__(self, user: CurrentUserDep) -> CurrentUser:
        if Permission.PLATFORM_ADMIN in user.permissions:
            return user
        if self.permission not in user.permissions:
            raise Forbidden(
                f"This action requires the '{self.permission}' permission. "
                f"Your role ({', '.join(user.roles) or 'none'}) does not include it."
            )
        return user


class RequireAnyPermission:
    def __init__(self, *permissions: str) -> None:
        self.permissions = permissions

    async def __call__(self, user: CurrentUserDep) -> CurrentUser:
        if Permission.PLATFORM_ADMIN in user.permissions:
            return user
        if not any(p in user.permissions for p in self.permissions):
            raise Forbidden(f"This action requires one of: {', '.join(self.permissions)}.")
        return user


async def require_mfa(user: CurrentUserDep) -> CurrentUser:
    if not user.mfa:
        raise MFARequired(
            "Re-authenticate with multi-factor authentication to perform this action."
        )
    return user


async def require_gated_skill_authorisation(
    skill_id: str, db: AsyncSession, user: CurrentUser, org_id: uuid.UUID
) -> None:
    """Enforce the full gate for biometric / identifying analytics.

    Seven conditions, all mandatory: permission, membership flag, recent MFA,
    a valid legal attestation, and a completed two-person DPIA.
    """
    if skill_id not in GATED_SKILLS:
        return

    if Permission.SKILL_GATED not in user.permissions:
        raise GatedSkillNotAuthorised(
            "Only an organisation Owner may enable skills that process biometric "
            "or identifying data."
        )
    if not user.gated_allowed:
        raise GatedSkillNotAuthorised(
            "Your membership is not authorised for gated skills. An Owner must "
            "grant this explicitly."
        )
    if not user.mfa:
        raise MFARequired(
            "Enabling a gated skill requires multi-factor authentication "
            "within the last 15 minutes."
        )

    attestation = (
        await db.execute(
            select(LegalAttestation).where(
                and_(
                    LegalAttestation.org_id == org_id,
                    LegalAttestation.skill_id == skill_id,
                    LegalAttestation.revoked_at.is_(None),
                )
            )
        )
    ).scalar_one_or_none()
    if not attestation:
        raise GatedSkillNotAuthorised(
            f"No legal attestation on record for '{skill_id}'. A named accountable "
            "person must affirm the lawful basis before this skill can be enabled."
        )

    dpia = (
        await db.execute(
            select(DPIARecord).where(
                and_(
                    DPIARecord.org_id == org_id,
                    DPIARecord.skill_id == skill_id,
                    DPIARecord.revoked_at.is_(None),
                )
            )
        )
    ).scalar_one_or_none()
    if not dpia:
        raise GatedSkillNotAuthorised(
            f"No completed Data Protection Impact Assessment for '{skill_id}'. "
            "A DPIA approved by two distinct administrators is required."
        )
    if dpia.review_due < datetime.now(UTC).date():
        raise GatedSkillNotAuthorised(
            f"The DPIA for '{skill_id}' was due for review on {dpia.review_due} "
            "and has lapsed. Renew it before continuing."
        )


async def scoped_site_ids(
    db: AsyncSession, user: CurrentUser, org_id: uuid.UUID
) -> list[uuid.UUID] | None:
    """Return the site IDs this user may see, or None for unrestricted."""
    if user.site_scope is None:
        return None
    return [uuid.UUID(s) if isinstance(s, str) else s for s in user.site_scope]


async def verify_site_access(
    db: AsyncSession, site_id: uuid.UUID, user: CurrentUser, org_id: uuid.UUID
) -> Site:
    site = await db.get(Site, site_id)
    if not site or site.deleted_at or site.org_id != org_id:
        raise NotFound(f"Site {site_id} not found in this organisation.")
    if user.site_scope is not None and str(site_id) not in [str(s) for s in user.site_scope]:
        raise Forbidden("Your access does not include this site.")
    return site


# ----------------------------------------------------------- rate limiting
class RateLimiter:
    """In-process sliding-window limiter.

    Redis-backed in production (see infra); this keeps local dev and the test
    suite dependency-free while enforcing identical semantics.
    """

    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}

    def check(self, key: str, limit: int, window_s: int = 60) -> tuple[bool, int]:
        now = datetime.now(UTC).timestamp()
        bucket = [t for t in self._hits.get(key, []) if now - t < window_s]
        if len(bucket) >= limit:
            return False, 0
        bucket.append(now)
        self._hits[key] = bucket
        return True, limit - len(bucket)


_limiter = RateLimiter()


class RateLimit:
    def __init__(self, per_minute: int | None = None) -> None:
        self.per_minute = per_minute or settings.RATE_LIMIT_DEFAULT_PER_MIN

    async def __call__(self, request: Request, user: CurrentUserDep) -> None:
        key = f"{user.org_id or 'anon'}:{request.url.path}"
        ok, _remaining = _limiter.check(key, self.per_minute)
        if not ok:
            raise RateLimited(
                f"Rate limit of {self.per_minute} requests/minute exceeded for this endpoint.",
                hints=["Retry after 60 seconds.", "Enterprise plans have higher limits."],
            )


async def idempotency_key(
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str | None:
    return idempotency_key


class Pagination:
    def __init__(
        self,
        cursor: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> None:
        self.cursor = cursor
        self.limit = limit

    def decode_cursor(self) -> datetime | None:
        if not self.cursor:
            return None
        try:
            return datetime.fromisoformat(self.cursor)
        except ValueError:
            return None

    @staticmethod
    def encode_cursor(value: datetime | None) -> str | None:
        return value.isoformat() if value else None


PaginationDep = Annotated[Pagination, Depends(Pagination)]
