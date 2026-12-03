"""
main.py — the actual entry point. Ties together unity_geometry/
unity_lights/unity_post_processing/etc, tools, agent, judge.

v2 loop: run the lighting agent -> deterministic guardrails -> judge the
result -> if it passed, stop; if not, feed the judge's own notes back into
the next attempt -> retry, up to MAX_ATTEMPTS -> give up and report the
last judgement if still failing. Each retry re-reads the CURRENT live
scene state, not the original state.

2026-12-03, Eran's call (readability pass): run() used to be one ~1,460-
line function. It's now a short sequence of named step functions — each
step function's own docstring says WHAT it does; the real WHY (every
guardrail's history, every calibration number) lives in
docs/unity-bridge-history.md's "main.py" section, not inline here.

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
from dataclasses import dataclass, field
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
from unity_mood_lighting_agent.frame_metrics import (
    CONTRAST_SPREAD_FLOOR,
    P10_CEILING,
    check_frame_contrast,
    check_frame_visibility,
)
from unity_mood_lighting_agent.unity_capture import capture_game_view, scene_has_active_scgi
from unity_mood_lighting_agent.unity_scene_baseline import (
    capture_scene_baseline,
    disable_baseline_lights,
    ensure_scene_ready,
    get_baseline_brightness,
    restore_scene_baseline,
)
from unity_mood_lighting_agent.unity_geometry import (
    check_rotation_aims_at_geometry,
    get_camera_view_bounds,
    get_scene_bounds,
    list_agent_lights,
    list_scene_transforms,
)
from unity_mood_lighting_agent.unity_scene import get_active_scene, open_scene
from unity_mood_lighting_agent.unity_post_processing import get_ambient, get_color_adjustments, get_fog, get_vignette
from unity_mood_lighting_agent.unity_lights import set_light_properties
from unity_mood_lighting_agent.unity_skybox import get_skybox
from unity_mood_lighting_agent.unity_cli_utils import image_to_data_url
from unity_mood_lighting_agent.unity_emissive import list_emissive_materials

load_dotenv()

MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS_DIAGNOSTIC_OVERRIDE", 3))  # permanent default stays 3; override is a one-off diagnostic knob, not a config to leave set
REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_PATH = REPO_ROOT / "mood_test_log.jsonl"
SCREENSHOTS_DIR = REPO_ROOT / "screenshots"

# --- Guardrail constants — see docs/unity-bridge-history.md's "main.py" section for calibration history ---
KEY_LIGHT_P90_LIFT_FLOOR = 0.15  # fraction of baseline p90 the attempt's own p90 must clear, high-contrast moods only, skipped for HORROR
RANGE_DIAGONAL_FRACTION_FLOOR = 0.25  # KEY range must be >= this fraction of the room diagonal (non-HORROR high-contrast moods)
HORROR_RANGE_DIAGONAL_FRACTION_CEILING = 0.45  # HORROR gets the OPPOSITE rule — KEY range must stay <= this fraction (a small contained pool)
GRADING_SEVERITY_FLOOR = 3.9  # pre-render arithmetic check on combined post-processing severity, see _grading_severity()


def _snapshot_lever_state() -> dict:
    """Real scene-state snapshot for deterministic lever-usage diffing —
    never trusts the agent's own self-reported lever_accounting. Uses the
    cheap lights-only read (list_agent_lights, inlined properties), not a
    full scene walk or per-light get_light_properties() calls. See
    docs/unity-bridge-history.md."""
    lights = {}
    for o in list_agent_lights(AGENT_LIGHT_PREFIX):
        lp = o.light
        if lp is None:
            continue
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
    pure value comparison, no LLM, no self-report trusted."""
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
    before_emissive = before.get("emissive", {})
    after_emissive = after.get("emissive", {})
    for key in set(before_emissive) & set(after_emissive):
        if before_emissive[key] != after_emissive[key]:
            changed.add("emissive")
            break
    return changed


def _grading_severity(snapshot: dict) -> float:
    """Heuristic pre-render estimate of how hard the combined post-
    processing chain is pushed — pure arithmetic, no render cost. See
    docs/unity-bridge-history.md for GRADING_SEVERITY_FLOOR's calibration."""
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
    """Which light ids were created/deleted between two snapshots — light
    COUNT is its own axis, distinct from which parameter of an existing
    light changed. Returns (created_ids, deleted_ids)."""
    before_ids = set(before["lights"])
    after_ids = set(after["lights"])
    return after_ids - before_ids, before_ids - after_ids


def _describe_lever_diff(before: dict, after: dict) -> str:
    """Human-readable numeric diff for console output — real before -> after
    values per touched light/setting."""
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
    """Shared JSON serialization for role assignments + real light state —
    used both for the agent's own attempt_history turn AND the judge's
    scene_state, so both sides read the identical ground-truth numbers."""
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
    — hybrid prose+JSON (reasoning stays prose, the VERIFIED diff and real
    state go in as JSON, never the agent's own self-report). See
    docs/unity-bridge-history.md."""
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


def _log_result(
    task: str,
    attempts_used: int,
    passed: bool,
    judgement,
    case_name: str | None = None,
    run_timestamp: datetime | None = None,
    guardrail_firings: list[str] | None = None,
) -> None:
    """Append one eval-result row to mood_test_log.jsonl. guardrail_firings
    is every guardrail this case fired before reaching this result, even
    on an ultimately-passing case."""
    ts = run_timestamp or datetime.now(timezone.utc)
    entry = {
        "timestamp": ts.isoformat(),
        "case_name": case_name,  # None for ad-hoc main.py calls; set when run via eval.py
        "task": task,
        "attempts_used": attempts_used,
        "passed": passed,
        "mood_match_score": judgement.mood_match_score,
        "contrast_execution": judgement.contrast_execution,
        "color_story_execution": judgement.color_story_execution,
        "shadow_structure": judgement.shadow_structure,
        "key_light_dominance": judgement.key_light_dominance,
        "content_ceiling_note": judgement.content_ceiling_note,  # informational only, never scored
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
    """Append one guardrail-rejection row — no MoodJudgement here, the
    judge was never called. all_firings is every guardrail this CASE
    fired, in order, not just the one that finally ended it."""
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


# --- Per-case mutable state + shared guardrail machinery ------------------

@dataclass
class _CaseState:
    """Everything one run() call needs to carry between its own step
    functions — one instance per case, mutated in place as attempts
    proceed. See docs/unity-bridge-history.md's "main.py" section for why
    each field exists."""

    task: str
    case_name: str | None
    run_started_at: datetime
    shot_dir: Path
    latest_dir: Path
    attempt: int = 0
    attempt_history: list[dict] = field(default_factory=list)
    prev_lever_snapshot: dict = field(default_factory=dict)
    levers_touched_this_run: set[str] = field(default_factory=set)
    guardrail_firings: list[str] = field(default_factory=list)
    key_rotation_fix_pending: set[str] = field(default_factory=set)
    last_real_aim_hit: dict = field(default_factory=dict)
    range_only_fix_expected: bool = False
    scores_this_run: list[int] = field(default_factory=list)
    static_transforms: list = field(default_factory=list)
    static_by_id: dict = field(default_factory=dict)


class _GiveUp(Exception):
    """Raised by a guardrail/judge step once the case is over (final
    attempt rejected, or final attempt failed the judge) — caught once at
    the top of run()'s loop. .message is exactly what run() used to
    `return` directly from deep inside the loop."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _reject_attempt(
    state: _CaseState,
    guardrail_name: str,
    feedback: str,
    details: dict,
    give_up_message: str,
    captured=None,
) -> None:
    """Shared tail for every guardrail rejection — call AFTER printing the
    guardrail's own specific message. Records the firing, appends feedback
    as the next attempt_history turn, and — only on the FINAL attempt —
    logs the rejection, saves a result screenshot, and raises _GiveUp."""
    state.guardrail_firings.append(guardrail_name)
    state.attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": feedback}]})
    if state.attempt != MAX_ATTEMPTS:
        return
    _log_guardrail_rejection(
        state.task, state.attempt, guardrail_name, details, state.case_name, state.run_started_at,
        all_firings=state.guardrail_firings,
    )
    result_shot = captured if captured is not None else capture_game_view()
    shutil.copyfile(result_shot.path, state.shot_dir / "result.png")
    shutil.copyfile(result_shot.path, state.latest_dir / "result.png")
    print(f"[screenshot] result saved: {result_shot.path} (+ latest/)")
    raise _GiveUp(give_up_message)


# --- Case setup -------------------------------------------------------------

def _ensure_correct_scene_open(scene_path: str | None) -> None:
    """Switch the Editor to scene_path if it isn't already the active
    scene — never silently assume the right scene is loaded."""
    if not scene_path:
        return
    active = get_active_scene()
    if active.path != scene_path:
        print(f"[scene] active scene '{active.path}' != requested '{scene_path}' — switching")
        open_scene(scene_path)
    else:
        print(f"[scene] already on '{scene_path}'")


def _reset_scene_to_true_baseline() -> None:
    """Clear any leftover agent lights from a previous run, then restore
    the scene to its captured TRUE original state (lights/probes/skybox/
    post-processing) and disable every original light wholesale so the
    agent builds entirely from scratch. This reset is deliberate and NOT
    skippable — it's what makes "did the agent actually use the tools
    correctly" a real, trustworthy question every run, not one
    contaminated by whatever the last run left behind (see
    docs/unity-bridge-history.md)."""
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
        "lights wholesale (agent builds lighting entirely from scratch now)"
    )
    readiness = ensure_scene_ready()
    print(
        f"[scene] ready: {readiness['light_count']} light(s) ({readiness['lights_fixed']} set to Realtime), "
        f"{readiness['probe_count']} probe(s) ({readiness['probes_fixed']} set to Realtime), "
        f"volume_created={readiness['volume_created']}, baseline_light_created={readiness['baseline_light_created']}, "
        f"tonemapping_added={readiness.get('tonemapping_added')}, tonemapping_mode={readiness.get('tonemapping_mode')}"
    )


async def _compute_scene_spatial_layout() -> None:
    """Calculate (or reuse the cached) scene spatial layout — which
    objects/areas exist and how they relate (room shape, anchor points,
    emissive objects). Runs AT MOST ONCE per scene, ever.

    >>> HIDDEN LLM AGENT CALL <<< — on a cache miss this calls
    ensure_spatial_breakdown() (spatial_agent.py), which itself calls
    `await Runner.run(spatial_agent, prompt)` — a real model call, not a
    deterministic Unity read. That's why this function is async and why
    it's awaited here, even though nothing about its own body looks like
    it's calling an LLM."""
    active_scene_path = get_active_scene().path
    cache_hit = load_cached_spatial_breakdown(active_scene_path) is not None
    spatial_breakdown = await ensure_spatial_breakdown(active_scene_path)
    print(f"[spatial] {'cache hit' if cache_hit else 'computed fresh'} — {len(spatial_breakdown.anchors)} anchor(s)")


def _init_case_state(task: str, case_name: str | None) -> _CaseState:
    """Build this case's screenshot folders (a fresh timestamped subfolder
    per run — a plain overwrite was silently destroying history), capture
    the baseline screenshot, and return the fresh mutable _CaseState every
    step function below reads/writes."""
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

    state = _CaseState(task=task, case_name=case_name, run_started_at=run_started_at, shot_dir=shot_dir, latest_dir=latest_dir)
    state.prev_lever_snapshot = _snapshot_lever_state()

    # ONE full-scene walk per case (not per attempt) — see
    # _collect_scene_state_this_attempt()'s docstring for why this is
    # safe: everything except agent lights is truly static within a
    # single Editor session, instance_ids included.
    all_transforms = list_scene_transforms()
    state.static_transforms = [
        o for o in all_transforms if not (o.is_light and o.name.startswith(AGENT_LIGHT_PREFIX))
    ]
    state.static_by_id = {o.instance_id: o for o in state.static_transforms}
    return state


# --- Per-attempt steps: build the prompt, run the agent --------------------

def _build_attempt_prompt(state: _CaseState) -> str:
    """This attempt's full prompt: fresh scene context + task, plus
    (attempt 1 only) the exaggerate-first-attempt strategy note, plus
    (if the score stalled) a try-a-different-lever nudge, plus the
    verified lever-usage-so-far summary. See docs/unity-bridge-history.md."""
    prompt_text = f"Current scene objects:\n{get_scene_context()}\n\nTask: {state.task}"
    if state.attempt == 1:
        prompt_text += (
            "\n\nFIRST ATTEMPT STRATEGY (Eran's call, 2026-11-25): if this mood calls for "
            "real drama/high contrast, don't start timid. Push your key light's intensity "
            "to a deliberately exaggerated, borderline-too-bright peak on this first attempt "
            "— overshoot on purpose. Pulling back down from too-bright, with real guardrail/"
            "judge feedback telling you exactly how far, is a far easier search than guessing "
            "how far to push up from too-dim, which is the failure pattern seen repeatedly "
            "when attempts started conservative and either stayed timid or overcorrected into "
            "near-black much later. This does not apply to soft/diffuse moods where a gentle "
            "intensity genuinely is the right choice. HORROR is NOT exempt from this — push "
            "the key hard here too, a small contained pool needs real punch where it lands, "
            "not a discount.\n\n"
            "CONCRETE NUMBER, not a vague 'bigger': for RESTRAINED/THREAT and HORROR moods "
            "specifically, your key's intensity should start at AT LEAST 3-5x the brightest "
            "EXISTING light currently in the scene (check the real values in the scene context "
            "above), not a modest bump from whatever that light already was."
        )
    if len(state.scores_this_run) >= 2 and state.scores_this_run[-1] <= state.scores_this_run[-2]:
        prompt_text += (
            "\n\nNOTE: your score did NOT improve (or got worse) on the last "
            "attempt despite the change you made. Pushing the same lever "
            "harder is not working \u2014 try a DIFFERENT lever this time (e.g. if "
            "you've been adding/intensifying lights, try color grading/vignette/"
            "fog instead, or vice versa; or change composition \u2014 fewer, more "
            "deliberate color choices instead of more lights)."
        )
    if state.levers_touched_this_run:
        never_touched = sorted({lv.value for lv in Lever} - state.levers_touched_this_run)
        prompt_text += (
            f"\n\nVERIFIED lever usage so far this run (from real scene-state diffs, "
            f"NOT self-report — your own lever_accounting has been caught diverging from "
            f"reality before): touched = {sorted(state.levers_touched_this_run)}."
        )
        if never_touched:
            prompt_text += (
                f" NEVER touched this run = {never_touched}. If your score hasn't been "
                "clearly improving, strongly consider one of these — a lever you haven't "
                "tried yet is a real, unused option, not evidence it wouldn't help."
            )
    return prompt_text


async def _run_lighting_agent(state: _CaseState, prompt_text: str) -> LightingDecision:
    """Capture the current live state as a visual starting point, build
    this attempt's full conversation turn, and run the lighting agent.

    settle=False: this capture is reference-only context for the agent's
    own eyes, never pixel-measured by a guardrail or the judge, so it
    doesn't need the ~85s GI settle wait that post_attempt_capture (the
    one that IS measured) still pays for. Halves the GI-settle cost per
    attempt — see docs/unity-bridge-history.md.

    >>> LLM AGENT CALL <<< — `await Runner.run(agent, prompt)` below is
    the actual model call that decides this attempt's lighting."""
    capture = capture_game_view(settle=False)
    image_url = image_to_data_url(capture.path)
    current_turn = {
        "role": "user",
        "content": [
            {"type": "input_text", "text": prompt_text},
            {"type": "input_image", "image_url": image_url},
        ],
    }
    prompt = state.attempt_history + [current_turn]
    result = await Runner.run(agent, prompt)
    return result.final_output


def _print_decision_debug(state: _CaseState, decision: LightingDecision) -> None:
    """Debug visibility into what the agent actually decided, BEFORE any
    guardrail can skip the rest of the loop — a rejected attempt's real
    plan must never be invisible in the logs."""
    print(
        f"[attempt {state.attempt}/{MAX_ATTEMPTS}] agent archetype="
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


def _collect_scene_state_this_attempt():
    """Cheap per-attempt agent-lights-only read (see list_agent_lights) —
    everything else in the scene was already captured once in
    state.static_transforms and never needs re-reading mid-case."""
    agent_lights_this_attempt = list_agent_lights(AGENT_LIGHT_PREFIX)
    agent_light_ids_this_scene = {o.instance_id for o in agent_lights_this_attempt}
    return agent_lights_this_attempt, agent_light_ids_this_scene


def _disable_unused_lights(decision: LightingDecision, agent_light_ids_this_scene: set[str]) -> None:
    """Actually disable any of the agent's OWN lights it marked UNUSED
    this attempt — UNUSED only ever applies to agent-created lights, the
    scene's originals are already disabled wholesale."""
    unused_ids_raw = [a.instance_id for a in decision.light_role_assignments if a.role == LightRole.UNUSED]
    unused_ids = [i for i in unused_ids_raw if i in agent_light_ids_this_scene]
    skipped_non_agent_light = set(unused_ids_raw) - agent_light_ids_this_scene
    if skipped_non_agent_light:
        print(f"  [skipped non-agent-light UNUSED assignment(s)] {skipped_non_agent_light}")
    if unused_ids:
        for instance_id in unused_ids:
            set_light_properties(target=instance_id, enabled=False)
        print(f"  [disabled unused] {unused_ids}")


def _collect_real_light_state(agent_lights_this_attempt) -> list[dict]:
    """Ground-truth state for the agent's OWN lights — read inline by
    list_agent_lights() already, no separate per-light
    get_light_properties() call needed. Printed so a rejected attempt's
    real light values are visible in the logs."""
    real_light_state = []
    for o in agent_lights_this_attempt:
        lp = o.light
        if lp is None:
            continue
        print(
            f"  [light] {o.name}: light_type={lp.light_type} intensity={lp.intensity} range={lp.range} "
            f"shadow_type={lp.shadow_type} shadow_strength={lp.shadow_strength} "
            f"color=({lp.color_r:.2f},{lp.color_g:.2f},{lp.color_b:.2f}) bounce_intensity={lp.bounce_intensity}"
        )
        real_light_state.append(
            {
                "instance_id": o.instance_id,
                "name": o.name,
                "light_type": lp.light_type,
                "intensity": lp.intensity,
                "range": lp.range,
                "shadow_type": lp.shadow_type,
                "shadow_strength": lp.shadow_strength,
                "color": [round(lp.color_r or 0.0, 2), round(lp.color_g or 0.0, 2), round(lp.color_b or 0.0, 2)],
                "bounce_intensity": lp.bounce_intensity,
            }
        )
    return real_light_state


def _print_target_vs_real_diagnostics(decision: LightingDecision, real_light_state: list[dict]) -> None:
    """Diagnostic-only prints (no guardrail yet) comparing what the agent
    committed to (target_key_fill_ratio, shadow_strength,
    target_effective_brightness) against the REAL measured values —
    observe real usage before deciding whether any of these are ever
    worth enforcing."""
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

    key_shadow_pairs = [
        (a.shadow_strength, s["shadow_strength"])
        for s in real_light_state
        for a in decision.light_role_assignments
        if a.instance_id == s["instance_id"] and a.role == LightRole.KEY
        and a.shadow_strength is not None and s.get("shadow_strength") is not None
    ]
    for target, real in key_shadow_pairs:
        print(f"  [shadow] target_shadow_strength={target:.2f} real_key_shadow_strength={real:.2f}")

    key_brightness_pairs = [
        (a.target_effective_brightness, s["intensity"] * max(s["color"]) * max(s["bounce_intensity"] or 1.0, 1.0))
        for s in real_light_state
        for a in decision.light_role_assignments
        if a.instance_id == s["instance_id"] and a.role == LightRole.KEY
        and a.target_effective_brightness is not None and s.get("intensity") is not None
    ]
    for target, real in key_brightness_pairs:
        print(f"  [brightness] target_effective_brightness={target:.2f} real_effective_brightness={real:.2f}")


# --- Pre-judge guardrails ---------------------------------------------------

def _check_rotation_fix_compliance(state: _CaseState, decision: LightingDecision, agent_lights_this_attempt) -> bool:
    """Judge->agent rotation feedback loop: if last attempt's judge asked
    for a rotation fix on a light, verify (via real raycast, not the
    agent's claim) that its real aim actually changed. Returns True if
    rejected (caller should `continue`); updates state.last_real_aim_hit
    either way. transforms_by_id merges the once-per-case static objects
    with this attempt's fresh agent lights (names on either side can be
    a rotation target)."""
    transforms_by_id = {**state.static_by_id, **{o.instance_id: o for o in agent_lights_this_attempt}}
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
                a.instance_id in state.key_rotation_fix_pending
                and real_hit is not None
                and real_hit == state.last_real_aim_hit.get(a.instance_id)
            ):
                rotation_fix_violations.append((a.instance_id, real_hit))
            state.last_real_aim_hit[a.instance_id] = real_hit

    if not rotation_fix_violations:
        return False

    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} judge explicitly asked for a rotation "
        f"fix last attempt, but this light still really aims at the SAME object as before "
        f"({rotation_fix_violations}) — rejected before judge call"
    )
    feedback = (
        f"The judge's last recommendation asked you to fix this light's rotation/aim: "
        f"{[v[0] for v in rotation_fix_violations]}. Verified from REAL scene state (not your "
        f"own claim): this light's rotation STILL actually hits the exact same object as last "
        f"attempt ({rotation_fix_violations}) — whatever aim_at_instance_id you stated, the "
        "real rotation never changed. Call aim_light_at with a genuinely DIFFERENT target "
        "object (or set_object_transform with a real new rotation), then confirm your "
        "aim_at_instance_id matches that new real target."
    )
    _reject_attempt(
        state, "rotation_fix_not_applied", feedback, {"violations": rotation_fix_violations},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: rotation fix "
        f"the judge asked for was never actually applied ({rotation_fix_violations}).",
    )
    return True


def _diff_and_record_levers(state: _CaseState, decision: LightingDecision):
    """Deterministic lever-usage diff for this attempt (never trusting the
    agent's own lever_accounting), printed and folded into
    state.levers_touched_this_run / state.prev_lever_snapshot. Returns
    (attempt_levers, created_lights, deleted_lights, new_lever_snapshot)."""
    new_lever_snapshot = _snapshot_lever_state()
    attempt_levers = _diff_levers(state.prev_lever_snapshot, new_lever_snapshot)
    created_lights, deleted_lights = _light_creation_diff(state.prev_lever_snapshot, new_lever_snapshot)
    print(f"  [diff]\n{_describe_lever_diff(state.prev_lever_snapshot, new_lever_snapshot)}")
    state.levers_touched_this_run |= attempt_levers
    state.prev_lever_snapshot = new_lever_snapshot

    self_reported = {lu.lever.value for lu in decision.lever_accounting if lu.changed}
    mismatch = self_reported ^ attempt_levers
    print(
        f"  [levers] verified_changed={sorted(attempt_levers)} "
        f"self_reported_changed={sorted(self_reported)}"
        + (f" MISMATCH={sorted(mismatch)}" if mismatch else "")
    )
    return attempt_levers, created_lights, deleted_lights, new_lever_snapshot


def _print_judge_ack_diagnostics(decision: LightingDecision, attempt_levers: set[str]) -> None:
    """Cross-check judge_feedback_acknowledgments against the SAME
    verified diff — proves the agent engaged with the judge's
    recommendations instead of trusting its own self-report."""
    for ack in decision.judge_feedback_acknowledgments:
        lever_label = ack.lever.value if ack.lever is not None else f"role->{ack.suggested_role.value if ack.suggested_role else '?'}"
        real_lever_touched = ack.lever is not None and ack.lever.value in attempt_levers
        flag = ""
        if ack.addressed and ack.lever is not None and not real_lever_touched:
            flag = " MISMATCH (claimed addressed, lever not actually touched)"
        print(f"  [ack] {ack.light_id or 'scene-wide'}: {lever_label} | addressed={ack.addressed} | {ack.note}{flag}")


def _record_decision_turn(
    state: _CaseState,
    decision: LightingDecision,
    attempt_levers: set[str],
    created_lights: set[str],
    deleted_lights: set[str],
    real_light_state: list[dict],
) -> tuple[str, str]:
    """Append this attempt's real decision as an assistant turn in
    attempt_history. Returns (role_json, state_json) so the judge call
    later can reuse the exact same blocks."""
    role_json, state_json = _build_role_and_state_json(decision, real_light_state)
    state.attempt_history.append(
        {
            "role": "assistant",
            "content": _serialize_decision(
                state.attempt, decision, attempt_levers, created_lights, deleted_lights,
                real_light_state, role_json, state_json,
            ),
        }
    )
    return role_json, state_json


def _check_grading_severity(state: _CaseState, new_lever_snapshot: dict) -> bool:
    """Pre-render guardrail: pure arithmetic on the values just diffed, no
    render/screenshot cost, catches a likely crush before paying for ANY
    image capture or judge call."""
    severity = _grading_severity(new_lever_snapshot)
    print(f"  [grading] severity={severity:.2f} (floor={GRADING_SEVERITY_FLOOR})")
    if severity < GRADING_SEVERITY_FLOOR:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} grading severity "
        f"{severity:.2f} >= floor {GRADING_SEVERITY_FLOOR} — rejected before "
        "any render/judge call"
    )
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
    _reject_attempt(
        state, "grading_severity", feedback, {"severity": severity},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"grading severity {severity:.2f} too high (likely crush).",
    )
    return True


def _check_transform_touched(state: _CaseState, attempt_levers: set[str]) -> bool:
    """Hard guardrail: at least one light's position/rotation must have
    EVER been changed across the whole case, not just this attempt. One
    waived attempt when it's the correct, minimal response to the range
    guardrail's rejection the attempt before — see docs/unity-bridge-history.md."""
    this_attempt_is_range_only_fix = state.range_only_fix_expected and "falloff_range" in attempt_levers
    state.range_only_fix_expected = False  # one-shot: never carries past this check
    if "position" in state.levers_touched_this_run or "rotation" in state.levers_touched_this_run or this_attempt_is_range_only_fix:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} no light's position or rotation has "
        "EVER been changed this case — rejected before judge call"
    )
    feedback = (
        "No light's position or rotation has EVER been changed across this whole case so far "
        "(verified from real scene state, not your own report) — this is now a hard "
        "requirement, not optional. You MUST change at least one light's position or rotation "
        "at some point in this case (it does not have to be THIS specific attempt, if an "
        "earlier attempt already did it you're covered — but none has yet). If the existing "
        "fixtures' positions genuinely can't serve this mood, create_light/create_light_near a "
        "NEW light exactly where the mood needs one instead of only retuning what's already there."
    )
    _reject_attempt(
        state, "no_transform_change", feedback, {},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        "no light position/rotation was ever changed.",
    )
    return True


def _check_emissive_touched(state: _CaseState) -> bool:
    """Hard guardrail, same cumulative pattern as _check_transform_touched
    — only fires when this scene actually has real emissive candidates."""
    emissive_candidates_exist = len(list_emissive_materials()) > 0
    if not emissive_candidates_exist or "emissive" in state.levers_touched_this_run:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} no emissive material has EVER "
        "been changed this case — rejected before judge call"
    )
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
    _reject_attempt(
        state, "no_emissive_change", feedback, {},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        "no emissive material was ever touched despite real candidates existing.",
    )
    return True


def _check_bounce_intensity_touched(state: _CaseState, decision: LightingDecision, real_light_state: list[dict]) -> bool:
    """Hard guardrail, GI scenes only: the real KEY light's bounce_intensity
    must have been pushed meaningfully above Unity's inert default at some
    point — checked against CURRENT REAL STATE, not this attempt's diff."""
    key_bounce_intensities = [
        s.get("bounce_intensity") for s in real_light_state
        for a in decision.light_role_assignments
        if a.instance_id == s["instance_id"] and a.role == LightRole.KEY
    ]
    key_bounce_intensity_used = any(bi is not None and bi > 3.0 for bi in key_bounce_intensities)
    if not scene_has_active_scgi() or key_bounce_intensity_used:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} no real KEY light has a meaningful "
        f"bounce_intensity on a GI-enabled scene (current KEY bounce_intensity(s)="
        f"{key_bounce_intensities or 'none'}) — rejected before judge call"
    )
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
    _reject_attempt(
        state, "no_bounce_intensity_change", feedback, {"key_bounce_intensities": key_bounce_intensities},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        "no KEY light ever had a meaningful bounce_intensity on a GI-enabled scene.",
    )
    return True


def _check_real_key_light_exists(state: _CaseState, decision: LightingDecision, real_light_state: list[dict]) -> bool:
    """Cheap, early guardrail: at least one role=KEY assignment must
    resolve to a REAL light that actually exists this attempt, for EVERY
    archetype, not just high-contrast ones."""
    real_light_ids_this_attempt = {s["instance_id"] for s in real_light_state}
    has_real_key = any(
        a.role == LightRole.KEY and a.instance_id in real_light_ids_this_attempt
        for a in decision.light_role_assignments
    )
    if has_real_key:
        return False
    claimed_key_ids = [a.instance_id for a in decision.light_role_assignments if a.role == LightRole.KEY]
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} no real KEY light exists "
        f"(claimed KEY id(s)={claimed_key_ids or 'none'}, none resolve to a real light "
        "this attempt) — skipping judge call"
    )
    feedback = (
        f"You claimed KEY role(s) for {claimed_key_ids or 'nothing'}, but none of those "
        "resolve to a REAL light that actually exists in the scene right now (verified "
        "from real state, not your own report) — either you never called create_light/"
        "create_light_near this attempt, or you referenced an id that doesn't exist. Every "
        "mood needs at least one real KEY light carving a real focal brightness zone, even "
        "low-contrast moods. Call create_light/create_light_near FIRST, use the REAL id it "
        "returns in light_role_assignments, never invent a placeholder id."
    )
    _reject_attempt(
        state, "no_real_key_light", feedback, {"claimed_key_ids": claimed_key_ids},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"no real KEY light exists (claimed {claimed_key_ids or 'none'}).",
    )
    return True


# --- Render-dependent guardrails ---------------------------------------------

def _check_frame_visibility_guardrail(state: _CaseState, post_attempt_capture) -> bool:
    """Code decides whether the actual rendered pixels are even visible,
    BEFORE paying for the judge LLM call — a compound stack of
    individually-reasonable changes can still render to near-black."""
    visibility = check_frame_visibility(post_attempt_capture.path)
    if visibility.visible:
        return False
    print(
        f"[guardrail] frame unreadable after attempt {state.attempt}/{MAX_ATTEMPTS} "
        f"(mean_brightness={visibility.mean_brightness}/255, "
        f"pct_near_black={visibility.pct_near_black}%) — skipping judge call"
    )
    feedback = (
        f"Your last change made the scene nearly completely black/unreadable "
        f"(mean brightness {visibility.mean_brightness}/255, "
        f"{visibility.pct_near_black}% of pixels near-black). This is NOT a valid "
        "interpretation of any mood — the scene's content must still be visible. "
        "Pull back exposure/vignette/fog/light intensity until content is visible "
        "again, then re-apply the mood more moderately — commit to the mood through "
        "color/contrast/shadow shape, not by erasing the image."
    )
    _reject_attempt(
        state, "visibility", feedback,
        {"mean_brightness": visibility.mean_brightness, "pct_near_black": visibility.pct_near_black},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected by "
        f"the visibility guardrail (frame unreadable: "
        f"mean_brightness={visibility.mean_brightness}/255).",
        captured=post_attempt_capture,
    )
    return True


def _check_contrast_dominance_and_range(
    state: _CaseState, decision: LightingDecision, post_attempt_capture, light_by_id: dict
) -> bool:
    """Only runs for requires_high_contrast moods, each check only runs
    once the previous one passed: real brightness-spread, then
    (non-HORROR) key-never-exceeds-baseline, then KEY range-vs-room-
    diagonal (HORROR gets the opposite ceiling rule from everyone else).
    light_by_id reuses this attempt's already-fetched real_light_state —
    no fresh get_light_properties() calls. See docs/unity-bridge-history.md."""
    contrast = check_frame_contrast(post_attempt_capture.path)
    if not contrast.has_real_contrast:
        spread_ok = contrast.spread >= CONTRAST_SPREAD_FLOOR
        print(
            f"[guardrail] frame failed contrast check after attempt "
            f"{state.attempt}/{MAX_ATTEMPTS} (p10={contrast.p10}, p90={contrast.p90}, "
            f"spread={contrast.spread}, spread_floor={CONTRAST_SPREAD_FLOOR}, "
            f"p10_ceiling={P10_CEILING}) — skipping judge call"
        )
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
        _reject_attempt(
            state, "contrast", feedback, {"p10": contrast.p10, "p90": contrast.p90, "spread": contrast.spread},
            f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected by "
            f"the contrast guardrail (too flat for a high-contrast mood: spread="
            f"{contrast.spread}, needed {CONTRAST_SPREAD_FLOOR}+).",
            captured=post_attempt_capture,
        )
        return True

    if decision.mood_breakdown.strategy_archetype != StrategyArchetype.HORROR:
        baseline_brightness = get_baseline_brightness()
        if baseline_brightness is not None:
            required_p90 = baseline_brightness.p90 * KEY_LIGHT_P90_LIFT_FLOOR
            if contrast.p90 < required_p90:
                print(
                    f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} key light never exceeded "
                    f"baseline brightness (p90={contrast.p90} < required {required_p90:.1f}, "
                    f"baseline_p90={baseline_brightness.p90}) — skipping judge call"
                )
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
                _reject_attempt(
                    state, "key_light_p90_lift", feedback,
                    {"p90": contrast.p90, "baseline_p90": baseline_brightness.p90, "required_p90": required_p90},
                    f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                    f"key light never exceeded baseline brightness (p90={contrast.p90}, "
                    f"needed {required_p90:.1f}).",
                    captured=post_attempt_capture,
                )
                return True

    key_assignments = [a for a in decision.light_role_assignments if a.role == LightRole.KEY]
    if not key_assignments:
        return False

    view_bounds = get_camera_view_bounds()
    required_diagonal = view_bounds.diagonal if view_bounds is not None else get_scene_bounds().diagonal
    bounds_label = "room (camera view)" if view_bounds is not None else "scene (whole-scene fallback)"

    if decision.mood_breakdown.strategy_archetype == StrategyArchetype.HORROR:
        wrong_type = [
            (a.instance_id, real_type)
            for a in key_assignments
            if (real_type := light_by_id.get(a.instance_id, {}).get("light_type")) not in ("Spot", "Point")
        ]
        if wrong_type:
            print(
                f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} HORROR KEY light_type "
                f"must be Spot or Point (for a real contained pool), not what it actually "
                f"is ({wrong_type}) — skipping judge call"
            )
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
            _reject_attempt(
                state, "horror_key_not_directional", feedback, {"wrong_type": wrong_type},
                f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                f"HORROR KEY light_type was not Directional ({wrong_type}).",
                captured=post_attempt_capture,
            )
            return True

        ceiling_range = required_diagonal * HORROR_RANGE_DIAGONAL_FRACTION_CEILING
        oversized = [
            (a.instance_id, real_range)
            for a in key_assignments
            if light_by_id.get(a.instance_id, {}).get("light_type") != "Directional"
            and (real_range := light_by_id.get(a.instance_id, {}).get("range")) is not None
            and real_range > ceiling_range * 1.01  # 1% tolerance for a float32 round-trip precision artifact
        ]
        if oversized:
            print(
                f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} HORROR KEY light range too "
                f"large for a contained pool ({oversized}, need <= {ceiling_range:.1f} = "
                f"{HORROR_RANGE_DIAGONAL_FRACTION_CEILING * 100:.0f}% of {bounds_label} "
                f"diagonal {required_diagonal:.1f}) — skipping judge call"
            )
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
            _reject_attempt(
                state, "horror_key_range_too_large", feedback,
                {"oversized": oversized, "ceiling_range": ceiling_range, "diagonal": required_diagonal,
                 "scope": "camera_view" if view_bounds is not None else "whole_scene_fallback"},
                f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                f"HORROR KEY light range too large for a contained pool ({oversized}, needed <= "
                f"{ceiling_range:.1f}).",
                captured=post_attempt_capture,
            )
            state.range_only_fix_expected = True
            return True
    else:
        required_range = required_diagonal * RANGE_DIAGONAL_FRACTION_FLOOR
        undersized = [
            (a.instance_id, real_range)
            for a in key_assignments
            if light_by_id.get(a.instance_id, {}).get("light_type") != "Directional"
            and (real_range := light_by_id.get(a.instance_id, {}).get("range")) is not None
            and real_range < required_range * 0.99
        ]
        if undersized:
            print(
                f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} KEY light range too small "
                f"for the room ({undersized}, need >= {required_range:.1f} = "
                f"{RANGE_DIAGONAL_FRACTION_FLOOR * 100:.0f}% of {bounds_label} diagonal {required_diagonal:.1f}) "
                "— skipping judge call"
            )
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
            _reject_attempt(
                state, "key_light_range_too_small", feedback,
                {"undersized": undersized, "required_range": required_range, "diagonal": required_diagonal,
                 "scope": "camera_view" if view_bounds is not None else "whole_scene_fallback"},
                f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
                f"KEY light range too small for the room ({undersized}, needed >= "
                f"{required_range:.1f}).",
                captured=post_attempt_capture,
            )
            state.range_only_fix_expected = True
            return True

    return False


def _check_horror_rim_vs_key(
    state: _CaseState, decision: LightingDecision, post_attempt_capture, light_by_id: dict
) -> bool:
    """HORROR only: a rim/secondary light competing with the key is the
    single most-repeated specific judge complaint on this archetype.
    light_by_id reuses this attempt's already-fetched real_light_state."""
    if decision.mood_breakdown.strategy_archetype != StrategyArchetype.HORROR:
        return False
    rim_assignments = [a for a in decision.light_role_assignments if a.role == LightRole.RIM]
    key_assignments_for_rim_check = [a for a in decision.light_role_assignments if a.role == LightRole.KEY]
    if not (rim_assignments and key_assignments_for_rim_check):
        return False
    key_intensities = [
        v for a in key_assignments_for_rim_check
        if (v := light_by_id.get(a.instance_id, {}).get("intensity")) is not None
    ]
    if not key_intensities:
        return False
    max_key_intensity = max(key_intensities)
    rim_ceiling = max_key_intensity * 0.35 * 1.01  # small tolerance for a float round-trip
    competing_rims = [
        (a.instance_id, real_intensity)
        for a in rim_assignments
        if (real_intensity := light_by_id.get(a.instance_id, {}).get("intensity")) is not None
        and real_intensity > rim_ceiling
    ]
    if not competing_rims:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} HORROR rim light "
        f"competing with key ({competing_rims}, need <= {rim_ceiling:.1f} = "
        f"35% of key intensity {max_key_intensity:.1f}) — skipping judge call"
    )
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
    _reject_attempt(
        state, "horror_rim_competing_with_key", feedback,
        {"competing_rims": competing_rims, "rim_ceiling": rim_ceiling, "max_key_intensity": max_key_intensity},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"HORROR rim light competing with key ({competing_rims}, needed <= "
        f"{rim_ceiling:.1f}).",
        captured=post_attempt_capture,
    )
    return True


def _check_horror_grading_ceiling(state: _CaseState, decision: LightingDecision, post_attempt_capture) -> bool:
    """HORROR only: post_exposure/contrast/fog/vignette ceilings, genuine
    whole-frame-crush prevention independent of GI/ambient."""
    if decision.mood_breakdown.strategy_archetype != StrategyArchetype.HORROR:
        return False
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
    if not grading_violations:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} HORROR grading stack exceeds "
        f"post-GI ceilings ({grading_violations}) — skipping judge call"
    )
    feedback = (
        f"Your current grading values exceed HORROR's post-GI ceilings: "
        f"{grading_violations}. Heavy post_exposure/contrast/fog/vignette crush the "
        "WHOLE frame including the key's own lit pool and any GI bounce it produces, "
        "not just the room's true dark edges. Pull back whichever lever(s) are listed "
        "above to within their ceiling, and let the key light's own pool carry more of "
        "the mood instead."
    )
    _reject_attempt(
        state, "horror_grading_exceeds_post_gi_ceiling", feedback, {"violations": grading_violations},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"HORROR grading stack exceeded post-GI ceilings ({grading_violations}).",
        captured=post_attempt_capture,
    )
    return True


def _check_horror_key_color_dim(
    state: _CaseState, decision: LightingDecision, post_attempt_capture, light_by_id: dict
) -> bool:
    """HORROR only: intensity*color*bounce_intensity combined — pushing
    intensity alone while the color stays near-black still caps out dim.
    light_by_id reuses this attempt's already-fetched real_light_state."""
    if decision.mood_breakdown.strategy_archetype != StrategyArchetype.HORROR:
        return False
    key_assignments_for_color_check = [a for a in decision.light_role_assignments if a.role == LightRole.KEY]
    KEY_EFFECTIVE_BRIGHTNESS_FLOOR = 1.5 * 0.95
    dim_keys = []
    for a in key_assignments_for_color_check:
        entry = light_by_id.get(a.instance_id)
        if entry is None or entry.get("intensity") is None:
            continue
        intensity = entry["intensity"]
        color = entry.get("color") or [0.0, 0.0, 0.0]
        max_channel = max(color)
        bounce = entry.get("bounce_intensity") if entry.get("bounce_intensity") is not None else 1.0
        effective = intensity * max_channel * max(bounce, 1.0)
        if effective < KEY_EFFECTIVE_BRIGHTNESS_FLOOR:
            dim_keys.append((a.instance_id, round(intensity, 2), round(max_channel, 3), round(bounce, 2), round(effective, 3)))
    if not dim_keys:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} HORROR key's intensity x color x bounce "
        f"is too dim to read as dominant ({dim_keys}, need >= {KEY_EFFECTIVE_BRIGHTNESS_FLOOR:.2f}) "
        "— skipping judge call"
    )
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
    _reject_attempt(
        state, "horror_key_color_value_too_dim", feedback,
        {"dim_keys": dim_keys, "floor": KEY_EFFECTIVE_BRIGHTNESS_FLOOR},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"HORROR key's intensity x color too dim ({dim_keys}).",
        captured=post_attempt_capture,
    )
    return True


# --- The judge call and its aftermath ---------------------------------------

def _build_judge_scene_state(
    state: _CaseState,
    decision: LightingDecision,
    role_json: str,
    state_json: str,
    new_lever_snapshot: dict,
    agent_lights_this_attempt,
) -> str:
    """Build the context block handed to the judge — same ground-truth
    role/state JSON the agent's own history gets, plus the agent's
    committed targets (ratio/shadow/brightness) so a gap between stated
    intent and reality is itself visible to score, plus how the agent
    says it addressed the judge's LAST recommendations (cross-checked
    against the real diff already). See docs/unity-bridge-history.md."""
    ack_text = "\n".join(
        f"- {a.light_id or 'scene-wide'}: "
        + (f"lever={a.lever.value}" if a.lever is not None else f"role->{a.suggested_role.value if a.suggested_role else 'unspecified'}")
        + f" | addressed={a.addressed} | {a.note}"
        for a in decision.judge_feedback_acknowledgments
    ) or "(none — attempt 1, or last attempt never reached you)"

    live_scene = state.static_transforms + agent_lights_this_attempt
    spatial_breakdown = load_cached_spatial_breakdown(get_active_scene().path, live_scene=live_scene)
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
    return (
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


async def _call_judge(state: _CaseState, decision: LightingDecision, post_attempt_capture, judge_scene_state: str):
    """Call the judge, record the score, print its verdict + axes +
    recommendations, and update state.key_rotation_fix_pending from its
    rotation recommendations for the NEXT attempt.

    >>> HIDDEN LLM AGENT CALL <<< — judge_mood_match() (judge.py) calls
    `await Runner.run(judge_agent, input_message)` internally. A real
    model call happens here even though the line below just looks like
    a normal async function call."""
    passed, judgement = await judge_mood_match(
        state.task, image_path=post_attempt_capture.path, scene_state=judge_scene_state
    )
    state.scores_this_run.append(judgement.mood_match_score)

    print(
        f"[attempt {state.attempt}/{MAX_ATTEMPTS}] agent archetype={decision.mood_breakdown.strategy_archetype.value} "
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

    state.key_rotation_fix_pending.clear()
    for r in judgement.recommended_levers:
        if r.lever == Lever.ROTATION and r.light_id:
            state.key_rotation_fix_pending.add(r.light_id)
    if state.key_rotation_fix_pending:
        print(f"  [rotation-fix-pending] {sorted(state.key_rotation_fix_pending)} must really change aim next attempt")

    return passed, judgement


def _finish_success(state: _CaseState, judgement, post_attempt_capture) -> str:
    """Case passed — log it, save the result screenshot, build the return string."""
    _log_result(state.task, state.attempt, True, judgement, state.case_name, state.run_started_at, state.guardrail_firings)
    shutil.copyfile(post_attempt_capture.path, state.shot_dir / "result.png")
    shutil.copyfile(post_attempt_capture.path, state.latest_dir / "result.png")
    print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
    return f"Success on attempt {state.attempt}: {judgement.reasoning}"


def _record_judge_feedback_and_maybe_finish(state: _CaseState, judgement, post_attempt_capture) -> None:
    """Append the judge's score/reasoning + recommendations as the next
    user turn (ROTATION recs pulled into their own MUST_FIX block — see
    docs/unity-bridge-history.md for why). On the FINAL attempt, logs the
    failure, saves a result screenshot, and raises _GiveUp."""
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
    state.attempt_history.append(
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
    if state.attempt != MAX_ATTEMPTS:
        return
    _log_result(state.task, state.attempt, False, judgement, state.case_name, state.run_started_at, state.guardrail_firings)
    shutil.copyfile(post_attempt_capture.path, state.shot_dir / "result.png")
    shutil.copyfile(post_attempt_capture.path, state.latest_dir / "result.png")
    print(f"[screenshot] result saved: {post_attempt_capture.path} (+ latest/)")
    raise _GiveUp(f"Gave up after {MAX_ATTEMPTS} attempts. Last judge score={judgement.mood_match_score}: {judgement.reasoning}")


# --- The actual loop ---------------------------------------------------------

async def run(task: str, case_name: str | None = None, scene_path: str | None = None) -> str:
    """The v2 loop, four stages per case:

    1. SCENE SETUP (once, not per attempt): open the right scene, wipe it
       back to its TRUE baseline (deletes any agent lights left over from
       a previous run, restores + re-disables the scene's original
       lights), make sure this scene's one-time spatial breakdown is cached.
    2. Per attempt, up to MAX_ATTEMPTS: ask the lighting agent for a
       decision, then read back what it ACTUALLY did in Unity — never
       trust its self-report.
    3. Run every deterministic guardrail (cheap, no LLM) against that real
       state. Any guardrail that fires short-circuits straight to the next
       attempt via `continue` — the judge is never called for a rejected attempt.
    4. Only if every guardrail passed: call the judge. Passed -> done.
       Failed -> its feedback is appended to the conversation and the loop
       retries, until MAX_ATTEMPTS runs out and the case gives up.

    See docs/unity-bridge-history.md's "main.py" section for the reasoning
    behind any individual guardrail/constant — this function is
    deliberately just the SEQUENCE of steps, not the reasoning.
    """
    # --- Stage 1: scene setup (once per case, not per attempt) -------------
    _ensure_correct_scene_open(scene_path)  # switch the Editor to the right scene if it isn't already open
    _reset_scene_to_true_baseline()  # wipe any leftover agent lights, restore + disable the scene's originals
    await _compute_scene_spatial_layout()  # calculate (or reuse cached) scene spatial layout — HIDDEN LLM AGENT CALL on a cache miss, see its docstring

    # state is this ONE case's mutable memory across every attempt: the
    # real conversation history fed back to the agent, which levers have
    # EVER been touched this case, any pending judge rotation-fix, scores
    # so far, and the scene's static (non-agent-light) objects cached once
    # at case start — see _CaseState's own docstring for the full field list.
    state = _init_case_state(task, case_name)

    with trace(
        workflow_name="mood_lighting_agent",
        group_id=case_name,  # links repeated runs of the SAME case together in the dashboard
        metadata={"task": task, "case_name": case_name or "adhoc"},
    ) as t:
        print(f"[trace] https://platform.openai.com/traces/trace?trace_id={t.trace_id}")
        try:
            for attempt in range(1, MAX_ATTEMPTS + 1):
                state.attempt = attempt

                # --- Stage 2: ask the lighting agent for this attempt's decision ---
                prompt_text = _build_attempt_prompt(state)
                decision = await _run_lighting_agent(state, prompt_text)  # <<< LLM AGENT CALL (the lighting agent)
                _print_decision_debug(state, decision)

                # --- Read back what the agent ACTUALLY did in Unity (ground
                # truth, never the agent's own claim). "agent lights" means
                # lights the agent itself created this case (named
                # AgentLight_*) — never the scene's own original fixtures,
                # those were disabled once in Stage 1 and never touched again.
                agent_lights_this_attempt, agent_light_ids_this_scene = _collect_scene_state_this_attempt()
                _disable_unused_lights(decision, agent_light_ids_this_scene)
                real_light_state = _collect_real_light_state(agent_lights_this_attempt)
                _print_target_vs_real_diagnostics(decision, real_light_state)

                if _check_rotation_fix_compliance(state, decision, agent_lights_this_attempt):
                    continue

                # A "lever" is one category of scene change the agent can
                # make (position, rotation, intensity, color, falloff_range,
                # emissive, bounce_intensity, ambient, skybox, global_grading
                # — see the Lever enum in agent.py). We diff the real
                # before/after scene state ourselves rather than trusting
                # the agent's own self-reported lever_accounting, which has
                # been caught diverging from reality before.
                attempt_levers, created_lights, deleted_lights, new_lever_snapshot = _diff_and_record_levers(state, decision)
                _print_judge_ack_diagnostics(decision, attempt_levers)

                # Append this attempt's decision + the VERIFIED diff above as
                # a real conversation turn, so next attempt's history matches
                # ground truth instead of the agent's own possibly-wrong report.
                role_json, state_json = _record_decision_turn(
                    state, decision, attempt_levers, created_lights, deleted_lights, real_light_state
                )

                # --- Stage 3a: pre-render guardrails — pure arithmetic/state
                # checks, no screenshot or judge call paid for yet. Any one
                # that fires skips straight to the next attempt.
                if _check_grading_severity(state, new_lever_snapshot):  # is the post-processing stack about to crush the frame?
                    continue
                if _check_transform_touched(state, attempt_levers):  # has any light's position/rotation EVER moved this case?
                    continue
                if _check_emissive_touched(state):  # has any emissive material EVER been touched this case?
                    continue
                if _check_bounce_intensity_touched(state, decision, real_light_state):  # GI scenes: has the KEY's bounce_intensity EVER been raised?
                    continue
                if _check_real_key_light_exists(state, decision, real_light_state):  # does a role=KEY assignment resolve to a REAL light?
                    continue

                post_attempt_capture = capture_game_view()  # only now, after every cheap check passed, pay for a real render

                # --- Stage 3b: render-dependent guardrails — need the
                # actual rendered pixels, so they run after capture above.
                if _check_frame_visibility_guardrail(state, post_attempt_capture):  # did the frame go unreadably dark?
                    continue
                light_by_id = {s["instance_id"]: s for s in real_light_state}  # instance_id -> real light dict, reused by every check below
                if decision.mood_breakdown.requires_high_contrast:
                    if _check_contrast_dominance_and_range(state, decision, post_attempt_capture, light_by_id):  # flat frame / key too dim / key range wrong for the room?
                        continue
                if _check_horror_rim_vs_key(state, decision, post_attempt_capture, light_by_id):  # HORROR: is the rim light rivaling the key?
                    continue
                if _check_horror_grading_ceiling(state, decision, post_attempt_capture):  # HORROR: has grading crushed the whole frame?
                    continue
                if _check_horror_key_color_dim(state, decision, post_attempt_capture, light_by_id):  # HORROR: is intensity*color*bounce still too dim?
                    continue

                # --- Stage 4: every guardrail passed — now, and only now, call the judge ---
                judge_scene_state = _build_judge_scene_state(
                    state, decision, role_json, state_json, new_lever_snapshot, agent_lights_this_attempt
                )
                passed, judgement = await _call_judge(state, decision, post_attempt_capture, judge_scene_state)  # <<< HIDDEN LLM AGENT CALL (the judge)
                if passed:
                    return _finish_success(state, judgement, post_attempt_capture)
                _record_judge_feedback_and_maybe_finish(state, judgement, post_attempt_capture)

            raise AssertionError("unreachable: loop always returns/raises on its last iteration")
        except _GiveUp as e:
            return e.message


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
