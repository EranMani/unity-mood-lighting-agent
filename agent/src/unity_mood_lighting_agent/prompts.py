"""prompts.py — every piece of prose fed back to the lighting agent or
built for the judge, collected in one place so tone/wording can be
reviewed and edited without touching guardrail or orchestration logic.

Each function takes exactly the data its caller already computed — no
re-deriving numbers here. This is a pure text-formatting layer; the
guardrail/orchestration code that calls it stays the one source of
truth for WHY a message fires and what values go into it, so a
threshold changing there can't silently leave this file's wording
describing the old number. See docs/unity-bridge-history.md for the
reasoning behind any given guardrail's message.
"""


# --- Per-attempt prompt pieces (main.py's _build_attempt_prompt) -----------

def first_attempt_strategy_note() -> str:
    """Attempt-1-only nudge: push the key light hard on the first try
    rather than starting timid."""
    return (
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


def score_stalled_note() -> str:
    """Score didn't improve (or got worse) since the last attempt — nudge
    toward a different lever instead of pushing the same one harder."""
    return (
        "\n\nNOTE: your score did NOT improve (or got worse) on the last "
        "attempt despite the change you made. Pushing the same lever "
        "harder is not working \u2014 try a DIFFERENT lever this time (e.g. if "
        "you've been adding/intensifying lights, try color grading/vignette/"
        "fog instead, or vice versa; or change composition \u2014 fewer, more "
        "deliberate color choices instead of more lights)."
    )


def lever_usage_summary(touched: list, never_touched: list) -> str:
    """Verified (never self-reported) lever usage so far this case."""
    text = (
        f"\n\nVERIFIED lever usage so far this run (from real scene-state diffs, "
        f"NOT self-report — your own lever_accounting has been caught diverging from "
        f"reality before): touched = {touched}."
    )
    if never_touched:
        text += (
            f" NEVER touched this run = {never_touched}. If your score hasn't been "
            "clearly improving, strongly consider one of these — a lever you haven't "
            "tried yet is a real, unused option, not evidence it wouldn't help."
        )
    return text


# --- Guardrail rejection feedback (guardrails.py) ---------------------------

def rotation_fix_not_applied_feedback(rotation_fix_violations: list) -> str:
    return (
        f"The judge's last recommendation asked you to fix this light's rotation/aim: "
        f"{[v[0] for v in rotation_fix_violations]}. Verified from REAL scene state (not your "
        f"own claim): this light's rotation STILL actually hits the exact same object as last "
        f"attempt ({rotation_fix_violations}) — whatever aim_at_instance_id you stated, the "
        "real rotation never changed. Call aim_light_at with a genuinely DIFFERENT target "
        "object (or set_object_transform with a real new rotation), then confirm your "
        "aim_at_instance_id matches that new real target."
    )


def grading_severity_feedback(severity: float) -> str:
    return (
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


def no_transform_change_feedback() -> str:
    return (
        "No light's position or rotation has EVER been changed across this whole case so far "
        "(verified from real scene state, not your own report) — this is now a hard "
        "requirement, not optional. You MUST change at least one light's position or rotation "
        "at some point in this case (it does not have to be THIS specific attempt, if an "
        "earlier attempt already did it you're covered — but none has yet). If the existing "
        "fixtures' positions genuinely can't serve this mood, create_light/create_light_near a "
        "NEW light exactly where the mood needs one instead of only retuning what's already there."
    )


def no_emissive_change_feedback() -> str:
    return (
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


def no_bounce_intensity_change_feedback() -> str:
    return (
        "Your KEY light's real bounce_intensity (verified from real scene state, not your "
        "own report) is still at or near Unity's inert default — this scene has real-time "
        "Surface Cache GI active, and a meaningful bounce_intensity on your KEY is now a "
        "hard requirement here, not optional. With GI live, bounce_intensity is the KEY's "
        "real dominance lever, not direct intensity — see your instructions' INTENSITY VS "
        "BOUNCE_INTENSITY guidance (direct ~1.0-2.5, bounce_intensity ~5-8x as a starting "
        "point per real settled A/B testing on this scene, not a hard target). You MUST call "
        "set_light_properties with a real bounce_intensity change on your KEY light."
    )


def no_real_key_light_feedback(claimed_key_ids: list) -> str:
    return (
        f"You claimed KEY role(s) for {claimed_key_ids or 'nothing'}, but none of those "
        "resolve to a REAL light that actually exists in the scene right now (verified "
        "from real state, not your own report) — either you never called create_light/"
        "create_light_near this attempt, or you referenced an id that doesn't exist. Every "
        "mood needs at least one real KEY light carving a real focal brightness zone, even "
        "low-contrast moods. Call create_light/create_light_near FIRST, use the REAL id it "
        "returns in light_role_assignments, never invent a placeholder id."
    )


def visibility_feedback(mean_brightness: float, pct_near_black: float) -> str:
    return (
        f"Your last change made the scene nearly completely black/unreadable "
        f"(mean brightness {mean_brightness}/255, "
        f"{pct_near_black}% of pixels near-black). This is NOT a valid "
        "interpretation of any mood — the scene's content must still be visible. "
        "Pull back exposure/vignette/fog/light intensity until content is visible "
        "again, then re-apply the mood more moderately — commit to the mood through "
        "color/contrast/shadow shape, not by erasing the image."
    )


def contrast_feedback(contrast, spread_ok: bool, spread_floor: float, p10_ceiling: float) -> str:
    """contrast: a CheckFrameContrast result (reads .spread/.p10/.p90)."""
    if not spread_ok:
        return (
            f"Your last change produced a frame with brightness spread={contrast.spread} "
            f"(p10={contrast.p10}, p90={contrast.p90}/255) — too flat for a high-contrast "
            f"mood, which needs at least {spread_floor} spread between its darkest "
            "and brightest zones. This usually means no single light is genuinely dominant "
            "(push ONE light's intensity clearly above the room's baseline and shrink its "
            "range to a tight pool) or global grading is flattening the differential the "
            "lights created (ease off post_exposure/contrast/vignette/fog and let the light "
            "itself create the contrast)."
        )
    return (
        f"Your last change has a wide brightness spread ({contrast.spread}) but its "
        f"darkest zone (p10={contrast.p10}/255) still isn't actually dark enough — a "
        f"high-contrast mood needs its dark zone at or below {p10_ceiling}/255. A wide "
        "spread from a generally bright, evenly-lit room with natural material variance "
        "is NOT the same as real dramatic falloff. Pull back the OTHER lights' intensity/"
        "range much further (near-off, not just dimmer) so large areas of the frame are "
        "genuinely near-black, not just dimmer than your key light."
    )


def key_light_p90_lift_feedback(contrast, baseline_p90: float, required_p90: float) -> str:
    return (
        f"Your last change has real spread/darkness (p10={contrast.p10}, "
        f"spread={contrast.spread}), but its BRIGHT zone (p90={contrast.p90}/255) "
        f"never actually got brighter than this scene's own UNTOUCHED baseline "
        f"(p90={baseline_p90}/255, {required_p90:.1f} required). A key light "
        "that's supposedly 'dominant' but dimmer than the room's own unlit highlight "
        "reads as 'the scene got dimmed', not 'a dramatic light was added' — this is "
        "the exact failure a judge will call underexposed/flat. Push your key light's "
        "intensity and/or narrow its range further so it genuinely outshines the "
        "baseline in its own pool, and check whether global grading (post_exposure/"
        "contrast/vignette) is eating the gain the light created."
    )


def horror_key_not_directional_feedback(wrong_type: list) -> str:
    return (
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


def horror_key_range_too_large_feedback(
    oversized: list, ceiling_range: float, ceiling_fraction: float, required_diagonal: float
) -> str:
    return (
        f"Your claimed KEY light(s) {[u[0] for u in oversized]} have range(s) "
        f"{[u[1] for u in oversized]}, but horror's key must stay a SMALL, contained "
        f"pool, at most {ceiling_range:.1f} ({ceiling_fraction * 100:.0f}% "
        f"of the room diagonal {required_diagonal:.1f}), not a room-shaping light. This "
        "is the opposite rule from other high-contrast moods — real horror lighting "
        "(Alien, Dead Space, Silent Hill) uses a small isolated pool surrounded by "
        "genuine blackness, not a broad falloff gradient across the floor/walls. "
        "Narrow the range, let fog/vignette/near-zero ambient carry the rest of the room."
    )


def key_light_range_too_small_feedback(
    undersized: list, required_range: float, required_fraction: float, required_diagonal: float
) -> str:
    return (
        f"Your claimed KEY light(s) {[u[0] for u in undersized]} have range(s) "
        f"{[u[1] for u in undersized]}, but the room's diagonal is "
        f"{required_diagonal:.1f} — a KEY light's range needs to be at least "
        f"{required_range:.1f} ({required_fraction * 100:.0f}% of the "
        "diagonal) to actually reach a meaningful portion of the room's floor/"
        "walls. At its current range, this light only lights its own small local "
        "radius — exactly the 'bright dot in the dark' failure, not a real "
        "shadow-shaping key, no matter how high its intensity is. Widen the range "
        "(or reposition it so a wider range still fits the mood) rather than only "
        "raising intensity."
    )


def horror_rim_competing_with_key_feedback(competing_rims: list, max_key_intensity: float) -> str:
    return (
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


def horror_grading_exceeds_post_gi_ceiling_feedback(grading_violations: list) -> str:
    return (
        f"Your current grading values exceed HORROR's post-GI ceilings: "
        f"{grading_violations}. Heavy post_exposure/contrast/fog/vignette crush the "
        "WHOLE frame including the key's own lit pool and any GI bounce it produces, "
        "not just the room's true dark edges. Pull back whichever lever(s) are listed "
        "above to within their ceiling, and let the key light's own pool carry more of "
        "the mood instead."
    )


def horror_key_color_value_too_dim_feedback(dim_keys: list) -> str:
    return (
        f"Your KEY light(s) {[d[0] for d in dim_keys]} have intensity={[d[1] for d in dim_keys]}, "
        f"color brightest channel={[d[2] for d in dim_keys]}, bounce_intensity={[d[3] for d in dim_keys]} "
        f"— combined effective brightness = {[d[4] for d in dim_keys]} is too dim to read as a "
        "dominant source. With real-time GI live, raise bounce_intensity (Unity calls this field "
        "'Indirect Multiplier') to around 8-15x rather than just raising direct intensity — that's "
        "the lever that actually carries dominance now. Alternatively raise the color's brightest "
        "channel (e.g. a saturated cyan like (0.2, 0.8, 0.9), not a near-black navy like "
        "(0.09, 0.19, 0.23)), or raise direct intensity further to compensate."
    )


# --- Judge-facing text (main.py's judge-context + feedback-turn builders) --

def must_fix_block(rotation_recs: list) -> str:
    """Rotation recommendations get pulled into their own top-priority
    block instead of buried among other recommendations — see
    docs/unity-bridge-history.md for why."""
    if not rotation_recs:
        return ""
    lines = "\n".join(f"- {r.light_id or 'scene-wide'}: {r.direction} | why: {r.reason}" for r in rotation_recs)
    return (
        "\n\nMUST_FIX (top priority this attempt, verified by a real raycast check afterward — "
        "address this even if you also act on recommendations below):\n" + lines
    )


def other_recommendations_block(other_recs: list) -> str:
    if not other_recs:
        return "(none given)"
    return "\n".join(
        f"- {r.light_id or 'scene-wide'}: "
        + (
            f"lever={r.lever.value}"
            if r.lever is not None
            else f"reassign role -> {r.suggested_role.value if r.suggested_role is not None else 'unspecified'}"
        )
        + f" | direction={r.direction} | why: {r.reason}"
        for r in other_recs
    )


def judge_feedback_turn_text(score: int, reasoning: str, must_fix_text: str, recommendations_text: str) -> str:
    return (
        f"JUDGE FEEDBACK:\nScore: {score}/10\n{reasoning}"
        f"{must_fix_text}\n\n"
        f"OTHER RECOMMENDED LEVERS (direction only, you decide magnitude):\n{recommendations_text}"
    )


def judge_scene_state_text(
    decision,
    role_json: str,
    state_json: str,
    ack_text: str,
    spatial_text: str,
    target_shadow_strength_text: str,
    target_effective_brightness_text: str,
    new_lever_snapshot: dict,
) -> str:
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
