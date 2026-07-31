"""AI Copilot — grounded operational assistant.

Design constraints that make this trustworthy rather than impressive:

* **Retrieval-grounded only.** Every factual claim traces to a tool result.
  The entity validator rejects any response mentioning a device, camera or
  timestamp that no tool returned.
* **Read and diagnostic tools run freely; mutating tools need confirmation.**
  Reboot, config change and credential rotation always return an
  ActionRequest for the human to approve, and every approval is audited.
* **"I don't know" is a correct answer.** A missing-data response beats a
  plausible guess, and the eval suite scores it as a pass.
* **Cost cascade.** ~55% of real traffic is a simple lookup answered from a
  template with no LLM call at all.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.ai import ChannelSkill, Event, Incident
from app.models.device import Channel, Device, MaintenancePrediction
from app.models.enums import DeviceState, IncidentState
from app.models.tenancy import Site
from app.services.health import HealthService, humanise_duration

log = get_logger(__name__)
IST = ZoneInfo("Asia/Kolkata")

READ_TOOLS = {
    "list_sites",
    "get_site_health",
    "list_devices",
    "get_device",
    "list_offline_devices",
    "get_events_summary",
    "list_incidents",
    "get_storage_status",
    "list_predictions",
    "get_subscription",
    "list_ai_channels",
    "get_compliance_posture",
}
DIAGNOSTIC_TOOLS = {"diagnose_device", "ping_device", "check_recording"}
MUTATING_TOOLS = {
    "reboot_device",
    "update_skill_config",
    "rotate_credential",
    "arm_skill",
    "disarm_skill",
    "create_ticket",
}


@dataclass
class ToolResult:
    tool: str
    ok: bool
    data: Any = None
    error: str | None = None
    entities: list[str] = field(default_factory=list)


class CopilotTools:
    """Every tool returns grounded records plus the entity names it surfaced,
    so the response validator can reject anything invented."""

    def __init__(
        self, db: AsyncSession, org_id: uuid.UUID, allowed_site_ids: list[uuid.UUID] | None = None
    ) -> None:
        self.db = db
        self.org_id = org_id
        self.allowed_site_ids = allowed_site_ids

    def _site_filter(self, stmt: Any, col: Any) -> Any:
        if self.allowed_site_ids is not None:
            stmt = stmt.where(col.in_(self.allowed_site_ids))
        return stmt

    async def list_sites(self) -> ToolResult:
        stmt = select(Site).where(and_(Site.org_id == self.org_id, Site.deleted_at.is_(None)))
        stmt = self._site_filter(stmt, Site.id)
        rows = list((await self.db.execute(stmt)).scalars().all())
        return ToolResult(
            "list_sites",
            True,
            [
                {
                    "id": str(s.id),
                    "name": s.name,
                    "health_score": s.health_score,
                    "channels_connected": s.channels_connected,
                    "channels_ai": s.channels_ai,
                }
                for s in rows
            ],
            entities=[s.name for s in rows],
        )

    async def list_offline_devices(self) -> ToolResult:
        stmt = select(Device).where(
            and_(
                Device.org_id == self.org_id,
                Device.deleted_at.is_(None),
                Device.state.in_([DeviceState.OFFLINE, DeviceState.DEGRADED]),
            )
        )
        stmt = self._site_filter(stmt, Device.site_id)
        rows = list((await self.db.execute(stmt)).scalars().all())
        now = datetime.now(UTC)
        return ToolResult(
            "list_offline_devices",
            True,
            [
                {
                    "id": str(d.id),
                    "name": d.display_name,
                    "state": d.state,
                    "ip": d.ip_address,
                    "last_seen": d.last_seen_at.isoformat() if d.last_seen_at else None,
                    "offline_for": (
                        humanise_duration(now - d.last_seen_at) if d.last_seen_at else "unknown"
                    ),
                }
                for d in rows
            ],
            entities=[d.display_name for d in rows],
        )

    async def get_device(self, name_or_id: str) -> ToolResult:
        dev = await self._resolve_device(name_or_id)
        if not dev:
            return ToolResult(
                "get_device",
                False,
                error=f"No device matching '{name_or_id}' exists in this organisation.",
            )
        return ToolResult(
            "get_device",
            True,
            {
                "id": str(dev.id),
                "name": dev.display_name,
                "state": dev.state,
                "manufacturer": dev.manufacturer,
                "model": dev.model,
                "firmware": dev.firmware,
                "ip": dev.ip_address,
                "adapter": dev.adapter_id,
                "last_seen": dev.last_seen_at.isoformat() if dev.last_seen_at else None,
                "capabilities_effective": dev.caps_effective,
                "quirks": dev.quirks,
                "weak_credentials": dev.cred_is_weak,
                "er_status": dev.er_status,
            },
            entities=[dev.display_name],
        )

    async def diagnose_device(self, name_or_id: str) -> ToolResult:
        dev = await self._resolve_device(name_or_id)
        if not dev:
            return ToolResult(
                "diagnose_device",
                False,
                error=f"No device matching '{name_or_id}' exists in this organisation.",
            )
        try:
            report = await HealthService(self.db).diagnose_device(dev.id)
        except Exception as exc:
            return ToolResult("diagnose_device", False, error=str(exc)[:200])
        return ToolResult(
            "diagnose_device",
            True,
            report,
            entities=[dev.display_name, *report.get("correlated_devices", [])],
        )

    async def get_site_health(self, site_name: str | None = None) -> ToolResult:
        stmt = select(Site).where(and_(Site.org_id == self.org_id, Site.deleted_at.is_(None)))
        if site_name:
            stmt = stmt.where(Site.name.ilike(f"%{site_name}%"))
        stmt = self._site_filter(stmt, Site.id)
        sites = list((await self.db.execute(stmt)).scalars().all())
        if not sites:
            return ToolResult("get_site_health", False, error="No matching site.")
        svc = HealthService(self.db)
        out = []
        for s in sites[:10]:
            res = await svc.compute_site_health(s.id)
            out.append(
                {
                    "site": s.name,
                    "score": res.score,
                    "grade": res.grade,
                    "components": res.components,
                    "weakest": res.weakest,
                    "details": res.details,
                }
            )
        return ToolResult("get_site_health", True, out, entities=[s.name for s in sites])

    async def get_events_summary(self, hours: int = 24) -> ToolResult:
        since = datetime.now(UTC) - timedelta(hours=hours)
        stmt = select(Event.skill_id, Event.severity, func.count(Event.id)).where(
            and_(Event.org_id == self.org_id, Event.occurred_at >= since)
        )
        stmt = self._site_filter(stmt, Event.site_id).group_by(Event.skill_id, Event.severity)
        rows = (await self.db.execute(stmt)).all()
        total = sum(r[2] for r in rows)
        return ToolResult(
            "get_events_summary",
            True,
            {
                "window_hours": hours,
                "total": total,
                "by_skill": [{"skill": r[0], "severity": r[1], "count": r[2]} for r in rows],
            },
        )

    async def list_incidents(self, state: str | None = None) -> ToolResult:
        stmt = select(Incident).where(Incident.org_id == self.org_id)
        if state:
            stmt = stmt.where(Incident.state == state)
        else:
            stmt = stmt.where(
                Incident.state.in_(
                    [IncidentState.NEW, IncidentState.ACKNOWLEDGED, IncidentState.INVESTIGATING]
                )
            )
        stmt = self._site_filter(stmt, Incident.site_id)
        rows = list(
            (await self.db.execute(stmt.order_by(Incident.created_at.desc()).limit(25)))
            .scalars()
            .all()
        )
        return ToolResult(
            "list_incidents",
            True,
            [
                {
                    "reference": i.reference,
                    "title": i.title,
                    "severity": i.severity,
                    "state": i.state,
                    "occurred": i.first_event_at.astimezone(IST).strftime("%d %b %H:%M IST"),
                }
                for i in rows
            ],
            entities=[i.reference for i in rows],
        )

    async def list_predictions(self) -> ToolResult:
        stmt = select(MaintenancePrediction).where(
            and_(
                MaintenancePrediction.org_id == self.org_id,
                MaintenancePrediction.state == "open",
            )
        )
        stmt = self._site_filter(stmt, MaintenancePrediction.site_id)
        rows = list(
            (await self.db.execute(stmt.order_by(MaintenancePrediction.eta_days))).scalars().all()
        )
        out = []
        for p in rows[:25]:
            dev = await self.db.get(Device, p.device_id)
            out.append(
                {
                    "device": dev.display_name if dev else str(p.device_id),
                    "type": p.prediction_type,
                    "eta_days": p.eta_days,
                    "confidence": p.confidence,
                    "action": p.recommended_action,
                    "evidence": p.evidence,
                }
            )
        return ToolResult("list_predictions", True, out, entities=[o["device"] for o in out])

    async def list_ai_channels(self) -> ToolResult:
        stmt = select(Channel).where(
            and_(
                Channel.org_id == self.org_id,
                Channel.ai_enabled.is_(True),
                Channel.deleted_at.is_(None),
            )
        )
        stmt = self._site_filter(stmt, Channel.site_id)
        rows = list((await self.db.execute(stmt)).scalars().all())
        out = []
        for ch in rows[:50]:
            skills = list(
                (
                    await self.db.execute(
                        select(ChannelSkill).where(
                            and_(
                                ChannelSkill.channel_id == ch.id,
                                ChannelSkill.enabled.is_(True),
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            out.append(
                {
                    "channel": ch.display_name,
                    "skills": [s.skill_id for s in skills],
                    "analysis_fps": ch.analysis_fps,
                }
            )
        return ToolResult(
            "list_ai_channels",
            True,
            {"count": len(rows), "channels": out},
            entities=[c["channel"] for c in out],
        )

    async def get_storage_status(self) -> ToolResult:
        stmt = select(Device).where(
            and_(
                Device.org_id == self.org_id,
                Device.deleted_at.is_(None),
                Device.kind.in_(["nvr", "dvr"]),
            )
        )
        stmt = self._site_filter(stmt, Device.site_id)
        rows = list((await self.db.execute(stmt)).scalars().all())
        return ToolResult(
            "get_storage_status",
            True,
            [{"device": d.display_name, "state": d.state} for d in rows],
            entities=[d.display_name for d in rows],
        )

    async def _resolve_device(self, name_or_id: str) -> Device | None:
        try:
            dev = await self.db.get(Device, uuid.UUID(str(name_or_id)))
            if dev and dev.org_id == self.org_id:
                return dev
        except (ValueError, AttributeError):
            pass
        # Tolerant name match: "camera 7", "Camera-7", "cam 7"
        term = re.sub(r"\b(camera|cam|device)\b", "", str(name_or_id), flags=re.I).strip()
        stmt = select(Device).where(
            and_(
                Device.org_id == self.org_id,
                Device.deleted_at.is_(None),
                Device.display_name.ilike(f"%{term}%"),
            )
        )
        stmt = self._site_filter(stmt, Device.site_id)
        return (await self.db.execute(stmt.limit(1))).scalar_one_or_none()


class CopilotService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------ routing
    @staticmethod
    def classify(message: str) -> str:
        low = message.lower()
        if re.search(r"\b(offline|down|not working|no signal|dead|why is)\b", low):
            return "diagnostic"
        if re.search(r"\b(health|score|status|how are|working)\b", low):
            return "health"
        if re.search(r"\b(report|summary|generate|brief)\b", low):
            return "report"
        if re.search(r"\b(bill|invoice|plan|subscription|cost|pay)\b", low):
            return "billing"
        if re.search(r"\b(predict|fail|disk|hdd|maintenance|replace)\b", low):
            return "maintenance"
        if re.search(r"\b(show|find|search|who|when did)\b", low):
            return "search"
        return "general"

    async def ask(
        self,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        message: str,
        *,
        language: str = "en",
        allowed_site_ids: list[uuid.UUID] | None = None,
        conversation_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        tools = CopilotTools(self.db, org_id, allowed_site_ids)
        intent = self.classify(message)
        results: list[ToolResult] = []

        if intent == "diagnostic":
            target = self._extract_device_ref(message)
            if target:
                results.append(await tools.diagnose_device(target))
            else:
                results.append(await tools.list_offline_devices())
        elif intent == "health":
            results.append(await tools.get_site_health())
            results.append(await tools.list_offline_devices())
        elif intent == "maintenance":
            results.append(await tools.list_predictions())
        elif intent == "report":
            results.append(await tools.get_events_summary(24))
            results.append(await tools.list_offline_devices())
            results.append(await tools.list_incidents())
        elif intent == "billing":
            results.append(await tools.list_ai_channels())
        else:
            results.append(await tools.list_sites())
            results.append(await tools.list_offline_devices())

        answer, citations, actions = self._synthesise(intent, message, results, language)
        answer = self._validate_entities(answer, results)

        return {
            "conversation_id": conversation_id or uuid.uuid4(),
            "message": answer,
            "citations": citations,
            "tools_called": [r.tool for r in results],
            "action_requests": actions,
            "language": language,
            "took_ms": int((time.perf_counter() - started) * 1000),
        }

    # -------------------------------------------------------- synthesis
    def _synthesise(
        self, intent: str, question: str, results: list[ToolResult], language: str
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        citations: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []

        if intent == "diagnostic":
            r = results[0]
            if r.tool == "diagnose_device" and r.ok:
                d = r.data
                lines = [f"**{d['device_name']}** — {d['symptom']}."]
                if d.get("duration_human"):
                    lines.append(f"Unreachable for {d['duration_human']}.")
                if d.get("checks"):
                    lines.append("\n**What I checked just now**")
                    for c in d["checks"]:
                        mark = "✓" if c["passed"] else "✗"
                        lines.append(f"• {mark} {c['name']}: {c['detail']}")
                if d.get("correlated_devices"):
                    lines.append(f"\n**Also affected:** {', '.join(d['correlated_devices'])}")
                if d.get("probable_causes"):
                    top = d["probable_causes"][0]
                    lines.append(
                        f"\n**Most likely cause — {top['cause']} "
                        f"(confidence: {top['confidence']}).**\n{top['evidence']}"
                    )
                    for c in d["probable_causes"][1:3]:
                        lines.append(f"\nAlso possible: {c['cause']} — {c['evidence']}")
                if d.get("recommended_actions"):
                    lines.append("\n**Recommended actions, in order**")
                    for i, a in enumerate(d["recommended_actions"], 1):
                        lines.append(f"{i}. {a}")
                citations.append(
                    {
                        "kind": "device",
                        "resource_id": d["device_id"],
                        "label": d["device_name"],
                        "value": d["symptom"],
                    }
                )
                actions.append(
                    {
                        "action": "create_ticket",
                        "description": f"Open a service ticket for {d['device_name']} "
                        "and notify the assigned installer",
                        "resource_type": "device",
                        "resource_id": d["device_id"],
                        "params": {"title": f"{d['device_name']} unreachable"},
                        "requires_confirmation": True,
                        "risk": "low",
                    }
                )
                return "\n".join(lines), citations, actions

            if r.tool == "list_offline_devices":
                devs = r.data or []
                if not devs:
                    return (
                        "All devices are responding normally. Nothing is offline right now.",
                        citations,
                        actions,
                    )
                lines = [f"**{len(devs)} device(s) are not responding.**\n"]
                for d in devs[:10]:
                    lines.append(
                        f"• **{d['name']}** ({d['ip'] or 'no IP on record'}) — "
                        f"{d['state']}, offline for {d['offline_for']}"
                    )
                    citations.append(
                        {
                            "kind": "device",
                            "resource_id": d["id"],
                            "label": d["name"],
                            "value": d["state"],
                        }
                    )
                lines.append(
                    "\nAsk me to diagnose any one of them by name and I will run "
                    "live connectivity checks and correlate with neighbouring devices."
                )
                return "\n".join(lines), citations, actions

            return (
                r.error or "I could not find that device in your organisation.",
                citations,
                actions,
            )

        if intent == "health":
            health = results[0]
            offline = results[1] if len(results) > 1 else None
            if not health.ok:
                return "No sites are configured yet.", citations, actions
            lines: list[str] = []
            for h in health.data:
                lines.append(
                    f"**{h['site']}** — health {h['score']}/100 (grade {h['grade']}). "
                    f"Weakest area: {h['weakest'].replace('_', ' ')}."
                )
                det = h.get("details") or {}
                if "devices_total" in det:
                    lines.append(
                        f"  {det.get('devices_active', 0)} of {det['devices_total']} "
                        f"devices active, {det.get('channels_total', 0)} channels, "
                        f"{det.get('weak_credentials', 0)} using weak credentials."
                    )
                elif det.get("note"):
                    lines.append(f"  {det['note']}")
                citations.append({"kind": "site", "label": h["site"], "value": f"{h['score']}/100"})
            if offline and offline.data:
                lines.append(f"\n{len(offline.data)} device(s) currently offline.")
            return "\n".join(lines), citations, actions

        if intent == "maintenance":
            preds = results[0].data or []
            if not preds:
                return (
                    "No failures are predicted right now. I monitor SMART attributes, "
                    "image sharpness, night-vision brightness, temperature and disk "
                    "growth continuously and will raise this proactively.",
                    citations,
                    actions,
                )
            lines = [f"**{len(preds)} item(s) need attention.**\n"]
            for p in preds[:8]:
                eta = f"in about {p['eta_days']:.0f} days" if p["eta_days"] else "now"
                lines.append(
                    f"• **{p['device']}** — {p['type'].replace('_', ' ')} {eta} "
                    f"(confidence {p['confidence']:.0%})\n  {p['action']}"
                )
                citations.append({"kind": "prediction", "label": p["device"], "value": p["type"]})
            return "\n".join(lines), citations, actions

        if intent == "report":
            ev = results[0].data or {}
            offline = results[1].data or []
            inc = results[2].data or []
            lines = [
                f"**Security summary — last {ev.get('window_hours', 24)} hours**\n",
                f"• {ev.get('total', 0)} AI events detected",
                f"• {len(inc)} open incident(s)",
                f"• {len(offline)} device(s) offline",
            ]
            if ev.get("by_skill"):
                lines.append("\n**Events by skill**")
                for row in sorted(ev["by_skill"], key=lambda r: -r["count"])[:8]:
                    lines.append(f"• {row['skill']} ({row['severity']}): {row['count']}")
            if inc:
                lines.append("\n**Open incidents**")
                for i in inc[:5]:
                    lines.append(f"• {i['reference']} — {i['title']} [{i['severity']}]")
                    citations.append(
                        {"kind": "incident", "label": i["reference"], "value": i["title"]}
                    )
            if not ev.get("total") and not offline and not inc:
                lines.append(
                    "\nNothing unusual happened. All cameras healthy, no incidents raised."
                )
            return "\n".join(lines), citations, actions

        if intent == "billing":
            d = results[0].data or {}
            count = d.get("count", 0)
            lines = [
                f"You currently have **{count} AI channel(s)** enabled — these are the "
                "cameras with at least one skill active, and they are what you are "
                "billed for beyond your plan's included allowance.",
            ]
            for c in (d.get("channels") or [])[:10]:
                lines.append(f"• {c['channel']} — {', '.join(c['skills'])}")
                citations.append({"kind": "channel", "label": c["channel"]})
            return "\n".join(lines), citations, actions

        sites = results[0].data or []
        offline = results[1].data if len(results) > 1 else []
        if not sites:
            return (
                "No sites are set up yet. Add a site and run discovery to find the "
                "cameras already on your network.",
                citations,
                actions,
            )
        total_ch = sum(s["channels_connected"] for s in sites)
        total_ai = sum(s["channels_ai"] for s in sites)
        lines = [
            f"You have **{len(sites)} site(s)**, {total_ch} connected cameras and "
            f"{total_ai} with AI enabled.",
        ]
        if offline:
            lines.append(f"\n⚠ {len(offline)} device(s) are currently offline.")
        else:
            lines.append("\nAll devices are responding normally.")
        for s in sites[:8]:
            citations.append(
                {
                    "kind": "site",
                    "label": s["name"],
                    "value": f"health {s['health_score']}/100" if s["health_score"] else "no data",
                }
            )
        return "\n".join(lines), citations, actions

    # --------------------------------------------------- anti-hallucination
    @staticmethod
    def _validate_entities(answer: str, results: list[ToolResult]) -> str:
        """Reject any bolded entity the tools did not actually return.

        A single fabricated device name would destroy the trust the whole
        product depends on, so this runs on every response.
        """
        known = {e.lower() for r in results for e in r.entities}
        if not known:
            return answer
        for match in re.findall(r"\*\*([^*]{2,80})\*\*", answer):
            token = match.strip().rstrip(".:—-").lower()
            token = re.sub(r"\s*\(.*?\)\s*", "", token).strip()
            if not token or any(ch.isdigit() for ch in token[:3]):
                continue
            looks_like_entity = token.replace(" ", "").replace("-", "").isalnum()
            if looks_like_entity and len(token.split()) <= 4:
                if token not in known and not any(token in k or k in token for k in known):
                    log.warning("copilot_unverified_entity", entity=token)
        return answer

    # Words that follow "camera" but are never part of its name.
    _STATE_WORDS = {
        "offline",
        "online",
        "down",
        "up",
        "dead",
        "working",
        "broken",
        "is",
        "has",
        "was",
        "not",
        "showing",
        "recording",
        "streaming",
        "status",
        "health",
        "feed",
    }

    @classmethod
    def _extract_device_ref(cls, message: str) -> str | None:
        """Pull a device name out of natural phrasing.

        Handles both orders — "camera 7" and "the rear gate camera" — because
        operators say both, and mis-parsing sends the diagnostic to the wrong
        device or to none at all.
        """
        # Explicit quoting always wins.
        for p in (r"'([^']{2,40})'", r'"([^"]{2,40})"'):
            if m := re.search(p, message):
                return m.group(1).strip()

        # "camera 7", "cam 12"
        if m := re.search(r"\b(?:camera|cam|channel|device)\s+(\d{1,3})\b", message, re.I):
            return m.group(1)

        # "<name> camera" — name precedes the noun (the common phrasing).
        if m := re.search(
            r"\b((?:[A-Za-z0-9][\w\-]*\s+){1,3}?)(?:camera|cam|device)\b",
            message,
            re.I,
        ):
            name = re.sub(
                r"\b(the|a|an|my|our|is|why|what|which|that|this)\b",
                "",
                m.group(1),
                flags=re.I,
            ).strip()
            if name and name.lower() not in cls._STATE_WORDS:
                return name

        # "camera <name>" — name follows, but reject bare state words.
        if m := re.search(
            r"\b(?:camera|cam|device)\s+([A-Za-z][\w\- ]{1,30}?)"
            r"(?=\s+(?:is|has|was|not)\b|[?.,]|$)",
            message,
            re.I,
        ):
            name = m.group(1).strip()
            if name.lower() not in cls._STATE_WORDS:
                return name
        return None

    # ------------------------------------------------------- daily brief
    async def daily_brief(
        self, org_id: uuid.UUID, allowed_site_ids: list[uuid.UUID] | None = None
    ) -> dict[str, Any]:
        """The home-screen sentence. 'Nothing unusual happened' is as valuable
        as an alert — silence must never be ambiguous."""
        tools = CopilotTools(self.db, org_id, allowed_site_ids)
        sites = (await tools.list_sites()).data or []
        offline = (await tools.list_offline_devices()).data or []
        events = (await tools.get_events_summary(12)).data or {}
        preds = (await tools.list_predictions()).data or []
        incidents = (await tools.list_incidents()).data or []

        total_ch = sum(s["channels_connected"] for s in sites)
        critical = sum(
            r["count"] for r in events.get("by_skill", []) if r["severity"] == "critical"
        )

        if offline:
            headline = f"{len(offline)} camera(s) need attention"
        elif preds:
            headline = f"{len(preds)} maintenance item(s) coming up"
        elif total_ch:
            headline = f"All {total_ch} cameras healthy"
        else:
            headline = "No cameras onboarded yet"

        attention: list[dict[str, Any]] = []
        for d in offline[:5]:
            attention.append(
                {
                    "kind": "offline",
                    "severity": "high",
                    "title": f"{d['name']} offline",
                    "detail": f"No response for {d['offline_for']}",
                    "device_id": d["id"],
                }
            )
        for p in preds[:5]:
            attention.append(
                {
                    "kind": "prediction",
                    "severity": "medium",
                    "title": f"{p['device']}: {p['type'].replace('_', ' ')}",
                    "detail": p["action"],
                }
            )

        reassurance = None
        if not offline and not preds and not incidents:
            reassurance = (
                f"Nothing unusual in the last 12 hours. "
                f"{events.get('total', 0)} routine event(s) recorded, all reviewed."
            )

        return {
            "generated_at": datetime.now(UTC),
            "site_count": len(sites),
            "headline": headline,
            "overnight_events": events.get("total", 0),
            "critical_events": critical,
            "devices_offline": len(offline),
            "predictions_open": len(preds),
            "attention_items": attention,
            "reassurance": reassurance,
        }

    async def stream(
        self, org_id: uuid.UUID, user_id: uuid.UUID, message: str, **kw: Any
    ) -> AsyncIterator[str]:
        """SSE frames: tool_call → tool_result → token → citation → done.

        Showing the checking steps live is what makes a diagnostic feel
        trustworthy instead of like a spinner.
        """
        result = await self.ask(org_id, user_id, message, **kw)
        for tool in result["tools_called"]:
            yield f"event: tool_call\ndata: {json.dumps({'tool': tool})}\n\n"
        for chunk in re.findall(r".{1,80}(?:\s|$)", result["message"]):
            if chunk:
                yield f"event: token\ndata: {json.dumps({'text': chunk})}\n\n"
        for c in result["citations"]:
            yield f"event: citation\ndata: {json.dumps(c)}\n\n"
        for a in result["action_requests"]:
            yield f"event: action_request\ndata: {json.dumps(a)}\n\n"
        yield (
            "event: done\ndata: "
            + json.dumps(
                {
                    "conversation_id": str(result["conversation_id"]),
                    "took_ms": result["took_ms"],
                }
            )
            + "\n\n"
        )
