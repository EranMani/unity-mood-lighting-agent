"""
spatial_agent.py — the scene's spatial "ground base," Eran's architecture
call (2026-11-24): a dedicated agent that analyzes a scene's geometry
ONCE and produces a reusable menu of good lighting-anchor candidates,
separate from the lighting agent that decides what mood-specific
technique to apply at each one.

Deliberately MOOD-BLIND (a design pushback this project settled on
before building this): this agent never sees the user's mood query. It
only reasons about geometry — which objects are compact/isolated (good
single dramatic highlights) vs large/central (good broad fill
candidates) vs near a wall (good rim/side-light candidates). Mixing
mood judgment in here would duplicate the archetype/contrast-target
reasoning agent.py's LightingDecision already owns, and would make this
NOT cacheable per-scene (every mood would need its own spatial call,
defeating the entire point of a one-time "ground base").

Cached per scene, same pattern as unity_bridge.py's scene_baselines:
computed once, reused across every mood and every attempt. NO tools —
this is pure analysis, it never moves anything, so it's a single cheap
call, not a multi-turn tool loop. The lighting agent still owns all
actual tool calls (set_object_transform/aim_light_at/set_light_
properties) and full creative freedom to deviate from these
suggestions — this is advisory context, like a richer get_scene_context(),
not a replacement for the lighting agent's own judgment.

Sequencing note (important, sync/async split): ensure_spatial_breakdown()
is ASYNC (it may call the LLM on a cache miss) and must be awaited ONCE
near the top of main.py's run(), before the attempt loop starts. Reading
it back inside the per-attempt loop goes through
load_cached_spatial_breakdown() instead — a plain SYNC disk read, never
an agent call — so it can live inside agent.py's (sync) get_scene_context()
without needing a nested event loop. By the time any attempt runs, the
cache is guaranteed to already exist on disk.
"""

import json
import os
import re

from agents import Agent, Runner
from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_geometry import (
    BOUNDS_VOLUME_PROMPT_FLOOR,
    get_scene_bounds,
    list_scene_transforms,
)
from unity_mood_lighting_agent.unity_emissive import EmissiveMaterialInfo, list_emissive_materials
from unity_mood_lighting_agent.unity_capture import capture_game_view
from unity_mood_lighting_agent.unity_cli_utils import image_to_data_url

_SPATIAL_DIR = os.path.join(os.path.dirname(__file__), "data", "spatial_breakdowns")


def _spatial_path_for_scene(scene_path: str) -> str:
    """Same safe-filename convention as unity_bridge._baseline_path_for_scene."""
    safe_name = "".join(c if c.isalnum() else "_" for c in scene_path)
    return os.path.join(_SPATIAL_DIR, f"{safe_name}.json")


class SpatialAnchor(BaseModel):
    """One candidate lighting anchor point — purely geometric traits,
    no mood language at all. The lighting agent cross-references this
    with its own mood/archetype knowledge to pick which anchor and
    which technique actually fits the requested mood."""

    anchor_object: str = Field(description="instance_id of the scene object this anchor is based on.")
    anchor_name: str = Field(description="Human-readable name of the anchor object, for readability in logs/prompts.")
    traits: str = Field(
        description="Geometric traits only, no mood words: is it compact/isolated (good single "
        "dramatic highlight) or large/central (good broad fill) or near a wall/corner (good "
        "rim/side-light)? Roughly how much open space surrounds it for a light to sit in."
    )
    suggested_light_position_x: float = Field(description="World-space X where a light could plausibly sit near this anchor, outside its own geometry.")
    suggested_light_position_y: float = Field(description="World-space Y where a light could plausibly sit near this anchor, outside its own geometry.")
    suggested_light_position_z: float = Field(description="World-space Z where a light could plausibly sit near this anchor, outside its own geometry.")


class SpatialBreakdown(BaseModel):
    """Structured output for the spatial agent. reasoning FIRST, same
    technique used everywhere else in this project (judge.py,
    agent.py's LightingDecision)."""

    reasoning: str = Field(description="Your overall read of the room's layout and spatial opportunities, before listing anchors.")
    anchors: list[SpatialAnchor] = Field(description="3-6 candidate lighting anchors spanning DIFFERENT parts of the room, not clustered together.")
    emissive_objects: list[EmissiveMaterialInfo] = Field(
        default_factory=list,
        description="2026-11-30, Eran's call: every object whose material has real-time emission enabled, "
        "a candidate pool for the lighting agent's own set_emissive_properties tool — NOT LLM-reasoned "
        "(computed deterministically by list_emissive_materials(), the spatial agent's own reasoning never "
        "touches this field), since 'does this shader keyword exist' is a plain boolean, not a judgment call. "
        "Deduped by base name just like anchors. The lighting agent still decides which of these are worth "
        "touching by cross-referencing against its own camera screenshot — material color alone can't tell "
        "you which object visibly glows when many objects share one atlas material (confirmed live).",
    )


spatial_agent = Agent(
    name="SpatialGroundBaseAgent",
    instructions=(
        "You are given a Unity scene's real bounding box, every object's "
        "name/instance_id/position, and a camera screenshot. Your ONLY "
        "job is spatial analysis — you have NO tools, you never move "
        "anything. Each object is tagged in_view=YES/no — this can be a "
        "big, multi-room scene where most of the object list is NOT in "
        "the current shot; your anchors MUST be chosen from in_view=YES "
        "objects (cross-check against the screenshot — an anchor the "
        "camera can't actually see is useless for lighting THIS shot). "
        "Identify 3-6 good candidate anchor points for FUTURE "
        "lighting decisions, spanning DIFFERENT parts of the room (not "
        "all clustered in one corner). For each, describe its geometric "
        "traits only — compact/isolated vs large/central vs near a wall "
        "— and propose one concrete, real-coordinate position near it "
        "where a light could sit without clipping into its geometry. "
        "Do NOT mention or reason about mood, color, or atmosphere at "
        "all — this analysis must stay reusable across every mood a "
        "future user might ask for, not tailored to any one of them."
    ),
    model="gpt-5.4-mini",
    output_type=SpatialBreakdown,
)


def load_cached_spatial_breakdown(scene_path: str, live_scene: list | None = None) -> SpatialBreakdown | None:
    """Pure sync disk read, NEVER calls the agent — safe to call from
    inside agent.py's sync get_scene_context(). Returns None if no cache
    exists yet (ensure_spatial_breakdown() hasn't run for this scene).

    live_scene (2026-11-29, Eran's call): re-resolves every cached
    anchor's instance_id against the LIVE scene by name before handing it
    back. Found live via trace inspection: Unity's instance ids are NOT
    stable across editor sessions/domain reloads, but this cache is
    written once and kept forever with no expiry — a genuinely stale id
    was being fed to the agent as an aim_at_target, guaranteed to fail
    ("no object with instance_id or name '...' found in the scene") on
    every single attempt until someone manually deleted the cache file.
    Pass the caller's own already-fetched list_scene_transforms() result
    when one is on hand (agent.py/main.py both call it nearby already)
    to avoid a redundant live Unity query; omit to let this function
    fetch its own (acceptable for the few call sites with nothing handy).
    """
    path = _spatial_path_for_scene(scene_path)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        breakdown = SpatialBreakdown(**json.load(f))
    scene = live_scene if live_scene is not None else list_scene_transforms()
    live_by_name = {o.name: o.instance_id for o in scene}
    resolved_anchors = []
    for a in breakdown.anchors:
        live_id = live_by_name.get(a.anchor_name)
        if live_id is None:
            print(f"[spatial] dropping stale cached anchor '{a.anchor_name}' (instance_id={a.anchor_object}) — no longer in the live scene")
            continue
        if live_id != a.anchor_object:
            print(f"[spatial] healed stale anchor '{a.anchor_name}': cached id {a.anchor_object} -> live id {live_id}")
            a = a.model_copy(update={"anchor_object": live_id})
        resolved_anchors.append(a)
    # Same stale-id healing as anchors above — emissive_objects' instance_ids
    # are just as session-dynamic (2026-11-30, added alongside the emissive
    # feature; this cache has no expiry, so skipping this would reproduce
    # the exact "no object with instance_id ... found" failure anchors had).
    #
    # FIX (2026-11-30, found live): can't reuse live_by_name (built from
    # list_scene_transforms(), which only enumerates COLLIDER-bearing
    # objects) here — confirmed live that 3/19 real emissive candidates on
    # the Cosmic Retro Mesa scene have no collider and were being silently
    # dropped every single attempt as "no longer in the live scene" even
    # though they genuinely are. list_emissive_materials() scans ALL
    # Renderers directly (the same population emissive_objects was built
    # from in the first place), so heal against THAT, not the collider-
    # filtered transform list.
    live_emissive_by_name = {m.name: m.instance_id for m in list_emissive_materials()}
    resolved_emissive = []
    for m in breakdown.emissive_objects:
        live_id = live_emissive_by_name.get(m.name)
        if live_id is None:
            print(f"[spatial] dropping stale cached emissive object '{m.name}' (instance_id={m.instance_id}) — no longer in the live scene")
            continue
        if live_id != m.instance_id:
            print(f"[spatial] healed stale emissive object '{m.name}': cached id {m.instance_id} -> live id {live_id}")
            m = m.model_copy(update={"instance_id": live_id})
        resolved_emissive.append(m)
    return breakdown.model_copy(update={"anchors": resolved_anchors, "emissive_objects": resolved_emissive})


async def ensure_spatial_breakdown(scene_path: str) -> SpatialBreakdown:
    """Create-if-missing, cached per scene (Eran's call, 2026-11-24):
    geometry doesn't change between moods or attempts, so this runs the
    spatial agent AT MOST ONCE per scene, ever — every subsequent run
    against the same scene reads the cached JSON instead. ASYNC because
    a cache miss calls the LLM; must be awaited once near the top of
    main.py's run(), before the attempt loop (see module docstring)."""
    cached = load_cached_spatial_breakdown(scene_path)
    if cached is not None:
        return cached

    scene = list_scene_transforms()
    bounds = get_scene_bounds()
    # 2026-11-29, Eran's call, same stopgap as agent.py's get_scene_context(): list_scene_transforms()
    # now correctly recurses to real collider-bearing geometry, which on this Synty scene means
    # thousands of objects instead of a handful. Filtered to in_view + deduped by base name (Unity's
    # auto " (N)" suffix stripped) for the same reason — 50-180 identical floor/wall tiles of one
    # prop add no new anchor opportunity beyond the first instance.
    seen_base_names: set[str] = set()
    deduped_scene = []
    for o in scene:
        if not o.is_light and o.bounds_volume < BOUNDS_VOLUME_PROMPT_FLOOR:
            continue
        base_name = re.sub(r" \(\d+\)$", "", o.name)
        if base_name in seen_base_names:
            continue
        seen_base_names.add(base_name)
        deduped_scene.append(o)
    lines = [
        f"- {o.name} (instance_id={o.instance_id}, is_light={o.is_light}, "
        f"in_view={'YES' if o.in_view else 'no, off-camera'}): "
        f"pos=({o.pos_x:.2f}, {o.pos_y:.2f}, {o.pos_z:.2f})"
        for o in deduped_scene
    ]
    scene_context = (
        "Scene objects (in_view=YES means actually visible from the "
        "camera right now — this is a big, multi-room scene, most "
        "objects are NOT in the current shot; strongly prefer in_view "
        "objects for your anchor suggestions, an off-camera anchor is "
        "useless for THIS shot even if geometrically interesting):\n"
        + "\n".join(lines) + "\n\n"
        f"Scene bounding box: x [{bounds.min_x:.1f}, {bounds.max_x:.1f}], "
        f"y [{bounds.min_y:.1f}, {bounds.max_y:.1f}], "
        f"z [{bounds.min_z:.1f}, {bounds.max_z:.1f}], diagonal={bounds.diagonal:.1f}"
    )
    capture = capture_game_view()
    image_url = image_to_data_url(capture.path)
    prompt = [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": scene_context},
                {"type": "input_image", "image_url": image_url},
            ],
        }
    ]
    result = await Runner.run(spatial_agent, prompt)
    breakdown: SpatialBreakdown = result.final_output

    # 2026-11-30, Eran's call: emissive detection is deterministic (a plain
    # shader-keyword check, no judgment involved), computed in Python and
    # FORCED here regardless of whatever the LLM did with this field in its
    # own output — same "verify, don't trust the model" pattern as every
    # other checkable field in this project. Deduped by base name, same
    # reasoning as deduped_scene above (dozens of identical floor/wall
    # tiles sharing one material add no new candidate beyond the first).
    emissive_raw = list_emissive_materials()
    seen_emissive_base_names: set[str] = set()
    deduped_emissive = []
    for m in emissive_raw:
        base_name = re.sub(r" \(\d+\)$", "", m.name)
        if base_name in seen_emissive_base_names:
            continue
        seen_emissive_base_names.add(base_name)
        deduped_emissive.append(m)
    breakdown = breakdown.model_copy(update={"emissive_objects": deduped_emissive})

    os.makedirs(_SPATIAL_DIR, exist_ok=True)
    with open(_spatial_path_for_scene(scene_path), "w", encoding="utf-8") as f:
        f.write(breakdown.model_dump_json(indent=2))
    return breakdown


def format_spatial_breakdown_for_prompt(breakdown: SpatialBreakdown) -> str:
    """Render as the extra context block appended to get_scene_context()'s
    output — advisory, not a constraint (see module docstring)."""
    lines = [
        f"- {a.anchor_name} (instance_id={a.anchor_object}): {a.traits} "
        f"Suggested light position near it: ({a.suggested_light_position_x}, {a.suggested_light_position_y}, {a.suggested_light_position_z})."
        for a in breakdown.anchors
    ]
    emissive_lines = [
        f"- {m.name} (instance_id={m.instance_id}, material_index={m.material_index}, "
        f"material={m.material_name}): current emission color ({m.emission_r:.2f}, {m.emission_g:.2f}, {m.emission_b:.2f})"
        for m in breakdown.emissive_objects
    ]
    emissive_section = (
        "\n\nEMISSIVE OBJECTS (2026-11-30, Eran's call — deterministic scan, not mood-reasoned: every "
        "object whose material has real-time emission actually enabled, a candidate pool for "
        "set_emissive_properties. IMPORTANT: many of these can share ONE atlas material (confirmed live "
        "on this scene, 37 objects sharing one material, all reporting the SAME color here) — this list "
        "alone can't tell you which object VISIBLY glows, cross-reference it against what you actually see "
        "lit up in your own camera screenshot before picking one. set_emissive_properties is scoped via "
        "MaterialPropertyBlock to ONLY the one object/material_index you target, other objects sharing the "
        "same material are never affected):\n" + "\n".join(emissive_lines)
    ) if emissive_lines else ""
    return (
        "Spatial ground-base analysis (computed once for this scene, geometry-only, "
        "NOT mood-specific — cross-reference with your own archetype/mood judgment "
        "for which anchor and technique actually fits THIS task):\n"
        f"{breakdown.reasoning}\n" + "\n".join(lines) + emissive_section
    )
