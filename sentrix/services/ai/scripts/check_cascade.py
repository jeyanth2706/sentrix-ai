#!/usr/bin/env python3
"""CI gate: the inference cascade must keep the VLM rare.

The entire unit-economic model depends on the most expensive stage seeing the
fewest frames. If this rate climbs, per-channel COGS climbs with it.
"""
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import uuid

from app.main import MODEL_REGISTRY, FrameRequest, SceneState, cascade

SAMPLE = 500
CEILING = 0.05


async def main() -> int:
    vlm = 0
    for i in range(SAMPLE):
        result = await cascade.run(
            FrameRequest(
                channel_id=uuid.uuid4(),
                frame_id=f"f{i}",
                scene_state=SceneState.ACTIVE,
                skills=["detect.human", "safety.fire"],
            )
        )
        vlm += int(result.vlm_invoked)

    rate = vlm / SAMPLE
    print(f"VLM invocation rate: {rate:.3%} over {SAMPLE} active-scene frames")
    if rate >= CEILING:
        print(f"ERROR: rate {rate:.1%} exceeds the {CEILING:.0%} ceiling", file=sys.stderr)
        return 1

    blocked = [m.id for m in MODEL_REGISTRY if not m.commercial_use_cleared]
    print(f"Models not cleared for commercial use: {blocked or 'none'}")
    return 0


sys.exit(asyncio.run(main()))
