"""SQLAlchemy model registry.

Importing this package populates ``Base.metadata`` for Alembic autogenerate
and for ``init_models()`` in tests.
"""

from __future__ import annotations

from app.models.ai import (
    ChannelSkill,
    CopilotConversation,
    Event,
    Incident,
    IncidentComment,
    SearchQuery,
    Skill,
    Track,
)
from app.models.billing import (
    Invoice,
    InvoiceLine,
    Payment,
    PaymentMandate,
    Plan,
    Subscription,
    UsageSnapshot,
)
from app.models.compliance import (
    AuditLog,
    ConsentRecord,
    DataRequest,
    DPIARecord,
    LegalAttestation,
    MediaObject,
    RetentionPolicy,
)
from app.models.device import (
    Channel,
    Device,
    DeviceModel,
    DeviceTelemetry,
    EdgeCommand,
    EdgeNode,
    MaintenancePrediction,
)
from app.models.partner import (
    AMCContract,
    Commission,
    DealRegistration,
    InventoryItem,
    Notification,
    Ticket,
    Webhook,
    WebhookDelivery,
)
from app.models.tenancy import (
    ApiKey,
    Membership,
    Organization,
    Partner,
    RefreshToken,
    Role,
    Site,
    SiteGroup,
    User,
)

__all__ = [
    "AMCContract",
    "ApiKey",
    "AuditLog",
    "Channel",
    "ChannelSkill",
    "Commission",
    "ConsentRecord",
    "CopilotConversation",
    "DPIARecord",
    "DataRequest",
    "DealRegistration",
    "Device",
    "DeviceModel",
    "DeviceTelemetry",
    "EdgeCommand",
    "EdgeNode",
    "Event",
    "Incident",
    "IncidentComment",
    "InventoryItem",
    "Invoice",
    "InvoiceLine",
    "LegalAttestation",
    "MaintenancePrediction",
    "MediaObject",
    "Membership",
    "Notification",
    "Organization",
    "Partner",
    "Payment",
    "PaymentMandate",
    "Plan",
    "RefreshToken",
    "RetentionPolicy",
    "Role",
    "SearchQuery",
    "Site",
    "SiteGroup",
    "Skill",
    "Subscription",
    "Ticket",
    "Track",
    "UsageSnapshot",
    "User",
    "Webhook",
    "WebhookDelivery",
]
