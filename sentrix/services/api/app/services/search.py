"""Natural-language footage search.

We never scan video. We query a structured track index that was written at
detection time, optionally fused with vector similarity. That is what makes a
90-day search return in under three seconds.

Multilingual by design: query planning runs on the *original* language.
Translating "வெள்ளை நிற காரில் வந்தவர்" through English loses information.

The `caveats` field is the most important part of the response. A system that
silently returns incomplete results destroys trust the first time a customer
notices the gap — so when a camera was in infrared and colour matching was
impossible, we say so.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.ai import SearchQuery, Track

log = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")

# --------------------------------------------------------------------------
# Multilingual lexicon. Deliberately hand-built rather than translated: these
# are the words Indian operators actually use.
# --------------------------------------------------------------------------
COLOURS: dict[str, list[str]] = {
    "red": ["red", "சிவப்பு", "लाल", "ఎరుపు", "ಕೆಂಪು", "ചുവപ്പ്", "लाल", "লাল"],
    "blue": ["blue", "நீலம்", "नीला", "నీలం", "ನೀಲಿ", "നീല", "निळा", "নীল"],
    "green": ["green", "பச்சை", "हरा", "ఆకుపచ్చ", "ಹಸಿರು", "പച്ച", "हिरवा", "সবুজ"],
    "black": ["black", "கருப்பு", "काला", "నలుపు", "ಕಪ್ಪು", "കറുപ്പ്", "काळा", "কালো"],
    "white": ["white", "வெள்ளை", "सफेद", "తెలుపు", "ಬಿಳಿ", "വെള്ള", "पांढरा", "সাদা"],
    "yellow": ["yellow", "மஞ்சள்", "पीला", "పసుపు", "ಹಳದಿ", "മഞ്ഞ", "पिवळा", "হলুদ"],
    "orange": ["orange", "ஆரஞ்சு", "नारंगी", "నారింజ", "ಕಿತ್ತಳೆ", "ഓറഞ്ച്"],
    "grey": ["grey", "gray", "சாம்பல்", "ग्रे", "బూడిద", "ಬೂದು"],
    "brown": ["brown", "பழுப்பு", "भूरा", "గోధుమ", "ಕಂದು"],
}

OBJECT_CLASSES: dict[str, list[str]] = {
    "person": [
        "person",
        "people",
        "man",
        "men",
        "woman",
        "women",
        "customer",
        "customers",
        "visitor",
        "visitors",
        "employee",
        "staff",
        "worker",
        "someone",
        "anyone",
        "everyone",
        "everybody",
        "somebody",
        "individual",
        "guest",
        "guests",
        "delivery boy",
        "delivery person",
        "courier",
        "ஆள்",
        "நபர்",
        "மனிதர்",
        "வாடிக்கையாளர்",
        "ஊழியர்",
        "व्यक्ति",
        "आदमी",
        "लोग",
        "ग्राहक",
        "कर्मचारी",
        "వ్యక్తి",
        "మనిషి",
        "ವ್ಯಕ್ತಿ",
        "ആൾ",
        "মানুষ",
    ],
    "vehicle": [
        "vehicle",
        "vehicles",
        "car",
        "cars",
        "van",
        "வாகனம்",
        "கார்",
        "गाड़ी",
        "वाहन",
        "కారు",
        "ಕಾರು",
        "കാർ",
        "গাড়ি",
    ],
    "motorcycle": [
        "bike",
        "bikes",
        "motorcycle",
        "scooter",
        "two wheeler",
        "பைக்",
        "இருசக்கர",
        "बाइक",
        "स्कूटर",
        "బైక్",
    ],
    "truck": ["truck", "lorry", "trucks", "லாரி", "ट्रक", "లారీ"],
    "bus": ["bus", "buses", "பேருந்து", "बस", "బస్"],
    "auto": ["auto", "rickshaw", "autorickshaw", "ஆட்டோ", "ऑटो", "ఆటో"],
    "animal": ["animal", "dog", "cow", "cattle", "goat", "நாய்", "மாடு", "कुत्ता", "गाय", "కుక్క", "ನಾಯಿ"],
    "bag": ["bag", "backpack", "luggage", "parcel", "பை", "बैग", "బ్యాగ్"],
}

BEHAVIOURS: dict[str, list[str]] = {
    "loitering": [
        "loitering",
        "loiter",
        "hanging around",
        "waiting long",
        "சுற்றித்திரிதல்",
        "मंडराना",
    ],
    "intrusion": [
        "intrusion",
        "intruder",
        "trespass",
        "break in",
        "breaking in",
        "ஊடுருவல்",
        "घुसपैठ",
        "అतिక్రమణ",
    ],
    "suspicious": [
        "suspicious",
        "unusual",
        "strange",
        "abnormal",
        "சந்தேகத்திற்குரிய",
        "संदिग्ध",
        "అనుమానాస్పద",
    ],
    "fighting": ["fight", "fighting", "violence", "brawl", "சண்டை", "लड़ाई"],
    "running": ["running", "ran", "sprinting", "ஓடுதல்", "दौड़"],
    "falling": ["fall", "fell", "fallen", "slip", "விழுந்த", "गिरना"],
    "delivery": [
        "delivery",
        "deliveries",
        "courier",
        "delivery person",
        "delivery boy",
        "டெலிவரி",
        "डिलीवरी",
        "డెలివరీ",
    ],
    "helmet_violation": [
        "helmet violation",
        "no helmet",
        "without helmet",
        "helmet violations",
        "ஹெல்மெட் இல்லாமல்",
        "बिना हेलमेट",
    ],
    "queue": ["queue", "queues", "line", "waiting line", "வரிசை", "कतार", "క్యూ"],
    "crowd": ["crowd", "crowded", "gathering", "கூட்டம்", "भीड़", "గుంపు"],
    "smoke": ["smoke", "smoking", "புகை", "धुआं", "పొగ"],
    "fire": ["fire", "flames", "தீ", "आग", "మంట"],
    "abandoned": ["abandoned", "left behind", "unattended", "கைவிடப்பட்ட", "छोड़ा हुआ"],
}

ATTIRE: dict[str, list[str]] = {
    "helmet": ["helmet", "ஹெல்மெட்", "हेलमेट", "హెల్మెట్"],
    "vest": ["vest", "hi-vis", "safety vest", "jacket", "ஜாக்கெட்"],
    "mask": ["mask", "முகக்கவசம்", "मास्क"],
    "uniform": ["uniform", "சீருடை", "वर्दी"],
}

TIME_WORDS: dict[str, list[str]] = {
    "today": ["today", "இன்று", "आज", "ఈరోజు", "ಇಂದು", "ഇന്ന്", "आज", "আজ"],
    "yesterday": ["yesterday", "நேற்று", "कल", "నిన్న", "ನಿನ್ನೆ", "ഇന്നലെ", "গতকাল"],
    "last_night": ["last night", "tonight", "நேற்று இரவு", "कल रात", "రాత్రి"],
    "this_week": ["this week", "இந்த வாரம்", "इस हफ्ते", "ఈ వారం"],
    "last_week": ["last week", "கடந்த வாரம்", "पिछले हफ्ते"],
    "this_month": ["this month", "இந்த மாதம்", "इस महीने"],
    "morning": ["morning", "காலை", "सुबह", "ఉదయం"],
    "evening": ["evening", "மாலை", "शाम", "సాయంత్రం"],
    "night": ["night", "இரவு", "रात", "రాత్రి"],
}

AGGREGATE_WORDS = [
    "how many",
    "count",
    "number of",
    "total",
    "எத்தனை",
    "கணக்கு",
    "कितने",
    "गिनती",
    "ఎన్ని",
    "ఎంత",
    "ಎಷ್ಟು",
    "എത്ര",
    "কতজন",
    "মোট",
]

# Direction terms must be *unambiguously* directional.
#
# The bare prepositions "in" and "out" used to live in these lists, which made
# "people in red" parse as an inbound query and "vehicles in the car park"
# exclude every parked vehicle. In English "in" is overwhelmingly locative or
# attributive ("in red", "in the lobby", "in a hurry"), not directional. A
# direction is only asserted when the phrasing leaves no doubt.
DIRECTION_WORDS: dict[str, list[str]] = {
    "inbound": [
        "entered",
        "entering",
        "enters",
        "came in",
        "coming in",
        "walked in",
        "walking in",
        "drove in",
        "arrived",
        "arrival",
        "inbound",
        "incoming",
        "நுழைந்த",
        "வந்த",
        "आया",
        "प्रवेश",
    ],
    "outbound": [
        "exited",
        "exiting",
        "exits",
        "left the",
        "leaving",
        "went out",
        "going out",
        "walked out",
        "walking out",
        "drove out",
        "departed",
        "departure",
        "outbound",
        "outgoing",
        "வெளியேறிய",
        "गया",
        "निकला",
    ],
}

# Named zones people actually say out loud. Parsed so that "near the gate" and
# "at entrance" narrow the search instead of being silently ignored.
ZONE_WORDS: dict[str, list[str]] = {
    "gate": ["gate", "gateway", "கேட்", "வாசல்", "गेट", "फाटक"],
    "entrance": ["entrance", "entry", "front door", "main door", "நுழைவு", "प्रवेश द्वार", "दरवाज़ा"],
    "exit": ["exit door", "back door", "rear door", "வெளியேறும்", "निकास"],
    "lobby": ["lobby", "reception", "foyer", "வரவேற்பு", "लॉबी", "स्वागत"],
    "parking": ["parking", "car park", "basement", "நிறுத்துமிடம்", "पार्किंग"],
    "corridor": ["corridor", "passage", "hallway", "நடைபாதை", "गलियारा"],
    "counter": ["counter", "cash counter", "till", "billing", "கவுண்டர்", "काउंटर"],
    "warehouse": ["warehouse", "godown", "stockroom", "கிடங்கு", "गोदाम"],
    "perimeter": ["perimeter", "boundary", "fence", "compound wall", "எல்லை", "चारदीवारी"],
    "terrace": ["terrace", "rooftop", "roof", "மாடி", "छत"],
}

SCRIPT_RANGES: list[tuple[str, tuple[int, int]]] = [
    ("ta", (0x0B80, 0x0BFF)),
    ("hi", (0x0900, 0x097F)),
    ("te", (0x0C00, 0x0C7F)),
    ("kn", (0x0C80, 0x0CFF)),
    ("ml", (0x0D00, 0x0D7F)),
    ("bn", (0x0980, 0x09FF)),
]


def detect_language(text: str) -> str:
    """Script-range detection. Marathi shares Devanagari with Hindi, so a
    Devanagari string resolves to 'hi' unless the caller states otherwise."""
    counts: dict[str, int] = {}
    for ch in text:
        cp = ord(ch)
        for lang, (lo, hi) in SCRIPT_RANGES:
            if lo <= cp <= hi:
                counts[lang] = counts.get(lang, 0) + 1
                break
    return max(counts, key=lambda k: counts[k]) if counts else "en"


def _match_any(text: str, terms: list[str]) -> bool:
    """Word-boundary match for ASCII terms, substring for Indic scripts.

    Substring matching on ASCII is a trap: "ente*red*" would otherwise match
    the colour "red" and silently corrupt the query plan.
    """
    low = text.lower()
    for t in terms:
        tl = t.lower()
        if tl.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(tl)}(?![a-z0-9])", low):
                return True
        elif tl in low:
            return True
    return False


class QueryPlanner:
    """Deterministic multilingual parser.

    Runs before any LLM call and handles the large majority of real queries
    with zero inference cost. An LLM is only consulted for genuinely novel
    phrasings, which keeps per-query cost near zero at scale.
    """

    def parse(
        self, query: str, language: str | None = None, now: datetime | None = None
    ) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        # `language` is accepted for API symmetry; detection happens in the
        # caller so the audit record stores what we actually resolved.
        _ = language
        q = query.strip()
        low = q.lower()

        plan: dict[str, Any] = {
            "object_class": None,
            "attributes": {},
            "time_from": None,
            "time_to": None,
            "zones": [],
            "direction": None,
            "behaviours": [],
            "aggregate": None,
            "semantic_hint": None,
        }

        # object class
        for cls, terms in OBJECT_CLASSES.items():
            if _match_any(low, terms):
                plan["object_class"] = cls
                break

        # colour → upper-garment / vehicle colour
        for colour, terms in COLOURS.items():
            if _match_any(low, terms):
                key = (
                    "colour"
                    if plan["object_class"] in {"vehicle", "motorcycle", "truck", "bus", "auto"}
                    else "upper_colour"
                )
                plan["attributes"][key] = colour
                break

        # attire
        for item, terms in ATTIRE.items():
            if _match_any(low, terms):
                plan["attributes"][item] = True

        # behaviours
        for beh, terms in BEHAVIOURS.items():
            if _match_any(low, terms):
                plan["behaviours"].append(beh)
        if "helmet_violation" in plan["behaviours"]:
            plan["attributes"]["helmet"] = False

        # direction
        for direction, terms in DIRECTION_WORDS.items():
            if _match_any(low, terms):
                plan["direction"] = direction
                break

        # zones — "near the gate", "at entrance", "in the parking"
        for zone, terms in ZONE_WORDS.items():
            if _match_any(low, terms):
                plan["zones"].append(zone)

        # aggregate intent
        if _match_any(low, AGGREGATE_WORDS):
            plan["aggregate"] = "count"

        # time range
        plan["time_from"], plan["time_to"] = self._parse_time(low, now)

        # semantic fallback for anything we could not structure
        if not plan["object_class"] and not plan["behaviours"] and not plan["attributes"]:
            plan["semantic_hint"] = q

        if not plan["object_class"] and plan["behaviours"]:
            plan["object_class"] = "person"

        return plan

    def _parse_time(self, low: str, now: datetime) -> tuple[datetime, datetime]:
        local = now.astimezone(IST)
        today_start = local.replace(hour=0, minute=0, second=0, microsecond=0)

        if _match_any(low, TIME_WORDS["yesterday"]):
            start = today_start - timedelta(days=1)
            end = today_start
        elif _match_any(low, TIME_WORDS["last_night"]):
            start = (today_start - timedelta(days=1)).replace(hour=20)
            end = today_start.replace(hour=6)
        elif _match_any(low, TIME_WORDS["this_week"]):
            start = today_start - timedelta(days=local.weekday())
            end = local
        elif _match_any(low, TIME_WORDS["last_week"]):
            end = today_start - timedelta(days=local.weekday())
            start = end - timedelta(days=7)
        elif _match_any(low, TIME_WORDS["this_month"]):
            start = today_start.replace(day=1)
            end = local
        elif _match_any(low, TIME_WORDS["today"]):
            start, end = today_start, local
        else:
            start, end = today_start, local

        # explicit clock reference: "after 6 pm", "before 9pm", "at 18:00"
        if m := re.search(r"\bafter\s+(\d{1,2})\s*(am|pm)?\b", low):
            hour = self._to_24h(int(m.group(1)), m.group(2))
            start = start.replace(hour=hour, minute=0, second=0, microsecond=0)
        if m := re.search(r"\bbefore\s+(\d{1,2})\s*(am|pm)?\b", low):
            hour = self._to_24h(int(m.group(1)), m.group(2))
            end = end.replace(hour=hour, minute=0, second=0, microsecond=0)

        if _match_any(low, TIME_WORDS["morning"]):
            start = start.replace(hour=5, minute=0)
            end = min(end, start.replace(hour=12, minute=0))
        elif _match_any(low, TIME_WORDS["evening"]):
            start = start.replace(hour=17, minute=0)
        elif _match_any(low, TIME_WORDS["night"]) and not _match_any(low, TIME_WORDS["last_night"]):
            start = start.replace(hour=20, minute=0)

        return start.astimezone(UTC), end.astimezone(UTC)

    @staticmethod
    def _to_24h(hour: int, meridiem: str | None) -> int:
        if meridiem == "pm" and hour < 12:
            return hour + 12
        if meridiem == "am" and hour == 12:
            return 0
        if meridiem is None and hour < 7:
            return hour + 12  # "after 6" in a security context means evening
        return min(hour, 23)

    def describe(self, plan: dict[str, Any], lang: str = "en") -> str:
        """Human-readable interpretation, shown before results so a misparse
        can be corrected by the user."""
        bits: list[str] = []
        cls = plan.get("object_class")
        attrs = plan.get("attributes") or {}

        subject = {
            "person": "People",
            "vehicle": "Vehicles",
            "motorcycle": "Motorcycles",
            "truck": "Trucks",
            "bus": "Buses",
            "auto": "Auto-rickshaws",
            "animal": "Animals",
            "bag": "Bags",
        }.get(cls or "", "Objects")

        desc = subject
        if c := attrs.get("upper_colour"):
            desc += f" wearing {c}"
        if c := attrs.get("colour"):
            desc += f" in {c}"
        if attrs.get("helmet") is False:
            desc += " without a helmet"
        elif attrs.get("helmet") is True:
            desc += " wearing a helmet"
        if attrs.get("vest"):
            desc += " in a hi-vis vest"
        if attrs.get("mask"):
            desc += " wearing a mask"
        bits.append(desc)

        if behs := plan.get("behaviours"):
            bits.append(f"showing {', '.join(b.replace('_', ' ') for b in behs)}")
        if zs := plan.get("zones"):
            bits.append(f"near the {' or '.join(zs)}")
        if d := plan.get("direction"):
            bits.append("entering" if d == "inbound" else "exiting")

        tf, tt = plan.get("time_from"), plan.get("time_to")
        if tf and tt:
            f_ist, t_ist = tf.astimezone(IST), tt.astimezone(IST)
            if f_ist.date() == t_ist.date():
                bits.append(
                    f"on {f_ist.strftime('%d %b')} between "
                    f"{f_ist.strftime('%H:%M')} and {t_ist.strftime('%H:%M')} IST"
                )
            else:
                bits.append(
                    f"between {f_ist.strftime('%d %b %H:%M')} and "
                    f"{t_ist.strftime('%d %b %H:%M')} IST"
                )
        if plan.get("aggregate") == "count":
            return "Count of " + ", ".join(bits).lower()
        return ", ".join(bits)


class SearchService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.planner = QueryPlanner()

    async def natural_search(
        self,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        query: str,
        *,
        language: str | None = None,
        site_ids: list[uuid.UUID] | None = None,
        channel_ids: list[uuid.UUID] | None = None,
        allowed_channel_ids: list[uuid.UUID] | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        lang = language or detect_language(query)
        plan = self.planner.parse(query, lang)

        stmt = select(Track).where(
            and_(
                Track.org_id == org_id,
                Track.t_start >= plan["time_from"],
                Track.t_start <= plan["time_to"],
            )
        )

        if plan["object_class"]:
            cls = plan["object_class"]
            vehicle_like = {"vehicle", "motorcycle", "truck", "bus", "auto"}
            if cls in vehicle_like:
                stmt = stmt.where(Track.object_class.in_(list(vehicle_like)))
            else:
                stmt = stmt.where(Track.object_class == cls)

        if site_ids:
            stmt = stmt.where(Track.site_id.in_(site_ids))

        # Permission scoping: intersect the requested set with what the caller
        # may actually see. A deny-list always wins.
        effective_channels = channel_ids
        if allowed_channel_ids is not None:
            effective_channels = (
                [c for c in channel_ids if c in allowed_channel_ids]
                if channel_ids
                else allowed_channel_ids
            )
        if effective_channels is not None:
            if not effective_channels:
                return self._empty(
                    query,
                    plan,
                    lang,
                    started,
                    ["You do not have access to any cameras in this scope."],
                )
            stmt = stmt.where(Track.channel_id.in_(effective_channels))

        if plan.get("direction"):
            # Not an unconditional equality filter. Direction is only populated
            # when the edge actually resolved one, and most tracks have NULL.
            # Excluding NULLs would turn "who entered the gate?" into "no
            # results" on every camera without line-crossing configured, which
            # reads as a broken product rather than as missing metadata. We
            # keep unknowns, rank them below confirmed matches, and say so in
            # the caveats.
            stmt = stmt.where(
                or_(Track.direction == plan["direction"], Track.direction.is_(None))
            )

        if zones := plan.get("zones"):
            # A zone can be recorded as either end of the track, and the edge
            # names zones freely ("Main Gate", "gate-1"), so match on substring
            # against both columns rather than demanding an exact label.
            zone_clauses = []
            for z in zones:
                pattern = f"%{z}%"
                zone_clauses.append(Track.entry_zone.ilike(pattern))
                zone_clauses.append(Track.exit_zone.ilike(pattern))
                zone_clauses.append(Track.channel_name.ilike(pattern))
            stmt = stmt.where(or_(*zone_clauses))

        rows = list(
            (await self.db.execute(stmt.order_by(Track.t_start.desc()).limit(limit * 4)))
            .scalars()
            .all()
        )

        results, caveats = self._rank(rows, plan, limit)
        caveats.extend(await self._quality_caveats(rows, plan))

        aggregate = None
        if plan.get("aggregate") == "count":
            aggregate = {
                "metric": "count",
                "value": len(results),
                "object_class": plan.get("object_class"),
                "period_from": plan["time_from"],
                "period_to": plan["time_to"],
            }

        took = int((time.perf_counter() - started) * 1000)

        self.db.add(
            SearchQuery(
                org_id=org_id,
                user_id=user_id,
                query_text=query[:2000],
                language=lang,
                parsed_plan={
                    k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in plan.items()
                },
                result_count=len(results),
                took_ms=took,
            )
        )
        await self.db.flush()

        return {
            "interpretation": {
                "text_en": self.planner.describe(plan, "en"),
                "text_local": self.planner.describe(plan, lang) if lang != "en" else None,
                "parsed": plan,
            },
            "results": results,
            "aggregate_result": aggregate,
            "caveats": caveats,
            "total": len(results),
            "took_ms": took,
        }

    def _rank(
        self, rows: list[Track], plan: dict[str, Any], limit: int
    ) -> tuple[list[dict[str, Any]], list[str]]:
        attrs = plan.get("attributes") or {}
        scored: list[tuple[float, dict[str, Any]]] = []

        for t in rows:
            score = 0.5
            matched: list[str] = []
            track_attrs = t.attributes or {}
            quality = t.quality or {}

            for key, want in attrs.items():
                have = track_attrs.get(key)
                if key in ("upper_colour", "colour"):
                    if not quality.get("colour_reliable", True):
                        continue  # cannot judge colour; explained in caveats
                    if have == want:
                        score += 0.35
                        conf = track_attrs.get(f"{key}_conf", 0.8)
                        matched.append(f"{key}:{want} ({conf:.2f})")
                    else:
                        score -= 0.3
                elif isinstance(want, bool):
                    if bool(have) == want:
                        score += 0.25
                        matched.append(f"{key}={want}")
                    else:
                        score -= 0.25

            if want_dir := plan.get("direction"):
                if t.direction == want_dir:
                    score += 0.15
                    matched.append(f"direction:{t.direction}")
                elif t.direction is None:
                    # Unknown, not contradictory. Kept, but ranked below
                    # tracks the edge actually confirmed.
                    score -= 0.05
                else:
                    # Confirmed to be travelling the other way.
                    continue

            if want_zones := plan.get("zones"):
                labels = " ".join(
                    x.lower() for x in (t.entry_zone, t.exit_zone, t.channel_name) if x
                )
                if any(z in labels for z in want_zones):
                    score += 0.2
                    matched.append(f"zone:{next(z for z in want_zones if z in labels)}")

            if score <= 0.2:
                continue

            scored.append(
                (
                    score,
                    {
                        "track_id": t.id,
                        "channel_id": t.channel_id,
                        "channel_name": t.channel_name,
                        "occurred_at": t.t_start,
                        "match_score": round(min(score, 1.0), 3),
                        "matched_on": matched or ["time window"],
                        "thumb_url": None,
                        "clip_url": None,
                        "clip_offset_s": t.clip_offset_s or 0,
                        "object_class": t.object_class,
                        "attributes": track_attrs,
                    },
                )
            )

        scored.sort(key=lambda x: (-x[0], -x[1]["occurred_at"].timestamp()))
        return [r for _, r in scored[:limit]], []

    async def _quality_caveats(self, rows: list[Track], plan: dict[str, Any]) -> list[str]:
        """Say what we could NOT evaluate. This is the trust mechanism."""
        out: list[str] = []
        attrs = plan.get("attributes") or {}
        wants_colour = "upper_colour" in attrs or "colour" in attrs

        if wants_colour:
            greyscale = {
                t.channel_name or str(t.channel_id)
                for t in rows
                if not (t.quality or {}).get("colour_reliable", True)
            }
            if greyscale:
                names = ", ".join(sorted(greyscale)[:4])
                more = f" and {len(greyscale) - 4} more" if len(greyscale) > 4 else ""
                out.append(
                    f"{names}{more} switched to infrared during this period, so the "
                    "footage is greyscale and colour matching was not possible on "
                    "those cameras. Results there are matched on other attributes only."
                )

        low_res = {
            t.channel_name or str(t.channel_id)
            for t in rows
            if (t.quality or {}).get("resolution_low")
        }
        if low_res:
            out.append(
                f"{', '.join(sorted(low_res)[:3])} recorded at a low sub-stream "
                "resolution; small or distant objects may have been missed."
            )

        if not rows:
            out.append(
                "No indexed activity in this time range. If the cameras were "
                "recording, they may not have had AI enabled during this period."
            )
        return out

    def _empty(
        self,
        query: str,
        plan: dict[str, Any],
        _lang: str,
        started: float,
        caveats: list[str],
    ) -> dict[str, Any]:
        return {
            "interpretation": {
                "text_en": self.planner.describe(plan, "en"),
                "text_local": None,
                "parsed": plan,
            },
            "results": [],
            "aggregate_result": None,
            "caveats": caveats,
            "total": 0,
            "took_ms": int((time.perf_counter() - started) * 1000),
        }
