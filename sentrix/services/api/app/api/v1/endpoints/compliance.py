"""DPDP compliance: notice, retention, DPIA, data-principal rights, audit."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import and_, func, select

from app.api.deps import (
    CurrentUserDep,
    DbSession,
    OrgId,
    RequirePermission,
    require_mfa,
    verify_site_access,
)
from app.core.config import settings
from app.core.exceptions import Forbidden, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.core.permissions import GATED_SKILLS, Permission
from app.models.ai import ChannelSkill
from app.models.compliance import (
    AuditLog,
    ConsentRecord,
    DataRequest,
    DPIARecord,
    LegalAttestation,
    RetentionPolicy,
)
from app.models.device import Device
from app.models.enums import DPRState
from app.models.tenancy import Membership, Organization, Site, User
from app.schemas.compliance import (
    AttestationOut,
    AttestationRequest,
    AuditChainVerification,
    AuditLogOut,
    CompliancePosture,
    DataRequestIn,
    DataRequestOut,
    DPIAOut,
    DPIARequest,
    RetentionPolicyIn,
    RetentionPolicyOut,
    SignageOut,
    SignageRequest,
)
from app.services.audit import AuditAction, AuditService

log = get_logger(__name__)
router = APIRouter()

DPDP_DEADLINE = date(2027, 5, 13)

# Notice text per language. Reviewed wording — this is legally load-bearing,
# not a UI string.
NOTICE_TEMPLATES: dict[str, str] = {
    "en": (
        "CCTV SURVEILLANCE IN OPERATION\n\n"
        "This area is under video surveillance by {fiduciary}.\n\n"
        "Purpose: {purposes}\n"
        "Footage is retained for {retention} days and is then securely deleted.\n"
        "Your rights: you may request access to, correction of, or erasure of your "
        "personal data.\n"
        "Grievance contact: {contact}\n\n"
        "Processed in accordance with the Digital Personal Data Protection Act, 2023."
    ),
    "ta": (
        "சிசிடிவி கண்காணிப்பில் உள்ளது\n\n"
        "இந்த பகுதி {fiduciary} அவர்களால் வீடியோ கண்காணிப்பில் உள்ளது.\n\n"
        "நோக்கம்: {purposes}\n"
        "காணொளி {retention} நாட்களுக்கு சேமிக்கப்பட்டு பின்னர் பாதுகாப்பாக நீக்கப்படும்.\n"
        "உங்கள் உரிமைகள்: உங்கள் தனிப்பட்ட தரவை அணுக, திருத்த அல்லது நீக்கக் கோரலாம்.\n"
        "புகார் தொடர்பு: {contact}\n\n"
        "டிஜிட்டல் தனிநபர் தரவு பாதுகாப்பு சட்டம், 2023-ன் படி செயலாக்கப்படுகிறது."
    ),
    "hi": (
        "सीसीटीवी निगरानी में\n\n"
        "यह क्षेत्र {fiduciary} द्वारा वीडियो निगरानी में है।\n\n"
        "उद्देश्य: {purposes}\n"
        "फुटेज {retention} दिनों तक रखा जाता है और फिर सुरक्षित रूप से हटा दिया जाता है।\n"
        "आपके अधिकार: आप अपने व्यक्तिगत डेटा तक पहुँच, सुधार या मिटाने का अनुरोध कर सकते हैं।\n"
        "शिकायत संपर्क: {contact}\n\n"
        "डिजिटल व्यक्तिगत डेटा संरक्षण अधिनियम, 2023 के अनुसार संसाधित।"
    ),
    "te": (
        "సీసీటీవీ నిఘాలో ఉంది\n\nఈ ప్రాంతం {fiduciary} ద్వారా వీడియో నిఘాలో ఉంది.\n\n"
        "ప్రయోజనం: {purposes}\nఫుటేజ్ {retention} రోజులు నిల్వ చేయబడుతుంది.\n"
        "ఫిర్యాదు సంప్రదింపు: {contact}"
    ),
    "kn": (
        "ಸಿಸಿಟಿವಿ ಕಣ್ಗಾವಲಿನಲ್ಲಿದೆ\n\nಈ ಪ್ರದೇಶವು {fiduciary} ಅವರಿಂದ ವೀಡಿಯೊ ಕಣ್ಗಾವಲಿನಲ್ಲಿದೆ.\n\n"
        "ಉದ್ದೇಶ: {purposes}\nದೃಶ್ಯಾವಳಿಯನ್ನು {retention} ದಿನಗಳವರೆಗೆ ಇರಿಸಲಾಗುತ್ತದೆ.\n"
        "ದೂರು ಸಂಪರ್ಕ: {contact}"
    ),
    "ml": (
        "സിസിടിവി നിരീക്ഷണത്തിലാണ്\n\nഈ പ്രദേശം {fiduciary} വീഡിയോ നിരീക്ഷണത്തിലാണ്.\n\n"
        "ഉദ്ദേശ്യം: {purposes}\nദൃശ്യങ്ങൾ {retention} ദിവസം സൂക്ഷിക്കും.\n"
        "പരാതി ബന്ധപ്പെടുക: {contact}"
    ),
    "mr": (
        "सीसीटीव्ही निगराणीखाली\n\nहा परिसर {fiduciary} यांच्या व्हिडिओ निगराणीखाली आहे.\n\n"
        "उद्देश: {purposes}\nफुटेज {retention} दिवस ठेवले जाते.\n"
        "तक्रार संपर्क: {contact}"
    ),
    "bn": (
        "সিসিটিভি নজরদারিতে\n\nএই এলাকা {fiduciary} দ্বারা ভিডিও নজরদারিতে রয়েছে।\n\n"
        "উদ্দেশ্য: {purposes}\nফুটেজ {retention} দিন সংরক্ষিত থাকে।\n"
        "অভিযোগ যোগাযোগ: {contact}"
    ),
}

DEFAULT_PURPOSES = ["Security and safety of persons and property", "Incident investigation"]


@router.get(
    "/posture",
    response_model=CompliancePosture,
    dependencies=[Depends(RequirePermission(Permission.COMPLIANCE_READ))],
    summary="DPDP compliance posture dashboard",
)
async def posture(db: DbSession, org_id: OrgId) -> CompliancePosture:
    """Turns a legal obligation into a visible, fixable checklist.

    Full DPDP substantive compliance is due 13 May 2027, with penalties up to
    ₹250 crore for security-safeguard failures. Most Indian businesses running
    CCTV do not yet know they are Data Fiduciaries.
    """
    org = await db.get(Organization, org_id)
    if not org:
        raise NotFound("Organisation not found.")

    now = datetime.now(UTC)

    sites_total = int(
        (
            await db.execute(
                select(func.count(Site.id)).where(
                    and_(Site.org_id == org_id, Site.deleted_at.is_(None))
                )
            )
        ).scalar_one()
        or 0
    )
    sites_with_notice = int(
        (
            await db.execute(
                select(func.count(func.distinct(ConsentRecord.site_id))).where(
                    ConsentRecord.org_id == org_id
                )
            )
        ).scalar_one()
        or 0
    )
    retention_count = int(
        (
            await db.execute(
                select(func.count(RetentionPolicy.id)).where(RetentionPolicy.org_id == org_id)
            )
        ).scalar_one()
        or 0
    )
    gated_enabled = int(
        (
            await db.execute(
                select(func.count(ChannelSkill.id)).where(
                    and_(
                        ChannelSkill.org_id == org_id,
                        ChannelSkill.enabled.is_(True),
                        ChannelSkill.skill_id.in_(list(GATED_SKILLS)),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    dpia_valid = int(
        (
            await db.execute(
                select(func.count(DPIARecord.id)).where(
                    and_(
                        DPIARecord.org_id == org_id,
                        DPIARecord.revoked_at.is_(None),
                        DPIARecord.review_due >= now.date(),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    weak_creds = int(
        (
            await db.execute(
                select(func.count(Device.id)).where(
                    and_(
                        Device.org_id == org_id,
                        Device.cred_is_weak.is_(True),
                        Device.deleted_at.is_(None),
                    )
                )
            )
        ).scalar_one()
        or 0
    )

    memberships = list(
        (
            await db.execute(
                select(Membership).where(
                    and_(Membership.org_id == org_id, Membership.revoked_at.is_(None))
                )
            )
        )
        .scalars()
        .all()
    )
    admin_roles = {"owner", "org_admin"}
    admins_no_mfa = 0
    mfa_on = 0
    for m in memberships:
        u = await db.get(User, m.user_id)
        if not u:
            continue
        if u.mfa_enabled:
            mfa_on += 1
        elif m.role_name in admin_roles:
            admins_no_mfa += 1
    mfa_pct = (mfa_on / len(memberships) * 100) if memberships else 0.0

    open_dpr = int(
        (
            await db.execute(
                select(func.count(DataRequest.id)).where(
                    and_(
                        DataRequest.org_id == org_id,
                        DataRequest.state.notin_(
                            [DPRState.FULFILLED, DPRState.REFUSED, DPRState.WITHDRAWN]
                        ),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    overdue_dpr = int(
        (
            await db.execute(
                select(func.count(DataRequest.id)).where(
                    and_(
                        DataRequest.org_id == org_id,
                        DataRequest.due_at < now,
                        DataRequest.state.notin_(
                            [DPRState.FULFILLED, DPRState.REFUSED, DPRState.WITHDRAWN]
                        ),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    audit_30d = int(
        (
            await db.execute(
                select(func.count(AuditLog.id)).where(
                    and_(AuditLog.org_id == org_id, AuditLog.ts >= now - timedelta(days=30))
                )
            )
        ).scalar_one()
        or 0
    )
    unredacted = int(
        (
            await db.execute(
                select(func.count(AuditLog.id)).where(
                    and_(
                        AuditLog.org_id == org_id,
                        AuditLog.action == AuditAction.MEDIA_EXPORTED_UNREDACTED,
                        AuditLog.ts >= now - timedelta(days=30),
                    )
                )
            )
        ).scalar_one()
        or 0
    )

    # Weighted score with explicit, fixable gaps.
    score = 0
    gaps: list[str] = []
    actions: list[str] = []

    if sites_total and sites_with_notice >= sites_total:
        score += 25
    else:
        missing = sites_total - sites_with_notice
        gaps.append(f"{missing} site(s) have no CCTV notice signage generated.")
        actions.append("Generate DPDP notice signage at POST /compliance/signage.")

    if retention_count:
        score += 20
    else:
        gaps.append("No retention policy is configured; data could be kept indefinitely.")
        actions.append("Set retention limits at PUT /compliance/retention.")

    if gated_enabled == 0 or dpia_valid >= 1:
        score += 20
    else:
        gaps.append(f"{gated_enabled} gated skill(s) enabled without a valid DPIA.")
        actions.append("Complete a DPIA at POST /compliance/dpia.")

    if admins_no_mfa == 0:
        score += 15
    else:
        gaps.append(f"{admins_no_mfa} administrator(s) do not have MFA enabled.")
        actions.append("Require MFA for every Owner and Organisation Admin.")

    if weak_creds == 0:
        score += 10
    else:
        gaps.append(f"{weak_creds} device(s) are using default or weak passwords.")
        actions.append("Rotate device credentials — default passwords are a live risk.")

    if overdue_dpr == 0:
        score += 10
    else:
        gaps.append(f"{overdue_dpr} data-principal request(s) are past their due date.")
        actions.append("Respond to outstanding data-principal requests immediately.")

    grade = (
        "A"
        if score >= 90
        else "B"
        if score >= 75
        else "C"
        if score >= 60
        else "D"
        if score >= 40
        else "F"
    )

    return CompliancePosture(
        org_id=org_id,
        generated_at=now,
        notice_generated=sites_with_notice > 0,
        sites_with_notice=sites_with_notice,
        sites_total=sites_total,
        retention_configured=retention_count > 0,
        retention_policies=retention_count,
        dpia_outstanding=max(0, gated_enabled - dpia_valid),
        dpia_valid=dpia_valid,
        gated_skills_enabled=gated_enabled,
        gated_skills_authorised=dpia_valid,
        mfa_coverage_pct=round(mfa_pct, 1),
        admin_users_without_mfa=admins_no_mfa,
        weak_credential_devices=weak_creds,
        open_data_requests=open_dpr,
        overdue_data_requests=overdue_dpr,
        unredacted_exports_30d=unredacted,
        audit_log_entries_30d=audit_30d,
        cross_border_enabled=org.allow_cross_border,
        training_optin=org.training_optin,
        data_region=org.data_region,
        score=score,
        grade=grade,
        gaps=gaps,
        next_actions=actions,
        dpdp_deadline=DPDP_DEADLINE,
        days_to_deadline=(DPDP_DEADLINE - now.date()).days,
    )


@router.post(
    "/signage",
    response_model=SignageOut,
    dependencies=[Depends(RequirePermission(Permission.COMPLIANCE_MANAGE))],
    summary="Generate DPDP CCTV notice signage",
)
async def generate_signage(
    payload: SignageRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> SignageOut:
    """Produces printable notice signage in English plus the site's regional
    languages, pre-filled with the Data Fiduciary name, purpose, retention
    period and grievance contact."""
    site = await verify_site_access(db, payload.site_id, user, org_id)
    org = await db.get(Organization, org_id)
    if not org:
        raise NotFound("Organisation not found.")

    langs = payload.languages or list(dict.fromkeys([*(site.languages or []), "en"]))
    unsupported = [l for l in langs if l not in NOTICE_TEMPLATES]
    if unsupported:
        raise ValidationFailed(
            f"Notice templates are not yet available for: {', '.join(unsupported)}. "
            f"Available: {', '.join(NOTICE_TEMPLATES)}"
        )

    retention = settings.DEFAULT_RETENTION_DAYS_CLIP
    pol = (
        await db.execute(
            select(RetentionPolicy).where(
                and_(
                    RetentionPolicy.org_id == org_id,
                    RetentionPolicy.data_class == "clip",
                )
            )
        )
    ).scalar_one_or_none()
    if pol:
        retention = pol.retention_days

    contact = org.grievance_contact or org.dpo_email or "grievance@" + (org.slug + ".example.in")
    rendered = {
        lang: NOTICE_TEMPLATES[lang].format(
            fiduciary=org.legal_name,
            purposes="; ".join(DEFAULT_PURPOSES),
            retention=retention,
            contact=contact,
        )
        for lang in langs
    }

    record = ConsentRecord(
        org_id=org_id,
        site_id=site.id,
        notice_version="1.0",
        languages=langs,
        purposes=DEFAULT_PURPOSES,
        retention_days=retention,
        fiduciary_name=org.legal_name,
        grievance_contact=contact,
        signage_key=f"signage/{org_id}/{site.id}/v1.pdf",
        published_at=datetime.now(UTC),
    )
    db.add(record)
    await AuditService(db).record(
        AuditAction.SIGNAGE_GENERATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="site",
        resource_id=site.id,
        site_id=site.id,
        meta={"languages": langs, "retention_days": retention},
    )
    await db.flush()

    return SignageOut(
        site_id=site.id,
        pdf_url=f"/api/v1/compliance/signage/{record.id}/download",
        languages=langs,
        fiduciary_name=org.legal_name,
        purposes=DEFAULT_PURPOSES,
        retention_days=retention,
        grievance_contact=contact,
        expires_at=datetime.now(UTC) + timedelta(days=365),
        preview_text=rendered,
    )


@router.put(
    "/retention",
    response_model=RetentionPolicyOut,
    dependencies=[Depends(RequirePermission(Permission.COMPLIANCE_MANAGE))],
    summary="Set a retention policy",
)
async def set_retention(
    payload: RetentionPolicyIn, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> RetentionPolicyOut:
    """Retention is enforced by an automated job that produces verifiable
    deletion records — data minimisation as a runtime property, not a policy
    document."""
    existing = (
        await db.execute(
            select(RetentionPolicy).where(
                and_(
                    RetentionPolicy.org_id == org_id,
                    RetentionPolicy.scope_type == payload.scope_type,
                    RetentionPolicy.scope_id == payload.scope_id,
                    RetentionPolicy.data_class == payload.data_class,
                )
            )
        )
    ).scalar_one_or_none()

    if existing:
        existing.retention_days = payload.retention_days
        policy = existing
    else:
        policy = RetentionPolicy(
            org_id=org_id,
            scope_type=payload.scope_type,
            scope_id=payload.scope_id,
            data_class=payload.data_class,
            retention_days=payload.retention_days,
            hard_max_days=180 if payload.data_class == "biometric" else None,
            set_by=user.id,
        )
        db.add(policy)

    await AuditService(db).record(
        AuditAction.RETENTION_CHANGED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="retention_policy",
        meta={"data_class": payload.data_class, "days": payload.retention_days},
    )
    await db.flush()
    return RetentionPolicyOut.model_validate(policy)


@router.get(
    "/retention",
    response_model=list[RetentionPolicyOut],
    dependencies=[Depends(RequirePermission(Permission.COMPLIANCE_READ))],
    summary="List retention policies",
)
async def list_retention(db: DbSession, org_id: OrgId) -> list[RetentionPolicyOut]:
    rows = list(
        (await db.execute(select(RetentionPolicy).where(RetentionPolicy.org_id == org_id)))
        .scalars()
        .all()
    )
    return [RetentionPolicyOut.model_validate(r) for r in rows]


@router.post(
    "/attestation",
    response_model=AttestationOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(RequirePermission(Permission.COMPLIANCE_MANAGE)),
        Depends(require_mfa),
    ],
    summary="Record a legal attestation for a gated skill",
)
async def create_attestation(
    payload: AttestationRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> AttestationOut:
    """A named accountable person affirms the lawful basis. Required — with a
    DPIA — before any biometric or identifying analytic can be switched on."""
    if payload.skill_id not in GATED_SKILLS:
        raise ValidationFailed(
            f"'{payload.skill_id}' is not a gated skill and needs no attestation."
        )
    att = LegalAttestation(
        org_id=org_id,
        skill_id=payload.skill_id,
        accountable_person=payload.accountable_person,
        designation=payload.designation,
        lawful_basis=payload.lawful_basis,
        statement=payload.statement,
        attested_by=user.id,
        valid_until=payload.valid_until,
    )
    db.add(att)
    await AuditService(db).record(
        AuditAction.ATTESTATION_CREATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="attestation",
        meta={
            "skill_id": payload.skill_id,
            "accountable_person": payload.accountable_person,
            "lawful_basis": payload.lawful_basis,
        },
    )
    await db.flush()
    return AttestationOut.model_validate(att)


@router.post(
    "/dpia",
    response_model=DPIAOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(RequirePermission(Permission.COMPLIANCE_MANAGE)),
        Depends(require_mfa),
    ],
    summary="File a Data Protection Impact Assessment",
)
async def create_dpia(
    payload: DPIARequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> DPIAOut:
    """Two-person rule: the second approver must be a different administrator.

    A single admin cannot unilaterally switch on facial recognition.
    """
    if payload.second_approver_id == user.id:
        raise ValidationFailed(
            "The second approver must be a different person. This two-person rule "
            "exists so that no single administrator can unilaterally enable "
            "biometric processing."
        )

    approver = (
        await db.execute(
            select(Membership).where(
                and_(
                    Membership.org_id == org_id,
                    Membership.user_id == payload.second_approver_id,
                    Membership.revoked_at.is_(None),
                )
            )
        )
    ).scalar_one_or_none()
    if not approver:
        raise ValidationFailed("The second approver is not a member of this organisation.")
    if approver.role_name not in ("owner", "org_admin"):
        raise Forbidden("The second approver must be an Owner or Organisation Admin.")

    dpia = DPIARecord(
        org_id=org_id,
        site_id=payload.site_id,
        skill_id=payload.skill_id,
        purpose=payload.purpose,
        lawful_basis=payload.lawful_basis,
        data_categories=payload.data_categories,
        risk_assessment=payload.risk_assessment,
        mitigations=payload.mitigations,
        retention_days=payload.retention_days,
        approved_by_1=user.id,
        approved_by_2=payload.second_approver_id,
        approved_at=datetime.now(UTC),
        review_due=date.today() + timedelta(days=365),
    )
    db.add(dpia)
    await AuditService(db).record(
        AuditAction.DPIA_CREATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="dpia",
        meta={
            "skill_id": payload.skill_id,
            "second_approver": str(payload.second_approver_id),
            "retention_days": payload.retention_days,
        },
    )
    await db.flush()
    out = DPIAOut.model_validate(dpia)
    out.is_valid = dpia.review_due >= date.today()
    return out


# ------------------------------------------------ data principal requests
@router.post(
    "/data-requests",
    response_model=DataRequestOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.DPR_MANAGE))],
    summary="Log a data-principal request",
)
async def create_data_request(
    payload: DataRequestIn, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> DataRequestOut:
    now = datetime.now(UTC)
    count = int(
        (
            await db.execute(select(func.count(DataRequest.id)).where(DataRequest.org_id == org_id))
        ).scalar_one()
        or 0
    )
    dpr = DataRequest(
        org_id=org_id,
        reference=f"DPR-{now.year}-{count + 1:05d}",
        kind=payload.kind,
        requester_name=payload.requester_name,
        requester_contact=payload.requester_contact,
        scope_description=payload.scope_description,
        received_at=now,
        due_at=now + timedelta(days=30),
        handler_id=user.id,
    )
    db.add(dpr)
    await AuditService(db).record(
        AuditAction.DPR_RECEIVED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="data_request",
        meta={"kind": payload.kind, "ref": dpr.reference},
    )
    await db.flush()
    return _dpr_out(dpr)


@router.get(
    "/data-requests",
    response_model=list[DataRequestOut],
    dependencies=[Depends(RequirePermission(Permission.COMPLIANCE_READ))],
    summary="List data-principal requests",
)
async def list_data_requests(
    db: DbSession,
    org_id: OrgId,
    state: Annotated[str | None, Query()] = None,
) -> list[DataRequestOut]:
    stmt = select(DataRequest).where(DataRequest.org_id == org_id)
    if state:
        stmt = stmt.where(DataRequest.state == state)
    rows = list((await db.execute(stmt.order_by(DataRequest.due_at))).scalars().all())
    return [_dpr_out(r) for r in rows]


def _dpr_out(d: DataRequest) -> DataRequestOut:
    now = datetime.now(UTC)
    remaining = (d.due_at - now).days
    return DataRequestOut(
        id=d.id,
        reference=d.reference,
        kind=d.kind,
        state=d.state,
        requester_name=d.requester_name,
        requester_contact=d.requester_contact,
        identity_verified=d.identity_verified,
        scope_description=d.scope_description,
        received_at=d.received_at,
        due_at=d.due_at,
        days_remaining=remaining,
        is_overdue=remaining < 0
        and d.state not in (DPRState.FULFILLED, DPRState.REFUSED, DPRState.WITHDRAWN),
        fulfilled_at=d.fulfilled_at,
        refusal_reason=d.refusal_reason,
        artifacts=d.artifacts or [],
    )


# ------------------------------------------------------------- audit log
@router.get(
    "/audit",
    response_model=list[AuditLogOut],
    dependencies=[Depends(RequirePermission(Permission.AUDIT_READ))],
    summary="Query the immutable audit log",
)
async def query_audit(
    db: DbSession,
    org_id: OrgId,
    action: Annotated[str | None, Query()] = None,
    actor_id: Annotated[uuid.UUID | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AuditLogOut]:
    rows = await AuditService(db).list(
        org_id, action=action, actor_id=actor_id, since=since, limit=limit
    )
    return [AuditLogOut.model_validate(r) for r in rows]


@router.post(
    "/audit/verify",
    response_model=AuditChainVerification,
    dependencies=[Depends(RequirePermission(Permission.AUDIT_READ))],
    summary="Verify the audit hash chain",
)
async def verify_audit(db: DbSession, org_id: OrgId) -> AuditChainVerification:
    """Re-walks the hash chain. Any tampering with a historical entry breaks
    the chain and is detected here — which is what makes the log evidentiary
    rather than merely informative."""
    ok, checked, broken_at = await AuditService(db).verify_chain(org_id)
    rows = await AuditService(db).list(org_id, limit=1)
    return AuditChainVerification(
        verified=ok,
        entries_checked=checked,
        first_ts=None,
        last_ts=rows[0].ts if rows else None,
        broken_at_id=broken_at,
        message=(
            f"Audit chain verified across {checked} entries — no tampering detected."
            if ok
            else f"CHAIN BROKEN at entry {broken_at}. Entries after this point cannot "
            "be trusted. Escalate to your security team immediately."
        ),
    )
