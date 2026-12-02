"""
main.py — the actual entry point. Ties together unity_bridge, tools, agent,
judge.

v2 loop (promoted from the README's v1/v2 split, decided live with Eran):
run the lighting agent -> judge the result -> if it passed, stop; if not,
feed the judge's own notes back into the next attempt so the agent knows
WHY it failed, not just that it failed -> retry, up to MAX_ATTEMPTS -> give
up and report the last judgement if still failing. Each retry re-reads the
CURRENT live scene state (get_scene_context()), not the original state —
attempt 2 builds on whatever attempt 1 actually left in the scene.

Retry feedback is REAL conversation history (2026-11-26, Eran's call), not
a flattened recap string rebuilt each attempt — attempt_history alternates
real assistant turns (the agent's own serialized decision, including its
light_role_assignments claims) and user turns (guardrail or judge
feedback). Deliberately asymmetric with judge.py: the judge stays
stateless/fresh every call (a judge with memory of its own past verdicts
would be tempted to score a "trying to improve" frame higher regardless
of whether it deserves it) — only the agent gets continuity, since it's
the one that needs to notice "I claimed this light was KEY last attempt
and it still didn't work."

Every run appends one row to mood_test_log.jsonl (task, attempts, final
score, pass/fail, notes) — Eran asked for a persistent record of mood
test results after compiling docs/mood-test-results.md by hand from
conversation history once; this makes future runs self-documenting
instead of needing another manual pass.

Usage:
    uv run python src/unity_mood_lighting_agent/main.py "your task here"
    uv run python src/unity_mood_lighting_agent/main.py
    (prompts for the task if not given as an argument)
"""

import asyncio
import json
import os
import re
import shutil
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from agents import Runner, trace
from dotenv import load_dotenv

from unity_mood_lighting_agent.agent import LightingDecision, Lever, LightRole, StrategyArchetype, agent, get_scene_context
from unity_mood_lighting_agent.judge import judge_mood_match
from unity_mood_lighting_agent.spatial_agent import (
    ensure_spatial_breakdown,
    format_spatial_breakdown_for_prompt,
    load_cached_spatial_breakdown,
)
from unity_mood_lighting_agent.tools import AGENT_LIGHT_PREFIX, cleanup_agent_lights
from unity_mood_lighting_agent.unity_bridge import (
    CONTRAST_SPREAD_FLOOR,
    P10_CEILING,
    capture_game_view,
    capture_scene_baseline,
    check_frame_contrast,
    check_frame_visibility,
    check_rotation_aims_at_geometry,
    disable_baseline_lights,
    ensure_scene_ready,
    get_active_scene,
    get_ambient,
    get_baseline_brightness,
    get_color_adjustments,
    get_fog,
    get_light_properties,
    set_light_properties,
    get_camera_view_bounds,
    get_scene_bounds,
    get_skybox,
    get_vignette,
    image_to_data_url,
    list_emissive_materials,
    list_scene_transforms,
    open_scene,
    restore_scene_baseline,
    scene_has_active_scgi,
)

load_dotenv()

MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS_DIAGNOSTIC_OVERRIDE", 3))  # permanent default stays 3; override is a one-off diagnostic knob, not a config to leave set
REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_PATH = REPO_ROOT / "mood_test_log.jsonl"

# Minimum fraction the attempt's own rendered p90 must exceed the
# scene's untouched baseline p90 by, for high-contrast moods only
# (2026-11-25, Eran's call). Found live: a horror attempt scored 4/10
# as "underexposed... reads like dimmed, not deliberately lit" while
# STILL passing the existing CONTRAST_SPREAD_FLOOR/P10_CEILING check
# (spread + dark-zone darkness were both fine) — measured its own p90
# at 44 against baseline p90=112, i.e. the "dominant key light" never
# actually got brighter than the room's own unlit ambient highlight.
# Spread/p10 catch "too flat" and "not dark enough"; neither catches
# "the supposedly dominant light never actually dominates," which is
# a third, independent failure mode. 1.05 (5% over baseline) is
# deliberately loose — this only needs to catch a key light that's
# net LOWER than or barely at the unlit baseline, not referee exact
# brightness taste.
#
# RECALIBRATED 2026-11-26, same camera-fix aftermath as the other two
# pixel-stat guardrails: after the camera fix, baseline p90 jumped to
# 145 (from 112), and EVERY confirmed-legible, genuinely good
# high-contrast eval result measured nowhere close to even the OLD
# ratio's new requirement (152.2) — horror p90=10, eerie_lab p90=3,
# noir p90=15, post_apocalyptic p90=24, all visually confirmed good.
# Root cause, deeper than a stale number: whole-frame p90 requires 10%
# of ALL pixels to be that bright — a tight, contained dramatic key
# light's pool (by design, covering a small fraction of the frame)
# essentially never moves a 90th-percentile statistic computed over the
# WHOLE frame, even when it's exactly the right, convincing look. Same
# "percentile stats can't see small salient highlights" limitation as
# CONTRAST_SPREAD_FLOOR and the visibility floor. 1.05 would reject
# every real good example by a wide margin, not a close one. Dropped to
# 0.15 (15% of baseline p90), clearing all 4 real confirmed-good
# examples' ratios (0.03-0.17) with the single highest (0.17,
# post_apocalyptic) landing just above it — still catches a key light
# that did essentially nothing (near-zero p90), but no longer vetoes
# legitimately contained, convincing lighting. A real fix (comparing
# brightness within the key light's own intended pool/ROI rather than
# the whole frame) would be more principled than any whole-frame
# percentile ratio — flagged for a future session, not solved here.
KEY_LIGHT_P90_LIFT_FLOOR = 0.15

# Found via the full eval suite (2026-11-26): every "restrained"-archetype
# failure shared the identical judge complaint (isolated bright dots, no
# real shadow-shaping key) while the agent's own reasoning used the exact
# right vocabulary -- it understood the concept, it just picked a `range`
# disconnected from the room's real physical scale (nothing in its prompt
# connected the scene bounding box to a range number before this). This
# guardrail checks the claimed KEY light's real range against the scene's
# real diagonal (get_scene_bounds) -- a KEY that only reaches a fraction
# of the room this small is lighting its own local radius, not the room.
RANGE_DIAGONAL_FRACTION_FLOOR = 0.25

# 2026-11-29, Eran's call: HORROR gets the OPPOSITE rule from every other archetype, confirmed via
# 3 independent research passes (real cited sources: ASC interviews, Dead Space's own GDC talks,
# Darkwood/Outlast postmortems) that horror's correct key is a SMALL, contained pool (5-15% of the
# room diagonal), not a room-shaping one. Before this, the single shared RANGE_DIAGONAL_FRACTION_FLOOR
# (a floor requiring >=25%) was actively REJECTING the structurally correct horror behavior and
# forcing the model toward a broad key it never actually wanted — this ceiling replaces that floor
# for horror specifically. Set a bit above the research's own upper bound (15%) for guardrail slack,
# not as a style target.
#
# 2026-11-30, Eran's call (found live, his own read of the result: "awful... looks like a
# flashlight rather than scene lighting"): 0.25 was too tight specifically BECAUSE the ceiling is a
# pure room-diagonal fraction with zero awareness of camera distance. Confirmed via a direct debug
# call against the live scene: camera focus_distance=3.82, and the resulting key range landed at
# 3.0 — almost exactly equal to focus_distance, meaning the light's falloff sphere barely reached
# PAST the subject it was aimed at, zero spill onto surrounding geometry (chair/wall/floor), which
# is exactly what reads as "a flashlight on one object" instead of "a light shaping a space."
# Bumped 0.25 -> 0.45 to give the key real room to spill onto nearby geometry while still being a
# genuine ceiling (not room-shaping across the whole scene). See also the new focus_distance-aware
# guidance in agent.py's HORROR entry — the range number itself should be reasoned about relative
# to how close the camera actually is, not just the room's total size.
HORROR_RANGE_DIAGONAL_FRACTION_CEILING = 0.45
# 2026-11-29, Eran's call: bumped 0.20 -> 0.25 after a passing attempt landed its key range
# EXACTLY at the old 0.20 ceiling (zero headroom left) and the judge's own "slightly widen, don't
# turn into full-room fill" feedback had nowhere to go. Still a deliberately small fraction, still
# clearly distinct from RESTRAINED/THREAT's 0.25+ FLOOR — this isn't a reversion to the broad-key
# behavior this guardrail exists to block, it's giving the judge's bounded nudge somewhere to land.


def _snapshot_lever_state() -> dict:
    """Real scene-state snapshot for deterministic lever-usage diffing
    (2026-11-25, Eran's call) — we no longer trust the agent's own
    self-reported lever_accounting alone, since its changes_summary has
    been caught diverging from reality before (see docs/mood-test-
    results.md). Captures everything a Lever category could touch.

    2026-11-29, Eran's call: scoped to AGENT-CREATED lights only. This
    was found live as a THIRD redundant per-light get_light_properties()
    loop (after get_scene_context() and the real_light_state loop,
    already fixed) — called twice per attempt (before + after), so on
    the 77-light Synty scene this alone was ~230s of pure Unity CLI
    round-trip overhead every attempt. The scene's original lights are
    disabled wholesale and never touched again this case, so there's
    nothing to diff there anyway."""
    lights = {}
    for o in list_scene_transforms():
        if not o.is_light or not o.name.startswith(AGENT_LIGHT_PREFIX):
            continue
        lp = get_light_properties(o.instance_id)
        lights[o.instance_id] = {
            "pos": (round(o.pos_x or 0.0, 3), round(o.pos_y or 0.0, 3), round(o.pos_z or 0.0, 3)),
            "rot": (round(o.rot_x or 0.0, 1), round(o.rot_y or 0.0, 1), round(o.rot_z or 0.0, 1)),
            "intensity": round(lp.intensity, 4),
            "color": (round(lp.color_r or 0.0, 3), round(lp.color_g or 0.0, 3), round(lp.color_b or 0.0, 3)),
            "range": round(lp.range, 3) if lp.range is not None else None,
            "spot_angle": round(lp.spot_angle, 2) if lp.spot_angle is not None else None,
            "bounce_intensity": round(lp.bounce_intensity, 4) if lp.bounce_intensity is not None else None,
        }
    color = get_color_adjustments()
    vignette = get_vignette()
    fog = get_fog()
    # 2026-11-30, Eran's call: emissive is a full scene-wide scan every
    # snapshot (not scoped to AGENT_LIGHT_PREFIX like lights above, since
    # emissive edits target EXISTING props, not agent-created objects) —
    # still cheap, list_emissive_materials() is ONE eval round trip
    # covering every renderer in C#, not an N-object loop like the old
    # per-light get_light_properties() cost this function's docstring
    # already warns about.
    emissive = {
        (m.instance_id, m.material_index): (round(m.emission_r, 3), round(m.emission_g, 3), round(m.emission_b, 3))
        for m in list_emissive_materials()
    }
    return {
        "lights": lights,
        "ambient": round(get_ambient().intensity, 4),
        "skybox": get_skybox().path,
        "color_adjustments": color.model_dump(),
        "vignette": vignette.model_dump(),
        "fog": fog.model_dump(),
        "emissive": emissive,
    }


def _diff_levers(before: dict, after: dict) -> set[str]:
    """Which Lever categories genuinely changed between two snapshots —
    pure value comparison, no LLM, no trusting anyone's self-report.
    A newly created light counts as a position/rotation change too
    (2026-11-25, fixed same day it was found live) — placing a brand
    new light IS a spatial decision, it shouldn't need a REDUNDANT
    separate move of an existing light just to satisfy the transform
    guardrail below."""
    changed = set()
    before_lights = before["lights"]
    after_lights = after["lights"]
    all_light_ids = set(before_lights) | set(after_lights)
    for light_id in all_light_ids:
        b = before_lights.get(light_id)
        a = after_lights.get(light_id)
        if b is None:
            changed.add("position")  # a light was created this attempt — its placement IS a spatial decision
            changed.add("rotation")
            continue
        if a is None:
            continue  # a light was deleted this attempt — nothing to diff
        if b["pos"] != a["pos"]:
            changed.add("position")
        if b["rot"] != a["rot"]:
            changed.add("rotation")
        if b["intensity"] != a["intensity"]:
            changed.add("intensity")
        if b["range"] != a["range"] or b["spot_angle"] != a["spot_angle"]:
            changed.add("falloff_range")
        if b["color"] != a["color"]:
            changed.add("color")
        if b.get("bounce_intensity") != a.get("bounce_intensity"):
            changed.add("bounce_intensity")
    if before["ambient"] != after["ambient"]:
        changed.add("ambient")
    if before["skybox"] != after["skybox"]:
        changed.add("skybox")
    if (
        before["color_adjustments"] != after["color_adjustments"]
        or before["vignette"] != after["vignette"]
        or before["fog"] != after["fog"]
    ):
        changed.add("global_grading")
    # Same before/after-key-presence handling as lights above — an
    # object whose emissive candidacy appeared/vanished between snapshots
    # (e.g. a different scene) isn't itself a change worth flagging, only
    # a genuinely DIFFERENT color on a key present in both counts.
    before_emissive = before.get("emissive", {})
    after_emissive = after.get("emissive", {})
    for key in set(before_emissive) & set(after_emissive):
        if before_emissive[key] != after_emissive[key]:
            changed.add("emissive")
            break
    return changed


GRADING_SEVERITY_FLOOR = 3.9  # see _grading_severity docstring for calibration


def _grading_severity(snapshot: dict) -> float:
    """Heuristic estimate of how hard the combined post-processing chain
    is being pushed, BEFORE any render/screenshot — pure arithmetic on
    the decision's own numbers, free, and catches a crush before paying
    for a render+vision guardrail call at all (2026-11-25, Eran's call
    on the pipeline-compounding finding).

    Calibrated against exactly ONE measured case on this scene (not a
    validated formula across many scenes — tune the floor if it over/
    under-triggers elsewhere): neutral grading measured mean=38.4;
    post_exposure=-0.35 + contrast=68 + saturation=-28 + a moderate
    color_filter together (severity ~2.5 by this formula) already cut
    it to ~9.9 (74% loss) with NO vignette involved yet; adding
    vignette=0.5 on top (severity ~3.25) crushed it to ~0.4 (near-total
    black). Floor set to 2.6, just above that ~2.5 first-drop point and
    below the ~3.25 full-crush point — deliberately checked against a
    REAL legitimate attempt too (horror attempt 1 on the real baseline,
    the closest-to-passing attempt all session, severity ~1.88 by this
    formula) to avoid false-positiving on a genuinely decent combo.

    RECALIBRATED 2026-11-26 after the camera near-clip-plane fix (see
    docs/unity-lighting-rendering-concepts.md) changed this scene's
    real baseline brightness enough that the 2.6 floor above started
    false-positive rejecting genuinely good eval results: eerie_lab
    (confirmed legible via direct visual check, severity=2.72),
    post_apocalyptic (confirmed legible, severity=2.98), noir
    (confirmed legible, severity=2.81) were all being rejected despite
    looking fine. Re-ran this same empirical crush-point test on the
    now-fixed camera: pushing grading further to severity~4.0 produced
    a genuinely flatter/darker result (mean=2.5, numerically almost
    identical to eerie_lab's good 2.2 — these two pixel stats alone
    can't tell them apart, a real metric limitation, not a tuning
    problem), and severity~5.0 was an unambiguous crush (mean=0.4).
    First pass raised the floor to 3.3 — turned out still too tight: a
    live eval re-run showed the agent's own later-attempt escalations
    landing at severity 3.36-3.65 (naturally pushing harder when an
    earlier attempt's score didn't improve), all BELOW the empirically-
    confirmed ambiguous point (~3.98) and comfortably below the
    confirmed crush point (~5.0) — meaning real attempts were being
    pre-render-rejected without ever finding out if they'd have
    rendered fine. Raised again to 3.9, directly tied to the measured
    ambiguous point rather than a guess, so only attempts in the
    genuinely-likely-to-crush zone get stopped before paying for a
    render. Revisit if a confirmed-crushed frame ever measures below
    3.9 in practice.

    RECALIBRATED 2026-11-26 (#2): the noir eval produced a genuinely
    good, legible full-B&W frame (saturation=-100) that this formula
    rejected anyway at severity=4.44, with the saturation term alone
    contributing 2.0 of that (abs(-100)/50). Root cause: URP's
    saturation is luma-preserving (lerps toward grayscale, doesn't
    scale luminance), confirmed by this exact case rendering fine —
    full desaturation isn't the same risk class as exposure/contrast/
    vignette, which genuinely do multiply luminance down. Changed to
    only penalize OVER-saturation (positive values, real clipping risk
    from oversaturated channels) and ignore negative values entirely.

    color_adjustments: contrast/50 and max(saturation, 0)/50 (both
    roughly 0-100 in this project's range) plus |post_exposure|
    (roughly -2..2) plus average color_filter deviation from white, all
    additive because each one is a SEPARATE multiplicative pass in the
    real pipeline (see agent.py's RENDER PIPELINE ORDER instructions) —
    stacking them is what compounds, this sum is a proxy for that."""
    ca = snapshot["color_adjustments"]
    v = snapshot["vignette"]
    color_filter_deviation = (
        abs(1 - ca.get("color_filter_r", 1.0))
        + abs(1 - ca.get("color_filter_g", 1.0))
        + abs(1 - ca.get("color_filter_b", 1.0))
    ) / 3
    return (
        abs(ca.get("post_exposure", 0.0))
        + ca.get("contrast", 0.0) / 50
        + max(ca.get("saturation", 0.0), 0.0) / 50
        + v.get("intensity", 0.0) * 1.5
        + color_filter_deviation
    )


def _light_creation_diff(before: dict, after: dict) -> tuple[set[str], set[str]]:
    """Separate from _diff_levers (2026-11-25, Eran's hypothesis,
    confirmed with real data): light count is its own axis, distinct
    from which PARAMETERS of an existing light changed. Returns
    (created_ids, deleted_ids) — found live that across every attempt in
    2 full eval runs, this was ALWAYS (set(), set()): the agent never
    once called create_light, only ever retuned the scene's original 2
    fixtures, exactly the same narrow-habit pattern as the lever gap."""
    before_ids = set(before["lights"])
    after_ids = set(after["lights"])
    return after_ids - before_ids, before_ids - after_ids


def _describe_lever_diff(before: dict, after: dict) -> str:
    """Human-readable numeric diff for console output (2026-11-25, Eran
    asked to actually SEE the diffs between retries, not just category
    names) — real before -> after values per touched light/setting."""
    lines = []
    before_lights = before["lights"]
    after_lights = after["lights"]
    created, deleted = _light_creation_diff(before, after)
    for light_id in created:
        lines.append(f"    + created light {light_id}: {after_lights[light_id]}")
    for light_id in deleted:
        lines.append(f"    - deleted light {light_id}: {before_lights[light_id]}")
    for light_id in set(before_lights) & set(after_lights):
        b, a = before_lights[light_id], after_lights[light_id]
        field_diffs = [f"{k}: {b[k]} -> {a[k]}" for k in b if b[k] != a[k]]
        if field_diffs:
            lines.append(f"    light {light_id}: " + "; ".join(field_diffs))
    for key in ("ambient", "skybox"):
        if before[key] != after[key]:
            lines.append(f"    {key}: {before[key]} -> {after[key]}")
    for key in ("color_adjustments", "vignette", "fog"):
        b, a = before[key], after[key]
        field_diffs = [f"{k}: {b[k]} -> {a[k]}" for k in b if b.get(k) != a.get(k)]
        if field_diffs:
            lines.append(f"    {key}: " + "; ".join(field_diffs))
    before_emissive = before.get("emissive", {})
    after_emissive = after.get("emissive", {})
    for emissive_key in set(before_emissive) & set(after_emissive):
        b, a = before_emissive[emissive_key], after_emissive[emissive_key]
        if b != a:
            instance_id, material_index = emissive_key
            lines.append(f"    emissive {instance_id} (material_index={material_index}): {b} -> {a}")
    return "\n".join(lines) if lines else "    (no scene-state change detected)"


def _build_role_and_state_json(decision: LightingDecision, real_light_state: list[dict]) -> tuple[str, str]:
    """Shared JSON serialization for role assignments + real light state
    (2026-11-27, split out of _serialize_decision) — used both for the
    agent's own attempt_history assistant turn AND for the judge's
    scene_state context, so both sides read the identical ground-truth
    numbers rather than two independently-built descriptions drifting
    apart over time."""
    role_json = json.dumps(
        [
            {"instance_id": a.instance_id, "role": a.role.value, "reasoning": a.reasoning}
            for a in decision.light_role_assignments
        ],
        indent=2,
    )
    state_json = json.dumps(real_light_state, indent=2)
    return role_json, state_json


def _serialize_decision(
    attempt: int,
    decision: LightingDecision,
    attempt_levers: set[str],
    created_lights: set[str],
    deleted_lights: set[str],
    real_light_state: list[dict],
    role_json: str,
    state_json: str,
) -> str:
    """Build the assistant-turn text fed back as real conversation history
    (2026-11-26, Eran's call) — hybrid prose+JSON, not one giant JSON blob:
    reasoning/changes_summary are narrative judgment with nothing
    structural to represent, so they stay plain prose, matching every
    other agent-facing text in this file (get_scene_context() etc). The
    parts that ARE records (role claims, the VERIFIED diff, real light
    state) go in as JSON, where precision matters and paraphrasing would
    lose it. role_assignments is the agent's CLAIM; real_light_state is
    what's actually true (from get_light_properties, not self-report) —
    deliberately placed side by side so a future attempt can see "I called
    light X my KEY" next to "light X's real intensity was Y", closing the
    claim-vs-reality gap the whole light_role_assignments field exists
    to expose. attempt_levers/created_lights/deleted_lights are the
    VERIFIED diff (_diff_levers), never decision.lever_accounting's
    self-report — same principle already applied to the console log.
    role_json/state_json are now built by the caller (_build_role_and_state_json)
    so the judge can be handed the identical blocks, see main.py's judge
    call site."""
    return (
        f"YOUR DECISION (attempt {attempt}):\n"
        f"Atmosphere reasoning: {decision.atmosphere_plan.reasoning}\n\n"
        f"Your role assignments:\n{role_json}\n\n"
        f"Your emissive adjustments: {[a.model_dump() for a in decision.atmosphere_plan.emissive_adjustments] or '(none this attempt)'}\n\n"
        f"VERIFIED changes (real scene diff, not self-report):\n"
        f"levers changed: {sorted(attempt_levers)}\n"
        f"lights created: {sorted(created_lights)}\n"
        f"lights deleted: {sorted(deleted_lights)}\n\n"
        f"Real light state after this attempt (not your claim — ground truth):\n{state_json}"
    )


SCREENSHOTS_DIR = REPO_ROOT / "screenshots"


def _log_result(
    task: str,
    attempts_used: int,
    passed: bool,
    judgement,
    case_name: str | None = None,
    run_timestamp: datetime | None = None,
    guardrail_firings: list[str] | None = None,
) -> None:
    """guardrail_firings (2026-12-02): every guardrail this case fired
    BEFORE reaching this passing/final judge call, if any — a case can
    pass and still have burned attempts on guardrail corrections first;
    visible here so that cost pattern isn't invisible just because the
    case ultimately passed."""
    ts = run_timestamp or datetime.now(timezone.utc)
    entry = {
        "timestamp": ts.isoformat(),
        "case_name": case_name,  # None for ad-hoc main.py calls; set when run via eval.py
        "task": task,
        "attempts_used": attempts_used,
        "passed": passed,
        "mood_match_score": judgement.mood_match_score,
        # 2026-11-27, Eran's call: mood_match_score is now computed from
        # these 4 lighting-only craft axes (judge.py's judge_mood_match),
        # logged individually so a stuck score's cause is visible without
        # re-reading reasoning prose — e.g. a low shadow_structure alone
        # pinpoints the small-practicals-not-a-key failure mode directly.
        "contrast_execution": judgement.contrast_execution,
        "color_story_execution": judgement.color_story_execution,
        "shadow_structure": judgement.shadow_structure,
        "key_light_dominance": judgement.key_light_dominance,
        # Informational only, never scored — see MoodJudgement's docstring.
        "content_ceiling_note": judgement.content_ceiling_note,
        "dominant_color_temp": judgement.dominant_color_temp,
        "contrast_level": judgement.contrast_level,
        "notes": judgement.reasoning,
        "guardrail_history": guardrail_firings or [],
    }
    if guardrail_firings:
        counts = Counter(guardrail_firings)
        print(f"[guardrail summary] this case fired: {dict(counts)} ({len(guardrail_firings)} total across all attempts)")
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _log_guardrail_rejection(
    task: str,
    attempt: int,
    guardrail_name: str,
    details: dict,
    case_name: str | None = None,
    run_timestamp: datetime | None = None,
    all_firings: list[str] | None = None,
) -> None:
    """Separate from _log_result — this is a guardrail catch, not a judge
    score. No MoodJudgement exists here (judge was never called, that's
    the whole point — save the LLM call on a frame with nothing to
    score). guardrail_name/details generalized 2026-11-24 to cover both
    the visibility guardrail (near-black) and the contrast guardrail
    (too flat for a high-contrast mood), same shape, different checks.

    all_firings (2026-12-02): every guardrail this CASE fired, in order,
    not just the one that finally ended it — e.g. ['no_emissive_change',
    'horror_grading_exceeds_post_gi_ceiling'] shows two different
    guardrails bit across the case's attempts, not just the last one.
    Written into the jsonl entry AND printed as a one-line case summary,
    so the pattern ("why does this case only get 1 real judge attempt")
    is visible without re-reading the whole console transcript."""
    ts = run_timestamp or datetime.now(timezone.utc)
    entry = {
        "timestamp": ts.isoformat(),
        "case_name": case_name,
        "task": task,
        "attempts_used": attempt,
        "passed": False,
        "guardrail_rejected": guardrail_name,
        "guardrail_history": all_firings or [guardrail_name],
        **details,
    }
    if all_firings:
        counts = Counter(all_firings)
        print(f"[guardrail summary] this case fired: {dict(counts)} ({len(all_firings)} total across all attempts)")
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _slugify(task: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", task.lower()).strip("_")
    return slug[:40] or "adhoc"


async def run(task: str, case_name: str | None = None, scene_path: str | None = None) -> str:
    if scene_path:
        active = get_active_scene()
        if active.path != scene_path:
            print(f"[scene] active scene '{active.path}' != requested '{scene_path}' — switching")
            open_scene(scene_path)
        else:
            print(f"[scene] already on '{scene_path}'")

    deleted = cleanup_agent_lights()
    if deleted:
        print(f"[cleanup] removed {len(deleted)} light(s) from a previous run: {deleted}")

    baseline = capture_scene_baseline()
    print(f"[baseline] {baseline['status']}")
    restore_scene_baseline()
    print("[scene] restored lights/probes/skybox/post-processing to captured baseline")
    disable_result = disable_baseline_lights()
    print(
        f"[scene] disabled {disable_result['disabled_count']}/{disable_result['total_lights']} original "
        "lights wholesale (2026-11-29, Eran's call: agent builds lighting entirely from scratch now; "
        "re-enabled for free by restore_scene_baseline() at case end via enabled_restore)"
    )
    readiness = ensure_scene_ready()
    print(
        f"[scene] ready: {readiness['light_count']} light(s) ({readiness['lights_fixed']} set to Realtime), "
        f"{readiness['probe_count']} probe(s) ({readiness['probes_fixed']} set to Realtime), "
        f"volume_created={readiness['volume_created']}, baseline_light_created={readiness['baseline_light_created']}, "
        f"tonemapping_added={readiness.get('tonemapping_added')}, tonemapping_mode={readiness.get('tonemapping_mode')}"
    )

    # Deterministic lever-usage tracking (2026-11-25, Eran's call): real
    # scene-state diffs, not the agent's own self-reported lever_accounting
    # — found live that self-reported changes_summary can diverge from
    # reality. prev_lever_snapshot starts as the true restored baseline;
    # levers_touched_this_run accumulates across every attempt and is fed
    # back into the NEXT attempt's prompt so "you've never tried X" is a
    # verified fact, not a guess.
    prev_lever_snapshot = _snapshot_lever_state()
    levers_touched_this_run: set[str] = set()
    # 2026-12-02, Eran's call: every guardrail firing this whole case,
    # final-attempt or not — the ONLY place this was visible before was
    # scattered per-attempt console prints; a guardrail that fires on a
    # non-final attempt (e.g. attempt 2 of 3) never reached
    # mood_test_log.jsonl at all, only the LAST attempt's rejection did.
    # Appended at every guardrail's own print() site below, read back by
    # _log_guardrail_rejection/_log_result at the end for a real per-case
    # summary — not to add a new agent/mechanism, just actual visibility
    # into something that was already happening and already being missed.
    guardrail_firings: list[str] = []
    # 2026-12-02, Eran's call: judge->agent rotation feedback loop. When a
    # judge call recommends lever=ROTATION for a specific light, that
    # light's instance_id goes in here for exactly the NEXT attempt. If
    # that next attempt's REAL aim (verified via check_rotation_aims_at_geometry,
    # not the agent's own claim) still hits the same object as last attempt,
    # a guardrail fires — "you were told to fix rotation, you did not."
    # Direct judge<->agent wiring instead of hoping prose nudges work, same
    # reasoning as every other guardrail added this session.
    key_rotation_fix_pending: set[str] = set()
    last_real_aim_hit: dict[str, str | None] = {}

    # Spatial ground-base (Eran's call, 2026-11-24): create-if-missing,
    # cached per scene — geometry doesn't change between moods or
    # attempts, so this runs the spatial agent AT MOST ONCE per scene,
    # ever. Must happen here (awaited, before any attempt) rather than
    # lazily inside get_scene_context(), which is sync and called fresh
    # every attempt — see spatial_agent.py's module docstring.
    active_scene_path = get_active_scene().path
    spatial_cache_hit = load_cached_spatial_breakdown(active_scene_path) is not None
    spatial_breakdown = await ensure_spatial_breakdown(active_scene_path)
    print(
        f"[spatial] {'cache hit' if spatial_cache_hit else 'computed fresh'} — "
        f"{len(spatial_breakdown.anchors)} anchor(s)"
    )

    # Screenshot pair for visual before/after comparison — root-level
    # screenshots/<case>/ so they're easy to find outside the Python
    # package (Eran's call: root repo folder, not buried under agent/src).
    # Named by case_name when run through eval.py; ad-hoc main.py calls
    # fall back to a slug of the task text so they still get a folder.
    #
    # Each run gets its OWN timestamped subfolder (decided live with
    # Eran, 2026-11-23) — a plain overwrite was silently destroying
    # history (couldn't see run N's screenshots once run N+1 happened to
    # the same case). The timestamp is generated ONCE here and reused for
    # both the folder name and the mood_test_log.jsonl entry — same
    # value in both places means a screenshot folder can always be
    # matched back to its exact log row with no extra bookkeeping field.
    # Windows forbids ':' in filenames, so this uses a sanitized format,
    # not a raw ISO string.
    run_started_at = datetime.now(timezone.utc)
    timestamp_slug = run_started_at.strftime("%Y%m%dT%H%M%SZ")
    case_dir = SCREENSHOTS_DIR / (case_name or _slugify(task))
    shot_dir = case_dir / timestamp_slug
    shot_dir.mkdir(parents=True, exist_ok=True)
    latest_dir = case_dir / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)

    baseline_shot = capture_game_view(output_path=str(shot_dir / "baseline.png"))
    shutil.copyfile(baseline_shot.path, latest_dir / "baseline.png")
    print(f"[screenshot] baseline saved: {baseline_shot.path} (+ latest/)")

    feedback = ""  # guardrail/judge message from THIS iteration, turned into a history turn before the next loop pass
    attempt_history: list[dict] = []  # REAL conversation turns (role/content), not a flattened string recap — alternates assistant (own decision) / user (feedback)
    scores_this_run: list[int] = []  # real judge scores only, for the stall-detection nudge below — guardrail-only rejections never reach the judge so don't count here
    # 2026-11-29, Eran's call (found live, first horror run after the archetype split): the
    # position/rotation hard-requirement below fired on an attempt that correctly, minimally did
    # EXACTLY what the prior attempt's range guardrail asked for (narrow falloff_range, nothing
    # else) — punishing the agent for following specific guardrail feedback precisely. Waives the
    # position/rotation requirement for exactly ONE following attempt when the previous attempt was
    # rejected specifically for a range problem (either the floor or HORROR's new ceiling) AND this
    # attempt's only real verified change is that same falloff_range lever.
    range_only_fix_expected = False

    with trace(
        workflow_name="mood_lighting_agent",
        group_id=case_name,  # links repeated runs of the SAME case together in the dashboard
        metadata={"task": task, "case_name": case_name or "adhoc"},
    ) as t:
        print(f"[trace] https://platform.openai.com/traces/trace?trace_id={t.trace_id}")
        for attempt in range(1, MAX_ATTEMPTS + 1):
            # NOTE (2026-11-29): the spatial breakdown does NOT need to be
            # appended here — get_scene_context() (agent.py) already
            # includes it via load_cached_spatial_breakdown(), reading the
            # same cache file ensure_spatial_breakdown() populates below.
            # An earlier version of this line duplicated it, adding the
            # full spatial-breakdown text to the prompt TWICE every
            # attempt — found live while investigating the 20-min/attempt
            # slowdown. Still explained to the agent (via instructions in
            # agent.py) to cross-reference spatial anchors against the
            # real screenshot, not place lights at a suggested point blindly.
            prompt_text = f"Current scene objects:\n{get_scene_context()}\n\nTask: {task}"
            if attempt == 1:
                prompt_text += (
                    "\n\nFIRST ATTEMPT STRATEGY (Eran's call, 2026-11-25): if this mood calls for "
                    "real drama/high contrast, don't start timid. Push your key light's intensity "
                    "to a deliberately exaggerated, borderline-too-bright peak on this first attempt "
                    "— overshoot on purpose. Pulling back down from too-bright, with real guardrail/"
                    "judge feedback telling you exactly how far, is a far easier search than guessing "
                    "how far to push up from too-dim, which is the failure pattern seen repeatedly "
                    "when attempts started conservative and either stayed timid or overcorrected into "
                    "near-black much later. This does not apply to soft/diffuse moods where a gentle "
                    "intensity genuinely is the right choice. HORROR (2026-11-29, corrected — an "
                    "earlier version of this note wrongly exempted horror as 'moderate, not maximal'; "
                    "real pixel evidence showed that was backwards) is NOT exempt from this — push "
                    "the key hard here too, a small contained pool needs real punch where it lands, "
                    "not a discount.\n\n"
                    "CONCRETE NUMBER, not a vague 'bigger' (2026-11-29, a real failure caught live: "
                    "the agent picked key intensity 0.9 against a scene whose existing lights sit "
                    "mostly at 0.1-0.5 — barely above baseline, nowhere near 'exaggerated', and the "
                    "key never read as dominant across 3 attempts as a direct result). For "
                    "RESTRAINED/THREAT and HORROR moods specifically: your key's "
                    "intensity should start at AT LEAST 3-5x the brightest EXISTING light currently "
                    "in the scene (check the real values in the scene context above), not a modest "
                    "bump from whatever that light already was."
                )
            if len(scores_this_run) >= 2 and scores_this_run[-1] <= scores_this_run[-2]:
                prompt_text += (
                    "\n\nNOTE: your score did NOT improve (or got worse) on the last "
                    "attempt despite the change you made. Pushing the same lever "
                    "harder is not working \u2014 try a DIFFERENT lever this time (e.g. if "
                    "you've been adding/intensifying lights, try color grading/vignette/"
                    "fog instead, or vice versa; or change composition \u2014 fewer, more "
                    "deliberate color choices instead of more lights)."
                )
            if levers_touched_this_run:
                never_touched = sorted({lv.value for lv in Lever} - levers_touched_this_run)
                prompt_text += (
                    f"\n\nVERIFIED lever usage so far this run (from real scene-state diffs, "
                    f"NOT self-report — your own lever_accounting has been caught diverging from "
                    f"reality before): touched = {sorted(levers_touched_this_run)}."
                )
                if never_touched:
                    prompt_text += (
                        f" NEVER touched this run = {never_touched}. If your score hasn't been "
                        "clearly improving, strongly consider one of these — a lever you haven't "
                        "tried yet is a real, unused option, not evidence it wouldn't help."
                    )

            # Capture the CURRENT live state as a visual starting point —
            # same input_image pattern already proven in judge.py. Numeric
            # transforms alone are a weak signal for spatial/mood
            # reasoning (the original v0 tool list's own rationale for
            # capture_viewport, never wired to this agent until now, only
            # to the judge). Re-captured every attempt, same reasoning as
            # get_scene_context() re-reading fresh each time.
            capture = capture_game_view()
            image_url = image_to_data_url(capture.path)
            current_turn = {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt_text},
                    {"type": "input_image", "image_url": image_url},
                ],
            }
            # attempt_history carries real prior turns (2026-11-26, Eran's
            # call) — the agent's own serialized decision + the feedback
            # that followed it, alternating, instead of a flattened recap
            # string rebuilt from scratch each time.
            prompt = attempt_history + [current_turn]

            result = await Runner.run(agent, prompt)
            decision: LightingDecision = result.final_output

            # Debug visibility: print what the agent actually did to every
            # LIGHT this attempt, BEFORE any guardrail can skip the rest of
            # the loop — previously this only printed after a guardrail
            # pass, so a rejected attempt's actual light values were
            # invisible in the logs, impossible to tell "did it even try
            # to dim the other lights" from "it tried and still failed."
            print(
                f"[attempt {attempt}/{MAX_ATTEMPTS}] agent archetype="
                f"{decision.mood_breakdown.strategy_archetype.value} "
                f"genre={decision.mood_breakdown.genre} "
                f"requires_high_contrast={decision.mood_breakdown.requires_high_contrast} "
                f"atmosphere_reasoning={decision.atmosphere_plan.reasoning[:120]!r}"
            )
            for assignment in decision.light_role_assignments:
                print(f"  [role] {assignment.instance_id}: {assignment.role.value} — {assignment.reasoning}")
            ca = decision.camera_awareness
            print(
                f"  [camera_awareness] focus_distance_considered={ca.focus_distance_considered} "
                f"lights_placed_outside_frustum={ca.lights_placed_outside_frustum} "
                f"reasoning={ca.reasoning[:160]!r}"
            )

            # 2026-11-29, Eran's call: scene originals are disabled
            # wholesale once per case now (disable_baseline_lights(),
            # called in setup, before attempt 1) — the old per-attempt
            # UNUSED-enforcement here was superseded by that, AND was one
            # of the two redundant per-light get_light_properties() loops
            # (77 Unity CLI round-trips, ~1.5s each) found live as the
            # dominant cost behind 20-min/attempt runs. UNUSED is now
            # scoped to the agent's OWN lights only (LightRoleAssignment's
            # docstring enforces this), so this loop only ever touches a
            # handful of lights, not 77.
            scene_transforms_this_attempt = list_scene_transforms()
            agent_light_ids_this_scene = {
                o.instance_id for o in scene_transforms_this_attempt
                if o.is_light and o.name.startswith(AGENT_LIGHT_PREFIX)
            }
            unused_ids_raw = [a.instance_id for a in decision.light_role_assignments if a.role == LightRole.UNUSED]
            unused_ids = [i for i in unused_ids_raw if i in agent_light_ids_this_scene]
            skipped_non_agent_light = set(unused_ids_raw) - agent_light_ids_this_scene
            if skipped_non_agent_light:
                # Benign skip: the model named a role for something that
                # isn't (or no longer is) one of its own lights — a
                # non-light container, or a baseline light it shouldn't
                # be assigning roles to in the first place per the new
                # scoped instructions.
                print(f"  [skipped non-agent-light UNUSED assignment(s)] {skipped_non_agent_light}")
            if unused_ids:
                for instance_id in unused_ids:
                    set_light_properties(target=instance_id, enabled=False)
                print(f"  [disabled unused] {unused_ids}")

            # Only read real state for the agent's OWN lights — this is
            # the other half of the N+1 fix: was iterating all 77
            # baseline lights + any agent lights every attempt before.
            real_light_state = []
            for o in scene_transforms_this_attempt:
                if o.is_light and o.instance_id in agent_light_ids_this_scene:
                    lp = get_light_properties(o.instance_id)
                    print(
                        f"  [light] {o.name}: light_type={lp.light_type} intensity={lp.intensity} range={lp.range} "
                        f"shadow_type={lp.shadow_type} shadow_strength={lp.shadow_strength} "
                        f"color=({lp.color_r:.2f},{lp.color_g:.2f},{lp.color_b:.2f}) bounce_intensity={lp.bounce_intensity}"
                    )
                    real_light_state.append(
                        {
                            "instance_id": o.instance_id,
                            "name": o.name,
                            "intensity": lp.intensity,
                            "range": lp.range,
                            "shadow_type": lp.shadow_type,
                            "shadow_strength": lp.shadow_strength,
                            "color": [round(lp.color_r or 0.0, 2), round(lp.color_g or 0.0, 2), round(lp.color_b or 0.0, 2)],
                            "bounce_intensity": lp.bounce_intensity,
                        }
                    )

            # Diagnostic only, no guardrail yet (2026-11-27) — compare the
            # agent's own committed target_key_fill_ratio against the REAL
            # intensity ratio of whatever it tagged KEY/FILL this attempt.
            # Observe real usage first before deciding whether this is
            # ever worth enforcing, same caution already applied to
            # LightRole's no-cap-yet decision.
            key_intensities = [
                s["intensity"] for s in real_light_state
                for a in decision.light_role_assignments
                if a.instance_id == s["instance_id"] and a.role == LightRole.KEY and s["intensity"]
            ]
            fill_intensities = [
                s["intensity"] for s in real_light_state
                for a in decision.light_role_assignments
                if a.instance_id == s["instance_id"] and a.role == LightRole.FILL and s["intensity"]
            ]
            if key_intensities and fill_intensities:
                real_ratio = max(key_intensities) / max(min(fill_intensities), 1e-6)
                print(
                    f"  [ratio] target_key_fill_ratio={decision.mood_breakdown.target_key_fill_ratio:.1f} "
                    f"real={real_ratio:.1f} (key={max(key_intensities):.2f}, fill={min(fill_intensities):.2f})"
                )
            elif key_intensities:
                print(
                    f"  [ratio] target_key_fill_ratio={decision.mood_breakdown.target_key_fill_ratio:.1f} "
                    "real=n/a (no FILL light tagged this attempt)"
                )

            # Matching diagnostic for the relocated per-KEY-light
            # shadow_strength field (2026-11-28, moved onto
            # LightRoleAssignment 2026-11-29) — same observe-before-
            # enforcing caution as the ratio diagnostic above. Compares
            # each KEY light's committed target against its real value.
            key_shadow_pairs = [
                (a.shadow_strength, s["shadow_strength"])
                for s in real_light_state
                for a in decision.light_role_assignments
                if a.instance_id == s["instance_id"] and a.role == LightRole.KEY
                and a.shadow_strength is not None and s.get("shadow_strength") is not None
            ]
            for target, real in key_shadow_pairs:
                print(f"  [shadow] target_shadow_strength={target:.2f} real_key_shadow_strength={real:.2f}")

            # Same target-vs-real cross-check for the new 2026-12-02 KEY-only
            # target_effective_brightness field, same pattern as shadow above.
            key_brightness_pairs = [
                (a.target_effective_brightness, s["intensity"] * max(s["color"]) * max(s["bounce_intensity"] or 1.0, 1.0))
                for s in real_light_state
                for a in decision.light_role_assignments
                if a.instance_id == s["instance_id"] and a.role == LightRole.KEY
                and a.target_effective_brightness is not None and s.get("intensity") is not None
            ]
            for target, real in key_brightness_pairs:
                print(f"  [brightness] target_effective_brightness={target:.2f} real_effective_brightness={real:.2f}")

            # Same target-vs-real cross-check for the new 2026-12-02 aim_at_instance_id
            # field — reuses check_rotation_aims_at_geometry (the same raycast the
            # create_light guardrail already uses) against the light's REAL current
            # position+rotation, so this asks "what does the light actually hit right
            # now", not a geometric angle-difference comparison.
            transforms_by_id = {o.instance_id: o for o in scene_transforms_this_attempt}
            rotation_fix_violations = []
            for a in decision.light_role_assignments:
                if a.role == LightRole.KEY and a.aim_at_instance_id:
                    light_t = transforms_by_id.get(a.instance_id)
                    target_t = transforms_by_id.get(a.aim_at_instance_id)
                    if light_t is None:
                        continue
                    claimed_name = target_t.name if target_t is not None else f"(unknown id {a.aim_at_instance_id})"
                    aim_check = check_rotation_aims_at_geometry(
                        (light_t.pos_x, light_t.pos_y, light_t.pos_z),
                        (light_t.rot_x, light_t.rot_y, light_t.rot_z),
                        self_id=a.instance_id,
                    )
                    real_hit = aim_check.hit_name if aim_check.hit else None
                    verdict = "MATCH" if aim_check.hit and target_t is not None and aim_check.hit_name == target_t.name else "MISMATCH"
                    print(f"  [aim] claimed_target={claimed_name} real_hit={real_hit or '(nothing)'} {verdict}")
                    if (
                        a.instance_id in key_rotation_fix_pending
                        and real_hit is not None
                        and real_hit == last_real_aim_hit.get(a.instance_id)
                    ):
                        rotation_fix_violations.append((a.instance_id, real_hit))
                    last_real_aim_hit[a.instance_id] = real_hit

            if rotation_fix_violations:
                print(
                    f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} judge explicitly asked for a rotation "
                    f"fix last attempt, but this light still really aims at the SAME object as before "
                    f"({rotation_fix_violations}) — rejected before judge call"
                )
                guardrail_firings.append("rotation_fix_not_applied")
                feedback = (
                    f"The judge's last recommendation asked you to fix this light's rotation/aim: "
                    f"{[v[0] for v in rotation_fix_violations]}. Verified from REAL scene state (not your "
                    f"own claim): this light's rotation STILL actually hits the exact same object as last "
                    f"attempt ({rotation_fix_violations}) — whatever aim_at_instance_id you stated, the "
                    "real rotation never changed. Call aim_light_at with a genuinely DIFFERENT target "
                    "object (or set_object_transform with a real new rotation), then confirm your "
                    "aim_at_instance_id matches that new real target."
                )
                attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                if attempt == MAX_ATTEMPTS:
                    _log_guardrail_rejection(
                        task, attempt, "rotation_fix_not_applied", {"violations": rotation_fix_violations}, case_name, run_started_at,
                        all_firings=guardrail_firings,
                    )
                    result_shot = capture_game_view(output_path=str(shot_dir / "result.png"))
                    shutil.copyfile(result_shot.path, latest_dir / "result.png")
                    print(f"[screenshot] result saved: {result_shot.path} (+ latest/)")
                    return (
                        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: rotation fix "
                        f"the judge asked for was never actually applied ({rotation_fix_violations})."
                    )
                continue  # skip the judge entirely, retry without burning that call

            # Deterministic lever-usage diff, same scene-reads as above —
            # independent of decision.lever_accounting's self-report.
            new_lever_snapshot = _snapshot_lever_state()
            attempt_levers = _diff_levers(prev_lever_snapshot, new_lever_snapshot)
            created_lights, deleted_lights = _light_creation_diff(prev_lever_snapshot, new_lever_snapshot)
            print(f"  [diff]\n{_describe_lever_diff(prev_lever_snapshot, new_lever_snapshot)}")
            levers_touched_this_run |= attempt_levers
            prev_lever_snapshot = new_lever_snapshot
            self_reported = {lu.lever.value for lu in decision.lever_accounting if lu.changed}
            mismatch = self_reported ^ attempt_levers
            print(
                f"  [levers] verified_changed={sorted(attempt_levers)} "
                f"self_reported_changed={sorted(self_reported)}"
                + (f" MISMATCH={sorted(mismatch)}" if mismatch else "")
            )

            # Cross-check judge_feedback_acknowledgments against the SAME
            # verified diff (2026-11-27, Eran's call) — the forcing
            # function only proves the agent engaged with the judge's
            # recommendations if addressed=True claims are checked against
            # reality, same principle as lever_accounting's MISMATCH check
            # above, not trusted on self-report alone.
            for ack in decision.judge_feedback_acknowledgments:
                lever_label = ack.lever.value if ack.lever is not None else f"role->{ack.suggested_role.value if ack.suggested_role else '?'}"
                real_lever_touched = ack.lever is not None and ack.lever.value in attempt_levers
                flag = ""
                if ack.addressed and ack.lever is not None and not real_lever_touched:
                    flag = " MISMATCH (claimed addressed, lever not actually touched)"
                print(f"  [ack] {ack.light_id or 'scene-wide'}: {lever_label} | addressed={ack.addressed} | {ack.note}{flag}")

            # Real conversation turn, not a flattened recap (2026-11-26,
            # Eran's call) — this attempt's actual decision goes into
            # attempt_history as an assistant turn; the feedback that
            # follows (guardrail or judge) becomes the paired user turn
            # below, at whichever branch this attempt falls into.
            # Build once, store for both this attempt's assistant turn
            # AND (if it reaches the judge) the judge's scene_state —
            # see _build_role_and_state_json's docstring.
            role_json, state_json = _build_role_and_state_json(decision, real_light_state)
            attempt_history.append(
                {
                    "role": "assistant",
                    "content": _serialize_decision(
                        attempt, decision, attempt_levers, created_lights, deleted_lights,
                        real_light_state, role_json, state_json,
                    ),
                }
            )

            # Pre-render grading-severity guardrail (2026-11-25, Eran's
            # call) — pure arithmetic on the values just diffed above, no
            # render/screenshot cost at all, catches a likely crush
            # before paying for ANY image capture or judge call. Direct
            # response to a live finding: compounding post-processing
            # (not undershooting lights) was what actually crushed
            # several attempts to full black this session.
            severity = _grading_severity(new_lever_snapshot)
            print(f"  [grading] severity={severity:.2f} (floor={GRADING_SEVERITY_FLOOR})")
            if severity >= GRADING_SEVERITY_FLOOR:
                print(
                    f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} grading severity "
                    f"{severity:.2f} >= floor {GRADING_SEVERITY_FLOOR} — rejected before "
                    "any render/judge call"
                )
                guardrail_firings.append("grading_severity")
                feedback = (
                    f"Your last attempt's combined post-processing (post_exposure, contrast, "
                    f"saturation, color_filter, vignette) scored a severity of {severity:.2f} on a "
                    f"scale where this scene has been measured to crush to near-total-black once "
                    f"combined severity passes roughly this range — even though no single value was "
                    "individually extreme. These stack MULTIPLICATIVELY (each stage transforms the "
                    "previous stage's already-darkened output), not additively. Pull back grading "
                    "significantly — if you need more drama, get it from light placement/intensity "
                    "instead, grading should be a light-touch finishing pass, not the primary "
                    "dramatic mechanism."
                )
                attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                if attempt == MAX_ATTEMPTS:
                    _log_guardrail_rejection(
                        task, attempt, "grading_severity", {"severity": severity}, case_name, run_started_at,
                        all_firings=guardrail_firings,
                    )
                    result_shot = capture_game_view(output_path=str(shot_dir / "result.png"))
                    shutil.copyfile(result_shot.path, latest_dir / "result.png")
                    print(f"[screenshot] result saved: {result_shot.path} (+ latest/)")
                    return (
                        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                        f"grading severity {severity:.2f} too high (likely crush)."
                    )
                continue  # skip render/judge entirely, retry without burning either cost

            # Hard guardrail (2026-11-25, Eran's explicit call: "its a
            # must", not a stronger-worded prompt) — require a REAL
            # transform change every attempt, verified from the diff
            # above, not the agent's own say-so. Direct response to a
            # 5-attempt diagnostic that found the agent never once
            # touched position/rotation on its own, no matter how many
            # times prose told it to try something different.
            #
            # 2026-11-29, Eran's call: exempt exactly ONE attempt when it's
            # the direct, correct, minimal response to a range-only
            # guardrail rejection from the attempt before it (see
            # range_only_fix_expected above) — e.g. HORROR's new range
            # ceiling genuinely only asks for a smaller range, not a move.
            # Found live: a correct attempt-3 that narrowed falloff_range
            # exactly as told got wrongly bounced here before ever reaching
            # this exemption.
            this_attempt_is_range_only_fix = range_only_fix_expected and "falloff_range" in attempt_levers
            range_only_fix_expected = False  # one-shot: never carries past this check
            # 2026-12-02, Eran's call: fixed to match the already-proven
            # cumulative pattern (same fix bounce_intensity's sibling
            # guardrail got on 2026-11-30) — checks levers_touched_this_run
            # (accumulated across the WHOLE case, see its own comment near
            # declaration) instead of this attempt's own diff. The old
            # per-attempt version wrongly rejected a correct attempt 3 that
            # had already moved a light earlier in the case and correctly
            # left position/rotation alone to fix something else this time.
            if "position" not in levers_touched_this_run and "rotation" not in levers_touched_this_run and not this_attempt_is_range_only_fix:
                print(
                    f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} no light's position or rotation has "
                    "EVER been changed this case — rejected before judge call"
                )
                guardrail_firings.append("no_transform_change")
                feedback = (
                    "No light's position or rotation has EVER been changed across this whole case so far "
                    "(verified from real scene state, not your own report) — this is now a hard "
                    "requirement, not optional. You MUST change at least one light's position or rotation "
                    "at some point in this case (it does not have to be THIS specific attempt, if an "
                    "earlier attempt already did it you're covered — but none has yet). If the existing "
                    "fixtures' positions genuinely can't serve this mood, create_light/create_light_near a "
                    "NEW light exactly where the mood needs one instead of only retuning what's already there."
                )
                attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                if attempt == MAX_ATTEMPTS:
                    _log_guardrail_rejection(
                        task, attempt, "no_transform_change", {}, case_name, run_started_at,
                        all_firings=guardrail_firings,
                    )
                    result_shot = capture_game_view(output_path=str(shot_dir / "result.png"))
                    shutil.copyfile(result_shot.path, latest_dir / "result.png")
                    print(f"[screenshot] result saved: {result_shot.path} (+ latest/)")
                    return (
                        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                        "no light position/rotation was ever changed."
                    )
                continue  # skip the judge entirely, retry without burning that call

            # Hard guardrail (2026-11-30, Eran's explicit call: "force it by
            # adding as a real lever") — mirrors no_transform_change above
            # exactly, same proven mechanism, same reason it's needed: found
            # live that across a full 3-attempt horror run, the agent never
            # once called set_emissive_properties despite EMISSIVE existing
            # in the Lever enum and full prose guidance in the instructions
            # — the enum entry alone, with no hard check behind it, changed
            # nothing (score plateaued 5->5->6 purely on light retuning,
            # exactly the "same 1-2 levers harder" pattern the Lever enum
            # was originally built to break). Gated on real candidates
            # actually existing in THIS scene (list_emissive_materials(),
            # not the cached/deduped spatial breakdown, so it can't be
            # fooled by a stale empty cache) — a scene with zero emissive
            # material would make this an impossible, not a safety, check.
            # 2026-12-02, Eran's call: fixed to match the already-proven
            # cumulative pattern (same fix no_transform_change got above,
            # same pattern bounce_intensity's sibling guardrail got on
            # 2026-11-30) — checks levers_touched_this_run (accumulated
            # across the WHOLE case) instead of this attempt's own diff.
            # Real data confirmed the bug: 8 of 8 eval runs fired this
            # guardrail on attempt 1 every single time, because it demanded
            # the emissive lever be touched EVERY attempt forever, even
            # after it was already correctly set once.
            emissive_candidates_exist = len(list_emissive_materials()) > 0
            if emissive_candidates_exist and "emissive" not in levers_touched_this_run:
                print(
                    f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} no emissive material has EVER "
                    "been changed this case — rejected before judge call"
                )
                guardrail_firings.append("no_emissive_change")
                feedback = (
                    "No object's emissive material has EVER been touched across this whole case so far "
                    "(verified from real scene state, not your own report) — this scene has real emissive "
                    "candidates available (see SCENE EMISSIVE OBJECTS in your context) and EMISSIVE is now "
                    "a hard requirement, not optional. You MUST call set_emissive_properties on at least "
                    "one real candidate at some point in this case (it does not have to be THIS specific "
                    "attempt, if an earlier attempt already did it you're covered — but none has yet). "
                    "Cross-reference the candidate list against what you actually see glowing in your own "
                    "camera screenshot to pick a sensible target — you do not have to make it dramatic, but "
                    "you do have to genuinely use the tool."
                )
                attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                if attempt == MAX_ATTEMPTS:
                    _log_guardrail_rejection(
                        task, attempt, "no_emissive_change", {}, case_name, run_started_at,
                        all_firings=guardrail_firings,
                    )
                    result_shot = capture_game_view(output_path=str(shot_dir / "result.png"))
                    shutil.copyfile(result_shot.path, latest_dir / "result.png")
                    print(f"[screenshot] result saved: {result_shot.path} (+ latest/)")
                    return (
                        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                        "no emissive material was ever touched despite real candidates existing."
                    )
                continue  # skip the judge entirely, retry without burning that call

            # Hard guardrail (2026-11-30, Eran's explicit call: "force him to
            # use it so we can play with contrast... using the indirect
            # multiplier to bring more light slightly to the area") — same
            # proven mechanism as no_emissive_change above. Confirmed live
            # this was needed, not speculative: a real eval run had
            # agent.py's own HORROR instructions telling the agent to target
            # bounce_intensity 8-15x for this GI-lit scene, but the agent
            # never touched it once across 3 attempts, pushing direct
            # intensity instead (turned out tools.py's guardrail was
            # silently rejecting anything over 5 — fixed above, but a stale
            # tool ceiling isn't the only risk, prose alone has already
            # failed to move this lever once in practice, hence a hard
            # check, not just the ceiling fix). Scoped to scenes with a
            # real, enabled SCGI Volume Override (scene_has_active_scgi())
            # so this can't fire on a scene like the outdoor Forest scene
            # (golden_hour) where bounce_intensity has no GI to multiply —
            # checked live per agentic-guardrail-engineering's collision
            # rule before adding this.
            #
            # 2026-11-30, SAME SESSION, caught live on the very first real
            # run of this guardrail (exact same false-rejection shape this
            # project already documented for no_transform_change): checking
            # attempt_levers (this attempt's OWN diff) requires the lever to
            # change EVERY single attempt forever, even after it's already
            # been set correctly — a run that set bounce_intensity=11 then
            # 12.5, then correctly left it alone on attempt 3 to fix
            # position/rotation instead, got wrongly rejected. Fixed to
            # check CURRENT REAL STATE on the real KEY light(s) instead of
            # the latest diff: has bounce_intensity actually been pushed
            # meaningfully above Unity's inert default (1.0), at any point,
            # not "did it change again just now."
            key_bounce_intensities = [
                s.get("bounce_intensity") for s in real_light_state
                for a in decision.light_role_assignments
                if a.instance_id == s["instance_id"] and a.role == LightRole.KEY
            ]
            key_bounce_intensity_used = any(
                bi is not None and bi > 3.0 for bi in key_bounce_intensities
            )
            if scene_has_active_scgi() and not key_bounce_intensity_used:
                print(
                    f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} no real KEY light has a meaningful "
                    f"bounce_intensity on a GI-enabled scene (current KEY bounce_intensity(s)="
                    f"{key_bounce_intensities or 'none'}) — rejected before judge call"
                )
                guardrail_firings.append("no_bounce_intensity_change")
                feedback = (
                    "Your KEY light's real bounce_intensity (verified from real scene state, not your "
                    "own report) is still at or near Unity's inert default — this scene has real-time "
                    "Surface Cache GI active, and a meaningful bounce_intensity on your KEY is now a "
                    "hard requirement here, not optional. With GI live, bounce_intensity is the KEY's "
                    "real dominance lever, not direct intensity — see your instructions' INTENSITY VS "
                    "BOUNCE_INTENSITY guidance (direct ~1.0-2.5, bounce_intensity ~5-8x as a starting "
                    "point per real settled A/B testing on this scene, not a hard target). You MUST call "
                    "set_light_properties with a real bounce_intensity change on your KEY light."
                )
                attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                if attempt == MAX_ATTEMPTS:
                    _log_guardrail_rejection(
                        task, attempt, "no_bounce_intensity_change", {"key_bounce_intensities": key_bounce_intensities}, case_name, run_started_at,
                        all_firings=guardrail_firings,
                    )
                    result_shot = capture_game_view(output_path=str(shot_dir / "result.png"))
                    shutil.copyfile(result_shot.path, latest_dir / "result.png")
                    print(f"[screenshot] result saved: {result_shot.path} (+ latest/)")
                    return (
                        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                        "no KEY light ever had a meaningful bounce_intensity on a GI-enabled scene."
                    )
                continue  # skip the judge entirely, retry without burning that call


            # 2026-11-29, Eran's call: a completely unlit scene (zero real KEY light) could
            # previously sail straight to the judge — the range guardrail above only runs
            # `if key_assignments:`, so claiming NO key at all skipped it entirely. Cheap, early,
            # no screenshot needed: at least one role=KEY assignment must resolve to a REAL light
            # that actually exists this attempt (verified against real_light_state, not self-report)
            # for EVERY archetype, not just high-contrast ones -- even SOFT_AMBIENT's own
            # instructions say "a real, gentle key still needs to carve a focal brightness zone".
            # Also serves as a second, more specific backstop for the placeholder-instance_id bug
            # (agent describes a plan without ever calling create_light) now that
            # tool_choice="required" should mostly prevent it at the source.
            real_light_ids_this_attempt = {s["instance_id"] for s in real_light_state}
            has_real_key = any(
                a.role == LightRole.KEY and a.instance_id in real_light_ids_this_attempt
                for a in decision.light_role_assignments
            )
            if not has_real_key:
                claimed_key_ids = [a.instance_id for a in decision.light_role_assignments if a.role == LightRole.KEY]
                print(
                    f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} no real KEY light exists "
                    f"(claimed KEY id(s)={claimed_key_ids or 'none'}, none resolve to a real light "
                    "this attempt) — skipping judge call"
                )
                guardrail_firings.append("no_real_key_light")
                feedback = (
                    f"You claimed KEY role(s) for {claimed_key_ids or 'nothing'}, but none of those "
                    "resolve to a REAL light that actually exists in the scene right now (verified "
                    "from real state, not your own report) — either you never called create_light/"
                    "create_light_near this attempt, or you referenced an id that doesn't exist. Every "
                    "mood needs at least one real KEY light carving a real focal brightness zone, even "
                    "low-contrast moods. Call create_light/create_light_near FIRST, use the REAL id it "
                    "returns in light_role_assignments, never invent a placeholder id."
                )
                attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                if attempt == MAX_ATTEMPTS:
                    _log_guardrail_rejection(
                        task, attempt, "no_real_key_light", {"claimed_key_ids": claimed_key_ids}, case_name, run_started_at,
                        all_firings=guardrail_firings,
                    )
                    result_shot = capture_game_view(output_path=str(shot_dir / "result.png"))
                    shutil.copyfile(result_shot.path, latest_dir / "result.png")
                    print(f"[screenshot] result saved: {result_shot.path} (+ latest/)")
                    return (
                        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                        f"no real KEY light exists (claimed {claimed_key_ids or 'none'})."
                    )
                continue  # skip the judge entirely, retry without burning that call

            # Guardrail: check the ACTUAL rendered pixels before paying
            # for the judge LLM call. Found live that per-field clamps
            # can't catch this — a compound stack of individually
            # "reasonable" changes (exposure+vignette+fog+lights) can
            # still render to near-black. Code decides this, not an LLM,
            # same split as everywhere else in this project.
            post_attempt_capture = capture_game_view()
            visibility = check_frame_visibility(post_attempt_capture.path)
            if not visibility.visible:
                print(
                    f"[guardrail] frame unreadable after attempt {attempt}/{MAX_ATTEMPTS} "
                    f"(mean_brightness={visibility.mean_brightness}/255, "
                    f"pct_near_black={visibility.pct_near_black}%) — skipping judge call"
                )
                guardrail_firings.append("visibility")
                feedback = (
                    f"Your last change made the scene nearly completely black/unreadable "
                    f"(mean brightness {visibility.mean_brightness}/255, "
                    f"{visibility.pct_near_black}% of pixels near-black). This is NOT a valid "
                    "interpretation of any mood — the scene's content must still be visible. "
                    "Pull back exposure/vignette/fog/light intensity until content is visible "
                    "again, then re-apply the mood more moderately — commit to the mood through "
                    "color/contrast/shadow shape, not by erasing the image."
                )
                attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                if attempt == MAX_ATTEMPTS:
                    _log_guardrail_rejection(
                        task, attempt, "visibility",
                        {"mean_brightness": visibility.mean_brightness, "pct_near_black": visibility.pct_near_black},
                        case_name, run_started_at,
                        all_firings=guardrail_firings,
                    )
                    # Save the EXACT frame the guardrail just scored (not a
                    # fresh re-capture — 2026-11-25 fix, see judge.py docstring).
                    shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                    shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                    print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                    return (
                        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected by "
                        f"the visibility guardrail (frame unreadable: "
                        f"mean_brightness={visibility.mean_brightness}/255)."
                    )
                continue  # skip the judge entirely, retry without burning that call

            # Second deterministic guardrail, the OPPOSITE failure mode:
            # a frame that's visible (not near-black) but still flat/
            # uniform, no real brightness spread between a lit zone and a
            # dark zone. Only meaningful for moods that actually call for
            # high contrast — gated on the agent's own requires_high_contrast,
            # never applied to soft_ambient/low-contrast moods where flat
            # IS the correct result. Calibrated against real reference
            # images, see check_frame_contrast()'s docstring.
            if decision.mood_breakdown.requires_high_contrast:
                contrast = check_frame_contrast(post_attempt_capture.path)
                if not contrast.has_real_contrast:
                    spread_ok = contrast.spread >= CONTRAST_SPREAD_FLOOR
                    p10_ok = contrast.p10 <= P10_CEILING
                    print(
                        f"[guardrail] frame failed contrast check after attempt "
                        f"{attempt}/{MAX_ATTEMPTS} (p10={contrast.p10}, p90={contrast.p90}, "
                        f"spread={contrast.spread}, spread_floor={CONTRAST_SPREAD_FLOOR}, "
                        f"p10_ceiling={P10_CEILING}) — skipping judge call"
                    )
                    guardrail_firings.append("contrast")
                    if not spread_ok:
                        feedback = (
                            f"Your last change produced a frame with brightness spread={contrast.spread} "
                            f"(p10={contrast.p10}, p90={contrast.p90}/255) — too flat for a high-contrast "
                            f"mood, which needs at least {CONTRAST_SPREAD_FLOOR} spread between its darkest "
                            "and brightest zones. This usually means no single light is genuinely dominant "
                            "(push ONE light's intensity clearly above the room's baseline and shrink its "
                            "range to a tight pool) or global grading is flattening the differential the "
                            "lights created (ease off post_exposure/contrast/vignette/fog and let the light "
                            "itself create the contrast)."
                        )
                    else:
                        feedback = (
                            f"Your last change has a wide brightness spread ({contrast.spread}) but its "
                            f"darkest zone (p10={contrast.p10}/255) still isn't actually dark enough — a "
                            f"high-contrast mood needs its dark zone at or below {P10_CEILING}/255. A wide "
                            "spread from a generally bright, evenly-lit room with natural material variance "
                            "is NOT the same as real dramatic falloff. Pull back the OTHER lights' intensity/"
                            "range much further (near-off, not just dimmer) so large areas of the frame are "
                            "genuinely near-black, not just dimmer than your key light."
                        )
                    attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                    if attempt == MAX_ATTEMPTS:
                        _log_guardrail_rejection(
                            task, attempt, "contrast",
                            {"p10": contrast.p10, "p90": contrast.p90, "spread": contrast.spread},
                            case_name, run_started_at,
                            all_firings=guardrail_firings,
                        )
                        shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                        shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                        print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                        return (
                            f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected by "
                            f"the contrast guardrail (too flat for a high-contrast mood: spread="
                            f"{contrast.spread}, needed {CONTRAST_SPREAD_FLOOR}+)."
                        )
                    continue  # skip the judge entirely, retry without burning that call

                # Third deterministic guardrail, independent of the one
                # above (2026-11-25, found live): has_real_contrast can
                # be True — a real spread AND a genuinely dark zone —
                # while the "dominant key light" still never got
                # brighter than the room's own UNTOUCHED baseline. The
                # case that caught this: p10=3.0, p90=44.0, spread=41.0
                # (has_real_contrast=True, sailed through the check
                # above) against baseline p90=112.0 — the bright zone
                # was still dimmer than the unlit room, which is exactly
                # the "underexposed/dimmed, not deliberately lit"
                # complaint the judge gave it. Only runs when the check
                # above already passed (has_real_contrast was True);
                # if it failed, that guardrail already rejected/fed
                # back and we never reach here.
                #
                # 2026-11-29, Eran's call: SKIPPED for HORROR specifically.
                # A correctly tiny, contained horror key (5-15% of room
                # diagonal, by design) covers too small a fraction of the
                # frame to reliably move a whole-frame p90 statistic, the
                # same documented blind spot that already bit noir's
                # genuinely-good localized key historically. Requiring
                # this here would reject the exact structure horror's own
                # research-backed archetype asks for.
                if decision.mood_breakdown.strategy_archetype != StrategyArchetype.HORROR:
                    baseline_brightness = get_baseline_brightness()
                    if baseline_brightness is not None:
                        required_p90 = baseline_brightness.p90 * KEY_LIGHT_P90_LIFT_FLOOR
                        if contrast.p90 < required_p90:
                            print(
                                f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} key light never exceeded "
                                f"baseline brightness (p90={contrast.p90} < required {required_p90:.1f}, "
                                f"baseline_p90={baseline_brightness.p90}) — skipping judge call"
                            )
                            guardrail_firings.append("key_light_p90_lift")
                            feedback = (
                                f"Your last change has real spread/darkness (p10={contrast.p10}, "
                                f"spread={contrast.spread}), but its BRIGHT zone (p90={contrast.p90}/255) "
                                f"never actually got brighter than this scene's own UNTOUCHED baseline "
                                f"(p90={baseline_brightness.p90}/255, {required_p90:.1f} required). A key light "
                                "that's supposedly 'dominant' but dimmer than the room's own unlit highlight "
                                "reads as 'the scene got dimmed', not 'a dramatic light was added' — this is "
                                "the exact failure a judge will call underexposed/flat. Push your key light's "
                                "intensity and/or narrow its range further so it genuinely outshines the "
                                "baseline in its own pool, and check whether global grading (post_exposure/"
                                "contrast/vignette) is eating the gain the light created."
                            )
                            attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                            if attempt == MAX_ATTEMPTS:
                                _log_guardrail_rejection(
                                    task, attempt, "key_light_p90_lift",
                                    {"p90": contrast.p90, "baseline_p90": baseline_brightness.p90, "required_p90": required_p90},
                                    case_name, run_started_at,
                                    all_firings=guardrail_firings,
                                )
                                shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                                shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                                print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                                return (
                                    f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                                    f"key light never exceeded baseline brightness (p90={contrast.p90}, "
                                    f"needed {required_p90:.1f})."
                                )
                            continue  # skip the judge entirely, retry without burning that call

                # Fourth deterministic guardrail (2026-11-26): the claimed
                # KEY light's real range vs. the ROOM's real diagonal.
                # Was: whole-scene diagonal (get_scene_bounds()) — correct
                # on this project's original single-room test scenes, but
                # on a big multi-room scene the whole-scene box is the
                # entire building, not the room the camera is actually
                # looking at, which demanded absurdly large ranges (found
                # live 2026-11-27 testing against the Synty Demo_Interior
                # scene: diagonal=96.6 required range>=24.1 for a light
                # correctly sized for its own room). Scoped to just what
                # the camera's frustum actually hits (get_camera_view_bounds,
                # Eran's call — "use the area the game camera is pointing
                # at, not the whole scene"); falls back to the whole-scene
                # diagonal only if too few probe rays hit real geometry.
                key_assignments = [a for a in decision.light_role_assignments if a.role == LightRole.KEY]
                if key_assignments:
                    view_bounds = get_camera_view_bounds()
                    if view_bounds is not None:
                        required_diagonal = view_bounds.diagonal
                    else:
                        required_diagonal = get_scene_bounds().diagonal
                    bounds_label = "room (camera view)" if view_bounds is not None else "scene (whole-scene fallback)"

                    if decision.mood_breakdown.strategy_archetype == StrategyArchetype.HORROR:
                        # 2026-12-02, Eran's call: REVERTED back to requiring Spot/Point, not
                        # Directional. The 2026-11-30 pivot to force Directional here (reasoning:
                        # camera-angle independence) created an undocumented structural
                        # contradiction with the guardrail right below this one
                        # (horror_key_range_too_large, the "contained pool" check): a Directional
                        # light has NO range/falloff at all (parallel rays, uniform in-direction
                        # illumination), so that guardrail explicitly SKIPS Directional lights —
                        # meaning horror's key could never form a pool once forced Directional,
                        # which is exactly the "void framing" shape horror's own archetype split
                        # (2026-11-29) was built around. Score history confirms this was a real
                        # regression, not a wash: horror hit 8/10 under the old Spot/Point
                        # void-framing key, then plateaued at 5-6/10 across every run since the
                        # Directional pivot, with the judge repeatedly complaining the key reads
                        # "too pool-like and under-shaped" / "lacks falloff" — the literal
                        # physical property Directional removes. Directional stays the correct
                        # default for NATURALISTIC/RESTRAINED/EXPANSIVE/SOFT_AMBIENT (full-room,
                        # camera-angle-independent base light); horror specifically wants a small,
                        # camera-angle-dependent pool, which is what Spot/Point exist for.
                        wrong_type = [
                            (a.instance_id, real_type)
                            for a in key_assignments
                            if (real_type := get_light_properties(a.instance_id).light_type) not in ("Spot", "Point")
                        ]
                        if wrong_type:
                            print(
                                f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} HORROR KEY light_type "
                                f"must be Spot or Point (for a real contained pool), not what it actually "
                                f"is ({wrong_type}) — skipping judge call"
                            )
                            guardrail_firings.append("horror_key_not_directional")
                            feedback = (
                                f"Your claimed KEY light(s) {[u[0] for u in wrong_type]} are actually "
                                f"light_type={[u[1] for u in wrong_type]} in Unity (verified via "
                                "get_light_properties, not your own description) — horror's KEY must be "
                                "a real Spot or Point light (see the LIGHT_TYPE guidance above), not "
                                "Directional. Horror's whole mood is a SMALL, CONTAINED pool of light "
                                "surrounded by real darkness — a Directional light has no range/falloff "
                                "at all (parallel rays, same intensity at any distance), so it can never "
                                "form a pool no matter how you tune it. Pass light_type='Spot' or "
                                "'Point' explicitly to create_light."
                            )
                            attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                            if attempt == MAX_ATTEMPTS:
                                _log_guardrail_rejection(
                                    task, attempt, "horror_key_not_directional",
                                    {"wrong_type": wrong_type},
                                    case_name, run_started_at,
                                    all_firings=guardrail_firings,
                                )
                                shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                                shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                                print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                                return (
                                    f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                                    f"HORROR KEY light_type was not Directional ({wrong_type})."
                                )
                            continue  # skip the judge entirely, retry without burning that call
                        # 2026-11-29, Eran's call: HORROR gets a CEILING here, not a floor — real
                        # cited research (ASC interviews, Dead Space GDC talks, Darkwood/Outlast
                        # postmortems) converged on horror's key needing to stay a SMALL, contained
                        # pool (5-15% of the room diagonal), the opposite of every other high-contrast
                        # archetype. A light here that's too BIG is the failure mode, not too small.
                        ceiling_range = required_diagonal * HORROR_RANGE_DIAGONAL_FRACTION_CEILING
                        # 2026-11-29, Eran's call (found live): float32 round-trip through Unity gave
                        # range=3.200000047683716 against ceiling_range=3.2 exactly — a genuine boundary
                        # hit got rejected on a float-precision artifact, not a real oversized light. 1%
                        # relative tolerance absorbs this without meaningfully loosening the guardrail.
                        # 2026-11-30, Eran's call (found live): Unity's Light component still
                        # populates m_Range even on a Directional light (confirmed: a real
                        # Directional key read back range=10.0), even though range is physically
                        # inert for Directional (no falloff radius exists). This check must skip
                        # Directional entirely, or it forces the agent to "narrow" a number that
                        # does nothing, which only reinforces a wrong mental model of what
                        # Directional lights even are.
                        oversized = [
                            (a.instance_id, real_range)
                            for a in key_assignments
                            if get_light_properties(a.instance_id).light_type != "Directional"
                            and (real_range := get_light_properties(a.instance_id).range) is not None
                            and real_range > ceiling_range * 1.01
                        ]
                        if oversized:
                            print(
                                f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} HORROR KEY light range too "
                                f"large for a contained pool ({oversized}, need <= {ceiling_range:.1f} = "
                                f"{HORROR_RANGE_DIAGONAL_FRACTION_CEILING * 100:.0f}% of {bounds_label} "
                                f"diagonal {required_diagonal:.1f}) — skipping judge call"
                            )
                            guardrail_firings.append("horror_key_range_too_large")
                            feedback = (
                                f"Your claimed KEY light(s) {[u[0] for u in oversized]} have range(s) "
                                f"{[u[1] for u in oversized]}, but horror's key must stay a SMALL, contained "
                                f"pool, at most {ceiling_range:.1f} ({HORROR_RANGE_DIAGONAL_FRACTION_CEILING * 100:.0f}% "
                                f"of the room diagonal {required_diagonal:.1f}), not a room-shaping light. This "
                                "is the opposite rule from other high-contrast moods — real horror lighting "
                                "(Alien, Dead Space, Silent Hill) uses a small isolated pool surrounded by "
                                "genuine blackness, not a broad falloff gradient across the floor/walls. "
                                "Narrow the range, let fog/vignette/near-zero ambient carry the rest of the room."
                            )
                            attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                            if attempt == MAX_ATTEMPTS:
                                _log_guardrail_rejection(
                                    task, attempt, "horror_key_range_too_large",
                                    {"oversized": oversized, "ceiling_range": ceiling_range, "diagonal": required_diagonal,
                                     "scope": "camera_view" if view_bounds is not None else "whole_scene_fallback"},
                                    case_name, run_started_at,
                                    all_firings=guardrail_firings,
                                )
                                shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                                shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                                print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                                return (
                                    f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                                    f"HORROR KEY light range too large for a contained pool ({oversized}, needed <= "
                                    f"{ceiling_range:.1f})."
                                )
                            range_only_fix_expected = True
                            continue  # skip the judge entirely, retry without burning that call

                    else:
                        required_range = required_diagonal * RANGE_DIAGONAL_FRACTION_FLOOR
                        # 2026-11-30, Eran's call: same Directional-range-is-inert bug as the
                        # HORROR ceiling above — a NATURALISTIC/RESTRAINED key legitimately using
                        # Directional (explicitly recommended for those moods) must not get its
                        # meaningless range field checked against a floor that only makes sense
                        # for Point/Spot falloff.
                        undersized = [
                            (a.instance_id, real_range)
                            for a in key_assignments
                            if get_light_properties(a.instance_id).light_type != "Directional"
                            and (real_range := get_light_properties(a.instance_id).range) is not None
                            and real_range < required_range * 0.99
                        ]
                        if undersized:
                            print(
                                f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} KEY light range too small "
                                f"for the room ({undersized}, need >= {required_range:.1f} = "
                                f"{RANGE_DIAGONAL_FRACTION_FLOOR * 100:.0f}% of {bounds_label} diagonal {required_diagonal:.1f}) "
                                "— skipping judge call"
                            )
                            guardrail_firings.append("key_light_range_too_small")
                            feedback = (
                                f"Your claimed KEY light(s) {[u[0] for u in undersized]} have range(s) "
                                f"{[u[1] for u in undersized]}, but the room's diagonal is "
                                f"{required_diagonal:.1f} — a KEY light's range needs to be at least "
                                f"{required_range:.1f} ({RANGE_DIAGONAL_FRACTION_FLOOR * 100:.0f}% of the "
                                "diagonal) to actually reach a meaningful portion of the room's floor/"
                                "walls. At its current range, this light only lights its own small local "
                                "radius — exactly the 'bright dot in the dark' failure, not a real "
                                "shadow-shaping key, no matter how high its intensity is. Widen the range "
                                "(or reposition it so a wider range still fits the mood) rather than only "
                                "raising intensity."
                            )
                            attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                            if attempt == MAX_ATTEMPTS:
                                _log_guardrail_rejection(
                                    task, attempt, "key_light_range_too_small",
                                    {"undersized": undersized, "required_range": required_range, "diagonal": required_diagonal,
                                     "scope": "camera_view" if view_bounds is not None else "whole_scene_fallback"},
                                    case_name, run_started_at,
                                    all_firings=guardrail_firings,
                                )
                                shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                                shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                                print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                                return (
                                    f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                                    f"KEY light range too small for the room ({undersized}, needed >= "
                                    f"{required_range:.1f})."
                                )
                            range_only_fix_expected = True
                            continue  # skip the judge entirely, retry without burning that call

            # 2026-11-29, Eran's call: rim/secondary light competing with the key is the single
            # most-repeated specific complaint across 4 separate passing/near-passing horror runs
            # (judge's own words, more than once: "the rim is competing with the key", "too present
            # for a subordinate cue") -- it was costing both color_story_execution and
            # key_light_dominance every time, even after the archetype's prose said rim should stay
            # "subordinate". Prose alone wasn't enough (same class of gap as KEY range earlier this
            # session -- concept right, no number to check against), so this is now a real verified
            # guardrail, not just an instruction. Scoped to HORROR for now since that's the only
            # archetype with real evidence of this failure; generalize later if it recurs elsewhere.
            if decision.mood_breakdown.strategy_archetype == StrategyArchetype.HORROR:
                rim_assignments = [a for a in decision.light_role_assignments if a.role == LightRole.RIM]
                key_assignments_for_rim_check = [a for a in decision.light_role_assignments if a.role == LightRole.KEY]
                if rim_assignments and key_assignments_for_rim_check:
                    key_intensities = [
                        v for a in key_assignments_for_rim_check
                        if (v := get_light_properties(a.instance_id).intensity) is not None
                    ]
                    if key_intensities:
                        max_key_intensity = max(key_intensities)
                        # Ceiling set a bit above the archetype's own stated 25-30% target (same
                        # "ceiling above the style target" pattern as the range guardrail) for
                        # guardrail slack, plus a small relative tolerance for float round-trip.
                        rim_ceiling = max_key_intensity * 0.35 * 1.01
                        competing_rims = [
                            (a.instance_id, real_intensity)
                            for a in rim_assignments
                            if (real_intensity := get_light_properties(a.instance_id).intensity) is not None
                            and real_intensity > rim_ceiling
                        ]
                        if competing_rims:
                            print(
                                f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} HORROR rim light "
                                f"competing with key ({competing_rims}, need <= {rim_ceiling:.1f} = "
                                f"35% of key intensity {max_key_intensity:.1f}) — skipping judge call"
                            )
                            guardrail_firings.append("horror_rim_competing_with_key")
                            feedback = (
                                f"Your claimed RIM light(s) {[c[0] for c in competing_rims]} have "
                                f"intensity {[c[1] for c in competing_rims]}, but the key's real "
                                f"intensity is {max_key_intensity:.1f} — a rim must stay at most ~35% "
                                "of the key's intensity to read as a subordinate edge cue, not a "
                                "second source rivaling the key. This is the exact pattern a judge has "
                                "flagged repeatedly on this archetype ('rim competing with the key', "
                                "'too present for a subordinate cue'). Step the rim's intensity down, "
                                "dim/desaturate its color relative to the key, or remove it entirely if "
                                "it isn't earning its place."
                            )
                            attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                            if attempt == MAX_ATTEMPTS:
                                _log_guardrail_rejection(
                                    task, attempt, "horror_rim_competing_with_key",
                                    {"competing_rims": competing_rims, "rim_ceiling": rim_ceiling, "max_key_intensity": max_key_intensity},
                                    case_name, run_started_at,
                                    all_firings=guardrail_firings,
                                )
                                shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                                shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                                print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                                return (
                                    f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                                    f"HORROR rim light competing with key ({competing_rims}, needed <= "
                                    f"{rim_ceiling:.1f})."
                                )
                            continue  # skip the judge entirely, retry without burning that call

            # 2026-11-30, Eran's call: real-time GI (Surface Cache GI) went live in the scene this
            # session, and the very first post-GI horror run immediately regressed by stacking
            # ambient near-zero + heavy post_exposure/contrast/fog/vignette all at once -- each lever
            # individually under its own old ceiling, but together crushing a genuinely GI-lit room
            # back to "soft cyan haze... not a convincing carved pool" (judge's own words), the exact
            # old flashlight-in-a-void failure reproduced through a different lever. The archetype's
            # prose already said not to over-grade and got ignored once already (same "concept right,
            # no number to check against" gap as the KEY range and rim-intensity guardrails above),
            # so per standing policy this is now a real hard guardrail, not just an instruction.
            #
            # 2026-12-02, Eran's call: DROPPED the ambient floor specifically. Root-caused where it
            # came from: this guardrail was added the same session HORROR's key was still Directional
            # (a flat, non-pool-forming wash) -- the "soft haze, not a carved pool" symptom it was
            # built to prevent was very likely that structural problem, not low ambient. The floor
            # itself directly contradicted this project's OWN existing instruction a few hundred lines
            # up in agent.py's FILL guidance (ambient should go near 0 for dramatic moods, independent
            # of fill ratio) -- two hard-contradicting rules on the same lever, never caught because
            # the Directional-key era's key never got narrow enough to expose it. GI's bounce
            # contribution for HORROR already has its own dedicated, correctly-gated guardrail
            # (no_bounce_intensity_change, scoped to scene_has_active_scgi()) that works off the KEY's
            # bounce_intensity, not scene ambient -- ambient was never the real GI-feeding lever here.
            # Kept the other 4 ceilings below (post_exposure/contrast/fog/vignette): those are genuine
            # whole-frame-crush prevention, independent of GI or ambient, still a real risk.
            if decision.mood_breakdown.strategy_archetype == StrategyArchetype.HORROR:
                real_color_adj = get_color_adjustments()
                real_vignette = get_vignette()
                real_fog = get_fog()
                POST_EXPOSURE_FLOOR = -0.1 * 1.05
                CONTRAST_CEILING = 35 * 1.05
                FOG_DENSITY_CEILING = 0.08 * 1.05
                VIGNETTE_CEILING = 0.5 * 1.05
                grading_violations = []
                if real_color_adj.post_exposure < POST_EXPOSURE_FLOOR:
                    grading_violations.append(f"post_exposure={real_color_adj.post_exposure:.3f} (need >= -0.1)")
                if real_color_adj.contrast > CONTRAST_CEILING:
                    grading_violations.append(f"contrast={real_color_adj.contrast:.1f} (need <= 35)")
                if real_fog.density > FOG_DENSITY_CEILING:
                    grading_violations.append(f"fog density={real_fog.density:.3f} (need <= 0.08)")
                if real_vignette.intensity > VIGNETTE_CEILING:
                    grading_violations.append(f"vignette={real_vignette.intensity:.3f} (need <= 0.5)")
                if grading_violations:
                    print(
                        f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} HORROR grading stack exceeds "
                        f"post-GI ceilings ({grading_violations}) — skipping judge call"
                    )
                    guardrail_firings.append("horror_grading_exceeds_post_gi_ceiling")
                    feedback = (
                        f"Your current grading values exceed HORROR's post-GI ceilings: "
                        f"{grading_violations}. Heavy post_exposure/contrast/fog/vignette crush the "
                        "WHOLE frame including the key's own lit pool and any GI bounce it produces, "
                        "not just the room's true dark edges. Pull back whichever lever(s) are listed "
                        "above to within their ceiling, and let the key light's own pool carry more of "
                        "the mood instead."
                    )
                    attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                    if attempt == MAX_ATTEMPTS:
                        _log_guardrail_rejection(
                            task, attempt, "horror_grading_exceeds_post_gi_ceiling",
                            {"violations": grading_violations},
                            case_name, run_started_at,
                            all_firings=guardrail_firings,
                        )
                        shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                        shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                        print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                        return (
                            f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                            f"HORROR grading stack exceeded post-GI ceilings ({grading_violations})."
                        )
                    continue  # skip the judge entirely, retry without burning that call

            # 2026-11-30, Eran's call: found live immediately after the grading-ceiling guardrail
            # above started working correctly -- intensity climbed 4.2 -> 6.2 -> 8.5 across 3 whole
            # attempts while the KEY's own color stayed (0.09, 0.19, 0.23), a near-black navy, the
            # entire time. Unity multiplies intensity BY each color channel, so a dark color is a
            # second, hidden intensity knob the agent wasn't accounting for -- pushing intensity
            # alone while the color itself stays near-black still caps out dim. Same "concept right,
            # no number to check against" gap as every other guardrail on this archetype, so this is
            # a real check, not just the prose addition above.
            #
            # 2026-11-30 UPDATE: real-time GI changed the correct recipe (see agent.py's INTENSITY VS
            # BOUNCE_INTENSITY section) -- direct intensity is now meant to stay LOW (~1-2.5) while
            # bounce_intensity ("Indirect Multiplier") carries the real dominance via GI bounce.
            # Without factoring bounce_intensity in here, this guardrail would wrongly reject exactly
            # the correct new recipe (e.g. intensity=1.68 x color_max=1.0 = 1.68, barely over the old
            # floor, but a bounce_intensity=11.37 setup is obviously not "too dim"). Folded in below.
            if decision.mood_breakdown.strategy_archetype == StrategyArchetype.HORROR:
                key_assignments_for_color_check = [a for a in decision.light_role_assignments if a.role == LightRole.KEY]
                KEY_EFFECTIVE_BRIGHTNESS_FLOOR = 1.5 * 0.95
                dim_keys = []
                for a in key_assignments_for_color_check:
                    lp = get_light_properties(a.instance_id)
                    if lp.intensity is None:
                        continue
                    max_channel = max(lp.color_r or 0.0, lp.color_g or 0.0, lp.color_b or 0.0)
                    bounce = lp.bounce_intensity if lp.bounce_intensity is not None else 1.0
                    effective = lp.intensity * max_channel * max(bounce, 1.0)
                    if effective < KEY_EFFECTIVE_BRIGHTNESS_FLOOR:
                        dim_keys.append((a.instance_id, round(lp.intensity, 2), round(max_channel, 3), round(bounce, 2), round(effective, 3)))
                if dim_keys:
                    print(
                        f"[guardrail] attempt {attempt}/{MAX_ATTEMPTS} HORROR key's intensity x color x bounce "
                        f"is too dim to read as dominant ({dim_keys}, need >= {KEY_EFFECTIVE_BRIGHTNESS_FLOOR:.2f}) "
                        "— skipping judge call"
                    )
                    guardrail_firings.append("horror_key_color_value_too_dim")
                    feedback = (
                        f"Your KEY light(s) {[d[0] for d in dim_keys]} have intensity={[d[1] for d in dim_keys]}, "
                        f"color brightest channel={[d[2] for d in dim_keys]}, bounce_intensity={[d[3] for d in dim_keys]} "
                        f"— combined effective brightness = {[d[4] for d in dim_keys]} is too dim to read as a "
                        "dominant source. With real-time GI live, raise bounce_intensity (Unity calls this field "
                        "'Indirect Multiplier') to around 8-15x rather than just raising direct intensity — that's "
                        "the lever that actually carries dominance now. Alternatively raise the color's brightest "
                        "channel (e.g. a saturated cyan like (0.2, 0.8, 0.9), not a near-black navy like "
                        "(0.09, 0.19, 0.23)), or raise direct intensity further to compensate."
                    )
                    attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
                    if attempt == MAX_ATTEMPTS:
                        _log_guardrail_rejection(
                            task, attempt, "horror_key_color_value_too_dim",
                            {"dim_keys": dim_keys, "floor": KEY_EFFECTIVE_BRIGHTNESS_FLOOR},
                            case_name, run_started_at,
                            all_firings=guardrail_firings,
                        )
                        shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                        shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                        print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                        return (
                            f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                            f"HORROR key's intensity x color too dim ({dim_keys})."
                        )
                    continue  # skip the judge entirely, retry without burning that call

            # Hand the judge the same real scene state the agent's own
            # attempt_history gets (2026-11-27, Eran's call) — role
            # assignments + real per-light values + global grading, so
            # recommended_levers is grounded in actual numbers, not a
            # guess from pixels alone. Reuses the exact json blocks
            # _serialize_decision already builds for this attempt.
            # Also hand it the agent's OWN committed target_key_fill_ratio
            # (2026-11-27, closing the other half of the language-gap fix:
            # the judge couldn't previously see what ratio the agent even
            # claimed to be aiming for, so it had no way to call out a
            # gap between stated intent and the real numbers it's also
            # being given below).
            #
            # 2026-11-27, SAME DAY, later: Eran's call — the judge STAYS
            # stateless (fresh Runner.run, no conversation history, never
            # sees its own prior score/reasoning — that anti-sycophancy
            # guardrail from 2026-11-26 is untouched), but it was blind to
            # (a) WHY the agent made this attempt's choices (only had the
            # raw diff, not the agent's own reasoning) and (b) whether its
            # OWN prior recommendations actually landed. Both closed here
            # without reopening the score-memory risk: decision.atmosphere_plan.reasoning
            # (this attempt's stated intent) and
            # decision.judge_feedback_acknowledgments (what the agent says
            # it did about the judge's LAST recommendations, already
            # cross-checked by main.py against the real diff above) are
            # both per-attempt data the agent just produced, not the
            # judge's own memory of anything.
            ack_text = "\n".join(
                f"- {a.light_id or 'scene-wide'}: "
                + (f"lever={a.lever.value}" if a.lever is not None else f"role->{a.suggested_role.value if a.suggested_role else 'unspecified'}")
                + f" | addressed={a.addressed} | {a.note}"
                for a in decision.judge_feedback_acknowledgments
            ) or "(none — attempt 1, or last attempt never reached you)"

            spatial_breakdown = load_cached_spatial_breakdown(get_active_scene().path, live_scene=scene_transforms_this_attempt)
            spatial_text = (
                format_spatial_breakdown_for_prompt(spatial_breakdown)
                if spatial_breakdown is not None
                else "(none cached for this scene)"
            )

            key_shadow_targets = [
                a.shadow_strength for a in decision.light_role_assignments
                if a.role == LightRole.KEY and a.shadow_strength is not None
            ]
            target_shadow_strength_text = (
                f"{max(key_shadow_targets):.2f}" if key_shadow_targets
                else "n/a (no KEY light assigned a shadow_strength target this attempt)"
            )
            key_brightness_targets = [
                a.target_effective_brightness for a in decision.light_role_assignments
                if a.role == LightRole.KEY and a.target_effective_brightness is not None
            ]
            target_effective_brightness_text = (
                f"{max(key_brightness_targets):.2f}" if key_brightness_targets
                else "n/a (no KEY light assigned a target_effective_brightness this attempt)"
            )
            judge_scene_state = (
                f"Agent's committed plan: archetype={decision.mood_breakdown.strategy_archetype.value}, "
                f"requires_high_contrast={decision.mood_breakdown.requires_high_contrast}, "
                f"target_key_fill_ratio={decision.mood_breakdown.target_key_fill_ratio:.1f} "
                "(the key:fill intensity ratio it says it's aiming for — compare against the REAL light "
                "state below; a big gap between this and reality is itself worth calling out), "
                f"target_shadow_strength={target_shadow_strength_text} "
                "(the KEY light's shadow_strength it committed to — compare against the real shadow_type/"
                "shadow_strength in the light state below; shadow is a co-equal success factor with key "
                "dominance, not a secondary detail, weigh it accordingly in your critique), "
                f"target_effective_brightness={target_effective_brightness_text} "
                "(the KEY light's committed intensity*color*bounce_intensity dominance number — compare "
                "against the real light state below; if the real number is clearly lower than this target, "
                "that's the agent under-delivering on its own stated intent, call it out specifically)\n\n"
                f"Agent's stated atmosphere reasoning for THIS attempt (its own intent, not your verdict):\n{decision.atmosphere_plan.reasoning}\n\n"
                f"How the agent says it addressed YOUR LAST recommendations (verified against the real "
                f"scene diff by code, not taken on faith):\n{ack_text}\n\n"
                f"Role assignments (the agent's claim):\n{role_json}\n\n"
                f"Real light state (ground truth, not self-report):\n{state_json}\n\n"
                f"Global state: ambient={new_lever_snapshot['ambient']}, "
                f"skybox={new_lever_snapshot['skybox']}, "
                f"color_adjustments={new_lever_snapshot['color_adjustments']}, "
                f"vignette={new_lever_snapshot['vignette']}, "
                f"fog={new_lever_snapshot['fog']}\n\n"
                f"Spatial ground-base (geometry-only, computed once for this scene):\n{spatial_text}"
            )
            passed, judgement = await judge_mood_match(
                task, image_path=post_attempt_capture.path, scene_state=judge_scene_state
            )
            scores_this_run.append(judgement.mood_match_score)

            print(
                f"[attempt {attempt}/{MAX_ATTEMPTS}] agent archetype={decision.mood_breakdown.strategy_archetype.value} "
                f"genre={decision.mood_breakdown.genre!r} "
                f"requires_high_contrast={decision.mood_breakdown.requires_high_contrast} | "
                f"judge score={judgement.mood_match_score} passed={passed}"
            )
            print(
                f"  [judge axes] contrast_execution={judgement.contrast_execution} "
                f"color_story_execution={judgement.color_story_execution} "
                f"shadow_structure={judgement.shadow_structure} "
                f"key_light_dominance={judgement.key_light_dominance}"
            )
            if judgement.content_ceiling_note:
                print(f"  [content ceiling, NOT scored] {judgement.content_ceiling_note}")
            for r in judgement.recommended_levers:
                lever_label = r.lever.value if r.lever is not None else f"role->{r.suggested_role.value if r.suggested_role else '?'}"
                print(f"  [judge rec] {r.light_id or 'scene-wide'}: {lever_label} | {r.direction} | {r.reason}")

            # 2026-12-02, Eran's call: direct judge->agent rotation wiring. Reset
            # each judge call (only binds the NEXT attempt, same scope as
            # judge_feedback_acknowledgments) — populated from THIS judge's own
            # recommended_levers, not the agent's self-report.
            key_rotation_fix_pending.clear()
            for r in judgement.recommended_levers:
                if r.lever == Lever.ROTATION and r.light_id:
                    key_rotation_fix_pending.add(r.light_id)
            if key_rotation_fix_pending:
                print(f"  [rotation-fix-pending] {sorted(key_rotation_fix_pending)} must really change aim next attempt")

            if passed:
                _log_result(task, attempt, True, judgement, case_name, run_started_at, guardrail_firings)
                shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                return f"Success on attempt {attempt}: {judgement.reasoning}"

            # Real user turn (2026-11-26, Eran's call), paired with this
            # attempt's assistant turn already appended above — the judge's
            # actual score+reasoning PLUS its recommended_levers
            # (2026-11-27: direction-only lever/role suggestions grounded
            # in the real scene state we just handed it), not a flattened
            # recap string.
            #
            # 2026-12-02, Eran's call: ROTATION recs specifically get pulled
            # out and surfaced as a single top-priority line, not buried as
            # one bullet among 3-4 others. Research backing this (RealInstruct/
            # DECRIM-style multi-constraint-compliance findings): compliance
            # drops as the number of live constraints in one instruction rises,
            # and models default to satisfying whichever is easiest — exactly
            # our symptom, the judge asks for rotation, the agent "fixes"
            # intensity/color instead because it's the cheaper lever. This is
            # a prompt-formatting fix only, no new field, no extra LLM call.
            rotation_recs = [r for r in judgement.recommended_levers if r.lever == Lever.ROTATION]
            other_recs = [r for r in judgement.recommended_levers if r.lever != Lever.ROTATION]
            must_fix_text = (
                "\n\nMUST_FIX (top priority this attempt, verified by a real raycast check afterward — "
                "address this even if you also act on recommendations below):\n"
                + "\n".join(f"- {r.light_id or 'scene-wide'}: {r.direction} | why: {r.reason}" for r in rotation_recs)
                if rotation_recs else ""
            )
            recommendations_text = "\n".join(
                f"- {r.light_id or 'scene-wide'}: "
                + (
                    f"lever={r.lever.value}"
                    if r.lever is not None
                    else f"reassign role -> {r.suggested_role.value if r.suggested_role is not None else 'unspecified'}"
                )
                + f" | direction={r.direction} | why: {r.reason}"
                for r in other_recs
            ) or "(none given)"
            attempt_history.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                f"JUDGE FEEDBACK:\nScore: {judgement.mood_match_score}/10\n{judgement.reasoning}"
                                f"{must_fix_text}\n\n"
                                f"OTHER RECOMMENDED LEVERS (direction only, you decide magnitude):\n{recommendations_text}"
                            ),
                        }
                    ],
                }
            )
            if attempt == MAX_ATTEMPTS:
                _log_result(task, attempt, False, judgement, case_name, run_started_at, guardrail_firings)
                shutil.copyfile(post_attempt_capture.path, shot_dir / "result.png")
                shutil.copyfile(post_attempt_capture.path, latest_dir / "result.png")
                print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
                return f"Gave up after {MAX_ATTEMPTS} attempts. Last judge score={judgement.mood_match_score}: {judgement.reasoning}"

    raise AssertionError("unreachable: loop always returns on its last iteration")


def main() -> None:
    args = sys.argv[1:]
    scene_path = None
    if args and args[0] == "--scene":
        scene_path = args[1]
        args = args[2:]
    task = " ".join(args) if args else input("Task: ")
    output = asyncio.run(run(task, scene_path=scene_path))
    print(output)


if __name__ == "__main__":
    main()
