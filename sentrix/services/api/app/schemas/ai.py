"""Skill, event, incident, search and copilot schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from app.schemas.common import SentrixModel


# ------------------------------------------------------------------ skills
class SkillOut(SentrixModel):
    id: str
    name: str
    category: str
    tier: str
    version: str
    description: str | None = None
    min_hw_profile: str = "E1"
    fps_cost: float = 1.0
    published_precision: float | None = None
    published_recall: float | None = None
    max_fp_per_day: float | None = None
    requires_attestation: bool = False
    is_beta: bool = False
    price_rupees_month: float = 0
    india_specific: bool = False
    config_schema: dict[str, Any] = Field(default_factory=dict)


class Zone(SentrixModel):
    name: str = Field(min_length=1, max_length=128)
    polygon: list[tuple[float, float]] = Field(
        min_length=3,
        description="Normalised 0–1 coordinates, so config survives resolution changes.",
    )
    classes: list[str] = Field(default_factory=lambda: ["person"])

    @field_validator("polygon")
    @classmethod
    def _normalised(cls, v: list[tuple[float, float]]) -> list[tuple[float, float]]:
        for x, y in v:
            if not (0 <= x <= 1 and 0 <= y <= 1):
                raise ValueError("Polygon coordinates must be normalised to the 0–1 range.")
        return v


class Tripwire(SentrixModel):
    name: str
    start: tuple[float, float]
    end: tuple[float, float]
    direction: Literal["both", "a_to_b", "b_to_a"] = "both"
    classes: list[str] = Field(default_factory=lambda: ["person"])


class ScheduleWindow(SentrixModel):
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]]
    from_time: str = Field(alias="from", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    to_time: str = Field(alias="to", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class SkillSchedule(SentrixModel):
    mode: Literal["always", "recurring"] = "always"
    windows: list[ScheduleWindow] = Field(default_factory=list)
    holidays: str | None = Field(
        default=None, description="Holiday calendar code, e.g. 'IN-TN' for Tamil Nadu."
    )


class NotifyConfig(SentrixModel):
    channels: list[str] = Field(default_factory=lambda: ["push"])
    escalation_chain_id: uuid.UUID | None = None
    quiet_hours: ScheduleWindow | None = None


class ChannelSkillIn(SentrixModel):
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)
    confidence_threshold: float = Field(default=0.70, ge=0, le=1)
    severity: str = "medium"
    schedule: SkillSchedule | None = None
    notify: NotifyConfig | None = None
    alert_budget_day: int = Field(
        default=40,
        ge=1,
        le=500,
        description="Hard cap. Exceeding it auto-raises thresholds rather than spamming.",
    )
    skip_simulation: bool = Field(
        default=False,
        description="Bypass the commissioning simulation. Strongly discouraged.",
    )


class ChannelSkillOut(SentrixModel):
    id: uuid.UUID
    channel_id: uuid.UUID
    channel_name: str | None = None
    skill_id: str
    skill_name: str | None = None
    skill_version: str
    tier: str | None = None
    enabled: bool
    config: dict[str, Any] = Field(default_factory=dict)
    confidence_threshold: float
    auto_threshold: float | None = None
    severity: str
    schedule: dict[str, Any] | None = None
    alert_budget_day: int
    alerts_today: int = 0
    suppressed_until: datetime | None = None
    simulated_at: datetime | None = None
    sim_predicted_per_day: float | None = None
    created_at: datetime


class SimulationRequest(SentrixModel):
    config: dict[str, Any] = Field(default_factory=dict)
    confidence_threshold: float = Field(default=0.70, ge=0, le=1)
    hours: int = Field(default=48, ge=1, le=168)


class SampleDetection(SentrixModel):
    ts: datetime
    confidence: float
    thumb_url: str | None = None
    likely_true_positive: bool = True
    note: str | None = None


class SimulationResult(SentrixModel):
    """Mandatory commissioning gate: shows the installer exactly how many
    alerts a config will produce, before it is armed."""

    simulated_from: datetime
    simulated_to: datetime
    hours: int
    predicted_alerts_per_day: float
    alert_budget: int
    within_budget: bool
    sample_detections: list[SampleDetection] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    recommendation: str


# ------------------------------------------------------------------ events
class DetectedObject(SentrixModel):
    track_id: str | None = None
    object_class: str
    confidence: float
    attributes: dict[str, Any] = Field(default_factory=dict)
    bbox: list[float] | None = Field(default=None, description="[x1,y1,x2,y2] normalised")


class EventMedia(SentrixModel):
    thumb_url: str | None = None
    clip_url: str | None = None
    clip_duration_s: int | None = None
    pre_roll_s: int = 8


class EventOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    channel_id: uuid.UUID
    channel_name: str | None = None
    skill_id: str
    skill_version: str
    occurred_at: datetime
    detected_at: datetime
    severity: str
    confidence: float
    confidence_label: str | None = Field(
        default=None,
        description="Human phrasing, e.g. 'very likely'. Never show a raw score to an operator.",
    )
    verified_by_vlm: bool = False
    explanation: str | None = Field(
        default=None, description="Plain language. Never 'motion detected'."
    )
    object_class: str | None = None
    object_count: int | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    zone_name: str | None = None
    media: EventMedia | None = None
    inference_location: str = "edge"
    model_ids: dict[str, Any] = Field(default_factory=dict)
    incident_id: uuid.UUID | None = None
    feedback: str | None = None


class EventIngest(SentrixModel):
    """Payload the edge agent pushes. Idempotent by construction."""

    idempotency_key: uuid.UUID
    channel_id: uuid.UUID
    skill_id: str
    skill_version: str = "1.0.0"
    occurred_at: datetime
    severity: str = "medium"
    confidence: float = Field(ge=0, le=1)
    verified_by_vlm: bool = False
    explanation: str | None = None
    object_class: str | None = None
    object_count: int | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    zone_name: str | None = None
    thumb_key: str | None = None
    clip_key: str | None = None
    clip_duration_s: int | None = None
    model_ids: dict[str, Any] = Field(default_factory=dict)


class EventBatch(SentrixModel):
    events: list[EventIngest] = Field(max_length=100)


class FeedbackIn(SentrixModel):
    verdict: Literal["correct", "wrong", "unsure"]
    reason: str | None = Field(
        default=None,
        description="e.g. reflection, shadow, authorised person, animal, ceiling fan",
        max_length=128,
    )


# --------------------------------------------------------------- incidents
class IncidentOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    reference: str
    title: str
    summary: str | None = None
    severity: str
    state: str
    event_count: int
    first_event_at: datetime
    last_event_at: datetime
    channels: list[str] = Field(default_factory=list)
    assignee_id: uuid.UUID | None = None
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    resolution_note: str | None = None
    escalation_level: int = 0
    legal_hold: bool = False
    created_at: datetime


class IncidentUpdate(SentrixModel):
    state: str | None = None
    assignee_id: uuid.UUID | None = None
    resolution_note: str | None = None
    severity: str | None = None
    legal_hold: bool | None = None


class IncidentComment(SentrixModel):
    body: str = Field(min_length=1, max_length=4000)
    attachments: list[dict[str, Any]] = Field(default_factory=list)


class TimelineEntryOut(SentrixModel):
    """One step in the causal chain, assembled from the real tables."""

    at: datetime
    kind: Literal["event", "incident", "notification", "comment", "action", "resolution"]
    title: str
    detail: str | None = None
    actor_id: uuid.UUID | None = None
    ref_id: uuid.UUID | None = None
    meta: dict[str, Any] | None = None


# ------------------------------------------------------------------ search
class SearchScope(SentrixModel):
    site_ids: list[uuid.UUID] | None = None
    channel_ids: list[uuid.UUID] | None = None


class NaturalSearchRequest(SentrixModel):
    query: str = Field(
        min_length=2,
        max_length=500,
        examples=[
            "show everyone wearing a red shirt today",
            "இன்று மாலை 6 மணிக்கு பிறகு வந்தவர்கள்",
            "कल रात गेट पर कौन आया",
            "find all deliveries yesterday",
            "show helmet violations this week",
        ],
    )
    language: str | None = None
    scope: SearchScope | None = None
    limit: int = Field(default=30, ge=1, le=200)


class ParsedPlan(SentrixModel):
    object_class: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    time_from: datetime | None = None
    time_to: datetime | None = None
    zones: list[str] = Field(default_factory=list)
    direction: str | None = None
    behaviours: list[str] = Field(default_factory=list)
    aggregate: str | None = Field(default=None, description="count | compare | none")
    semantic_hint: str | None = None


class SearchInterpretation(SentrixModel):
    """Shown to the user immediately so a misparse can be corrected."""

    text_en: str
    text_local: str | None = None
    parsed: ParsedPlan


class SearchResultItem(SentrixModel):
    track_id: uuid.UUID
    channel_id: uuid.UUID
    channel_name: str | None = None
    occurred_at: datetime
    match_score: float
    matched_on: list[str] = Field(default_factory=list)
    thumb_url: str | None = None
    clip_url: str | None = None
    clip_offset_s: int = 0
    object_class: str
    attributes: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(SentrixModel):
    interpretation: SearchInterpretation
    results: list[SearchResultItem] = Field(default_factory=list)
    aggregate_result: dict[str, Any] | None = None
    caveats: list[str] = Field(
        default_factory=list,
        description=(
            "Explicit statements of what could NOT be evaluated — e.g. a camera that "
            "was in infrared, so colour matching was unavailable. Silently returning "
            "incomplete results destroys trust the first time a customer notices."
        ),
    )
    total: int = 0
    took_ms: int = 0


# ----------------------------------------------------------------- copilot
class CopilotRequest(SentrixModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: uuid.UUID | None = None
    language: str | None = None
    scope: SearchScope | None = None
    stream: bool = True


class Citation(SentrixModel):
    kind: str
    resource_id: str | None = None
    label: str
    value: str | None = None
    url: str | None = None


class ActionRequest(SentrixModel):
    """A mutating action the copilot proposes. Always needs confirmation."""

    action: str
    description: str
    resource_type: str
    resource_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    requires_confirmation: bool = True
    risk: str = Field(default="low", pattern="^(low|medium|high)$")


class CopilotResponse(SentrixModel):
    conversation_id: uuid.UUID
    message: str
    citations: list[Citation] = Field(default_factory=list)
    tools_called: list[str] = Field(default_factory=list)
    action_requests: list[ActionRequest] = Field(default_factory=list)
    language: str = "en"
    took_ms: int = 0


class DailyBrief(SentrixModel):
    generated_at: datetime
    site_count: int
    headline: str = Field(
        description="One sentence. 'All 32 cameras healthy' or '3 cameras need attention'."
    )
    overnight_events: int = 0
    critical_events: int = 0
    devices_offline: int = 0
    predictions_open: int = 0
    attention_items: list[dict[str, Any]] = Field(default_factory=list)
    reassurance: str | None = Field(
        default=None,
        description="'Nothing unusual happened' is as valuable as an alert — silence must not be ambiguous.",
    )
