"""Event value-chain metrics.

These live on the **default** ``prometheus_client`` registry — the same one
``app.main`` uses for ``sentrix_http_*`` — so ``/metrics`` exposes everything
from a single scrape endpoint. We never build a second registry.

The module is import-safe in three awkward situations that all occur in this
repo:

* ``prometheus_client`` is an optional dependency (``app.main`` already guards
  its import), so every symbol degrades to a no-op stub when it is absent;
* pytest imports the app repeatedly inside one process, and a duplicated
  ``Counter`` name raises ``ValueError`` on the default registry;
* workers import this module without ever building the FastAPI app.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "EVENTS_INGESTED",
    "EVENTS_DUPLICATE",
    "INCIDENTS_CREATED",
    "INCIDENTS_CORRELATED",
    "TRACKS_INDEXED",
    "NOTIFICATIONS_CREATED",
    "NOTIFICATIONS_SENT",
    "NOTIFICATIONS_FAILED",
    "NOTIFICATIONS_SUPPRESSED",
    "EVENT_PROCESSING_LATENCY",
    "NOTIFICATION_DELIVERY_LATENCY",
    "METRICS_AVAILABLE",
]


class _NoopMetric:
    """Stand-in used when prometheus_client is not installed.

    Mirrors the subset of the client API we call so that instrumentation never
    needs a truthiness check at the call site.
    """

    def labels(self, *_a: Any, **_kw: Any) -> _NoopMetric:
        return self

    def inc(self, *_a: Any, **_kw: Any) -> None:
        return None

    def observe(self, *_a: Any, **_kw: Any) -> None:
        return None


try:  # pragma: no cover - exercised implicitly by both branches in CI
    from prometheus_client import REGISTRY, Counter, Histogram

    METRICS_AVAILABLE = True

    def _counter(name: str, doc: str, labels: list[str] | None = None) -> Any:
        """Create a Counter, or return the one already registered.

        Re-importing this module in the same interpreter (pytest does) must not
        explode on ``Duplicated timeseries``.
        """
        try:
            return Counter(name, doc, labels or [])
        except ValueError:
            existing = REGISTRY._names_to_collectors.get(name)  # noqa: SLF001
            return existing if existing is not None else _NoopMetric()

    def _histogram(name: str, doc: str, labels: list[str], buckets: tuple[float, ...]) -> Any:
        try:
            return Histogram(name, doc, labels, buckets=buckets)
        except ValueError:
            existing = REGISTRY._names_to_collectors.get(name)  # noqa: SLF001
            return existing if existing is not None else _NoopMetric()

except ImportError:  # pragma: no cover
    METRICS_AVAILABLE = False

    def _counter(name: str, doc: str, labels: list[str] | None = None) -> Any:
        return _NoopMetric()

    def _histogram(name: str, doc: str, labels: list[str], buckets: tuple[float, ...]) -> Any:
        return _NoopMetric()


# Latency buckets are tuned for an ingest path that should stay well under a
# second; the long tail matters more than fine resolution at the bottom.
_PIPELINE_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_DELIVERY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)


EVENTS_INGESTED = _counter(
    "sentrix_events_ingested_total",
    "Events accepted at the ingest endpoint and persisted.",
    ["skill_id", "severity"],
)
EVENTS_DUPLICATE = _counter(
    "sentrix_events_duplicate_total",
    "Ingest submissions rejected as replays of an already-stored idempotency key.",
)
INCIDENTS_CREATED = _counter(
    "sentrix_incidents_created_total",
    "Incidents opened because no existing incident could absorb the event.",
    ["severity"],
)
INCIDENTS_CORRELATED = _counter(
    "sentrix_incidents_correlated_total",
    "Events attached to an already-open incident instead of opening a new one.",
    ["severity"],
)
TRACKS_INDEXED = _counter(
    "sentrix_tracks_indexed_total",
    "Tracks written to the search index from ingested events.",
    ["object_class"],
)
NOTIFICATIONS_CREATED = _counter(
    "sentrix_notifications_created_total",
    "Notification rows created by the notification policy.",
    ["channel", "severity"],
)
NOTIFICATIONS_SENT = _counter(
    "sentrix_notifications_sent_total",
    "Notifications a provider confirmed as sent or delivered.",
    ["channel", "provider"],
)
NOTIFICATIONS_FAILED = _counter(
    "sentrix_notifications_failed_total",
    "Notification delivery attempts that failed or had no configured provider.",
    ["channel", "reason"],
)
NOTIFICATIONS_SUPPRESSED = _counter(
    "sentrix_notifications_suppressed_total",
    "Notifications deliberately not created, labelled with the guardrail that fired.",
    ["reason"],
)
EVENT_PROCESSING_LATENCY = _histogram(
    "sentrix_event_processing_latency_seconds",
    "Wall time to run one event through validation, correlation, indexing and policy.",
    ["outcome"],
    _PIPELINE_BUCKETS,
)
NOTIFICATION_DELIVERY_LATENCY = _histogram(
    "sentrix_notification_delivery_latency_seconds",
    "Wall time of a single provider delivery attempt.",
    ["channel", "status"],
    _DELIVERY_BUCKETS,
)
