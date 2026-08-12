"""Domain enumerations shared across models and schemas."""

from __future__ import annotations

from enum import StrEnum


class OrgStatus(StrEnum):
    TRIAL = "trial"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    SUSPENDED = "suspended"
    CHURNED = "churned"


class DeviceKind(StrEnum):
    IP_CAMERA = "ip_camera"
    DVR = "dvr"
    NVR = "nvr"
    ENCODER = "encoder"
    EDGE_NODE = "edge_node"
    SENSOR = "sensor"


class DeviceState(StrEnum):
    DISCOVERED = "discovered"
    CLAIMED = "claimed"
    AUTHENTICATING = "authenticating"
    CONFIGURING = "configuring"
    ACTIVE = "active"
    DEGRADED = "degraded"
    OFFLINE = "offline"
    DECOMMISSIONED = "decommissioned"


class EdgeCommandKind(StrEnum):
    """Work the cloud can hand to an edge node over the heartbeat channel."""

    DISCOVER = "discover"
    PROBE_DEVICE = "probe_device"
    VERIFY_CREDENTIALS = "verify_credentials"
    TEST_STREAM = "test_stream"


class EdgeCommandStatus(StrEnum):
    PENDING = "pending"
    DISPATCHED = "dispatched"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    EXPIRED = "expired"


class Transport(StrEnum):
    ONVIF = "onvif"
    RTSP = "rtsp"
    SDK = "sdk"
    CLOUD_RELAY = "cloud_relay"
    FILE = "file"


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentState(StrEnum):
    NEW = "new"
    ACKNOWLEDGED = "acknowledged"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    CLOSED = "closed"
    FALSE_POSITIVE = "false_positive"


class FeedbackVerdict(StrEnum):
    CORRECT = "correct"
    WRONG = "wrong"
    UNSURE = "unsure"


class InferenceLocation(StrEnum):
    EDGE = "edge"
    CLOUD = "cloud"
    DEVICE_NATIVE = "device_native"


class DeploymentMode(StrEnum):
    """M1 Edge-Lite · M2 Edge-Standard · M3 Edge-Pro · M4 Cloud-Direct
    M5 Hybrid · M6 Sovereign/Air-gapped"""

    M1 = "M1"
    M2 = "M2"
    M3 = "M3"
    M4 = "M4"
    M5 = "M5"
    M6 = "M6"


class PlanCode(StrEnum):
    FREE = "free"
    STARTER = "starter"
    PROFESSIONAL = "professional"
    BUSINESS = "business"
    ENTERPRISE = "enterprise"


class SubscriptionStatus(StrEnum):
    TRIALING = "trialing"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    GRACE = "grace"
    SUSPENDED = "suspended"
    CANCELLED = "cancelled"


class BillingTerm(StrEnum):
    MONTHLY = "monthly"
    ANNUAL = "annual"


class InvoiceStatus(StrEnum):
    DRAFT = "draft"
    ISSUED = "issued"
    PAID = "paid"
    PARTIALLY_PAID = "partially_paid"
    OVERDUE = "overdue"
    VOID = "void"
    REFUNDED = "refunded"


class PaymentStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUNDED = "refunded"


class PaymentMethod(StrEnum):
    UPI = "upi"
    UPI_AUTOPAY = "upi_autopay"
    CARD = "card"
    NETBANKING = "netbanking"
    NACH = "nach"
    WALLET = "wallet"
    BANK_TRANSFER = "bank_transfer"


class PartnerTier(StrEnum):
    REGISTERED = "registered"
    SILVER = "silver"
    GOLD = "gold"
    ELITE = "elite"


class SkillTier(StrEnum):
    CORE = "core"
    PRO = "pro"
    PREMIUM = "premium"
    GATED = "gated"


class ERStatus(StrEnum):
    """MeitY Essential Requirements / STQC posture. Advisory only —
    the mandate governs sale, not continued operation of installed units."""

    COMPLIANT = "compliant"
    NON_COMPLIANT = "non_compliant"
    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"


class DPRKind(StrEnum):
    ACCESS = "access"
    ERASURE = "erasure"
    CORRECTION = "correction"
    GRIEVANCE = "grievance"


class DPRState(StrEnum):
    RECEIVED = "received"
    VERIFYING = "verifying"
    PROCESSING = "processing"
    FULFILLED = "fulfilled"
    REFUSED = "refused"
    WITHDRAWN = "withdrawn"


class TicketStatus(StrEnum):
    OPEN = "open"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    WAITING_CUSTOMER = "waiting_customer"
    RESOLVED = "resolved"
    CLOSED = "closed"


class TicketSource(StrEnum):
    MANUAL = "manual"
    PREDICTIVE = "predictive"
    COPILOT = "copilot"
    HEALTH = "health"


class MediaKind(StrEnum):
    CLIP = "clip"
    THUMBNAIL = "thumbnail"
    EXPORT = "export"
    REPORT = "report"
    SNAPSHOT = "snapshot"


class StorageTier(StrEnum):
    HOT = "hot"
    WARM = "warm"
    COLD = "cold"


class NotificationChannel(StrEnum):
    IN_APP = "in_app"
    PUSH = "push"
    EMAIL = "email"
    SMS = "sms"
    WHATSAPP = "whatsapp"
    WEBHOOK = "webhook"
    TELEGRAM = "telegram"


class PredictionType(StrEnum):
    HDD_FAILURE = "hdd_failure"
    IR_DEGRADATION = "ir_degradation"
    OVERHEAT = "overheat"
    IMAGE_DEGRADATION = "image_degradation"
    LENS_OBSTRUCTION = "lens_obstruction"
    NETWORK_CONGESTION = "network_congestion"
    POWER_INSTABILITY = "power_instability"
    STORAGE_FULL = "storage_full"
    REBOOT_PATTERN = "reboot_pattern"
    UPS_BATTERY = "ups_battery"
