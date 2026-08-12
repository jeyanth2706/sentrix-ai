"""Device onboarding: the step between "a camera exists" and "it is monitored".

The full sequence the installer walks through::

    DISCOVER → IDENTIFY → PROBE → SHOW CAPABILITIES → ENTER CREDENTIALS
      → VERIFY → CREATE DEVICE → CREATE CHANNELS → SYNC BILLING → MONITOR

The persistence half of that lived inline in ``devices.py``'s auto-configure
endpoint. It is lifted here unchanged in behaviour so the edge path and the
direct path create devices identically — two code paths that both create
Devices will diverge, and the one that diverges is always the one that
forgets to sync the billing meter.

Credential handling, which is the part that must not be got wrong:

* Passwords arrive over TLS, are encrypted with the existing AES-256-GCM
  ``CredentialCipher`` (tenant id as AAD), and the plaintext is never
  persisted, logged, echoed in a response, or written into audit metadata.
* Weak passwords are flagged rather than rejected. An installer at a site
  with a camera on ``admin/admin`` needs it onboarded *and* flagged; refusing
  the onboarding just means the camera stays unmonitored and still weak.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import and_, select

from app.adapters.base import DeviceCredentials
from app.core.exceptions import Conflict, ValidationFailed
from app.core.logging import get_logger
from app.core.security import credential_cipher
from app.models.device import Channel, Device
from app.models.enums import DeviceKind, DeviceState, ERStatus, Transport
from app.services.audit import AuditAction, AuditService
from app.services.billing import BillingService
from app.services.capabilities import build_matrix
from app.services.device_identity import apply_identity, resolve_identity

log = get_logger(__name__)

# Defaults shipped by vendors and left in place at a depressing number of
# sites. Flagged, never silently accepted as fine.
WEAK_PASSWORDS = {
    "admin",
    "admin123",
    "12345",
    "123456",
    "1234",
    "password",
    "pass",
    "root",
    "888888",
    "666666",
    "abc123",
    "admin@123",
    "",
}


class OnboardingService:
    """Creates devices and channels from a completed probe."""

    def __init__(self, db: Any) -> None:
        self.db = db

    # ------------------------------------------------------------- guards
    async def check_available(self, site_id: uuid.UUID, ip: str) -> None:
        """Reject a duplicate before any credential work happens."""
        existing = (
            await self.db.execute(
                select(Device).where(
                    and_(
                        Device.site_id == site_id,
                        Device.ip_address == ip,
                        Device.deleted_at.is_(None),
                    )
                )
            )
        ).scalar_one_or_none()
        if existing:
            raise Conflict(
                f"A device at {ip} is already managed at this site "
                f"('{existing.display_name}').",
                hints=[
                    "Open the existing device to update its credentials or channels.",
                    "Remove the existing device first if the hardware was replaced.",
                ],
            )

    @staticmethod
    def credentials_from(username: str, password: str) -> DeviceCredentials:
        return DeviceCredentials(username=username, password=password)

    # ---------------------------------------------------------- creation
    async def create_from_probe(
        self,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        ip: str,
        probe: dict[str, Any],
        username: str,
        password: str,
        display_name: str | None,
        purchased_brand: str | None,
        ports: dict[str, int] | None,
        edge_node_id: uuid.UUID | None,
        actor_id: uuid.UUID | None,
        ownership_affirmed: bool,
        channel_indexes: list[int] | None = None,
    ) -> tuple[Device, list[Channel], dict[str, Any]]:
        """Persist a probed device, its channels, and its billing impact.

        ``probe`` is the output of UDAL ``auto_configure`` — from the cloud
        directly, or relayed from the edge node. Both shapes are identical by
        construction; that is why the edge returns it verbatim.
        """
        if not ownership_affirmed:
            # A deliberate speed bump. Scanning and adopting cameras someone
            # else owns is the failure mode that ends a security company.
            raise ValidationFailed(
                "Confirm that you are authorised to connect this device before onboarding it.",
                hints=["Set ownership_affirmed to true once the customer has authorised it."],
            )

        await self.check_available(site_id, ip)

        identity = probe.get("identity") or {}
        caps = probe.get("capabilities") or {}
        channels = probe.get("channels") or []
        adapter_id = probe.get("adapter_id")

        # An installer may adopt only some inputs of a 16-channel recorder.
        # The capability matrix is still built from everything the device
        # reported — what the hardware can do does not change because fewer
        # channels were selected.
        selected = channels
        if channel_indexes is not None:
            wanted = set(channel_indexes)
            selected = [c for c in channels if c.get("index") in wanted]
            if not selected:
                raise ValidationFailed(
                    "None of the selected channels exist on this device.",
                    hints=[
                        "Channels reported by the device: "
                        + (
                            ", ".join(str(c.get("index")) for c in channels)
                            or "none were enumerated"
                        )
                    ],
                )

        resolved = resolve_identity(
            purchased_brand=purchased_brand,
            detected_brand=identity.get("manufacturer") or probe.get("manufacturer"),
            evidence=probe.get("evidence") or {},
            adapter_id=adapter_id,
            model=identity.get("model"),
            oem_lineage=identity.get("oem_lineage"),
        )
        matrix = build_matrix(caps or None, channels=channels, adapter_id=adapter_id)

        now = datetime.now(UTC)
        device = Device(
            org_id=org_id,
            site_id=site_id,
            edge_node_id=edge_node_id,
            display_name=(
                display_name
                or identity.get("model")
                or f"{resolved['manufacturer'] or 'Camera'} {ip}"
            ),
            # More than one channel means a recorder, not a camera. Getting
            # this wrong misprices the site.
            kind=DeviceKind.NVR if len(channels) > 1 else DeviceKind.IP_CAMERA,
            firmware=identity.get("firmware"),
            serial_number=identity.get("serial"),
            mac_address=identity.get("mac"),
            ip_address=ip,
            ports=ports or {"http": 80, "rtsp": 554},
            adapter_version=probe.get("adapter_version"),
            transport=(
                Transport.ONVIF if adapter_id and "onvif" in adapter_id else Transport.RTSP
            ),
            quirks=probe.get("quirks") or [],
            caps_declared=caps.get("declared", []),
            caps_effective=caps.get("effective", []),
            caps_probed_at=now if caps else None,
            caps_notes=caps.get("notes", []),
            caps_matrix=matrix,
            cred_username=username,
            cred_ciphertext=credential_cipher.encrypt(password, str(org_id)),
            cred_rotated_at=now,
            cred_is_weak=password.lower() in WEAK_PASSWORDS,
            # DEGRADED, not ACTIVE, when nothing was proven to work: the
            # device is adopted but the dashboard must not imply it is healthy.
            state=DeviceState.ACTIVE if caps.get("effective") else DeviceState.DEGRADED,
            state_changed_at=now,
            last_seen_at=now,
            installed_by=actor_id,
            installed_at=date.today(),
            er_status=ERStatus.UNKNOWN,
        )
        apply_identity(device, resolved)
        self.db.add(device)
        await self.db.flush()

        created = await self.create_channels(
            device=device, org_id=org_id, site_id=site_id, channels=selected
        )

        await AuditService(self.db).record(
            AuditAction.DEVICE_CREATED,
            org_id=org_id,
            actor_id=actor_id,
            resource_type="device",
            resource_id=device.id,
            site_id=site_id,
            meta={
                "ip": ip,
                "brand_purchased": resolved["brand_purchased"],
                "brand_detected": resolved["brand_detected"],
                "oem_lineage": resolved["oem_lineage"],
                "adapter": adapter_id,
                "channels": len(created),
                "ownership_affirmed": ownership_affirmed,
                "credential_username": username,
                "capabilities_supported": matrix["summary"]["supported"],
                "capabilities_unknown": matrix["summary"]["unknown"],
                # No password, and no field that could carry one.
            },
        )
        await self.db.flush()

        # Billing follows the hardware. A channel that exists but is not
        # metered is revenue lost silently.
        await BillingService(self.db).sync_subscription_quantities(site_id)

        if device.cred_is_weak:
            log.warning(
                "weak_device_credentials",
                device_id=str(device.id),
                site_id=str(site_id),
                detail="Device onboarded with a known-default password.",
            )
        if resolved["brand_conflict"]:
            log.info(
                "device_brand_conflict",
                device_id=str(device.id),
                recorded=resolved["brand_purchased"],
                reported=resolved["brand_detected"],
            )

        return device, created, {"identity": resolved, "capability_matrix": matrix}

    async def create_channels(
        self,
        *,
        device: Device,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        channels: list[dict[str, Any]],
    ) -> list[Channel]:
        """Create one Channel row per enumerated video input.

        A device with no enumerable channels still gets one: a camera that
        streams but will not answer ONVIF channel enumeration is common, and
        an onboarded device with zero channels can neither be viewed nor
        billed.
        """
        if not channels:
            channels = [{"index": 0, "name": "Channel 1"}]

        created: list[Channel] = []
        for ch in channels:
            row = Channel(
                org_id=org_id,
                site_id=site_id,
                device_id=device.id,
                channel_index=ch.get("index", 0),
                display_name=ch.get("name") or f"Channel {ch.get('index', 0) + 1}",
                main_stream=ch.get("main_stream"),
                sub_stream=ch.get("sub_stream"),
                is_ptz=bool(ch.get("is_ptz", False)),
                has_audio=bool(ch.get("has_audio", False)),
            )
            self.db.add(row)
            created.append(row)
        await self.db.flush()
        return created

    # ------------------------------------------------------------ updates
    async def record_probe(self, device: Device, probe: dict[str, Any]) -> dict[str, Any]:
        """Refresh capabilities on an existing device after a re-probe.

        Capabilities drift: a firmware update adds ONVIF events, or a failing
        disk removes storage reporting. A device probed once at onboarding and
        never again slowly becomes fiction.
        """
        caps = probe.get("capabilities") or {}
        channels = probe.get("channels") or []
        matrix = build_matrix(
            caps or None, channels=channels, adapter_id=probe.get("adapter_id")
        )
        if caps:
            device.caps_declared = caps.get("declared", [])
            device.caps_effective = caps.get("effective", [])
            device.caps_notes = caps.get("notes", [])
            device.caps_probed_at = datetime.now(UTC)
        device.caps_matrix = matrix
        if quirks := probe.get("quirks"):
            device.quirks = quirks

        identity = probe.get("identity") or {}
        resolved = resolve_identity(
            purchased_brand=device.brand_purchased,
            detected_brand=identity.get("manufacturer") or probe.get("manufacturer"),
            evidence=probe.get("evidence") or {},
            adapter_id=probe.get("adapter_id") or device.adapter_id,
            model=identity.get("model") or device.model,
            oem_lineage=identity.get("oem_lineage") or device.oem_lineage,
        )
        apply_identity(device, resolved)
        device.last_seen_at = datetime.now(UTC)
        return {"identity": resolved, "capability_matrix": matrix}
