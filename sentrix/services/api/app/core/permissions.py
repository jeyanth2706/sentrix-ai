"""Role-based access control.

Permissions are `resource:action` strings. Roles are named bundles. A user's
effective permission set is the union of their role's permissions, intersected
with site scope, minus any explicit camera deny-list.
"""

from __future__ import annotations

from enum import StrEnum


class Permission(StrEnum):
    # organisation
    ORG_READ = "org:read"
    ORG_UPDATE = "org:update"
    ORG_DELETE = "org:delete"
    # sites
    SITE_READ = "site:read"
    SITE_CREATE = "site:create"
    SITE_UPDATE = "site:update"
    SITE_DELETE = "site:delete"
    # devices
    DEVICE_READ = "device:read"
    DEVICE_CREATE = "device:create"
    DEVICE_UPDATE = "device:update"
    DEVICE_DELETE = "device:delete"
    DEVICE_CONTROL = "device:control"  # reboot, PTZ, config push
    DEVICE_CREDENTIALS = "device:credentials"
    # media
    MEDIA_LIVE = "media:live"
    MEDIA_PLAYBACK = "media:playback"
    MEDIA_EXPORT = "media:export"
    MEDIA_EXPORT_UNREDACTED = "media:export_unredacted"
    MEDIA_DELETE = "media:delete"
    # ai
    AI_SEARCH = "ai:search"
    AI_COPILOT = "ai:copilot"
    SKILL_READ = "skill:read"
    SKILL_MANAGE = "skill:manage"
    SKILL_GATED = "skill:gated"  # FRT / ANPR / weapon
    # events
    EVENT_READ = "event:read"
    EVENT_FEEDBACK = "event:feedback"
    INCIDENT_READ = "incident:read"
    INCIDENT_MANAGE = "incident:manage"
    # users
    USER_READ = "user:read"
    USER_INVITE = "user:invite"
    USER_UPDATE = "user:update"
    USER_DELETE = "user:delete"
    ROLE_MANAGE = "role:manage"
    # billing
    BILLING_READ = "billing:read"
    BILLING_MANAGE = "billing:manage"
    # compliance
    COMPLIANCE_READ = "compliance:read"
    COMPLIANCE_MANAGE = "compliance:manage"
    AUDIT_READ = "audit:read"
    DPR_MANAGE = "dpr:manage"  # data-principal requests
    # partner
    PARTNER_READ = "partner:read"
    PARTNER_MANAGE = "partner:manage"
    PARTNER_FLEET = "partner:fleet"
    TICKET_READ = "ticket:read"
    TICKET_MANAGE = "ticket:manage"
    AMC_MANAGE = "amc:manage"
    # platform
    API_KEY_MANAGE = "apikey:manage"
    WEBHOOK_MANAGE = "webhook:manage"
    PLATFORM_ADMIN = "platform:admin"


P = Permission

_VIEWER: set[str] = {
    P.ORG_READ,
    P.SITE_READ,
    P.DEVICE_READ,
    P.MEDIA_LIVE,
    P.EVENT_READ,
    P.INCIDENT_READ,
    P.SKILL_READ,
}

_OPERATOR: set[str] = _VIEWER | {
    P.MEDIA_PLAYBACK,
    P.EVENT_FEEDBACK,
    P.INCIDENT_MANAGE,
    P.AI_SEARCH,
    P.AI_COPILOT,
    P.DEVICE_CONTROL,
}

_SITE_MANAGER: set[str] = _OPERATOR | {
    P.SITE_UPDATE,
    P.DEVICE_CREATE,
    P.DEVICE_UPDATE,
    P.SKILL_MANAGE,
    P.MEDIA_EXPORT,
    P.USER_READ,
    P.TICKET_READ,
    P.TICKET_MANAGE,
    P.COMPLIANCE_READ,
}

_ORG_ADMIN: set[str] = _SITE_MANAGER | {
    P.ORG_UPDATE,
    P.SITE_CREATE,
    P.SITE_DELETE,
    P.DEVICE_DELETE,
    P.DEVICE_CREDENTIALS,
    P.MEDIA_EXPORT_UNREDACTED,
    P.MEDIA_DELETE,
    P.USER_INVITE,
    P.USER_UPDATE,
    P.USER_DELETE,
    P.ROLE_MANAGE,
    P.BILLING_READ,
    P.BILLING_MANAGE,
    P.COMPLIANCE_MANAGE,
    P.AUDIT_READ,
    P.DPR_MANAGE,
    P.API_KEY_MANAGE,
    P.WEBHOOK_MANAGE,
}

_OWNER: set[str] = _ORG_ADMIN | {P.ORG_DELETE, P.SKILL_GATED}

_AUDITOR: set[str] = {
    P.ORG_READ,
    P.SITE_READ,
    P.DEVICE_READ,
    P.EVENT_READ,
    P.INCIDENT_READ,
    P.AUDIT_READ,
    P.COMPLIANCE_READ,
    P.BILLING_READ,
}

_INSTALLER: set[str] = {
    P.SITE_READ,
    P.SITE_UPDATE,
    P.DEVICE_READ,
    P.DEVICE_CREATE,
    P.DEVICE_UPDATE,
    P.DEVICE_CONTROL,
    P.DEVICE_CREDENTIALS,
    P.MEDIA_LIVE,
    P.SKILL_READ,
    P.SKILL_MANAGE,
    P.TICKET_READ,
    P.TICKET_MANAGE,
    P.EVENT_READ,
}

_PARTNER_TECH: set[str] = _INSTALLER | {P.PARTNER_READ, P.AMC_MANAGE}

_PARTNER_ADMIN: set[str] = _PARTNER_TECH | {
    P.PARTNER_MANAGE,
    P.PARTNER_FLEET,
    P.ORG_READ,
    P.SITE_CREATE,
    P.USER_INVITE,
    P.BILLING_READ,
}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "owner": _OWNER,
    "org_admin": _ORG_ADMIN,
    "site_manager": _SITE_MANAGER,
    "operator": _OPERATOR,
    "viewer": _VIEWER,
    "auditor": _AUDITOR,
    "installer": _INSTALLER,
    "partner_tech": _PARTNER_TECH,
    "partner_admin": _PARTNER_ADMIN,
    "platform_admin": set(Permission),
}

SYSTEM_ROLES = tuple(ROLE_PERMISSIONS.keys())

ROLE_LABELS: dict[str, str] = {
    "owner": "Owner",
    "org_admin": "Organisation Admin",
    "site_manager": "Site Manager",
    "operator": "Operator",
    "viewer": "Viewer",
    "auditor": "Auditor",
    "installer": "Installer",
    "partner_tech": "Partner Technician",
    "partner_admin": "Partner Admin",
    "platform_admin": "Platform Admin",
}

# Gated skills require attestation + DPIA + MFA + two-person auth on top of
# the SKILL_GATED permission. See app/services/compliance.py.
GATED_SKILLS: frozenset[str] = frozenset(
    {"face.recognise", "face.attendance", "detect.weapon", "vehicle.anpr"}
)


def permissions_for_roles(roles: list[str]) -> set[str]:
    out: set[str] = set()
    for r in roles:
        out |= ROLE_PERMISSIONS.get(r, set())
    return out


def has_permission(user_perms: set[str] | list[str], required: str) -> bool:
    perms = set(user_perms)
    return P.PLATFORM_ADMIN in perms or required in perms


def has_any(user_perms: set[str] | list[str], required: list[str]) -> bool:
    perms = set(user_perms)
    if P.PLATFORM_ADMIN in perms:
        return True
    return any(r in perms for r in required)
