"""guardrails.py — every deterministic (no-LLM) check main.py's attempt
loop runs before (sometimes instead of) calling the judge. Each function
takes the state/decision/data it needs, prints its own verdict, and —
on a real rejection — appends feedback (from prompts.py) and calls
_reject_attempt() (case_state.py), returning True so the caller's
`continue` skips straight to the next attempt.

History (every threshold's calibration, every real bug a guardrail was
added to catch) lives in docs/unity-bridge-history.md's "main.py" section.
"""

from unity_mood_lighting_agent import prompts
from unity_mood_lighting_agent.agent import LightingDecision, LightRole, StrategyArchetype
from unity_mood_lighting_agent.case_state import (
    GRADING_SEVERITY_FLOOR,
    HORROR_RANGE_DIAGONAL_FRACTION_CEILING,
    KEY_LIGHT_P90_LIFT_FLOOR,
    MAX_ATTEMPTS,
    RANGE_DIAGONAL_FRACTION_FLOOR,
    _CaseState,
    _grading_severity,
    _reject_attempt,
)
from unity_mood_lighting_agent.frame_metrics import CONTRAST_SPREAD_FLOOR, P10_CEILING, check_frame_contrast, check_frame_visibility
from unity_mood_lighting_agent.unity_capture import scene_has_active_scgi
from unity_mood_lighting_agent.unity_emissive import list_emissive_materials
from unity_mood_lighting_agent.unity_geometry import check_rotation_aims_at_geometry, get_camera_view_bounds, get_scene_bounds
from unity_mood_lighting_agent.unity_post_processing import get_color_adjustments, get_fog, get_vignette
from unity_mood_lighting_agent.unity_scene_baseline import get_baseline_brightness


# --- Pre-judge guardrails ---------------------------------------------------

def check_rotation_fix_compliance(state: _CaseState, decision: LightingDecision, agent_lights_this_attempt) -> bool:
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
    _reject_attempt(
        state, "rotation_fix_not_applied", prompts.rotation_fix_not_applied_feedback(rotation_fix_violations),
        {"violations": rotation_fix_violations},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: rotation fix "
        f"the judge asked for was never actually applied ({rotation_fix_violations}).",
    )
    return True


def check_grading_severity(state: _CaseState, new_lever_snapshot: dict) -> bool:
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
    _reject_attempt(
        state, "grading_severity", prompts.grading_severity_feedback(severity), {"severity": severity},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"grading severity {severity:.2f} too high (likely crush).",
    )
    return True


def check_transform_touched(state: _CaseState, attempt_levers: set) -> bool:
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
    _reject_attempt(
        state, "no_transform_change", prompts.no_transform_change_feedback(), {},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        "no light position/rotation was ever changed.",
    )
    return True


def check_emissive_touched(state: _CaseState) -> bool:
    """Hard guardrail, same cumulative pattern as check_transform_touched
    — only fires when this scene actually has real emissive candidates."""
    emissive_candidates_exist = len(list_emissive_materials()) > 0
    if not emissive_candidates_exist or "emissive" in state.levers_touched_this_run:
        return False
    print(
        f"[guardrail] attempt {state.attempt}/{MAX_ATTEMPTS} no emissive material has EVER "
        "been changed this case — rejected before judge call"
    )
    _reject_attempt(
        state, "no_emissive_change", prompts.no_emissive_change_feedback(), {},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        "no emissive material was ever touched despite real candidates existing.",
    )
    return True


def check_bounce_intensity_touched(state: _CaseState, decision: LightingDecision, real_light_state: list) -> bool:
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
    _reject_attempt(
        state, "no_bounce_intensity_change", prompts.no_bounce_intensity_change_feedback(),
        {"key_bounce_intensities": key_bounce_intensities},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        "no KEY light ever had a meaningful bounce_intensity on a GI-enabled scene.",
    )
    return True


def check_real_key_light_exists(state: _CaseState, decision: LightingDecision, real_light_state: list) -> bool:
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
    _reject_attempt(
        state, "no_real_key_light", prompts.no_real_key_light_feedback(claimed_key_ids), {"claimed_key_ids": claimed_key_ids},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"no real KEY light exists (claimed {claimed_key_ids or 'none'}).",
    )
    return True


# --- Render-dependent guardrails ---------------------------------------------

def check_frame_visibility_guardrail(state: _CaseState, post_attempt_capture) -> bool:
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
    _reject_attempt(
        state, "visibility", prompts.visibility_feedback(visibility.mean_brightness, visibility.pct_near_black),
        {"mean_brightness": visibility.mean_brightness, "pct_near_black": visibility.pct_near_black},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected by "
        f"the visibility guardrail (frame unreadable: "
        f"mean_brightness={visibility.mean_brightness}/255).",
        captured=post_attempt_capture,
    )
    return True


def check_contrast_dominance_and_range(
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
        _reject_attempt(
            state, "contrast", prompts.contrast_feedback(contrast, spread_ok, CONTRAST_SPREAD_FLOOR, P10_CEILING),
            {"p10": contrast.p10, "p90": contrast.p90, "spread": contrast.spread},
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
                _reject_attempt(
                    state, "key_light_p90_lift",
                    prompts.key_light_p90_lift_feedback(contrast, baseline_brightness.p90, required_p90),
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
            _reject_attempt(
                state, "horror_key_not_directional", prompts.horror_key_not_directional_feedback(wrong_type),
                {"wrong_type": wrong_type},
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
            _reject_attempt(
                state, "horror_key_range_too_large",
                prompts.horror_key_range_too_large_feedback(
                    oversized, ceiling_range, HORROR_RANGE_DIAGONAL_FRACTION_CEILING, required_diagonal
                ),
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
            _reject_attempt(
                state, "key_light_range_too_small",
                prompts.key_light_range_too_small_feedback(
                    undersized, required_range, RANGE_DIAGONAL_FRACTION_FLOOR, required_diagonal
                ),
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


def check_horror_rim_vs_key(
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
    _reject_attempt(
        state, "horror_rim_competing_with_key",
        prompts.horror_rim_competing_with_key_feedback(competing_rims, max_key_intensity),
        {"competing_rims": competing_rims, "rim_ceiling": rim_ceiling, "max_key_intensity": max_key_intensity},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"HORROR rim light competing with key ({competing_rims}, needed <= "
        f"{rim_ceiling:.1f}).",
        captured=post_attempt_capture,
    )
    return True


def check_horror_grading_ceiling(state: _CaseState, decision: LightingDecision, post_attempt_capture) -> bool:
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
    _reject_attempt(
        state, "horror_grading_exceeds_post_gi_ceiling",
        prompts.horror_grading_exceeds_post_gi_ceiling_feedback(grading_violations),
        {"violations": grading_violations},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"HORROR grading stack exceeded post-GI ceilings ({grading_violations}).",
        captured=post_attempt_capture,
    )
    return True


def check_horror_key_color_dim(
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
    _reject_attempt(
        state, "horror_key_color_value_too_dim", prompts.horror_key_color_value_too_dim_feedback(dim_keys),
        {"dim_keys": dim_keys, "floor": KEY_EFFECTIVE_BRIGHTNESS_FLOOR},
        f"Gave up after {MAX_ATTEMPTS} attempts. Final attempt was rejected: "
        f"HORROR key's intensity x color too dim ({dim_keys}).",
        captured=post_attempt_capture,
    )
    return True
