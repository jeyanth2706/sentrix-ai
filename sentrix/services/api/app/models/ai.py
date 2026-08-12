"""Skills, events, tracks, incidents and the AI copilot conversation store."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.config import settings
from app.core.database import GUID, Base, JSONBType, TimestampMixin, UTCDateTime, UUIDMixin
from app.models.enums import IncidentState, InferenceLocation, Severity, SkillTier


class Skill(Base, TimestampMixin):
    """Catalogue entry for a deployable analytic."""

    __tablename__ = "skills"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # 'zone.intrusion'
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    tier: Mapped[str] = mapped_column(String(16), default=SkillTier.CORE, nullable=False)
    version: Mapped[str] = mapped_column(String(16), default="1.0.0", nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    config_schema: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    model_bindings: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    min_hw_profile: Mapped[str] = mapped_column(String(8), default="E1", nullable=False)
    fps_cost: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)

    published_precision: Mapped[float | None] = mapped_column(Float)
    published_recall: Mapped[float | None] = mapped_column(Float)
    max_fp_per_day: Mapped[float | None] = mapped_column(Float)

    requires_attestation: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_beta: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    price_paise_month: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    india_specific: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (Index("ix_skills_tier", "tier"), Index("ix_skills_category", "category"))


class ChannelSkill(Base, UUIDMixin, TimestampMixin):
    """A Skill enabled on a Channel with its scene configuration."""

    __tablename__ = "channel_skills"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    channel_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("channels.id", ondelete="CASCADE"), nullable=False
    )
    skill_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("skills.id", ondelete="RESTRICT"), nullable=False
    )
    skill_version: Mapped[str] = mapped_column(String(16), default="1.0.0", nullable=False)

    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    confidence_threshold: Mapped[float] = mapped_column(Float, default=0.70, nullable=False)
    auto_threshold: Mapped[float | None] = mapped_column(Float)
    severity: Mapped[str] = mapped_column(String(16), default=Severity.MEDIUM, nullable=False)
    schedule: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)
    notify_config: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    # alert-fatigue guardrail
    alert_budget_day: Mapped[int] = mapped_column(
        Integer, default=settings.ALERT_BUDGET_PER_CAMERA_DAY, nullable=False
    )
    alerts_today: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    alerts_reset_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    suppressed_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    suppress_reason: Mapped[str | None] = mapped_column(Text)

    # mandatory commissioning simulation
    simulated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    sim_predicted_per_day: Mapped[float | None] = mapped_column(Float)

    enabled_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))

    channel: Mapped[Channel] = relationship(back_populates="skills")  # noqa: F821

    __table_args__ = (
        UniqueConstraint("channel_id", "skill_id", name="uq_channel_skill"),
        CheckConstraint(
            "confidence_threshold >= 0 AND confidence_threshold <= 1", name="conf_range"
        ),
        Index("ix_channel_skills_org_skill", "org_id", "skill_id"),
        Index("ix_channel_skills_channel", "channel_id"),
    )


class Event(Base, UUIDMixin):
    """A structured AI detection. Highest-volume table in the system."""

    __tablename__ = "events"

    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    channel_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    channel_name: Mapped[str | None] = mapped_column(String(255))

    skill_id: Mapped[str] = mapped_column(String(64), nullable=False)
    skill_version: Mapped[str] = mapped_column(String(16), default="1.0.0", nullable=False)
    detected_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    severity: Mapped[str] = mapped_column(String(16), default=Severity.MEDIUM, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    verified_by_vlm: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    inference_location: Mapped[str] = mapped_column(
        String(16), default=InferenceLocation.EDGE, nullable=False
    )
    # plain-language reason shown to the user — never "motion detected"
    explanation: Mapped[str | None] = mapped_column(Text)

    object_class: Mapped[str | None] = mapped_column(String(32))
    object_count: Mapped[int | None] = mapped_column(SmallInteger)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    zone_name: Mapped[str | None] = mapped_column(String(128))

    thumb_key: Mapped[str | None] = mapped_column(Text)
    clip_key: Mapped[str | None] = mapped_column(Text)
    clip_duration_s: Mapped[int | None] = mapped_column(SmallInteger)

    model_ids: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    edge_node_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    idempotency_key: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, unique=True)

    incident_id: Mapped[uuid.UUID | None] = mapped_column(GUID())

    feedback: Mapped[str | None] = mapped_column(String(16))
    feedback_by: Mapped[uuid.UUID | None] = mapped_column(GUID())
    feedback_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    feedback_reason: Mapped[str | None] = mapped_column(String(128))

    notified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="event_conf_range"),
        Index("ix_events_org_ts", "org_id", "occurred_at"),
        Index("ix_events_org_site_ts", "org_id", "site_id", "occurred_at"),
        Index("ix_events_channel_ts", "channel_id", "occurred_at"),
        Index("ix_events_org_skill_ts", "org_id", "skill_id", "occurred_at"),
        Index("ix_events_incident", "incident_id"),
        Index("ix_events_feedback", "org_id", "feedback"),
    )


class Track(Base, UUIDMixin):
    """Searchable object record. Backs natural-language search.

    We never scan video — we query this index plus a vector store.
    """

    __tablename__ = "tracks"

    # Provenance. Unique so a store-and-forward replay of the same event
    # cannot index the same person twice and inflate a count.
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("events.id", ondelete="CASCADE"), unique=True
    )

    t_start: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    t_end: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    channel_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    channel_name: Mapped[str | None] = mapped_column(String(255))

    object_class: Mapped[str] = mapped_column(String(32), nullable=False)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    entry_zone: Mapped[str | None] = mapped_column(String(128))
    exit_zone: Mapped[str | None] = mapped_column(String(128))
    direction: Mapped[str | None] = mapped_column(String(16))
    dwell_seconds: Mapped[int | None] = mapped_column(Integer)

    embedding_id: Mapped[str | None] = mapped_column(String(64))
    # quality.colour_reliable tells search when an attribute cannot be trusted
    # (e.g. camera in infrared at night) so we can explain rather than mislead
    quality: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    thumb_key: Mapped[str | None] = mapped_column(Text)
    clip_key: Mapped[str | None] = mapped_column(Text)
    clip_offset_s: Mapped[int | None] = mapped_column(SmallInteger)

    __table_args__ = (
        Index("ix_tracks_org_ts", "org_id", "t_start"),
        Index("ix_tracks_org_class_ts", "org_id", "object_class", "t_start"),
        Index("ix_tracks_channel_ts", "channel_id", "t_start"),
    )


class Incident(Base, UUIDMixin, TimestampMixin):
    """Correlated events escalated into an actionable item with lifecycle."""

    __tablename__ = "incidents"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(20), default=IncidentState.NEW, nullable=False)

    event_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    first_event_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_event_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    channels: Mapped[list[str]] = mapped_column(JSONBType, default=list)

    assignee_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    resolution_note: Mapped[str | None] = mapped_column(Text)

    escalation_level: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    comments: Mapped[list[IncidentComment]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("org_id", "reference", name="uq_incident_ref"),
        Index("ix_incidents_org_state", "org_id", "state", "severity"),
        Index("ix_incidents_assignee", "assignee_id"),
    )


class IncidentComment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "incident_comments"

    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)

    incident: Mapped[Incident] = relationship(back_populates="comments")

    __table_args__ = (Index("ix_incident_comments_incident", "incident_id"),)


class CopilotConversation(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "copilot_conversations"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255))
    language: Mapped[str] = mapped_column(String(2), default="en", nullable=False)
    messages: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (Index("ix_copilot_org_user", "org_id", "user_id"),)


class SearchQuery(Base, UUIDMixin, TimestampMixin):
    """Audit + analytics record for every natural-language search."""

    __tablename__ = "search_queries"

    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(2), default="en", nullable=False)
    parsed_plan: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    result_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    took_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (Index("ix_search_queries_org_ts", "org_id", "created_at"),)
