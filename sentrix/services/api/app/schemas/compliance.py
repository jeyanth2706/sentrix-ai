"""DPDP compliance schemas: retention, DPIA, data-principal requests, audit."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from app.schemas.common import SentrixModel


class RetentionPolicyIn(SentrixModel):
    scope_type: Literal["org", "site", "channel"] = "org"
    scope_id: uuid.UUID | None = None
    data_class: Literal[
        "raw_video", "clip", "thumbnail", "embedding", "biometric", "event", "audit"
    ]
    retention_days: int = Field(ge=1, le=2555)

    @field_validator("retention_days")
    @classmethod
    def _biometric_cap(cls, v: int, info: Any) -> int:
        # Biometric templates carry the shortest default and a hard ceiling.
        if info.data.get("data_class") == "biometric" and v > 180:
            raise ValueError(
                "Biometric template retention cannot exceed 180 days. "
                "Default is 30 days; anything longer requires a documented justification."
            )
        return v


class RetentionPolicyOut(SentrixModel):
    id: uuid.UUID
    scope_type: str
    scope_id: uuid.UUID | None = None
    data_class: str
    retention_days: int
    hard_max_days: int | None = None
    created_at: datetime


class SignageRequest(SentrixModel):
    site_id: uuid.UUID
    languages: list[str] | None = Field(
        default=None, description="Defaults to the site's configured languages plus English."
    )
    size: Literal["A4", "A3", "A5"] = "A4"
    include_qr: bool = True


class SignageOut(SentrixModel):
    site_id: uuid.UUID
    pdf_url: str
    languages: list[str]
    fiduciary_name: str
    purposes: list[str]
    retention_days: int
    grievance_contact: str
    expires_at: datetime
    preview_text: dict[str, str] = Field(
        default_factory=dict, description="Rendered notice text keyed by language."
    )


class DPIARequest(SentrixModel):
    """Mandatory before any Gated Skill. Requires two distinct approvers."""

    skill_id: str
    site_id: uuid.UUID | None = None
    purpose: str = Field(min_length=20, max_length=2000)
    lawful_basis: Literal[
        "legitimate_use_employment",
        "legitimate_use_safety",
        "consent",
        "legal_obligation",
        "public_interest",
    ]
    data_categories: list[str] = Field(min_length=1)
    risk_assessment: dict[str, Any] = Field(
        description="Keys: likelihood, impact, affected_principals, mitigating_controls"
    )
    mitigations: str = Field(min_length=20, max_length=2000)
    retention_days: int = Field(ge=1, le=180)
    second_approver_id: uuid.UUID = Field(
        description="Must differ from the requesting user. Two-person rule."
    )


class DPIAOut(SentrixModel):
    id: uuid.UUID
    skill_id: str
    site_id: uuid.UUID | None = None
    purpose: str
    lawful_basis: str
    data_categories: list[str]
    mitigations: str
    retention_days: int
    approved_by_1: uuid.UUID
    approved_by_2: uuid.UUID
    approved_at: datetime
    review_due: date
    revoked_at: datetime | None = None
    is_valid: bool = True


class AttestationRequest(SentrixModel):
    skill_id: str
    accountable_person: str = Field(min_length=2, max_length=255)
    designation: str = Field(min_length=2, max_length=128)
    lawful_basis: str
    statement: str = Field(
        min_length=50,
        description="Signed statement affirming lawful basis and the purposes of processing.",
    )
    valid_until: date | None = None
    accept_frt_rider: bool = Field(
        description="Acceptance of the Facial Recognition Rider prohibiting enumerated uses."
    )

    @field_validator("accept_frt_rider")
    @classmethod
    def _must_accept(cls, v: bool) -> bool:
        if not v:
            raise ValueError(
                "The Facial Recognition Rider must be accepted. It prohibits mass "
                "public-space identification, covert monitoring without notice, "
                "emotion or demographic inference, and automated adverse decisions "
                "without human review."
            )
        return v


class AttestationOut(SentrixModel):
    id: uuid.UUID
    skill_id: str
    accountable_person: str
    designation: str
    lawful_basis: str
    attested_by: uuid.UUID
    created_at: datetime
    valid_until: date | None = None
    revoked_at: datetime | None = None


class DataRequestIn(SentrixModel):
    kind: Literal["access", "erasure", "correction", "grievance"] = "access"
    requester_name: str = Field(min_length=2, max_length=255)
    requester_contact: str = Field(min_length=5, max_length=255)
    scope_description: str = Field(min_length=10, max_length=2000)
    site_ids: list[uuid.UUID] | None = None
    date_from: date | None = None
    date_to: date | None = None


class DataRequestUpdate(SentrixModel):
    state: Literal["verifying", "processing", "fulfilled", "refused", "withdrawn"] | None = None
    identity_verified: bool | None = None
    verification_note: str | None = None
    refusal_reason: str | None = None


class DataRequestOut(SentrixModel):
    id: uuid.UUID
    reference: str
    kind: str
    state: str
    requester_name: str
    requester_contact: str
    identity_verified: bool
    scope_description: str
    received_at: datetime
    due_at: datetime
    days_remaining: int | None = None
    is_overdue: bool = False
    fulfilled_at: datetime | None = None
    refusal_reason: str | None = None
    artifacts: list[dict[str, Any]] = Field(default_factory=list)


class CompliancePosture(SentrixModel):
    """The compliance dashboard. Turns a legal obligation into a visible,
    fixable checklist — and into our renewal hook."""

    org_id: uuid.UUID
    generated_at: datetime

    notice_generated: bool = False
    sites_with_notice: int = 0
    sites_total: int = 0

    retention_configured: bool = False
    retention_policies: int = 0

    dpia_outstanding: int = 0
    dpia_valid: int = 0
    gated_skills_enabled: int = 0
    gated_skills_authorised: int = 0

    mfa_coverage_pct: float = 0
    admin_users_without_mfa: int = 0
    weak_credential_devices: int = 0

    open_data_requests: int = 0
    overdue_data_requests: int = 0

    unredacted_exports_30d: int = 0
    audit_log_entries_30d: int = 0

    cross_border_enabled: bool = False
    training_optin: bool = False
    data_region: str = "ap-south-1"

    score: int = Field(default=0, ge=0, le=100)
    grade: str = "F"
    gaps: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)
    dpdp_deadline: date = Field(
        default=date(2027, 5, 13),
        description="Full DPDP substantive compliance deadline.",
    )
    days_to_deadline: int = 0


class AuditLogOut(SentrixModel):
    id: int
    ts: datetime
    actor_id: uuid.UUID | None = None
    actor_type: str
    action: str
    resource_type: str | None = None
    resource_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    channel_id: uuid.UUID | None = None
    purpose: str | None = None
    ip_address: str | None = None
    request_id: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    entry_hash: str


class AuditChainVerification(SentrixModel):
    verified: bool
    entries_checked: int
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    broken_at_id: int | None = None
    message: str


class MediaExportRequest(SentrixModel):
    channel_id: uuid.UUID
    time_from: datetime = Field(alias="from")
    time_to: datetime = Field(alias="to")
    redact_faces: bool = True
    redact_plates: bool = True
    watermark: bool = True
    purpose: str = Field(
        min_length=5,
        max_length=255,
        description="Recorded in the audit log. Required for every export.",
    )
    include_manifest: bool = True


class MediaExportOut(SentrixModel):
    job_id: uuid.UUID
    status: str
    download_url: str | None = None
    manifest_url: str | None = None
    sha256: str | None = None
    redacted: bool = True
    expires_at: datetime | None = None


class BreachReportIn(SentrixModel):
    """Starts the 72-hour DPDP notification clock."""

    title: str = Field(min_length=5, max_length=255)
    description: str = Field(min_length=20)
    discovered_at: datetime
    severity: Literal["sev1", "sev2", "sev3", "sev4"]
    affected_data_classes: list[str]
    estimated_principals_affected: int = Field(ge=0)
    containment_actions: str | None = None


class BreachReportOut(SentrixModel):
    id: uuid.UUID
    reference: str
    title: str
    severity: str
    discovered_at: datetime
    board_notification_due: datetime
    hours_remaining: float
    principals_notified: bool = False
    board_notified: bool = False
    state: str = "open"
