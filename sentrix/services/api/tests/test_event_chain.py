"""The production event value chain, end to end.

These tests exercise the path a real detection takes: an edge agent posts an
event, it becomes an incident, a searchable track and a queued notification,
a human acknowledges it, and a worker attempts delivery. The emphasis is on
the properties that decide whether the system is trustworthy in a shop at
2am — idempotency, tenant isolation, and honest reporting of delivery state —
rather than on happy-path plumbing.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select

from app.models import Channel, Event, Incident, Notification, Track
from app.services.correlation import highest_severity, severity_rank
from app.services.delivery import (
    TERMINAL_STATUSES,
    DeliveryDispatcher,
    build_dedupe_key,
)
from app.services.incidents import ALLOWED_TRANSITIONS
from app.services.search import QueryPlanner

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------- fixtures
@pytest_asyncio.fixture
async def camera(client: AsyncClient, registered: dict, site: dict, session_factory) -> dict:
    """A real claimed camera with a real channel.

    The device goes through the public API so adapter selection and ownership
    affirmation are exercised for real. The channel is then created directly,
    because channel creation normally happens during ONVIF probing against
    live hardware, which is not available in a test run. Everything the event
    chain reads from a channel — org, site, device, display name — is real.
    """
    r = await client.post(
        "/api/v1/devices",
        headers=registered["headers"],
        json={
            "site_id": site["id"],
            "display_name": "Shop Floor Gate",
            "kind": "ip_camera",
            "ip_address": "192.168.1.64",
            "manufacturer": "Hikvision",
            "model": "DS-2CD2143G2-I",
            "ownership_affirmed": True,
        },
    )
    assert r.status_code == 201, r.text
    device = r.json()

    async with session_factory() as s:
        channel = Channel(
            org_id=uuid.UUID(site["org_id"]),
            site_id=uuid.UUID(site["id"]),
            device_id=uuid.UUID(device["id"]),
            channel_index=1,
            display_name="Gate Camera",
            zone_label="gate",
            ai_enabled=True,
        )
        s.add(channel)
        await s.commit()
        await s.refresh(channel)

    return {"device": device, "channel": {"id": str(channel.id), "site_id": site["id"]}}


def _event(channel_id: str, **over) -> dict:
    """A well-formed edge detection payload."""
    base = {
        "idempotency_key": str(uuid.uuid4()),
        "channel_id": channel_id,
        "skill_id": "intrusion.detect",
        "skill_version": "1.2.0",
        "occurred_at": datetime.now(UTC).isoformat(),
        "severity": "high",
        "confidence": 0.91,
        "object_class": "person",
        "object_count": 1,
        "attributes": {"upper_colour": "red", "direction": "in"},
        "zone_name": "gate",
        "thumb_key": "thumbs/abc.jpg",
        "clip_key": "clips/abc.mp4",
        "clip_duration_s": 12,
        "model_ids": {"detector": "yolov8n", "vlm": "qwen2-vl-2b"},
    }
    base.update(over)
    return base


async def _ingest(client: AsyncClient, headers: dict, *events: dict) -> dict:
    r = await client.post(
        "/api/v1/events/ingest", headers=headers, json={"events": list(events)}
    )
    assert r.status_code == 202, r.text
    return r.json()


# ----------------------------------------------------- 1. event -> incident
async def test_event_ingest_creates_incident_track_and_notification(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """One high-severity detection should produce the whole chain."""
    body = await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))

    assert body["accepted"] == 1
    assert body["duplicates"] == 0
    assert body["incidents_created"] == 1
    assert body["tracks_indexed"] == 1
    # The owner is a recipient of their own org's alerts.
    assert body["notifications_queued"] >= 1


async def test_informational_event_does_not_create_an_incident(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """A low-severity people-count tick is data, not an emergency. If these
    raised incidents the console would be unusable within a day."""
    body = await _ingest(
        client,
        registered["headers"],
        _event(camera["channel"]["id"], severity="info", skill_id="people.count"),
    )

    assert body["accepted"] == 1
    assert body["incidents_created"] == 0
    assert body["notifications_queued"] == 0
    # ...but it is still searchable.
    assert body["tracks_indexed"] == 1


async def test_repeat_detections_correlate_into_one_incident(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """Someone loitering triggers the same skill repeatedly. That is one
    incident with a rising event count, not five separate incidents."""
    ch = camera["channel"]["id"]
    now = datetime.now(UTC)
    first = await _ingest(
        client, registered["headers"], _event(ch, occurred_at=now.isoformat())
    )
    assert first["incidents_created"] == 1

    later = await _ingest(
        client,
        registered["headers"],
        _event(ch, occurred_at=(now + timedelta(seconds=30)).isoformat()),
        _event(ch, occurred_at=(now + timedelta(seconds=60)).isoformat()),
    )
    assert later["incidents_created"] == 0
    assert later["incidents_correlated"] == 2

    r = await client.get("/api/v1/incidents", headers=registered["headers"])
    incidents = r.json()["data"]
    assert len(incidents) == 1
    assert incidents[0]["event_count"] == 3


async def test_correlation_does_not_merge_across_a_long_gap(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """Two intrusions six hours apart are two separate incidents. Merging them
    would understate how often the site is being probed."""
    ch = camera["channel"]["id"]
    now = datetime.now(UTC)
    await _ingest(client, registered["headers"], _event(ch, occurred_at=now.isoformat()))
    second = await _ingest(
        client,
        registered["headers"],
        _event(ch, occurred_at=(now - timedelta(hours=6)).isoformat()),
    )
    assert second["incidents_created"] == 1

    incidents = (
        await client.get("/api/v1/incidents", headers=registered["headers"])
    ).json()["data"]
    assert len(incidents) == 2


async def test_highest_severity_wins_when_correlating(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """An incident that starts medium and escalates to critical must end up
    critical. Severity ratchets up and never silently downgrades."""
    ch = camera["channel"]["id"]
    now = datetime.now(UTC)
    await _ingest(
        client, registered["headers"], _event(ch, severity="medium", occurred_at=now.isoformat())
    )
    await _ingest(
        client,
        registered["headers"],
        _event(
            ch, severity="critical", occurred_at=(now + timedelta(seconds=20)).isoformat()
        ),
    )
    await _ingest(
        client,
        registered["headers"],
        _event(ch, severity="low", occurred_at=(now + timedelta(seconds=40)).isoformat()),
    )

    incidents = (
        await client.get("/api/v1/incidents", headers=registered["headers"])
    ).json()["data"]
    assert len(incidents) == 1
    assert incidents[0]["severity"] == "critical"


def test_severity_ordering_is_total() -> None:
    assert severity_rank("critical") > severity_rank("high") > severity_rank("medium")
    assert severity_rank("medium") > severity_rank("low") > severity_rank("info")
    assert highest_severity("low", "critical") == "critical"
    assert highest_severity("critical", "low") == "critical"
    # An unrecognised label must not outrank a real one.
    assert highest_severity("high", "banana") == "high"


# ------------------------------------------------------------ idempotency
async def test_replayed_batch_creates_no_duplicates_anywhere(
    client: AsyncClient, registered: dict, camera: dict, db
) -> None:
    """The edge agent stores and forwards. After a reconnect it will resend
    batches it already delivered. Nothing downstream may be duplicated —
    not the event, not the incident, not the track, not the notification."""
    ev = _event(camera["channel"]["id"])

    first = await _ingest(client, registered["headers"], ev)
    assert first["accepted"] == 1
    notifications_first = first["notifications_queued"]

    for _ in range(3):
        replay = await _ingest(client, registered["headers"], ev)
        assert replay["accepted"] == 0
        assert replay["duplicates"] == 1
        assert replay["incidents_created"] == 0
        assert replay["tracks_indexed"] == 0
        assert replay["notifications_queued"] == 0

    key = uuid.UUID(ev["idempotency_key"])
    events = (await db.execute(select(Event).where(Event.idempotency_key == key))).scalars().all()
    assert len(events) == 1

    incidents = (await db.execute(select(Incident))).scalars().all()
    assert len(incidents) == 1

    tracks = (await db.execute(select(Track).where(Track.event_id == events[0].id))).scalars().all()
    assert len(tracks) == 1

    notes = (await db.execute(select(Notification))).scalars().all()
    assert len(notes) == notifications_first


async def test_duplicate_idempotency_key_within_one_batch(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """A malformed batch that repeats a key internally is still deduplicated."""
    ev = _event(camera["channel"]["id"])
    body = await _ingest(client, registered["headers"], ev, ev, ev)
    assert body["accepted"] == 1
    assert body["duplicates"] == 2


# --------------------------------------------------------- event -> track
async def test_track_is_populated_from_the_real_event(
    client: AsyncClient, registered: dict, camera: dict, db
) -> None:
    """Track fields must come from the event, never from plausible-looking
    defaults. A fabricated colour would send someone after the wrong person."""
    ev = _event(
        camera["channel"]["id"],
        attributes={"upper_colour": "red", "lower_colour": "black", "direction": "in"},
        zone_name="gate",
    )
    await _ingest(client, registered["headers"], ev)

    track = (
        await db.execute(
            select(Track).join(Event, Track.event_id == Event.id).where(
                Event.idempotency_key == uuid.UUID(ev["idempotency_key"])
            )
        )
    ).scalar_one()

    assert track.object_class == "person"
    assert track.attributes["upper_colour"] == "red"
    assert track.direction == "inbound"  # normalised from the edge's "in"
    assert track.entry_zone == "gate"
    assert track.thumb_key == "thumbs/abc.jpg"
    assert track.channel_id == uuid.UUID(camera["channel"]["id"])
    assert track.org_id is not None


async def test_track_leaves_unknown_fields_null_rather_than_guessing(
    client: AsyncClient, registered: dict, camera: dict, db
) -> None:
    """A bare detection with no attributes must produce nulls, not defaults."""
    ev = _event(
        camera["channel"]["id"],
        attributes={},
        zone_name=None,
        object_class=None,
        thumb_key=None,
        clip_key=None,
        clip_duration_s=None,
    )
    await _ingest(client, registered["headers"], ev)

    track = (
        await db.execute(
            select(Track).join(Event, Track.event_id == Event.id).where(
                Event.idempotency_key == uuid.UUID(ev["idempotency_key"])
            )
        )
    ).scalar_one()

    assert track.direction is None
    assert track.entry_zone is None
    assert track.thumb_key is None
    # Track.object_class is NOT NULL in the schema, so it cannot be null here.
    # It must be the explicit "unknown" sentinel rather than a plausible guess
    # like "person" — a search for people must not return this row.
    assert track.object_class == "unknown"


# ------------------------------------------------------- search regression
def test_in_is_not_parsed_as_a_direction() -> None:
    """'people in red' is a colour query. Treating 'in' as inbound made this
    return only people walking towards the camera — the original defect."""
    planner = QueryPlanner()

    plan = planner.parse("people in red")
    assert plan["direction"] is None
    assert plan["attributes"].get("upper_colour") == "red"

    plan = planner.parse("person in blue shirt")
    assert plan["direction"] is None
    assert plan["attributes"].get("upper_colour") == "blue"

    plan = planner.parse("cars in the parking lot")
    assert plan["direction"] is None
    assert "parking" in plan["zones"]


def test_real_direction_phrases_still_parse() -> None:
    planner = QueryPlanner()
    assert planner.parse("who entered the gate")["direction"] == "inbound"
    assert planner.parse("show people going out")["direction"] == "outbound"
    assert planner.parse("vehicles that departed")["direction"] == "outbound"


def test_zone_queries_are_understood() -> None:
    planner = QueryPlanner()

    plan = planner.parse("people near the gate")
    assert plan["object_class"] == "person"
    assert "gate" in plan["zones"]
    assert plan["direction"] is None

    plan = planner.parse("vehicles at entrance")
    assert plan["object_class"] == "vehicle"
    assert "entrance" in plan["zones"]
    assert plan["direction"] is None


async def test_search_still_finds_tracks_with_unknown_direction(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """Most cameras never report a direction. If direction were an
    unconditional SQL filter, every one of those tracks would be invisible."""
    await _ingest(
        client,
        registered["headers"],
        _event(
            camera["channel"]["id"],
            attributes={"upper_colour": "red"},  # no direction from this camera
            object_class="person",
        ),
    )

    r = await client.post(
        "/api/v1/search/natural",
        headers=registered["headers"],
        json={"query": "people in red today"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["total"] >= 1


# --------------------------------------------------- incident lifecycle
async def test_incident_acknowledge_and_resolve(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    h = registered["headers"]
    await _ingest(client, h, _event(camera["channel"]["id"]))
    incident = (await client.get("/api/v1/incidents", headers=h)).json()["data"][0]

    r = await client.patch(
        f"/api/v1/incidents/{incident['id']}", headers=h, json={"state": "acknowledged"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "acknowledged"
    assert r.json()["acknowledged_at"] is not None

    r = await client.patch(
        f"/api/v1/incidents/{incident['id']}",
        headers=h,
        json={"state": "resolved", "resolution_note": "Staff member, badge verified."},
    )
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "resolved"
    assert r.json()["resolved_at"] is not None


async def test_invalid_state_transition_is_rejected(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """A closed incident cannot jump straight back to acknowledged."""
    h = registered["headers"]
    await _ingest(client, h, _event(camera["channel"]["id"]))
    incident = (await client.get("/api/v1/incidents", headers=h)).json()["data"][0]

    await client.patch(f"/api/v1/incidents/{incident['id']}", headers=h, json={"state": "resolved"})
    await client.patch(f"/api/v1/incidents/{incident['id']}", headers=h, json={"state": "closed"})

    r = await client.patch(
        f"/api/v1/incidents/{incident['id']}", headers=h, json={"state": "acknowledged"}
    )
    assert r.status_code in (400, 409, 422), r.text


def test_lifecycle_uses_only_existing_states() -> None:
    """Guard against inventing states the model cannot store."""
    known = {"new", "acknowledged", "investigating", "resolved", "false_positive", "closed"}
    for src, dests in ALLOWED_TRANSITIONS.items():
        assert src in known, f"unknown source state {src}"
        assert set(dests) <= known, f"unknown target from {src}: {set(dests) - known}"


async def test_incident_timeline_tells_the_whole_story(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    """Event -> incident -> notification -> action -> resolution, in order.
    This is what an operator reads during a dispute."""
    h = registered["headers"]
    await _ingest(client, h, _event(camera["channel"]["id"]))
    incident = (await client.get("/api/v1/incidents", headers=h)).json()["data"][0]

    await client.patch(f"/api/v1/incidents/{incident['id']}", headers=h, json={"state": "acknowledged"})
    await client.patch(
        f"/api/v1/incidents/{incident['id']}",
        headers=h,
        json={"state": "resolved", "resolution_note": "False alarm — cat."},
    )

    r = await client.get(f"/api/v1/incidents/{incident['id']}/timeline", headers=h)
    assert r.status_code == 200, r.text
    entries = r.json()
    kinds = {e["kind"] for e in entries}
    assert "event" in kinds
    assert kinds & {"action", "resolution", "incident"}

    times = [datetime.fromisoformat(e["at"].replace("Z", "+00:00")) for e in entries]
    assert times == sorted(times), "timeline must be chronological"


async def test_incident_events_endpoint_returns_contributing_events(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    h = registered["headers"]
    ch = camera["channel"]["id"]
    now = datetime.now(UTC)
    await _ingest(client, h, _event(ch, occurred_at=now.isoformat()))
    await _ingest(client, h, _event(ch, occurred_at=(now + timedelta(seconds=30)).isoformat()))

    incident = (await client.get("/api/v1/incidents", headers=h)).json()["data"][0]
    r = await client.get(f"/api/v1/incidents/{incident['id']}/events", headers=h)
    assert r.status_code == 200, r.text
    assert len(r.json()) == 2


# ------------------------------------------------------------ notifications
async def test_notification_inbox_list_get_and_read(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    h = registered["headers"]
    await _ingest(client, h, _event(camera["channel"]["id"]))

    r = await client.get("/api/v1/notifications", headers=h)
    assert r.status_code == 200, r.text
    notes = r.json()["data"]
    assert notes, "the owner should have been notified"
    assert notes[0]["read_at"] is None

    note_id = notes[0]["id"]
    r = await client.get(f"/api/v1/notifications/{note_id}", headers=h)
    assert r.status_code == 200, r.text

    r = await client.post(f"/api/v1/notifications/{note_id}/read", headers=h)
    assert r.status_code == 200, r.text

    r = await client.get(f"/api/v1/notifications/{note_id}", headers=h)
    assert r.json()["read_at"] is not None

    # Reading twice must not error or shift the original timestamp.
    first_read = r.json()["read_at"]
    await client.post(f"/api/v1/notifications/{note_id}/read", headers=h)
    r = await client.get(f"/api/v1/notifications/{note_id}", headers=h)
    assert r.json()["read_at"] == first_read


async def test_mark_all_read_and_unread_counts(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    h = registered["headers"]
    ch = camera["channel"]["id"]
    now = datetime.now(UTC)
    for i in range(3):
        await _ingest(
            client, h, _event(ch, occurred_at=(now - timedelta(hours=i * 3)).isoformat())
        )

    counts = (await client.get("/api/v1/notifications/counts", headers=h)).json()
    assert counts["unread"] >= 1

    r = await client.post("/api/v1/notifications/read-all", headers=h)
    assert r.status_code == 200, r.text

    counts = (await client.get("/api/v1/notifications/counts", headers=h)).json()
    assert counts["unread"] == 0


# ---------------------------------------------------------------- delivery
async def test_unconfigured_provider_is_recorded_honestly_not_faked(
    client: AsyncClient, registered: dict, camera: dict, db
) -> None:
    """The single most dangerous lie this system could tell is 'alert sent'
    when no SMS provider is configured. It must say so."""
    await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))

    notes = (await db.execute(select(Notification))).scalars().all()
    assert notes

    dispatcher = DeliveryDispatcher(db)
    stats = await dispatcher.dispatch_pending(limit=50)
    assert stats["attempted"] >= 1

    await db.commit()
    notes = (await db.execute(select(Notification))).scalars().all()
    for n in notes:
        assert n.status in {
            "queued",
            "sent",
            "delivered",
            "failed",
            "provider_not_configured",
        }
        if n.channel in {"sms", "whatsapp", "email", "push"}:
            # No credentials in the test environment, so these cannot succeed.
            assert n.status != "delivered", (
                f"{n.channel} claimed delivery with no provider configured"
            )
        if n.status == "provider_not_configured":
            assert n.failed_reason


async def test_in_app_notification_is_genuinely_delivered(
    client: AsyncClient, registered: dict, camera: dict, db
) -> None:
    """in_app needs no external provider — the row in the database *is* the
    delivery — so it is the one channel allowed to report success."""
    await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))
    await DeliveryDispatcher(db).dispatch_pending(limit=50)
    await db.commit()

    in_app = (
        await db.execute(select(Notification).where(Notification.channel == "in_app"))
    ).scalars().all()
    assert in_app
    for n in in_app:
        assert n.status == "delivered"
        assert n.delivered_at is not None


async def test_delivery_is_idempotent_across_repeated_dispatch(
    client: AsyncClient, registered: dict, camera: dict, db
) -> None:
    """A worker restart must not re-deliver. Two alerts for one break-in is
    an annoyance; two for every alert is why people mute the app."""
    await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))

    dispatcher = DeliveryDispatcher(db)
    await dispatcher.dispatch_pending(limit=50)
    await db.commit()

    before = {
        n.id: (n.status, n.attempts, n.delivered_at)
        for n in (await db.execute(select(Notification))).scalars().all()
        if n.status in TERMINAL_STATUSES
    }
    assert before, "expected at least one notification to reach a terminal state"

    for _ in range(3):
        await dispatcher.dispatch_pending(limit=50)
    await db.commit()

    after = {
        n.id: (n.status, n.attempts, n.delivered_at)
        for n in (await db.execute(select(Notification))).scalars().all()
    }
    for nid, state in before.items():
        assert after[nid] == state, "a terminal notification was re-attempted"


def test_dedupe_key_is_stable_and_discriminating() -> None:
    user, event, incident = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    kw = {"user_id": user, "event_id": event, "incident_id": incident}
    a = build_dedupe_key(channel="push", **kw)
    b = build_dedupe_key(channel="push", **kw)
    assert a == b
    assert a != build_dedupe_key(channel="sms", **kw)
    assert a != build_dedupe_key(
        channel="push", user_id=uuid.uuid4(), event_id=event, incident_id=incident
    )
    assert len(a) <= 160


async def test_delivery_worker_drain_is_safe_to_call_repeatedly(
    client: AsyncClient, registered: dict, camera: dict, session_factory
) -> None:
    from app.workers.notifications import drain_once

    await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))

    first = await drain_once(limit=50, session_factory=session_factory)
    second = await drain_once(limit=50, session_factory=session_factory)

    assert first["attempted"] >= 1
    # Everything terminal on the first pass; nothing left to redo.
    assert second["attempted"] <= first["attempted"]


# ------------------------------------------------------------- multi-tenant
@pytest_asyncio.fixture
async def other_org(client: AsyncClient) -> dict:
    suffix = uuid.uuid4().hex[:6]
    r = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Ravi Subramanian",
            "email": f"ravi.{suffix}@coimbatoretextiles.in",
            "phone": f"+9197{uuid.uuid4().int % 100000000:08d}",
            "password": "AnotherStrong2026!",
            "organization_name": f"Coimbatore Textiles {suffix}",
            "vertical": "retail",
        },
    )
    assert r.status_code == 201, r.text
    tokens = r.json()
    return {"headers": {"Authorization": f"Bearer {tokens['access_token']}"}}


async def test_incidents_are_invisible_across_tenants(
    client: AsyncClient, registered: dict, camera: dict, other_org: dict
) -> None:
    await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))
    incident = (
        await client.get("/api/v1/incidents", headers=registered["headers"])
    ).json()["data"][0]

    listing = (await client.get("/api/v1/incidents", headers=other_org["headers"])).json()
    assert listing["data"] == []

    for path in (
        f"/api/v1/incidents/{incident['id']}",
        f"/api/v1/incidents/{incident['id']}/timeline",
        f"/api/v1/incidents/{incident['id']}/events",
    ):
        r = await client.get(path, headers=other_org["headers"])
        assert r.status_code in (403, 404), f"{path} leaked to another tenant: {r.status_code}"

    r = await client.patch(
        f"/api/v1/incidents/{incident['id']}",
        headers=other_org["headers"],
        json={"state": "resolved"},
    )
    assert r.status_code in (403, 404)


async def test_notifications_are_private_to_their_recipient(
    client: AsyncClient, registered: dict, camera: dict, other_org: dict
) -> None:
    await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))
    note = (
        await client.get("/api/v1/notifications", headers=registered["headers"])
    ).json()["data"][0]

    assert (await client.get("/api/v1/notifications", headers=other_org["headers"])).json()[
        "data"
    ] == []

    r = await client.get(f"/api/v1/notifications/{note['id']}", headers=other_org["headers"])
    assert r.status_code in (403, 404)

    r = await client.post(f"/api/v1/notifications/{note['id']}/read", headers=other_org["headers"])
    assert r.status_code in (403, 404)

    # And it is still unread for its real owner.
    r = await client.get(f"/api/v1/notifications/{note['id']}", headers=registered["headers"])
    assert r.json()["read_at"] is None


async def test_event_cannot_be_written_onto_another_orgs_camera(
    client: AsyncClient, registered: dict, camera: dict, other_org: dict
) -> None:
    """An edge node authenticated for org B guessing org A's channel id must
    be rejected outright, not silently accepted."""
    body = await _ingest(
        client, other_org["headers"], _event(camera["channel"]["id"])
    )
    assert body["accepted"] == 0
    assert body["rejected"] == 1

    incidents = (await client.get("/api/v1/incidents", headers=registered["headers"])).json()
    assert incidents["data"] == []


async def test_unauthenticated_access_is_refused(client: AsyncClient) -> None:
    for method, path in (
        ("get", "/api/v1/notifications"),
        ("get", "/api/v1/incidents"),
        ("post", "/api/v1/notifications/read-all"),
    ):
        r = await getattr(client, method)(path)
        assert r.status_code in (401, 403), path


# ------------------------------------------------------------------ metrics
async def test_metrics_are_exported_after_ingest(
    client: AsyncClient, registered: dict, camera: dict
) -> None:
    await _ingest(client, registered["headers"], _event(camera["channel"]["id"]))

    r = await client.get("/metrics")
    assert r.status_code == 200
    body = r.text
    for metric in (
        "sentrix_events_ingested_total",
        "sentrix_incidents_created_total",
        "sentrix_tracks_indexed_total",
        "sentrix_notifications_created_total",
        "sentrix_event_processing_latency_seconds",
    ):
        assert metric in body, f"missing metric: {metric}"


# -------------------------------------------------------------------- audit
async def test_incident_actions_are_audited(
    client: AsyncClient, registered: dict, camera: dict, db
) -> None:
    """Every state change must be attributable. Without this the incident
    history is unusable as evidence."""
    from app.models import AuditLog

    h = registered["headers"]
    await _ingest(client, h, _event(camera["channel"]["id"]))
    incident = (await client.get("/api/v1/incidents", headers=h)).json()["data"][0]

    await client.patch(f"/api/v1/incidents/{incident['id']}", headers=h, json={"state": "acknowledged"})
    await client.patch(
        f"/api/v1/incidents/{incident['id']}",
        headers=h,
        json={"state": "resolved", "resolution_note": "Verified on site."},
    )

    rows = (await db.execute(select(AuditLog))).scalars().all()
    actions = {r.action for r in rows}
    assert "incident.created" in actions, f"no creation audit row in {actions}"
    assert "incident.acknowledged" in actions
    assert "incident.resolved" in actions

    for row in rows:
        if row.action not in {"incident.acknowledged", "incident.resolved"}:
            continue
        # A human pressed the button, so the row must name them.
        assert row.actor_type == "user"
        assert row.actor_id is not None, f"{row.action} recorded with no actor"

    # The correlator raised the incident with no human involved, and says so
    # rather than attributing it to whoever happened to be logged in.
    created = next(r for r in rows if r.action == "incident.created")
    assert created.actor_type == "system"
    assert created.actor_id is None
