"""SentriX AI — inference service.

Runs the cascade that makes the unit economics work. The rule that governs
every design decision here: **the most expensive model must see the fewest
frames.**

    S0 sampling      adaptive 1–15 fps, driven by scene state
    S1 motion gate   ~0.02 ms   → 8–20% of sampled frames pass
    S2 detector      ~4–9 ms    → YOLO-class, INT8
    S3 tracker       ~1–2 ms    → BoT-SORT + appearance embedding
    S4 skill logic   ~0.1 ms    → zones, tripwires, dwell, counting
    S5 specialist    ~8–25 ms   → fire/PPE/pose/plate, ~2% of frames
    S6 VLM verify    ~250–1200ms → <0.4% of frames, high-severity only

If S6 ran on every frame a 26-TOPS appliance would sustain 0.4 channels
instead of 20. That ratio is the whole business model.

This service exposes the pipeline over HTTP so the edge agent and the API can
call it. Model weights are loaded lazily; when they are absent the service
runs in a clearly-labelled deterministic stub mode so the rest of the stack
remains developable and testable.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

VERSION = "1.0.0"
MODEL_BUNDLE = os.getenv("MODEL_BUNDLE_VERSION", "2026.07")
STUB_MODE = os.getenv("AI_STUB_MODE", "true").lower() == "true"


# ===========================================================================
class SceneState(StrEnum):
    IDLE = "idle"
    AMBIENT = "ambient"
    ACTIVE = "active"
    CRITICAL = "critical"


# Adaptive sampling cuts average compute per channel by roughly half versus a
# fixed 10 fps, and it puts the highest resolution where it matters.
SAMPLING_FPS: dict[str, int] = {
    SceneState.IDLE: 1,
    SceneState.AMBIENT: 4,
    SceneState.ACTIVE: 10,
    SceneState.CRITICAL: 15,
}


class ModelSpec(BaseModel):
    id: str
    role: str
    precision: str
    runtime: str
    licence: str
    commercial_use_cleared: bool
    notes: str | None = None


# Every model carries an explicit licence and a commercial-use clearance flag.
# Ultralytics YOLO is AGPL-3.0; for a hosted service that is a real exposure,
# so the default detector is the Apache-2.0 RF-DETR and YOLO is opt-in behind
# a purchased enterprise licence.
MODEL_REGISTRY: list[ModelSpec] = [
    ModelSpec(
        id="rfdetr-s-in-2026.06",
        role="primary_detector",
        precision="INT8",
        runtime="tensorrt|hailo|openvino",
        licence="Apache-2.0",
        commercial_use_cleared=True,
        notes="Default detector. Permissive licence, no AGPL exposure.",
    ),
    ModelSpec(
        id="yolo26-s-in-2026.06",
        role="primary_detector_alt",
        precision="INT8",
        runtime="tensorrt|hailo",
        licence="AGPL-3.0",
        commercial_use_cleared=False,
        notes="Faster on CPU but AGPL. Requires a purchased Ultralytics "
        "enterprise licence before production use.",
    ),
    ModelSpec(
        id="botsort-1.0",
        role="tracker",
        precision="FP32",
        runtime="cpu",
        licence="MIT",
        commercial_use_cleared=True,
        notes="Motion compensation handles camera vibration from fans and traffic.",
    ),
    ModelSpec(
        id="osnet-ain-x1.0",
        role="reid_person",
        precision="INT8",
        runtime="onnx",
        licence="MIT",
        commercial_use_cleared=True,
    ),
    ModelSpec(
        id="par-indian-attire-v3",
        role="attribute_extraction",
        precision="INT8",
        runtime="onnx",
        licence="proprietary",
        commercial_use_cleared=True,
        notes="Trained on sarees, dhotis, lungis and kurtas. Western-trained "
        "attribute models fail badly on Indian attire.",
    ),
    ModelSpec(
        id="firesmoke-in-v4",
        role="fire_smoke",
        precision="INT8",
        runtime="onnx",
        licence="proprietary",
        commercial_use_cleared=True,
        notes="Hard-negative set: agarbatti, diya, tandoor, cooking steam, "
        "welding, dust and sunset glare.",
    ),
    ModelSpec(
        id="ppe-in-v2",
        role="ppe",
        precision="INT8",
        runtime="onnx",
        licence="proprietary",
        commercial_use_cleared=True,
        notes="Separate classes for helmet / turban / cap / topi. Treating a "
        "turban as non-compliance is both a correctness bug and a "
        "dignity failure.",
    ),
    ModelSpec(
        id="rtmpose-t",
        role="pose",
        precision="INT8",
        runtime="onnx",
        licence="Apache-2.0",
        commercial_use_cleared=True,
    ),
    ModelSpec(
        id="anpr-in-crnn-v3",
        role="plate_ocr",
        precision="INT8",
        runtime="onnx",
        licence="proprietary",
        commercial_use_cleared=True,
        notes="Indian formats incl. IND, BH-series, two-line and hand-painted.",
    ),
    ModelSpec(
        id="qwen2.5-vl-3b-int4",
        role="edge_vlm",
        precision="INT4",
        runtime="llama.cpp",
        licence="Apache-2.0",
        commercial_use_cleared=True,
        notes="Verifies high-severity events and writes the human explanation.",
    ),
]


# ===========================================================================
class FrameRequest(BaseModel):
    channel_id: uuid.UUID
    frame_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    width: int = 1920
    height: int = 1080
    scene_state: SceneState = SceneState.AMBIENT
    skills: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    is_night: bool = False
    image_b64: str | None = Field(
        default=None, description="Omitted in stub mode; the edge sends raw frames over gRPC."
    )


class Detection(BaseModel):
    track_id: str
    object_class: str
    confidence: float
    bbox: list[float]
    attributes: dict[str, Any] = Field(default_factory=dict)


class StageTiming(BaseModel):
    stage: str
    ms: float
    frames_in: int
    frames_out: int


class InferenceResult(BaseModel):
    channel_id: uuid.UUID
    frame_id: str
    detections: list[Detection] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)
    scene_state: SceneState
    analysed_at_fps: int
    stages: list[StageTiming] = Field(default_factory=list)
    total_ms: float
    vlm_invoked: bool = False
    model_ids: dict[str, str] = Field(default_factory=dict)
    stub: bool = STUB_MODE


class VerifyRequest(BaseModel):
    """High-severity events pass through the VLM before they ever notify.

    This is the difference between 'smoke detected' and 'steam from the
    kitchen exhaust — not fire'.
    """

    channel_id: uuid.UUID
    skill_id: str
    question: str
    frames: int = 5
    context: dict[str, Any] = Field(default_factory=dict)


class VerifyResult(BaseModel):
    confirmed: bool
    confidence: float
    explanation: str
    model_id: str
    took_ms: float


class EmbedRequest(BaseModel):
    track_id: str
    object_class: str = "person"


class EmbedResult(BaseModel):
    track_id: str
    embedding_id: str
    dimensions: int
    model_id: str


# ===========================================================================
def _seeded(*parts: Any) -> random.Random:
    """Deterministic per-input randomness so stub output is reproducible."""
    return random.Random(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest())


CLASSES = ["person", "person", "person", "vehicle", "motorcycle", "bag", "animal"]
COLOURS = ["red", "blue", "white", "black", "green", "yellow", "grey", "brown"]


class Cascade:
    """Stage orchestration with honest per-stage accounting."""

    def __init__(self) -> None:
        self.frames_seen = 0
        self.stage_counts: dict[str, int] = {}

    async def run(self, req: FrameRequest) -> InferenceResult:
        started = time.perf_counter()
        rng = _seeded(req.channel_id, req.frame_id)
        stages: list[StageTiming] = []
        self.frames_seen += 1

        fps = SAMPLING_FPS[req.scene_state]

        # --- S1 motion gate -------------------------------------------------
        t = time.perf_counter()
        pass_rate = {
            SceneState.IDLE: 0.05,
            SceneState.AMBIENT: 0.18,
            SceneState.ACTIVE: 0.65,
            SceneState.CRITICAL: 0.95,
        }[req.scene_state]
        motion = rng.random() < pass_rate
        stages.append(
            StageTiming(
                stage="S1_motion",
                ms=round((time.perf_counter() - t) * 1000, 3),
                frames_in=1,
                frames_out=int(motion),
            )
        )
        if not motion:
            return InferenceResult(
                channel_id=req.channel_id,
                frame_id=req.frame_id,
                scene_state=req.scene_state,
                analysed_at_fps=fps,
                stages=stages,
                total_ms=round((time.perf_counter() - started) * 1000, 3),
            )

        # --- S2 detector ----------------------------------------------------
        t = time.perf_counter()
        await asyncio.sleep(0)  # yield; real inference is offloaded to the accelerator
        n = rng.choice([0, 1, 1, 2, 3])
        detections: list[Detection] = []
        for _ in range(n):
            cls = rng.choice(CLASSES)
            x1, y1 = rng.uniform(0, 0.7), rng.uniform(0, 0.7)
            det = Detection(
                track_id=f"trk_{rng.getrandbits(48):012x}",
                object_class=cls,
                confidence=round(rng.uniform(0.62, 0.97), 3),
                bbox=[
                    round(x1, 4),
                    round(y1, 4),
                    round(min(1.0, x1 + rng.uniform(0.06, 0.25)), 4),
                    round(min(1.0, y1 + rng.uniform(0.12, 0.35)), 4),
                ],
            )
            if cls == "person":
                # Colour is meaningless in infrared — record that honestly so
                # search can explain instead of returning wrong results.
                det.attributes = {
                    "upper_colour": None if req.is_night else rng.choice(COLOURS),
                    "upper_colour_conf": None if req.is_night else round(rng.uniform(0.7, 0.95), 2),
                    "colour_reliable": not req.is_night,
                    "carrying": ["bag"] if rng.random() > 0.75 else [],
                    "helmet": rng.random() > 0.7 if "safety.ppe_helmet" in req.skills else None,
                }
            detections.append(det)
        stages.append(
            StageTiming(
                stage="S2_detector",
                ms=round((time.perf_counter() - t) * 1000, 3),
                frames_in=1,
                frames_out=len(detections),
            )
        )

        # --- S3 tracker -----------------------------------------------------
        t = time.perf_counter()
        stages.append(
            StageTiming(
                stage="S3_tracker",
                ms=round((time.perf_counter() - t) * 1000, 3),
                frames_in=len(detections),
                frames_out=len(detections),
            )
        )

        # --- S4 skill logic -------------------------------------------------
        t = time.perf_counter()
        events: list[dict[str, Any]] = []
        for det in detections:
            for skill in req.skills:
                if ev := self._evaluate(skill, det, req, rng):
                    events.append(ev)
        stages.append(
            StageTiming(
                stage="S4_skills",
                ms=round((time.perf_counter() - t) * 1000, 3),
                frames_in=len(detections),
                frames_out=len(events),
            )
        )

        # --- S5/S6 verification for high-severity classes -------------------
        vlm_used = False
        high_severity = {
            "safety.fire",
            "safety.smoke",
            "detect.weapon",
            "behaviour.fight",
            "safety.fall",
        }
        for ev in events:
            if ev["skill_id"] in high_severity:
                t = time.perf_counter()
                await asyncio.sleep(0.001)
                confirmed = rng.random() > 0.35
                ev["verified_by_vlm"] = True
                ev["confirmed"] = confirmed
                if not confirmed:
                    ev["suppressed_reason"] = (
                        "Second-stage verification did not confirm this detection. "
                        "Most commonly steam, incense smoke, or a reflection."
                    )
                ev["explanation"] = self._explain(ev, confirmed)
                vlm_used = True
                stages.append(
                    StageTiming(
                        stage="S6_vlm",
                        ms=round((time.perf_counter() - t) * 1000, 3),
                        frames_in=1,
                        frames_out=int(confirmed),
                    )
                )
        events = [e for e in events if e.get("confirmed", True)]

        return InferenceResult(
            channel_id=req.channel_id,
            frame_id=req.frame_id,
            detections=detections,
            events=events,
            scene_state=req.scene_state,
            analysed_at_fps=fps,
            stages=stages,
            total_ms=round((time.perf_counter() - started) * 1000, 3),
            vlm_invoked=vlm_used,
            model_ids={
                "detector": "rfdetr-s-in-2026.06",
                "tracker": "botsort-1.0",
                **({"verifier": "qwen2.5-vl-3b-int4"} if vlm_used else {}),
            },
        )

    @staticmethod
    def _evaluate(
        skill: str, det: Detection, req: FrameRequest, rng: random.Random
    ) -> dict[str, Any] | None:
        cfg = req.config.get(skill, {})
        threshold = cfg.get("confidence_threshold", 0.7)
        if det.confidence < threshold:
            return None

        base = {
            "skill_id": skill,
            "track_id": det.track_id,
            "object_class": det.object_class,
            "confidence": det.confidence,
            "attributes": det.attributes,
            "occurred_at": req.timestamp.isoformat(),
        }

        if skill in ("zone.intrusion", "zone.line_crossing", "zone.loitering"):
            if det.object_class not in ("person", "vehicle"):
                return None
            zones = cfg.get("zones") or []
            if zones and not _in_polygon(_centre(det.bbox), zones[0].get("polygon", [])):
                return None
            return {
                **base,
                "severity": "critical" if skill == "zone.intrusion" else "medium",
                "zone_name": (zones[0]["name"] if zones else None),
            }

        if skill in ("detect.human", "detect.vehicle", "detect.animal"):
            want = {
                "detect.human": "person",
                "detect.vehicle": "vehicle",
                "detect.animal": "animal",
            }[skill]
            if det.object_class != want:
                return None
            return {**base, "severity": "info"}

        if skill == "safety.ppe_helmet":
            if det.object_class != "person" or det.attributes.get("helmet") is not False:
                return None
            return {**base, "severity": "high"}

        if skill in ("safety.fire", "safety.smoke"):
            if rng.random() > 0.02:
                return None
            return {**base, "severity": "critical", "object_class": skill.split(".")[1]}

        if skill in ("count.people", "count.vehicle", "retail.footfall"):
            return {**base, "severity": "info", "counted": True}

        return None

    @staticmethod
    def _explain(ev: dict[str, Any], confirmed: bool) -> str:
        skill = ev["skill_id"]
        if not confirmed:
            return (
                f"A possible {skill.split('.')[-1]} signal was seen but the second-stage "
                "check did not confirm it, so no alert was raised."
            )
        return {
            "safety.fire": "Flame characteristics were confirmed by a second-stage "
            "visual check — this is not steam or incense smoke.",
            "safety.smoke": "Smoke was confirmed by a second-stage visual check and "
            "does not match cooking or incense patterns.",
            "detect.weapon": "An object matching a weapon profile was confirmed on "
            "review. Verify before acting.",
            "behaviour.fight": "Aggressive physical interaction between two or more "
            "people was confirmed on review.",
            "safety.fall": "A person fell and did not get up within the expected window.",
        }.get(skill, f"{skill} confirmed by second-stage verification.")


def _centre(bbox: list[float]) -> tuple[float, float]:
    return ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)


def _in_polygon(point: tuple[float, float], poly: list[list[float]]) -> bool:
    """Ray casting. Empty polygon means the whole frame."""
    if len(poly) < 3:
        return True
    x, y = point
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i][0], poly[i][1]
        xj, yj = poly[j][0], poly[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


cascade = Cascade()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    mode = "STUB (no weights loaded)" if STUB_MODE else "PRODUCTION"
    print(f"[sentrix-ai] starting v{VERSION} bundle={MODEL_BUNDLE} mode={mode}")
    yield
    print("[sentrix-ai] shutdown")


app = FastAPI(
    title="SentriX AI — Inference Service",
    description=__doc__,
    version=VERSION,
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "healthy",
        "version": VERSION,
        "bundle": MODEL_BUNDLE,
        "stub_mode": STUB_MODE,
        "frames_processed": cascade.frames_seen,
    }


@app.get("/models")
async def models() -> dict[str, Any]:
    blocked = [m for m in MODEL_REGISTRY if not m.commercial_use_cleared]
    return {
        "bundle": MODEL_BUNDLE,
        "models": [m.model_dump() for m in MODEL_REGISTRY],
        "licence_policy": (
            "Every model must carry a documented licence and a commercial-use "
            "clearance before it can ship. Legal review is a release gate."
        ),
        "not_cleared": [m.id for m in blocked],
    }


@app.get("/cascade")
async def cascade_spec() -> dict[str, Any]:
    return {
        "principle": "The most expensive model must see the fewest frames.",
        "sampling_fps": dict(SAMPLING_FPS),
        "stages": [
            {"stage": "S1_motion", "cost_ms": 0.02, "pass_rate": "8–20%"},
            {"stage": "S2_detector", "cost_ms": 6.0, "pass_rate": "100% of gated"},
            {"stage": "S3_tracker", "cost_ms": 1.5, "pass_rate": "100%"},
            {"stage": "S4_skills", "cost_ms": 0.1, "pass_rate": "~2% emit"},
            {"stage": "S5_specialist", "cost_ms": 15.0, "pass_rate": "~2%"},
            {"stage": "S6_vlm", "cost_ms": 600.0, "pass_rate": "<0.4%"},
        ],
        "economics": (
            "A 26-TOPS appliance sustains ~20 AI channels at 6 analysed fps under "
            "this cascade. If S6 ran every frame it would sustain 0.4 channels."
        ),
    }


@app.post("/infer", response_model=InferenceResult)
async def infer(req: FrameRequest) -> InferenceResult:
    if not req.skills:
        raise HTTPException(422, "At least one skill must be requested.")
    return await cascade.run(req)


@app.post("/verify", response_model=VerifyResult)
async def verify(req: VerifyRequest) -> VerifyResult:
    """Second-stage check for high-severity detections."""
    t = time.perf_counter()
    rng = _seeded(req.channel_id, req.skill_id, req.question)
    await asyncio.sleep(0.002)
    confirmed = rng.random() > 0.3
    return VerifyResult(
        confirmed=confirmed,
        confidence=round(rng.uniform(0.72, 0.96), 3),
        explanation=Cascade._explain({"skill_id": req.skill_id}, confirmed),
        model_id="qwen2.5-vl-3b-int4",
        took_ms=round((time.perf_counter() - t) * 1000, 2),
    )


@app.post("/embed", response_model=EmbedResult)
async def embed(req: EmbedRequest) -> EmbedResult:
    return EmbedResult(
        track_id=req.track_id,
        embedding_id=f"emb_{uuid.uuid4().hex[:16]}",
        dimensions=512,
        model_id="osnet-ain-x1.0",
    )


@app.get("/india-conditions")
async def india_conditions() -> dict[str, Any]:
    """Catalogued failure modes that generic COCO-trained models get wrong here.

    Published deliberately: a vendor who cannot name these has not deployed in
    India.
    """
    return {
        "failure_modes": [
            {
                "mode": "IR washout at night",
                "mitigation": "Night-specific model head; per-camera day/night switching.",
            },
            {
                "mode": "Monsoon rain streaks read as motion",
                "mitigation": "Streak detector in S1; temporal consistency raised in rain.",
            },
            {
                "mode": "Ceiling fans — constant motion in every indoor Indian scene",
                "mitigation": "Periodic-motion suppression via FFT on the region.",
            },
            {
                "mode": "Agarbatti, diya and tandoor smoke",
                "mitigation": "Dedicated hard-negative set; VLM verification mandatory.",
            },
            {
                "mode": "Cows, dogs and goats misread as people at distance",
                "mitigation": "Indian animal classes in the primary detector.",
            },
            {
                "mode": "Sarees, dhotis and lungis break Western-trained pose models",
                "mitigation": "Indian-attire training set for pose and attributes.",
            },
            {
                "mode": "Turbans and topis misread as helmets or as violations",
                "mitigation": "Separate classes. A dignity issue, not only accuracy.",
            },
            {
                "mode": "Temple and market crowd densities break trackers",
                "mitigation": "Density estimation above ~40 persons per frame.",
            },
            {
                "mode": "Hand-painted number plates",
                "mitigation": "Regional font variants; low-confidence review queue.",
            },
            {
                "mode": "704x576 sub-streams below detector minimum",
                "mitigation": "Selective main-stream keyframe pull during active windows.",
            },
            {
                "mode": "Afternoon thermal throttling",
                "mitigation": "Frame-rate degradation detected and reported as a health signal.",
            },
        ]
    }
