"""
main.py — the actual entry point. Ties together case_state, guardrails,
prompts, tools, agent, judge.

v2 loop: run the lighting agent -> deterministic guardrails -> judge the
result -> if it passed, stop; if not, feed the judge's own notes back into
the next attempt -> retry, up to MAX_ATTEMPTS -> give up and report the
last judgement if still failing. Each retry re-reads the CURRENT live
scene state, not the original state.

2026-12-03, Eran's call: split out of what used to be one 1,680-line
file into four: case_state.py (per-case mutable state + lever-usage
diffing + logging), guardrails.py (every deterministic check), prompts.py
(every piece of prose fed to the agent/judge), and this file
(orchestration only). See docs/unity-bridge-history.md's "main.py"
section for the reasoning behind any individual guardrail/constant.

Usage:
    uv run python src/unity_mood_lighting_agent/main.py "your task here"
    uv run python src/unity_mood_lighting_agent/main.py
    (prompts for the task if not given as an argument)
"""

import asyncio
import json
import shutil
import sys

from agents import Runner, trace
from dotenv import load_dotenv

from unity_mood_lighting_agent import guardrails, prompts
from unity_mood_lighting_agent.agent import LightingDecision, Lever, LightRole, agent, get_scene_context
from unity_mood_lighting_agent.case_state import (
    MAX_ATTEMPTS,
    _CaseState,
    _diff_and_record_levers,
    _GiveUp,
    _init_case_state,
    _log_result,
)
from unity_mood_lighting_agent.judge import judge_mood_match
from unity_mood_lighting_agent.spatial_agent import (
    ensure_spatial_breakdown,
    format_spatial_breakdown_for_prompt,
    load_cached_spatial_breakdown,
)
from unity_mood_lighting_agent.tools import AGENT_LIGHT_PREFIX, cleanup_agent_lights
from unity_mood_lighting_agent.unity_capture import capture_game_view
from unity_mood_lighting_agent.unity_cli_utils import image_to_data_url
from unity_mood_lighting_agent.unity_geometry import list_agent_lights
from unity_mood_lighting_agent.unity_lights import set_light_properties
from unity_mood_lighting_agent.unity_scene import get_active_scene, open_scene
from unity_mood_lighting_agent.unity_scene_baseline import (
    capture_scene_baseline,
    disable_baseline_lights,
    ensure_scene_ready,
    restore_scene_baseline,
)

load_dotenv()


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


# --- Per-attempt steps: build the prompt, run the agent --------------------

def _build_attempt_prompt(state: _CaseState) -> str:
    """This attempt's full prompt: fresh scene context + task, plus
    (attempt 1 only) the exaggerate-first-attempt strategy note, plus
    (if the score stalled) a try-a-different-lever nudge, plus the
    verified lever-usage-so-far summary. See docs/unity-bridge-history.md."""
    prompt_text = f"Current scene objects:\n{get_scene_context()}\n\nTask: {state.task}"
    if state.attempt == 1:
        prompt_text += prompts.first_attempt_strategy_note()
    if len(state.scores_this_run) >= 2 and state.scores_this_run[-1] <= state.scores_this_run[-2]:
        prompt_text += prompts.score_stalled_note()
    if state.levers_touched_this_run:
        never_touched = sorted({lv.value for lv in Lever} - state.levers_touched_this_run)
        prompt_text += prompts.lever_usage_summary(sorted(state.levers_touched_this_run), never_touched)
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
    everything else in the scene was already captured once (see
    case_state._init_case_state) and never needs re-reading mid-case."""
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
    return prompts.judge_scene_state_text(
        decision, role_json, state_json, ack_text, spatial_text,
        target_shadow_strength_text, target_effective_brightness_text, new_lever_snapshot,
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
    user turn (ROTATION recs pulled into their own MUST_FIX block via
    prompts.must_fix_block — see docs/unity-bridge-history.md for why).
    On the FINAL attempt, logs the failure, saves a result screenshot,
    and raises _GiveUp."""
    rotation_recs = [r for r in judgement.recommended_levers if r.lever == Lever.ROTATION]
    other_recs = [r for r in judgement.recommended_levers if r.lever != Lever.ROTATION]
    text = prompts.judge_feedback_turn_text(
        judgement.mood_match_score,
        judgement.reasoning,
        prompts.must_fix_block(rotation_recs),
        prompts.other_recommendations_block(other_recs),
    )
    state.attempt_history.append({"role": "user", "content": [{"type": "input_text", "text": text}]})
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
    # at case start — see _CaseState's own docstring (case_state.py) for
    # the full field list.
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

                if guardrails.check_rotation_fix_compliance(state, decision, agent_lights_this_attempt):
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
                if guardrails.check_grading_severity(state, new_lever_snapshot):  # is the post-processing stack about to crush the frame?
                    continue
                if guardrails.check_transform_touched(state, attempt_levers):  # has any light's position/rotation EVER moved this case?
                    continue
                if guardrails.check_emissive_touched(state):  # has any emissive material EVER been touched this case?
                    continue
                if guardrails.check_bounce_intensity_touched(state, decision, real_light_state):  # GI scenes: has the KEY's bounce_intensity EVER been raised?
                    continue
                if guardrails.check_real_key_light_exists(state, decision, real_light_state):  # does a role=KEY assignment resolve to a REAL light?
                    continue

                post_attempt_capture = capture_game_view()  # only now, after every cheap check passed, pay for a real render

                # --- Stage 3b: render-dependent guardrails — need the
                # actual rendered pixels, so they run after capture above.
                if guardrails.check_frame_visibility_guardrail(state, post_attempt_capture):  # did the frame go unreadably dark?
                    continue
                light_by_id = {s["instance_id"]: s for s in real_light_state}  # instance_id -> real light dict, reused by every check below
                if decision.mood_breakdown.requires_high_contrast:
                    if guardrails.check_contrast_dominance_and_range(state, decision, post_attempt_capture, light_by_id):  # flat frame / key too dim / key range wrong for the room?
                        continue
                if guardrails.check_horror_rim_vs_key(state, decision, post_attempt_capture, light_by_id):  # HORROR: is the rim light rivaling the key?
                    continue
                if guardrails.check_horror_grading_ceiling(state, decision, post_attempt_capture):  # HORROR: has grading crushed the whole frame?
                    continue
                if guardrails.check_horror_key_color_dim(state, decision, post_attempt_capture, light_by_id):  # HORROR: is intensity*color*bounce still too dim?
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
