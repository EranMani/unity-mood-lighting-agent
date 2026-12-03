"""case_state.py — per-case mutable state, deterministic lever-usage
diffing, and run-result logging. The foundational module for main.py's
loop: has no dependency on guardrails.py or main.py itself, so both can
import from here without a circular import.

History (the lever-diffing rationale, the N+1 per-light fixes, the
screenshot-folder-per-run fix) lives in docs/unity-bridge-history.md's
"main.py" section.
"""

import json
import os
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from unity_mood_lighting_agent.tools import AGENT_LIGHT_PREFIX
from unity_mood_lighting_agent.unity_capture import capture_game_view
from unity_mood_lighting_agent.unity_emissive import list_emissive_materials
from unity_mood_lighting_agent.unity_geometry import list_agent_lights, list_scene_transforms
from unity_mood_lighting_agent.unity_post_processing import get_ambient, get_color_adjustments, get_fog, get_vignette
from unity_mood_lighting_agent.unity_skybox import get_skybox

MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS_DIAGNOSTIC_OVERRIDE", 3))  # permanent default stays 3; override is a one-off diagnostic knob, not a config to leave set
REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_PATH = REPO_ROOT / "logs" / "mood_test_log.jsonl"
SCREENSHOTS_DIR = REPO_ROOT / "screenshots"

# --- Guardrail constants — see docs/unity-bridge-history.md's "main.py" section for calibration history ---
# Kept here (not in guardrails.py) so main.py can import them without creating a
# main.py <-> guardrails.py circular dependency; guardrails.py imports them from here too.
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


def _diff_and_record_levers(state: "_CaseState", decision) -> tuple[set[str], set[str], set[str], dict]:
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


def _log_result(
    task: str,
    attempts_used: int,
    passed: bool,
    judgement,
    case_name: str | None = None,
    run_timestamp: datetime | None = None,
    guardrail_firings: list | None = None,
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
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _log_guardrail_rejection(
    task: str,
    attempt: int,
    guardrail_name: str,
    details: dict,
    case_name: str | None = None,
    run_timestamp: datetime | None = None,
    all_firings: list | None = None,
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
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _slugify(task: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", task.lower()).strip("_")
    return slug[:40] or "adhoc"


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
    attempt_history: list = field(default_factory=list)
    prev_lever_snapshot: dict = field(default_factory=dict)
    levers_touched_this_run: set = field(default_factory=set)
    guardrail_firings: list = field(default_factory=list)
    key_rotation_fix_pending: set = field(default_factory=set)
    last_real_aim_hit: dict = field(default_factory=dict)
    range_only_fix_expected: bool = False
    scores_this_run: list = field(default_factory=list)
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
    # main.py's _collect_scene_state_this_attempt() docstring for why this
    # is safe: everything except agent lights is truly static within a
    # single Editor session, instance_ids included.
    all_transforms = list_scene_transforms()
    state.static_transforms = [
        o for o in all_transforms if not (o.is_light and o.name.startswith(AGENT_LIGHT_PREFIX))
    ]
    state.static_by_id = {o.instance_id: o for o in state.static_transforms}
    return state
