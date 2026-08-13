"""Event → Track indexing.

``Track`` is what natural-language search actually queries — we never scan
video. So every event that describes a physical object has to land here, or
the answer to "show me everyone in a red shirt yesterday" is silently wrong.

The rule that governs this whole module: **we copy, we never invent.** If the
edge did not report a direction, the track has no direction. If it did not
report a colour, there is no colour attribute — as opposed to a guessed one,
which would make search confidently wrong, which is worse than useless in a
security product.

The one unavoidable compromise is ``Track.object_class``, which is NOT NULL in
the existing schema. When an event carries no class we store the literal
``"unknown"`` rather than fabricating "person". Search filters on a concrete
class, so an unknown track is retained as evidence without polluting results.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.core.logging import get_logger
from app.core.metrics import TRACKS_INDEXED
from app.models.ai import Event, Track

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger(__name__)

UNKNOWN_CLASS = "unknown"

# Attribute keys the edge may use for the same concept. Adapters differ by
# vendor and we would rather read three spellings than lose the data.
_DIRECTION_KEYS = ("direction", "movement", "travel_direction")
_DWELL_KEYS = ("dwell_seconds", "dwell_s", "dwell")
_ENTRY_KEYS = ("entry_zone", "from_zone", "entered_zone")
_EXIT_KEYS = ("exit_zone", "to_zone", "exited_zone")
_EMBEDDING_KEYS = ("embedding_id", "embedding", "vector_id")

# Values the Track.direction column is allowed to hold. Anything else is
# dropped rather than coerced — a bogus direction breaks search filtering.
_VALID_DIRECTIONS = {"inbound", "outbound", "crossing", "stationary"}


class TrackIndexService:
    """Projects events into the searchable track index."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def index_event(self, event: Event) -> Track | None:
        """Create the track for ``event``. Returns ``None`` if one exists.

        Idempotency is enforced by ``tracks.event_id`` being unique, so a
        store-and-forward replay cannot double-count a person.
        """
        if event.id is None:  # pragma: no cover - defensive
            return None

        existing = (
            await self.db.execute(select(Track).where(Track.event_id == event.id))
        ).scalar_one_or_none()
        if existing is not None:
            return None

        attrs: dict[str, Any] = dict(event.attributes or {})
        occurred = _as_utc(event.occurred_at)
        duration = event.clip_duration_s if event.clip_duration_s and event.clip_duration_s > 0 else 0
        dwell = _first_int(attrs, _DWELL_KEYS)

        # t_end: prefer an explicit dwell, then clip length, then a point in
        # time. We do not pad an arbitrary window onto a single detection.
        span = dwell if dwell is not None else duration
        t_end = occurred + timedelta(seconds=span) if span else occurred

        track = Track(
            event_id=event.id,
            t_start=occurred,
            t_end=t_end,
            org_id=event.org_id,
            site_id=event.site_id,
            channel_id=event.channel_id,
            channel_name=event.channel_name,
            object_class=(event.object_class or UNKNOWN_CLASS),
            attributes=self._searchable_attributes(event, attrs),
            entry_zone=_first_str(attrs, _ENTRY_KEYS) or event.zone_name,
            exit_zone=_first_str(attrs, _EXIT_KEYS),
            direction=self._direction(attrs),
            dwell_seconds=dwell if dwell is not None else (duration or None),
            embedding_id=_first_str(attrs, _EMBEDDING_KEYS),
            quality=self._quality(event, attrs),
            thumb_key=event.thumb_key,
            clip_key=event.clip_key,
            clip_offset_s=0 if event.clip_key else None,
        )
        self.db.add(track)
        await self.db.flush()
        TRACKS_INDEXED.labels(track.object_class).inc()
        return track

    # ----------------------------------------------------------- internals
    def _searchable_attributes(self, event: Event, attrs: dict[str, Any]) -> dict[str, Any]:
        """Carry the edge's attributes through, plus the few facts search
        ranks on that live on the event rather than in the attribute bag."""
        out = dict(attrs)
        # Confidence is on the event; search wants it per attribute match.
        out.setdefault("detection_confidence", round(float(event.confidence or 0.0), 4))
        if event.object_count is not None:
            out.setdefault("object_count", event.object_count)
        if event.skill_id:
            out.setdefault("skill_id", event.skill_id)
        if event.verified_by_vlm:
            out.setdefault("verified_by_vlm", True)
        # Never invent a colour. Only normalise the one we were given.
        for key in ("upper_colour", "colour"):
            value = out.get(key)
            if isinstance(value, str):
                out[key] = value.strip().lower()
        return out

    def _direction(self, attrs: dict[str, Any]) -> str | None:
        raw = _first_str(attrs, _DIRECTION_KEYS)
        if raw is None:
            return None
        value = raw.strip().lower()
        aliases = {
            "in": "inbound",
            "entry": "inbound",
            "enter": "inbound",
            "entering": "inbound",
            "out": "outbound",
            "exit": "outbound",
            "exiting": "outbound",
            "cross": "crossing",
            "idle": "stationary",
        }
        value = aliases.get(value, value)
        return value if value in _VALID_DIRECTIONS else None

    def _quality(self, event: Event, attrs: dict[str, Any]) -> dict[str, Any]:
        """Record what search may and may not trust about this track.

        ``colour_reliable`` is the important one: a camera in infrared renders
        everything greyscale, so a colour match is not merely wrong, it is
        unknowable. Search reads this flag to explain the gap rather than
        return a confident non-answer. We only set it when the edge actually
        told us something — absent evidence, we do not assert either way.
        """
        supplied = attrs.get("quality")
        quality: dict[str, Any] = dict(supplied) if isinstance(supplied, dict) else {}

        ir = attrs.get("ir_mode")
        if ir is None:
            ir = attrs.get("infrared")
        if ir is None and isinstance(attrs.get("is_night"), bool):
            ir = attrs["is_night"]
        if isinstance(ir, bool):
            quality.setdefault("colour_reliable", not ir)
            quality.setdefault("ir_mode", ir)

        if event.confidence is not None:
            quality.setdefault("detection_confidence", round(float(event.confidence), 4))
        if event.inference_location:
            quality.setdefault("inference_location", event.inference_location)
        return quality


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _first_str(attrs: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        v = attrs.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _first_int(attrs: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for k in keys:
        v = attrs.get(k)
        if isinstance(v, bool):
            continue
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            return int(v)
        if isinstance(v, str) and v.strip().isdigit():
            return int(v.strip())
    return None
