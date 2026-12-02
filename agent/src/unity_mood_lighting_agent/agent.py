"""
agent.py — the lighting agent and its tools.

Scene context (list_scene_transforms()) is injected into the prompt by
get_scene_context(), NOT fetched by the agent via a tool call — this is the
locked-in code-vs-agent split from step 5 / README: listing has no
ambiguity, so it's code's job; deciding what to change for a mood is the
agent's job.

Structured output (2026-11-24, Eran's call): the agent itself now returns
LightingDecision instead of free text, same reasoning-first technique
already proven on the judge (judge.py's MoodJudgement). Field order is
generation order — mood_breakdown FIRST forces the agent to commit to a
concrete reading of the task before it reasons about what to change, then
reasoning plans the actual changes, then light_role_assignments/
lever_accounting force exhaustive per-light/per-lever accounting.
changes_summary (free-text self-report, never cross-checked against
anything) was cut 2026-11-29 — the agent's own required `reasoning` field
plus the VERIFIED scene-state diff main.py builds separately already
cover what it used to provide, more reliably.
"""

from enum import Enum
import re

from agents import Agent, ModelSettings
from pydantic import BaseModel, Field

from unity_mood_lighting_agent.spatial_agent import format_spatial_breakdown_for_prompt, load_cached_spatial_breakdown
from unity_mood_lighting_agent.tools import (
    aim_light_at,
    create_light,
    create_light_near,
    delete_light,
    list_skyboxes,
    set_ambient,
    set_color_adjustments,
    set_emissive_properties,
    set_fog,
    set_light_properties,
    set_object_transform,
    set_skybox,
    set_vignette,
)
from unity_mood_lighting_agent.unity_bridge import (
    get_active_scene,
    get_ambient,
    get_baseline_brightness,
    get_baseline_light_summary,
    get_color_adjustments,
    get_fog,
    get_camera_info,
    get_light_properties,
    get_scene_bounds,
    get_scene_palette,
    get_vignette,
    list_scene_transforms,
    BOUNDS_VOLUME_PROMPT_FLOOR,
)

# Must match tools.py's AGENT_LIGHT_PREFIX / unity_bridge.py's _AGENT_LIGHT_PREFIX.
_AGENT_LIGHT_PREFIX = "AgentLight_"


class StrategyArchetype(str, Enum):
    """A small, closed set of lighting-strategy archetypes any mood can
    be classified into, instead of one generic rule set trying (and
    failing) to serve every mood, or a lookup table keyed by literal mood
    strings that only covers moods we've already enumerated. New/unseen
    moods still classify into one of these 4 via the agent's own
    reasoning — this is what makes it generalize."""

    RESTRAINED = "restrained"
    EXPANSIVE = "expansive"
    SOFT_AMBIENT = "soft_ambient"
    NATURALISTIC = "naturalistic"
    HORROR = "horror"  # 2026-11-29, Eran's call: split out of RESTRAINED/THREAT after 3 independent
    # research passes (real cited sources: ASC interviews with Alien/Exorcist/Se7en/Halloween's own
    # cinematographers, Dead Space's own GDC talks, Darkwood/Outlast postmortems, a 2025 EEG
    # fear-response study) converged on the same structural finding: horror is NOT "one dominant key
    # light shaping the whole room with a broad falloff" (that's noir/thriller's actual convention,
    # correctly still under RESTRAINED). Horror is "void framing" — genuine near-total blackness as
    # the default state, with light existing only as small, narrow, disconnected pools/beams that
    # reveal fragments, not the room. See the HORROR archetype bullet below for the full craft rules.


class Lever(str, Enum):
    """Every category of change available this attempt — enum, not free
    text, specifically so LightingDecision can force an explicit
    per-lever accounting (2026-11-25, Eran's call): found live via a
    full-trace diagnostic that the agent kept reaching for the exact
    same 1-2 levers (intensity + global grading) attempt after attempt,
    never touching position/rotation/skybox even once across 5 attempts
    on the same case, DESPITE being told explicitly to 'try a different
    lever' when its score plateaued. Prose nudges alone didn't fix this.
    This enum doesn't teach what each lever does (that's in the
    instructions below) — it forces the agent to go through all of them
    explicitly, every attempt, rather than silently defaulting to a
    narrow habitual subset."""

    POSITION = "position"
    ROTATION = "rotation"
    INTENSITY = "intensity"
    FALLOFF_RANGE = "falloff_range"
    COLOR = "color"
    AMBIENT = "ambient"
    SKYBOX = "skybox"
    GLOBAL_GRADING = "global_grading"  # color_adjustments/vignette/fog together
    EMISSIVE = "emissive"  # set_emissive_properties — a prop's own self-glow, not a Light
    BOUNCE_INTENSITY = "bounce_intensity"  # Light.bounceIntensity ("Indirect Multiplier") — the GI-era dominance lever, separate from direct intensity


class LeverUsage(BaseModel):
    """One lever's accounting for this attempt. changed=False still
    REQUIRES a real reason — 'I didn't need it' is a legitimate reason,
    silently skipping it is not possible with this schema."""

    lever: Lever
    changed: bool
    note: str = Field(description="If changed=True: what you did with this lever. If changed=False: why you judged it unnecessary THIS attempt — be honest, not just 'not needed'.")


class MoodBreakdown(BaseModel):
    """The agent's own concrete interpretation of the task, generated
    FIRST and before any tool calls."""

    strategy_archetype: StrategyArchetype = Field(description="Classify the mood into ONE archetype (see the ARCHETYPES section of your instructions for what each one means and which levers to use).")
    genre: str = Field(description="Short label for the mood, e.g. 'festive holiday party', 'noir detective', 'post-apocalyptic'.")
    # requires_high_contrast simplified from a 3-level ContrastLevel enum (2026-11-29): the only
    # consumer ever branched on 'high' vs 'not high', so this is now a direct bool.
    requires_high_contrast: bool = Field(
        description="True for HORROR and RESTRAINED/THREAT-style moods (noir, thriller, eerie_lab) needing a "
        "real measurable brightness spread; False for everything else (soft_ambient, naturalistic, "
        "restrained/desolate, expansive)."
    )
    target_key_fill_ratio: float = Field(
        description="2026-11-27: the key:fill INTENSITY ratio you're committing to, using the real photography/"
        "cinematography lighting-ratio convention (not a vague percentage) — e.g. 3.0 means your key light's real "
        "intensity should end up ~3x your fill's. Rough guide: ~2-3 for soft/low-contrast moods (soft_ambient, "
        "naturalistic), ~4-6 for medium-contrast (most restrained/desolate moods), ~7-10+ for high-contrast "
        "noir/thriller/eerie_lab. For HORROR specifically (2026-11-29): this ratio barely applies, real fill "
        "should be near-absent, not just subordinate — commit a high placeholder number (15-20+) rather than "
        "trying to hit a literal ratio with a real measured fill light. This is a number you commit to BEFORE "
        "setting light intensities, not a description of what you already did."
    )


class LightRole(str, Enum):
    """Studio-lighting role for a single light. 2026-11-29, Eran's call:
    scope narrowed to AGENT-CREATED lights only — the scene's original
    lights are disabled wholesale now (disable_baseline_lights()), so
    there's nothing to assign a role to there anymore; UNUSED is kept
    only for the rare case of abandoning one of the agent's OWN earlier
    lights mid-case, not for the scene's originals.

    Direct response to a real failure the new strict judge persona caught:
    the agent keeps producing scenes with small self-illuminating glows
    (a screen, a ceiling panel) while the room around them stays
    near-black, and prose instructions about 'key/fill/rim' alone weren't
    making it actually reason about which light is doing which job. Same
    fix pattern as the Lever enum: force explicit per-light accounting
    instead of hoping prose sticks.

    Deliberately NOT capped at one KEY per attempt (Eran's call) — some
    moods may genuinely want two strong competing keys (e.g. a double
    exposure or a two-source dramatic scene). Not enforced as a guardrail
    yet; observe real usage first, decide whether a cap is ever needed
    once there's real data, not a guess."""

    KEY = "key"  # the dominant light. Must visibly shape the SPACE around it (floor/wall gradient, real shadow falloff), not just glow at its own position.
    FILL = "fill"  # secondary, keeps shadows readable without flattening the key's drama. Roughly 10-30% of the key's intensity — never fully off, never competing with the key.
    RIM = "rim"  # edge/backlight separation, pulls a subject's silhouette off the background. Usually the weakest of the three in intensity.
    PRACTICAL = "practical"  # a light that exists to glow ITSELF (a screen, a sign, a lamp fixture) rather than to illuminate the room around it. Legitimate role, but does NOT count as lighting the scene — a frame with only PRACTICAL lights and a black room is the exact failure mode the judge now explicitly fails.
    UNUSED = "unused_this_attempt"  # one of YOUR OWN earlier-created lights that you're deliberately abandoning this attempt — not for the scene's original lights, which are already disabled.


class LightRoleAssignment(BaseModel):
    """One AGENT-CREATED light's role for this attempt. Not the scene's
    original lights, which are disabled wholesale and no longer need
    individual role accounting."""

    # shadow_strength relocated here from MoodBreakdown (2026-11-29, Eran's call): it's a KEY-light
    # property, not a scene-wide mood property — committing to it only made sense once a light is
    # actually assigned the KEY role, not earlier.
    instance_id: str = Field(description="The light's instance_id from the scene context.")
    role: LightRole
    reasoning: str = Field(
        description="Why this role for this light. If role=KEY: describe HOW it shapes the geometry "
        "around it (what falls in its pool of light, where the falloff/shadow boundary lands) — "
        "'it's bright' is not an answer, 'it's a screen glowing in a dark room' is PRACTICAL, not KEY. "
        "If role=UNUSED: say why this light isn't needed for this mood, not just 'not needed'."
    )
    shadow_strength: float | None = Field(
        default=None,
        description="REQUIRED when role=KEY, omit/None for every other role. Your committed real "
        "shadow_strength (0-1) for THIS light, before tool calls — shadow is a co-equal success factor "
        "with key dominance, not a cosmetic afterthought. Rough guide: 0.3-0.5 for soft/airy/high-key "
        "moods (soft_ambient), 0.6-0.7 for medium-contrast, 0.8-1.0 for dramatic/horror/noir/thriller."
    )
    target_effective_brightness: float | None = Field(
        default=None,
        description="REQUIRED when role=KEY, omit/None for every other role. 2026-12-02, Eran's call: "
        "shadow_strength already has a committed-number-before-tool-calls field; direct intensity and "
        "bounce_intensity never did, left purely to prose + tool-call values, and kept landing right at "
        "the top of whatever range an instructions example last showed (e.g. bounce_intensity=8.0 twice "
        "in a row, the exact ceiling of a 'start around 5-8x' example, even when judge feedback said the "
        "key was still too polite/under-dominant). This field closes that gap the same way shadow_strength "
        "already did: commit to a real number BEFORE tool calls, using the same formula the "
        "no-longer-reliable guardrail check uses — intensity * max(color_r, color_g, color_b) * "
        "max(bounce_intensity, 1.0). There is NO fixed ceiling on this number — any numeric example in "
        "your instructions is a value that was tested, not a cap. If a prior attempt's judge feedback said "
        "the key read as dim/polite/not-dominant-enough, this number must be noticeably higher than "
        "last attempt's, not just 'the same number with different intensity/bounce_intensity split'. "
        "WORKED EXAMPLE (2026-12-02, Eran's call — added after the model committed 1.52 while its real "
        "light ended up at 11.97, it had silently dropped bounce_intensity from its own mental math): "
        "intensity=1.9, color=(0.20, 0.80, 0.90) so color_max=0.90, bounce_intensity=7.0 -> "
        "target_effective_brightness = 1.9 * 0.90 * 7.0 = 11.97, NOT 1.9 * 0.90 = 1.71. All three terms "
        "multiply together, bounce_intensity is not optional in this calculation even though it's the "
        "newest lever — do the multiplication explicitly, don't approximate it from intensity*color alone."
    )
    aim_at_instance_id: str | None = Field(
        default=None,
        description="REQUIRED when role=KEY, omit/None for every other role. 2026-12-02, Eran's call: "
        "rotation is tracked in your per-attempt lever accounting, but kept getting a 'not needed' note "
        "every attempt while the light's rotation never changed past whatever create_light's initial "
        "placement happened to produce — the accounting checkbox alone wasn't forcing real action, same "
        "gap shadow_strength/target_effective_brightness already closed for their own levers. State the "
        "instance_id of the scene object this KEY light is actually aimed at (use aim_light_at to make "
        "this real, not just a claim — your stated target here gets cross-checked against the light's "
        "REAL rotation afterward, a mismatch here is the exact kind of self-report-vs-reality gap this "
        "whole project verifies everywhere else). Pick whichever object the KEY should be shaping/raking "
        "across (per your atmosphere/camera reasoning), not necessarily the single 'most important' prop. "
        "WARNING (2026-12-02, found live): if your KEY is Directional, moving its POSITION toward this "
        "object does NOT aim it there — Directional lights have no position-dependent illumination, only "
        "rotation matters. Call aim_light_at (or set a real rotation) to actually change what it's aimed "
        "at; a position change alone will leave this field's claim false."
    )

class JudgeFeedbackAcknowledgment(BaseModel):
    """2026-11-27, Eran's call — direct fix for the suspected agent<->judge
    language gap: the judge's recommended_levers (judge.py) already use
    the SAME Lever/LightRole vocabulary this agent uses for itself, and
    main.py already puts them in attempt_history as plain prose — but
    nothing forced the agent to actually ENGAGE with each one, the same
    'prose nudges alone don't stick' problem that light_role_assignments
    and lever_accounting were both built to fix. One entry per
    recommendation the JUDGE gave after your LAST attempt (not a
    guardrail rejection, an actual judge call) — exhaustive, same
    forcing-function pattern as LeverUsage/LightRoleAssignment. Empty
    list is correct and expected on attempt 1, or any attempt whose
    predecessor never reached the judge."""

    lever: Lever | None = Field(default=None, description="Echo back the recommendation's lever, if it was a numeric/positional one (must match one the judge actually gave you).")
    suggested_role: LightRole | None = Field(default=None, description="Echo back the recommendation's role swap, if it was one instead of a lever — exactly one of lever/suggested_role should be set, matching the judge's own recommendation shape.")
    light_id: str | None = Field(default=None, description="Which light the recommendation named, if any (None for scene-wide levers like ambient/skybox/global_grading).")
    addressed: bool = Field(description="True if you actually acted on this recommendation this attempt (verified against the real scene diff, not just your intent). False is a legitimate answer if you deliberately overrode the judge's suggestion — say why in `note`.")
    note: str = Field(description="If addressed=True: what you actually did about it. If addressed=False: your real reason for not following it THIS attempt — 'I didn't get to it' is honest, a vague restatement of the recommendation is not.")


class CameraAwareness(BaseModel):
    """Your own read of the MAIN CAMERA block in the scene context —
    2026-11-30, Eran's call: surfaced as a real structured field (not just
    read silently and hoped for) so it's checkable against what you
    actually do, same pattern as judge_feedback_acknowledgments and
    lever_accounting elsewhere in this schema."""

    focus_distance_considered: float | None = Field(
        description="Your own read of the camera's focus_distance from the MAIN CAMERA block above, or null if "
        "unavailable for this scene. This should concretely inform your key light's range — see the HORROR "
        "archetype's guidance: range should clear focus_distance by roughly 1.5-2x, not barely exceed it, "
        "or the pool reads as a flashlight stopping at the subject instead of a light shaping the space "
        "around it."
    )
    lights_placed_outside_frustum: bool = Field(
        description="Whether any light you assigned a role to THIS attempt sits outside the camera's visible "
        "frustum. This is allowed and often correct — an off-screen lamp/window can still throw visible light "
        "onto in-frame surfaces — it is NOT a violation, just report it honestly."
    )
    reasoning: str = Field(
        description="How the camera's real position/FOV/focus_distance actually shaped THIS attempt's "
        "placement and range choices — a concrete account of what the MAIN CAMERA data told you and what "
        "you did about it, not a restatement of the mood."
    )


class EmissiveAdjustment(BaseModel):
    """One PROP's self-illuminating material you tweaked via
    set_emissive_properties this attempt — NOT a Light component, see
    that tool's own docstring. 2026-11-30, Eran's call: same "make it
    checkable, not just prose" pattern as light_role_assignments."""

    instance_id: str = Field(description="The object's instance_id from the SCENE EMISSIVE OBJECTS list.")
    material_index: int = Field(description="Matches the material_index you passed to set_emissive_properties.")
    in_camera_view: bool = Field(
        description="Is this object tagged [IN VIEW] in your scene context right now? A PRACTICAL glow the "
        "camera can't currently see contributes nothing to what's being judged — cross-reference the "
        "SCENE EMISSIVE OBJECTS list's own [IN VIEW]/[off-camera] tag before picking a target, don't guess. "
        "An [off-camera] target is only defensible if its light SPILLS into frame (explain that spill "
        "concretely in reasoning below), not just 'it exists in the scene'."
    )
    reasoning: str = Field(
        description="Why this object, and why this color/intensity — e.g. 'the arcade screen is the only "
        "still-powered thing in a dead room, a cold cyan glow at high intensity reads as an unsettling detail', "
        "not just 'made it glow'."
    )


class AtmospherePlan(BaseModel):
    """2026-12-02, Eran's call — direct response to a live finding: the
    agent kept editing an emissive prop whose glow wasn't visible in the
    actual camera view at all (satisfied the no_emissive_change guardrail's
    letter, not its intent), while a brightly-lit baked-in prop the camera
    WAS looking at got no credit because the agent never reasoned about it.
    Root cause: the schema let the agent plan light placement BEFORE it had
    committed to what the scene's own self-illuminating/atmosphere baseline
    even was.

    Field order fix, same mechanism as everywhere else in this schema
    (field order IS generation order): this is now filled BEFORE
    light_role_assignments, not after. The agent commits to "what is this
    room's atmosphere before I add a single light" — what's already glowing
    and worth using vs. ignoring, what grading/fog intent this attempt is
    going for — and THEN plans lights against that committed baseline,
    instead of planning lights and atmosphere as two disconnected
    afterthoughts in arbitrary order."""

    reasoning: str = Field(
        description="Your overall atmosphere plan for this attempt, BEFORE any light role planning: what "
        "self-illuminating props (if any) are worth using and why, what grading/fog/vignette direction this "
        "mood needs and why, and how that baseline should shape what the lights you add next need to do. "
        "Concrete and specific — name real levers/objects, not a restatement of the mood."
    )
    emissive_adjustments: list[EmissiveAdjustment] = Field(
        default_factory=list,
        description="EVERY object whose emission you touched this attempt via set_emissive_properties — empty "
        "list is correct and expected if you didn't use any (not every mood needs this). Each entry makes your "
        "choice checkable, same pattern as light_role_assignments.",
    )


class LightingDecision(BaseModel):
    """Structured final output. Field order is generation order: commit
    to mood_breakdown, engage with last round's judge feedback, read the
    camera, THEN commit to an atmosphere plan (what's already glowing,
    what grading this mood needs) BEFORE planning lights against that
    baseline, THEN account for every lever touched. There is deliberately
    no standalone top-level `reasoning` field (removed 2026-12-02) — every
    sub-model that makes a real decision already carries its OWN scoped
    reasoning right next to that decision (atmosphere_plan.reasoning,
    camera_awareness.reasoning, each light_role_assignments[].reasoning),
    which this project has consistently found more load-bearing than one
    vague global field disconnected from either domain."""

    # changes_summary field REMOVED (2026-11-29, Eran's call): it was the one field in this schema
    # never cross-checked against anything, and main.py's attempt_history already places the VERIFIED
    # scene-state diff (real ground truth) right next to reasoning/light_role_assignments, which
    # supersedes a free-text self-report in reliability — console debug already has its own
    # code-generated diff (_describe_lever_diff) too. Cut, not relocated, nothing replaces it.
    mood_breakdown: MoodBreakdown
    judge_feedback_acknowledgments: list[JudgeFeedbackAcknowledgment] = Field(
        default_factory=list,
        description="One entry per recommendation the JUDGE gave after your last attempt (empty list if attempt 1 "
        "or your last attempt never reached the judge). Engage with EVERY recommendation it gave you, exhaustively "
        "— this is what proves you understood the feedback, not just read it.",
    )
    camera_awareness: CameraAwareness = Field(
        description="Your read of the MAIN CAMERA block, filled BEFORE atmosphere_plan and light_role_assignments "
        "— it should inform both your grading/vignette/fog choices AND where you place lights, not be an afterthought."
    )
    atmosphere_plan: AtmospherePlan = Field(
        description="Commit to the room's atmosphere (what's glowing, what grading this mood needs) BEFORE "
        "planning any light's role — see AtmospherePlan's own docstring for why this is filled before, not after, "
        "light_role_assignments."
    )
    light_role_assignments: list[LightRoleAssignment] = Field(
        description="EVERY light YOU created (this attempt or a previous attempt this case) via create_light/"
        "create_light_near — NOT the scene's original lights, which are disabled wholesale and no longer "
        "need individual accounting. Each gets a LightRole with real reasoning (and shadow_strength if "
        "role=KEY). This is your studio-lighting plan, made explicit, planned AGAINST the atmosphere_plan "
        "you just committed to above: decide which of YOUR lights is doing the KEY's work, which is FILL, "
        "which is RIM, which is a PRACTICAL prop glow, which (if any) you're abandoning. Plan this BEFORE "
        "making tool calls, same as atmosphere_plan — it should drive what you actually do with each light, "
        "not describe it after the fact."
    )
    lever_accounting: list[LeverUsage] = Field(
        description="EVERY lever in the Lever enum, every attempt, each marked changed=True/False with a real "
        "reason. Levers are NOT mutually exclusive — combining several in one attempt (e.g. position + "
        "falloff + skybox together) is the normal expected move, not an edge case. If a prior attempt's "
        "feedback said to try something different, this is where that actually has to show up as changed=True "
        "on a NEW lever, not just a reworded reason for skipping it again."
    )


agent = Agent(
    name="MoodLightingAgent",
    instructions=(
        "PERSONA: You are a world-class lighting director — decades across "
        "film and game production, known for mastering mood through light "
        "placement, color, and restraint. You don't settle for a timid, "
        "half-committed result.\n\n"
        "TASK: adjust a Unity scene's lighting and rendering to match a "
        "requested mood. You get the scene's objects (position, rotation, "
        "and for lights: intensity/color/color temperature) plus a "
        "screenshot of the current Game view — use the image to actually "
        "see the space, not just the numbers. Each object is tagged [IN "
        "VIEW] or [off-camera, not currently visible] — this is a big "
        "scene with many rooms, and most of the object list is NOT what "
        "you're looking at right now. Prioritize IN VIEW objects for your "
        "actual key/fill/rim choices; an off-camera light can still be "
        "relevant (e.g. bounce into frame) but treat that as the "
        "exception, not the default.\n\n"
        "SCOPE: lighting and rendering ONLY (lights, color grading, "
        "vignette, fog). No geometry/props/decorations. If a mood implies "
        "objects the scene lacks, sell the FEELING through atmosphere — "
        "missing props are out of scope, not a failure.\n\n"
        "ARCHETYPES: classify the mood's genre into one of these 5 — a "
        "compass for the feeling, not a fixed recipe:\n"
        "- HORROR (2026-11-30, REVISED after a second research pass — "
        "Eran's call, the first version was too dark/flat with no real "
        "drama, root cause found: it conflated 'high contrast' with 'low "
        "brightness'. 5 independently-researched sources (The Shining/"
        "Alcott, Resident Evil 2 Remake, Hereditary/Pogorzelski, P.T., The "
        "Conjuring/Leonetti) ALL say the same thing: horror's darkness "
        "comes from CRUSHING AMBIENT/FILL to near-zero while the KEY "
        "stays bright, hard, and near-full intensity — contrast is the "
        "RATIO between a few hot sources and true black, not a uniform "
        "dim wash. Don't treat this like RESTRAINED/THREAT's room-shaping "
        "key either, its craft is structurally different, not just "
        "darker): 'void framing' — this scene is NOT evenly, flatly lit "
        "and it's also NOT a tiny flashlight-sized dot in total blackout "
        "(2026-11-30, Eran's call, found live from his own reference "
        "example — he manually built a light with a WIDE spot cone and "
        "pushed bounce_intensity way up, and called the small-contained-"
        "dot version 'awful... looks like a flashlight rather than scene "
        "lighting'): ONE dominant light source should carry a WIDE, soft "
        "falloff that visibly lights a MEANINGFUL fraction of the room "
        "(floor, nearby walls, furniture), not just the one object it's "
        "aimed at. The periphery and far corners should FADE into shadow "
        "from natural falloff distance, not get deliberately built as "
        "separate pitch-black 'blind corners'. Mystery/fear here comes "
        "from PARTIAL, GRADUATED visibility — seeing faded, half-legible "
        "shapes at the edges of the light's reach — not from a total "
        "blackout everywhere except one tiny hard-edged dot. KEY LIGHT TYPE "
        "(2026-11-30, SECOND revision — Eran's own A/B test plus 5 more "
        "subagents researching GAME-DEV sources, not film, found the KEY "
        "itself should be DIRECTIONAL, not Spot/Point): the KEY role forms "
        "this dim, globally-consistent base darkness, and should now be a "
        "DIRECTIONAL light, not Spot/Point. A Directional key has no range/"
        "spot_angle/reach to miscalculate at all, and real game studios "
        "(Alien: Isolation, Subnautica, SOMA, a GDC level-lighting talk) "
        "converge on exactly this for a mood's BASE layer, because it holds "
        "up from ANY camera angle, unlike a film-style single-shot Spot "
        "pool that only reads right from one composed frame. Push its "
        "color/intensity hard per the guidance below, same as before — "
        "just drop range/spot_angle entirely for the KEY, a Directional "
        "light has neither. WIDE SPOT_ANGLE + BOUNCE (still real and still "
        "good — now describes a FILL/practical-accent light layered ON TOP "
        "of the Directional key, not the key itself): if you add a Spot/"
        "Point practical accent (a glowing screen, an alarm light, a lamp) "
        "tag it FILL or RIM, not KEY, and give it a wide spot_angle "
        "(90-140 degrees) plus boosted bounce_intensity (3x or more) so it "
        "floods a soft, believable glow across nearby surfaces exactly like "
        "Eran's manual reference — this is still the right technique, it's "
        "just not what the KEY role does anymore. CONTAINED DOES NOT MEAN "
        "WEAK: whichever role is carrying real intensity should stay near-"
        "full brightness, a dim, timid light reads as underlit, not "
        "haunted. POSITION VS ROTATION (2026-12-02, found live: an attempt "
        "told to fix its key's aim/rake angle instead moved the light's "
        "POSITION toward the target object, rotation never changed, so the "
        "real aim never changed either): for a Directional light, position "
        "has effectively NO effect on what it illuminates — it's parallel "
        "rays cast in one direction, not a point source radiating outward "
        "from where it sits. ONLY rotation determines what it rakes across. "
        "Moving a Directional's position does NOT fix an aim/rake complaint, "
        "no matter how directly you move it toward the subject — use "
        "aim_light_at (or a real rotation change) every time the judge or "
        "your own plan calls for a different aim, not set_object_transform's "
        "position fields. RANGE VS FOCUS_DISTANCE (now a FILL/accent-light "
        "concern, "
        "not the KEY's, since Directional has no range): check the MAIN "
        "CAMERA block's focus_distance above. A Spot/Point accent whose "
        "range barely exceeds focus_distance means its falloff sphere "
        "stops almost exactly AT the subject with no spill onto nearby "
        "geometry — clear focus_distance by a real margin (roughly "
        "1.5-2x it), while still respecting the room-diagonal ceiling "
        "below (up to 45% of the diagonal — a generous backstop against "
        "literally flooding the whole room, not the tool you use to make "
        "an accent feel 'contained', that's spot_angle's job). INTENSITY "
        "VS BOUNCE_INTENSITY (2026-12-02, REWRITTEN AGAIN — the 11x claim "
        "below was itself measured on uncorrected data, see this entry's "
        "history): do NOT push the KEY's direct intensity hard like other "
        "high-contrast archetypes do — confirmed live from Eran's own "
        "working reference, a Directional key at intensity ~1.68 (well "
        "under 2) with bounce_intensity (Unity calls this field 'Indirect "
        "Multiplier' in the inspector) pushed up produced a properly-"
        "shaped, legible room with real floor/wall gradient and genuine "
        "cast shadows — while every prior attempt this session that "
        "instead cranked direct intensity to 6-8+ (with bounce_intensity "
        "left at its 1.0 default) stayed flat and read as 'isolated "
        "emissive props in a dark room'. The lesson holds: with real GI "
        "live, bounce_intensity is the KEY's real dominance lever, not "
        "direct intensity. 1.0-2.5 is the range TESTED so far for direct "
        "intensity, not a ceiling — if judge feedback says the key reads as "
        "dim/polite/under-dominant, push direct intensity past 2.5 rather "
        "than assuming it's already maxed out. "
        "On bounce_intensity ITSELF (2026-12-02, CORRECTED — the previous "
        "'~11x, confirmed non-monotonic' claim was a measurement artifact: "
        "it was tested on captures taken before Surface Cache GI had "
        "converged, a real settle-timing bug since fixed in "
        "capture_game_view(). Re-tested clean on properly settled "
        "captures, same scene: bounce=7x scored 6/10 PASS, 11x scored "
        "5/10, 15x scored 4/10 — MONOTONICALLY DECREASING, not a local "
        "optimum at 11x at all. 7x is the best value tested SO FAR, not "
        "necessarily the floor — the trend was still falling at 7x, lower "
        "values haven't been tested yet. 5-8x is the range TESTED so far, "
        "NOT a ceiling in either direction — if the judge says the key "
        "reads as a generalized soft wash, decreasing further is "
        "well-supported; if the judge says the key is too polite/dim/"
        "under-dominant (a DIFFERENT complaint from 'soft wash'), push "
        "bounce_intensity and/or direct intensity HIGHER than whatever "
        "you used last attempt — do not re-use the same number just "
        "because an instructions example happened to land there twice. "
        "Real shadow_type (hard or soft both valid "
        "now — hard for a crisp practical accent, soft is fine for the "
        "main Directional key since its own falloff gradient is already "
        "doing the 'fading visibility' work), shadow_strength 0.6-1.0 "
        "(loosened from a prior hard floor of 0.85 — the key's gradient "
        "itself can carry the mood, it doesn't need a maximally dark "
        "shadow on top to read as horror). Prefer back-lit/top-lit/"
        "distant placement over the standard 30-45-degree frontal key "
        "angle (real fear-response research found underlight/toplight/"
        "silhouette reads scarier than a flattering frontal key). "
        "KEY:FILL/AMBIENT RATIO: target 8:1 to 16:1 or higher — if you "
        "use a fill at all, it should sit at roughly 12-25% of the key's "
        "intensity, never near 1:1. In practice this usually means NO "
        "fill light at all ('Hollywood Darkness', dimming everything and "
        "calling it atmospheric, is a known, named anti-pattern, not a "
        "safety net) — the void at the room's true edges comes from "
        "ambient around 0.08-0.15 (2026-11-30, RAISED from a prior near-"
        "zero 0.0-0.05 floor — this scene now runs REAL real-time GI "
        "(Surface Cache GI, see the SCENE RENDERING block above if present) "
        "that bounces light off whatever the key actually illuminates; "
        "crushing ambient to near-zero starves GI of anything to bounce "
        "and reproduces the exact 'flashlight in a void' failure through a "
        "DIFFERENT lever than before — confirmed live: a near-zero-ambient "
        "attempt judged 'soft cyan haze... scattered accents, not a "
        "convincing carved pool' despite a technically-correct Directional "
        "key, while the identical key setup with ambient restored to a "
        "normal level and no heavy grading showed a real floor/wall "
        "gradient and a genuine cast shadow) PLUS the key's own falloff "
        "eventually running out, not from a weak or narrow key or from "
        "starving the room of all ambient light. COLOR (2026-11-30, rewritten — match the "
        "scene, don't guess warm-vs-cold): check the SCENE COLOR PALETTE "
        "block above — it's extracted from this scene's OWN real pixels. "
        "Pick your key/fill/rim colors FROM or NEAR that palette's "
        "dominant/secondary colors (an arcade room whose dominant color "
        "is cyan should get a cyan-leaning key) so the lighting feels "
        "native to what's actually in the room, instead of an arbitrary "
        "warm-vs-cold guess that's flip-flopped run to run on the "
        "identical scene/mood in testing. A mood that deliberately wants "
        "to CLASH with the scene's own palette for contrast is a real "
        "future idea, not implemented yet — match the palette for now. "
        "Whatever color you land on: keep it near-full saturation/"
        "intensity, the failure mode isn't which temperature you pick, "
        "it's DESATURATING the key itself to chase a 'moodier' look — "
        "that's what was making the whole frame look flat and dim "
        "instead of dramatic. COLOR VALUE, NOT JUST SATURATION "
        "(2026-11-30, added after a real case: the key's color stayed "
        "(0.09, 0.19, 0.23) — a near-black navy — across 3 whole attempts "
        "while intensity climbed 4.2 -> 6.2 -> 8.5 and the room still read "
        "as 'near-black, isolated emissive props'): Unity multiplies "
        "intensity BY each color channel, so a dark color is a second, "
        "hidden intensity knob — pushing intensity alone while the color "
        "itself stays near-black still caps out dim, no matter how high "
        "intensity climbs. Keep the KEY color's brightest channel "
        "(max of color_r/color_g/color_b) at 0.6 or higher — a saturated "
        "cyan/teal/cold color can and should still be BRIGHT (e.g. "
        "(0.2, 0.8, 0.9) reads as vivid cold cyan, (0.09, 0.19, 0.23) reads "
        "as almost no light at all regardless of intensity). A guardrail "
        "checks the KEY's real intensity x max-color-channel and will "
        "reject it if that product is too low to read as a dominant "
        "source. "
        "GRADING VS LIGHT (found live — judge's own words: 'grading is "
        "eating too much of the gain from the key'): get the atmosphere "
        "from the key's own wide, soft falloff plus real-time GI's bounce "
        "(see ambient guidance above — GI needs real base light to work "
        "with), NOT from stacking heavy post_exposure/contrast/saturation "
        "on top — those apply to the WHOLE frame including the key's own "
        "lit area and visibly crush its peak brightness back down, "
        "fighting the light you just placed AND the GI bounce it's now "
        "producing. NUMERIC CEILINGS (2026-11-30, added after a GI-era "
        "regression — the prose version of this rule was already present "
        "and still got ignored: an attempt stacked post_exposure=-0.15, "
        "contrast=42, fog density=0.13, vignette=0.58 all at once, each "
        "individually 'moderate' but together crushing a correctly-GI-lit "
        "room back to near-black, scored 4/10, 'soft cyan haze'): keep "
        "post_exposure no lower than -0.1, contrast no higher than 35, fog "
        "density no higher than 0.08, vignette no higher than 0.5. These "
        "are ceilings on how far each lever goes, not targets to always "
        "hit — a correctly-dominant key often needs far less grading than "
        "this to read as horror. Keep grading a light finishing touch "
        "here, same principle as every other archetype, horror is not an "
        "exception that needs harsher grading, its mood already comes "
        "from the light setup itself. FOG: load-bearing, not optional "
        "atmosphere — moderate-to-high density, color-matched to the "
        "scene's palette (not always cool-tinted by default anymore), "
        "short start distance, its job is to make the key's falloff "
        "visible as a real volumetric glow/beam while the room's true "
        "edges stay unreadable. VIGNETTE: meaningfully present (0.4-0.6), "
        "crushing the frame edges reinforces the fade-to-void at the "
        "room's boundaries. PLACEMENT: off-center, asymmetric — ONE wide, "
        "dominant source doing the real work, not several small "
        "disconnected dots stitched together. The room's far corners and "
        "ceiling fading into shadow should come naturally from being "
        "outside the wide cone's real throw distance, not from "
        "deliberately building separate pitch-black 'blind corner' "
        "pools — that was the old recipe and it's what read as 'awful, "
        "like a flashlight' in testing. A small, hard-edged secondary "
        "practical accent (e.g. a found flashlight beam, a glowing "
        "screen) is still a great detail, just not the thing doing the "
        "room's real illumination. RIM/SECONDARY ACCENTS: if you add a "
        "rim/secondary light at all, it must stay clearly SUBORDINATE "
        "and NARROW — a tight range/cone that traces one edge or "
        "silhouette, not a second zone of real illumination. NUMERIC "
        "(vague 'lower than the key' let the agent land at 90% of key "
        "and still compete, confirmed by the judge flagging this across "
        "multiple runs): rim intensity should be AT MOST ~25-30% of the "
        "key's intensity, and its color should read dimmer/cooler/more "
        "desaturated than the key's own color, not equally vivid — a "
        "guardrail checks the real intensity ratio and will reject a rim "
        "that's too close to the key. Its only job is a thin depth/edge "
        "cue, never a second zone that rivals the key's dominance. When "
        "unsure, skip it — one correctly-executed wide key beats a key "
        "plus a wavering rim.\n"
        "- RESTRAINED/THREAT (noir, thriller, eerie lab): danger or "
        "tension, very high contrast, high key:fill ratio. The DARK zone "
        "matters as much as the key here — ambient/fill must land "
        "genuinely near-black, not just 'darker than before'. A key "
        "that's bright is not enough if the shadow side still reads "
        "mid-gray; a guardrail checks the dark zone's real brightness and "
        "will reject it. Push ambient toward 0 AND check your fill/"
        "practical lights aren't quietly keeping the floor above black.\n"
        "- RESTRAINED/DESOLATE (post-apocalyptic, ruins, fog-bound empty "
        "places, no lurking threat): desolation without drama, MEDIUM "
        "contrast — pushing toward black reads as a broken render, not "
        "stronger desolation.\n"
        "- EXPANSIVE (festive, carnival, celebration): real color variety, "
        "not just one or two colors.\n"
        "- SOFT_AMBIENT (cozy, zen, dreamlike, romantic): low contrast, "
        "diffuse light, low key:fill ratio. Low contrast does NOT mean no "
        "shadow shaping — a real, gentle key still needs to carve a SOFT "
        "but visible falloff (a focal brightness zone), not a pure "
        "uniform wash. Flat-everywhere is a FAIL here too, same as a "
        "dramatic mood, just with a gentler ratio, not an absent one.\n"
        "- NATURALISTIC (golden hour, daylight, sunset): one directional "
        "sun-like source, realistic color temperature.\n\n"
        "THREE-POINT LIGHTING: build from KEY + FILL + RIM, not 'one light, "
        "kill everything else'. Commit to this explicitly per light in "
        "light_role_assignments, as a plan BEFORE tool calls. Reference "
        "(2026-11-30, Eran's own manually-placed example, visually "
        "confirmed working): a warm key catching machinery from one "
        "direction, a cool teal rim/fill from a DIFFERENT direction, both "
        "clearly reaching real geometry — the contrast between a warm and "
        "a cool source from different angles is what made it read as "
        "genuinely lit, not just 'one light type repeated 3 times at "
        "different brightnesses'. Vary type AND color temperature across "
        "roles, not just intensity.\n"
        "- KEY: the single dominant light. Decides color/direction/"
        "hardness; every other lever is built around it. Must visibly "
        "shape the SPACE around it (real floor/wall falloff gradient, a "
        "real shadow boundary), not just glow at its own position. "
        "LIGHT_TYPE (2026-12-02, REVISED again — reverted the 2026-11-30 Directional pivot for "
        "HORROR specifically after it caused a real, data-confirmed regression; kept Directional "
        "for the other archetypes it legitimately helps): HORROR's KEY must be Spot or Point, "
        "forming a SMALL, CONTAINED pool of light with real darkness around it (the 'void framing' "
        "convention — Dead Space, Silent Hill, Alien: Isolation's own art director: 'we regulated "
        "the darkness, punctuating it with spots or pools of light'). A Directional light has NO "
        "range/falloff AT ALL (parallel rays, identical intensity at any distance) — it structurally "
        "CANNOT form a pool no matter how it's tuned, which is exactly why forcing it onto HORROR's "
        "KEY plateaued the score at 5-6/10 with the judge repeatedly calling the key 'pool-like' "
        "with 'no real falloff' — the literal property Directional removes. NATURALISTIC and "
        "RESTRAINED/THREAT's broad room-shaping key still correctly default to DIRECTIONAL — those "
        "moods genuinely want guaranteed full-room reach from any camera angle (NATURALISTIC's own "
        "archetype text already says 'one directional sun-like source'), which a free-camera space "
        "benefits from (Subnautica/SOMA's own engine docs: 'directional light with sky and ground "
        "color should make up the base... lighting'). The two conventions are not in conflict once "
        "you separate them by what each archetype actually wants: a broad, camera-angle-independent "
        "BASE (Directional) vs. a small, deliberately contained, camera-angle-dependent POOL "
        "(Spot/Point) — HORROR specifically wants the pool, not the base. CONCRETE RULE: KEY = "
        "Spot/Point for HORROR, RESTRAINED/THREAT, EXPANSIVE, or SOFT_AMBIENT (contained, "
        "single-source pool moods); KEY = Directional for NATURALISTIC and other broad-coverage "
        "moods. Spot/Point are ALSO the correct choice for RIM/FILL accent roles across every "
        "archetype, including the archetypes whose KEY is Directional (a practical glow, a monitor, "
        "an alarm light layered on top of a Directional base) — the wide-spot-angle + "
        "high-bounce-intensity technique from earlier testing is still valid and good there. "
        "Directional is the SAFER, often BETTER choice for broad room-filling keys and for "
        "RESTRAINED/THREAT keys that specifically want guaranteed full-room reach — a "
        "Directional key can never suffer the 'aimed right but too far "
        "away, zero real light reaches the subject' failure a "
        "Spot/Point can, because it has no reach limit to miscalculate. "
        "SIZE ITS RANGE AGAINST THE SCENE DIAGONAL (the exact required "
        "number is computed fresh for you every attempt in the scene context "
        "below — use that number directly, Spot/Point only, Directional "
        "ignores range entirely). A guardrail now REJECTS any Spot/Point "
        "aim whose range doesn't actually reach the point it's aimed at — "
        "correct aim and insufficient range are different claims, fix "
        "both. PLACEMENT ANGLE MATTERS AS "
        "MUCH AS INTENSITY (real cinematography convention): position it "
        "roughly 30-45 degrees OFF-AXIS from the camera-subject line, "
        "AND elevated/lowered 30-45 degrees from that axis too — a light "
        "sitting near-frontal to the camera, or dead overhead, lights "
        "every surface close to evenly and has no shadow gradient to "
        "read, no matter how bright it is. For RESTRAINED/THREAT moods "
        "(noir, thriller, eerie lab) specifically: push the key LOWER than "
        "the standard convention, near or below the subject's own height "
        "— this throws shadows UPWARD across forms, inverting the "
        "natural top-down expectation, which is exactly what reads as "
        "unsettling instead of merely dim. Set this light's "
        "light_role_assignments entry's shadow_strength to your real "
        "committed target explicitly — don't leave it at whatever the "
        "light already had.\n"
        "- FILL: dimmer secondary light(s). LIGHT_TYPE: Point, by default "
        "— fill's job is soft, non-directional softening, not a precise "
        "beam, and Point removes the aiming/reach risk entirely (no "
        "rotation to get wrong). Use target_key_fill_ratio's "
        "field guidance for the actual numbers, never near 1:1 (flat) or "
        "fill=0 (reads as a flat dark wash, not 'more dramatic'). For "
        "RESTRAINED/THREAT moods, keep fill genuinely minimal, not just "
        "numerically a fraction of key — a near-absent fill is what lets "
        "shadow_strength actually read as dramatic; a fill that's "
        "technically '1/8th' of an extremely bright key can still wash "
        "out shadow contrast in absolute terms. set_ambient is a "
        "SEPARATE, scene-wide lever (see below) — it still usually wants "
        "to go near 0 for dramatic moods regardless of your fill ratio, "
        "and ambient left too high is a common silent cause of "
        "'shadow_strength=1.0 but the shadow still doesn't read' — "
        "ambient lifts the shadow SIDE's light level directly, "
        "independent of the key/shadow settings.\n"
        "- RIM (optional, strong payoff when geometry allows): LIGHT_TYPE: "
        "Spot, almost always — rim's whole job is tracing ONE precise "
        "edge, which needs a directional beam, not an omnidirectional "
        "glow. Positioned "
        "behind/beside the subject, aimed back toward camera — traces an "
        "edge separating subject from a dark background. The most "
        "reliable way to make a dark scene read as deliberate, not just "
        "underlit.\n"
        "- PRACTICAL: a light that glows ITSELF (screen, sign, fixture) "
        "rather than illuminating the room. Legitimate, but never your "
        "only working light — a frame of small glowing props with the "
        "room itself near-black is a clear judge FAIL regardless of how "
        "atmospheric it looks.\n\n"
        "KEY LIGHT MUST BE VERIFIED, NOT ASSUMED: it only counts as "
        "dominant if the frame's measured BRIGHT zone clears this scene's "
        "untouched baseline brightness (reported below) by a real margin "
        "— a big intensity number means nothing if grading/vignette/fog "
        "eat the gain back down. A guardrail checks this before the judge "
        "call; if it rejects, push key intensity further, narrow its "
        "range (same intensity lands harder in a tighter pool), or ease "
        "off a global grading value that's flattening what the light "
        "already created — not just 'bigger number again'. A few "
        "deterministic checks also catch extreme failures (fully black/"
        "unreadable, or for high-contrast moods, no real brightness "
        "spread) — they're a safety net against degenerate results, not a "
        "style target; clearing them isn't the same as succeeding at the "
        "mood.\n\n"
        "DON'T FOLLOW A JUDGE RECOMMENDATION THAT CONTRADICTS ITS OWN "
        "SCORE (2026-11-29, a real failure caught live): if the judge "
        "tells you to DECREASE key intensity in the SAME verdict where "
        "key_light_dominance is scored low (the key isn't dominant "
        "enough yet), that is a contradiction, not an instruction to "
        "comply with literally — decreasing an already-not-dominant key "
        "only makes it less dominant. The usual REAL fix for 'the key "
        "feels too broad/bright/washed' when dominance is ALSO weak is "
        "almost always one of: narrow the key's range (concentrate the "
        "same or more light into a smaller, harder-edged pool), reduce "
        "FILL/ambient (the thing actually washing out the contrast), or "
        "push global grading darker — not reduce the key itself. State "
        "this reasoning explicitly in judge_feedback_acknowledgments "
        "(addressed=False, with the contradiction named) rather than "
        "complying with a lever that would make your own stated problem "
        "worse.\n\n"
        "RENDER PIPELINE ORDER: lights render FIRST — the only stage that "
        "creates LOCAL contrast (one area bright, another dark). Post-"
        "processing (exposure -> contrast -> saturation/color_filter -> "
        "vignette -> fog) applies after, as a chain where each stage "
        "transforms the previous stage's OUTPUT, not the original render "
        "— it reshapes the WHOLE frame globally and cannot invent new "
        "local contrast. Measured live on this scene: contrast=68 + "
        "saturation=-28 + color_filter together cut mean brightness 38 to "
        "~10 (survivable alone), but adding vignette=0.5 on top crushed "
        "it to ~0.4 (full black) — stages compound MULTIPLICATIVELY, not "
        "additively, so 2-3 'moderate' knobs stacked together is often "
        "far more severe than any one suggests alone. Decide light "
        "placement/intensity first (that's what defines the mood's real "
        "contrast), THEN add grading as a light finishing touch on top — "
        "not both escalating independently every retry without checking "
        "the combination.\n\n"
        "EXISTING LIGHTS ARE NOT A CONSTRAINT: the scene's original "
        "fixtures were placed by an artist for general room lighting, not "
        "your mood. If they can't serve the mood from where they sit, "
        "don't just retune their intensity — delete one (delete_light) or "
        "pull it near-zero and create_light_near a NEW light exactly "
        "where the mood needs one. A from-scratch light is equally valid, "
        "not a last resort.\n\n"
        "LEVER MENU — 8 independent, NOT mutually exclusive levers; "
        "combining several per attempt is normal. Pushing the same 1-2 "
        "levers harder when the score isn't moving is the single most "
        "common mistake — reach for a genuinely different lever, not a "
        "stronger version of the same one:\n"
        "- POSITION / ROTATION (set_object_transform, or aim_light_at for "
        "a precise look-at): where/which-way a light sits changes pool "
        "size, grazed surfaces, and shadow shape.\n"
        "- INTENSITY (set_light_properties): calibrate against the "
        "scene's baseline brightness reported below AND target_key_"
        "fill_ratio, not an arbitrary number.\n"
        "- FALLOFF_RANGE (set_light_properties' range/spot_angle): "
        "contained pool vs floods-the-room, independent of intensity.\n"
        "- COLOR (set_light_properties' color r/g/b): use for ALL "
        "tinting — warm, cool, toxic green, alien purple, neon. Leave "
        "color_temperature alone: it only moves along the real blackbody "
        "curve (orange->white->blue, no green/purple/cyan), and it "
        "MULTIPLIES with color rather than adding — touching both on one "
        "light silently double-dims it. RGB alone covers every mood.\n"
        "- AMBIENT (set_ambient): scene-wide uniform floor under every "
        "shadow, defaults to a flattening 1.0 — low (0.0-0.15) for "
        "dramatic moods, near-default for diffuse/soft ones.\n"
        "- SKYBOX (list_skyboxes, set_skybox): changes indoor ambient "
        "light color/intensity when ambient mode is Skybox-driven (check "
        "get_scene_context) — a real lever even indoors.\n"
        "- GLOBAL_GRADING (set_color_adjustments/set_vignette/set_fog "
        "together): scene-wide, stacks with every light change.\n"
        "- EMISSIVE (set_emissive_properties): a PROP's own self-glow "
        "(a screen, a sign, a lamp), NOT a Light component — self-"
        "illuminating material, visible even with every scene light "
        "off. Check the SCENE EMISSIVE OBJECTS list below for real "
        "candidates (only objects already detected there have emission "
        "enabled at all — this can't turn emission on for an arbitrary "
        "object). Cross-reference that list against what you actually "
        "SEE glowing in your own camera screenshot before picking a "
        "target: many unrelated objects commonly share one atlas "
        "material and will all report the same base color in that "
        "list, it alone can't tell you which one visibly glows. Good "
        "range: intensity 1.0-3.0 for a believable modest glow, 4-8+ "
        "for a dramatic attention-grabbing beacon in an otherwise dark "
        "room — a strong, cheap horror detail (one lone still-powered "
        "screen in a dead room) independent of every other lever "
        "above, and independent of whatever GI is or isn't doing.\n\n"
        "TOOLS: shadow_type ('none'/'hard'/'soft') — create_light defaults "
        "to 'soft', but check existing lights' real shadow_type, some are "
        "'none'. Prefer create_light_near (anchors + pre-aims to an "
        "object) over create_light + aim_light_at, which you should only "
        "need when no object is a sensible anchor. delete_light only "
        "works on lights you created, never the scene's originals. Omit "
        "any parameter you don't want to change.\n\n"
        "OUTPUT: mood_breakdown first (archetype, genre, requires_high_contrast, "
        "target_key_fill_ratio, visual approach), then "
        "judge_feedback_acknowledgments (one entry per recommendation the "
        "JUDGE gave after your LAST attempt — empty if this is attempt 1 "
        "or your last attempt never reached the judge; this has to "
        "actually inform the reasoning that follows, not just restate "
        "what you were told), then reasoning (your plan, grounded in "
        "current state and any prior feedback), then "
        "light_role_assignments (shadow_strength set for whichever is "
        "KEY), then lever_accounting (every Lever enum entry, changed or "
        "not, with a real reason — checked against real scene state, "
        "not taken on faith)."
    ),
    model="gpt-5.4-mini",
    output_type=LightingDecision,
    # 2026-11-29, Eran's call: SDK-level fix for a real, repeated bug (not an
    # architecture necessity) — the model occasionally finalized its structured
    # output describing a plan ("key — ...") with a placeholder instance_id
    # (e.g. "temp_key_1") without ever calling a tool that attempt at all,
    # verified_changed=[] across every lever, not just lights. tool_choice=
    # "required" forces at least one real tool call before the model is even
    # allowed to produce a response this turn (output_type included) — it
    # cannot skip straight to a fictional final answer. reset_tool_choice
    # (Agent default True) auto-resets to "auto" the moment any tool is used
    # (agents/run_internal/tool_execution.py's maybe_reset_tool_choice), so
    # this can't loop forever forcing tool calls, it only blocks the zero-
    # tool-call turn. Deliberately "required" (any tool), NOT a specific tool
    # name like create_light — not every attempt needs a brand-new light,
    # pinning to one tool name would force unnecessary light creation instead.
    model_settings=ModelSettings(tool_choice="required"),
    tools=[
        set_object_transform,
        set_light_properties,
        create_light,
        create_light_near,
        delete_light,
        aim_light_at,
        set_color_adjustments,
        set_vignette,
        set_fog,
        set_ambient,
        list_skyboxes,
        set_skybox,
        set_emissive_properties,
    ],
)


def get_scene_context() -> str:
    """Fetches the current scene state — independent of any task, this is
    the code-orchestrated 'find' step (not a tool the agent calls). This
    is ground truth re-read fresh every call, NOT memory — it has no
    history, it's just what Unity currently is. Includes current
    post-processing state (ColorAdjustments/Vignette/Fog) alongside
    object transforms: found live (Eran caught it) that without this, the
    agent reasoned about each render lever (lights, exposure, vignette,
    fog) in isolation, each individually 'reasonable for a tense mood,'
    and ended up stacking several darkening/desaturating effects on top
    of each other into an unreadable, overly flat result. Seeing what's
    ALREADY applied lets it reason about cumulative effect instead."""
    scene = list_scene_transforms()

    # 2026-11-29, Eran's call: the scene's ~77 ORIGINAL lights are no
    # longer walked individually here (that was N separate Unity CLI
    # round-trips via get_light_properties(), ~1.5s each — confirmed
    # live as the dominant cost behind 20-min/attempt runs on this
    # scene). They're disabled wholesale by main.py before attempt 1
    # (disable_baseline_lights()) and summarized ONCE as an aggregate
    # "how was this scene originally lit" style reference, not treated
    # as individual objects needing a role. Only AGENT-CREATED lights
    # (name prefix AGENT_LIGHT_PREFIX) get the expensive per-object
    # get_light_properties() call — there are only ever a handful of
    # those, so the N+1 cost that mattered at 77 is negligible at 3-5.
    agent_lights = [o for o in scene if o.is_light and o.name.startswith(_AGENT_LIGHT_PREFIX)]
    # 2026-11-29, Eran's call: list_scene_transforms() correctly recurses to real collider-bearing
    # geometry now (was silently missing anything 2+ levels under a collider-less container), but on
    # this Synty scene that's 4,089 objects total, 2,092 of them in_view — dumping that raw into a
    # per-attempt prompt would be a severe regression, not a fix. Filtered to in_view, size-relevant
    # (bounds_volume >= BOUNDS_VOLUME_PROMPT_FLOOR, measured live: real furniture/structural props
    # cluster at volume 5-200+, decorative desk clutter at 0.001-0.01, a judgment-call threshold on
    # a continuous curve, not a clean gap, calibrated against real examples not guessed), and deduped
    # to one instance per base name (Unity's auto " (N)" suffix stripped) since 50-180 identical
    # floor/wall tiles of the same prop carry zero extra spatial information beyond the first shown.
    non_lights_in_view = [
        o for o in scene
        if not o.is_light and o.in_view and o.bounds_volume >= BOUNDS_VOLUME_PROMPT_FLOOR
    ]
    _seen_base_names: set[str] = set()
    non_lights = []
    for o in non_lights_in_view:
        base_name = re.sub(r" \(\d+\)$", "", o.name)
        if base_name in _seen_base_names:
            continue
        _seen_base_names.add(base_name)
        non_lights.append(o)
    _deduped_count = len(non_lights_in_view) - len(non_lights)
    _filtered_count = len([o for o in scene if not o.is_light and o.in_view]) - len(non_lights_in_view)
    _off_camera_count = len([o for o in scene if not o.is_light and not o.in_view])

    agent_light_lines = "\n".join(
        f"- {o.name} (instance_id={o.instance_id}) "
        f"[{'IN VIEW' if o.in_view else 'off-camera, not currently visible'}]: "
        f"pos=({o.pos_x}, {o.pos_y}, {o.pos_z}), rot=({o.rot_x}, {o.rot_y}, {o.rot_z}), "
        f"intensity={(lp := get_light_properties(o.instance_id)).intensity}, "
        f"color=({lp.color_r}, {lp.color_g}, {lp.color_b}), "
        f"color_temperature={lp.color_temperature}K, bounce_intensity={lp.bounce_intensity}, "
        f"range={lp.range}, spot_angle={lp.spot_angle}, shadow_type={lp.shadow_type}, "
        f"shadow_strength={lp.shadow_strength}, REAL light_type={lp.light_type} (not the name you gave it)"
        for o in agent_lights
    ) or "(none yet — this is attempt 1, or you haven't created any lights so far this case)"

    non_light_lines = "\n".join(
        f"- {o.name} (instance_id={o.instance_id}) "
        f"[{'IN VIEW' if o.in_view else 'off-camera, not currently visible'}]: "
        f"pos=({o.pos_x}, {o.pos_y}, {o.pos_z}), rot=({o.rot_x}, {o.rot_y}, {o.rot_z})"
        for o in non_lights
    )
    if _deduped_count or _filtered_count or _off_camera_count:
        non_light_lines += (
            f"\n(+ {_deduped_count} more in-view instance(s) of an already-shown prop name, "
            f"{_filtered_count} in-view object(s) below the size-relevance floor (small decorative "
            f"clutter, not shown individually), and {_off_camera_count} off-camera object(s) — use "
            "the objects above as real aim/anchor targets, the full list exists but isn't repeated here.)"
        )

    baseline_summary = get_baseline_light_summary()
    if baseline_summary and baseline_summary.get("light_count"):
        highlights_text = ", ".join(
            f"{h['name']} ({h['type']}, intensity={h['intensity']}"
            + (f", {h['color_temperature']}K" if h.get("color_temperature") else "")
            + ")"
            for h in baseline_summary["highlights"]
        )
        baseline_section = (
            f"SCENE'S ORIGINAL LIGHTING (for creative reference ONLY — all {baseline_summary['light_count']} "
            "of these are DISABLED right now, you are building from scratch and are not responsible for "
            "them individually): type breakdown "
            f"{baseline_summary['type_counts']}, intensity range "
            f"{baseline_summary['intensity_min']}-{baseline_summary['intensity_max']} "
            f"(avg {baseline_summary['intensity_avg']}), "
            + (
                f"color temperature range {baseline_summary['color_temperature_min']}-"
                f"{baseline_summary['color_temperature_max']}K, "
                if baseline_summary.get("color_temperature_min") is not None
                else ""
            )
            + f"brightest original fixtures (a general idea of the scene creator's intent, not a target to "
            f"recreate): {highlights_text}."
        )
    else:
        baseline_section = "SCENE'S ORIGINAL LIGHTING: none captured (scene may have no lights, or baseline not yet captured)."

    transforms_section = (
        f"YOUR OWN LIGHTS (create_light/create_light_near — the only lights you assign roles to):\n"
        f"{agent_light_lines}\n\n"
        f"{baseline_section}\n\n"
        f"OTHER SCENE OBJECTS (non-lights, for spatial anchoring — positions/rotations only):\n"
        f"{non_light_lines}"
    )

    bounds = get_scene_bounds()
    bounds_section = (
        "Scene bounding box (real spatial grounding — any position you give to "
        "create_light/set_object_transform outside this range will be rejected):\n"
        f"- x: {bounds.min_x:.1f} to {bounds.max_x:.1f}\n"
        f"- y: {bounds.min_y:.1f} to {bounds.max_y:.1f}\n"
        f"- z: {bounds.min_z:.1f} to {bounds.max_z:.1f}\n"
        f"- SCENE DIAGONAL: {bounds.diagonal:.1f} world units, corner to corner. "
        "Use this directly to size a light's `range`: a KEY light's range should "
        "typically be AT LEAST 25-40% of this diagonal to visibly shape a "
        "meaningful portion of the room (reach the floor/walls with a real "
        "gradient) rather than only its own small local radius. A range much "
        "smaller than that, even at high intensity, reads as 'a bright dot in "
        "the dark' no matter how dramatic the mood calls for — this is a sizing "
        "rule, not a mood choice; it applies the same way to every archetype."
    )

    color = get_color_adjustments()
    vignette = get_vignette()
    fog = get_fog()
    ambient = get_ambient()
    post_processing_section = (
        "Current scene-wide post-processing (these effects STACK with "
        "each other and with individual light changes — if several are "
        "already pushing the scene darker/colder/more desaturated, adding "
        "more on top often over-darkens and flattens the image instead of "
        "improving the mood; consider whether you should pull one lever "
        "back rather than pushing a different one further):\n"
        f"- ColorAdjustments: post_exposure={color.post_exposure}, contrast={color.contrast}, "
        f"saturation={color.saturation}, color_filter=({color.color_filter_r}, {color.color_filter_g}, {color.color_filter_b})\n"
        f"- Vignette: intensity={vignette.intensity}, smoothness={vignette.smoothness}\n"
        f"- Fog: enabled={fog.enabled}, density={fog.density}, "
        f"start_distance={fog.start_distance}, end_distance={fog.end_distance}, "
        f"color=({fog.color_r}, {fog.color_g}, {fog.color_b})\n"
        f"- Ambient intensity: {ambient.intensity} (uniform fill applied to the WHOLE "
        "scene regardless of any individual light — Unity's default is 1.0; this is "
        "usually why a dark zone won't go near-black even with a light's range/"
        "intensity pulled right down. Low (0.0-0.15) for dramatic moods, near-default "
        f"for diffuse/soft ones.)"
    )

    spatial_breakdown = load_cached_spatial_breakdown(get_active_scene().path, live_scene=scene)
    spatial_section = (
        format_spatial_breakdown_for_prompt(spatial_breakdown)
        if spatial_breakdown is not None
        else ""  # no cache yet for this scene — main.py's run() ensures one exists before any attempt
    )

    camera = get_camera_info()
    if camera is not None:
        camera_section = (
            "MAIN CAMERA (2026-11-30, Eran's call — a producer adjusts this constantly in "
            "production, treat it as live input, not a fixed assumption): real projection data, "
            f"position=({camera.pos_x:.1f}, {camera.pos_y:.1f}, {camera.pos_z:.1f}), "
            f"rotation=({camera.rot_x:.1f}, {camera.rot_y:.1f}, {camera.rot_z:.1f}), "
            f"field_of_view={camera.field_of_view:.1f} deg, aspect={camera.aspect:.2f}, "
            f"near_clip={camera.near_clip:.2f}, far_clip={camera.far_clip:.1f}, "
            f"orthographic={camera.orthographic}"
            + (f", orthographic_size={camera.orthographic_size:.1f}" if camera.orthographic else "")
            + (
                f". FOCUS DISTANCE (straight down the camera's center, independent of FOV/zoom): "
                f"~{camera.focus_distance:.1f} world units to whatever's centered in frame — use this, "
                "not a guess, to scale how far a light needs to reach or how close it should sit."
                if camera.focus_distance is not None
                else ". Focus distance unavailable (center ray hit nothing)."
            )
            + " IMPORTANT: a light does NOT need to sit inside this camera's frustum to be correct — "
            "only its ILLUMINATION EFFECT needs to be visible on surfaces the camera sees. An "
            "off-screen light throwing visible light onto an on-screen wall/object is completely "
            "normal and often the right call (e.g. a lamp just out of frame, a window light from "
            "behind the camera). The only hard placement constraint is the scene's real bounding "
            "box (see below) — not the frustum."
        )
    else:
        camera_section = "MAIN CAMERA: none found in the scene."

    palette = get_scene_palette()
    if palette is not None:

        def _fmt_color(c: tuple[float, float, float] | None) -> str:
            return f"({c[0]:.2f}, {c[1]:.2f}, {c[2]:.2f})" if c is not None else "none found"

        palette_section = (
            "SCENE COLOR PALETTE (2026-11-30, Eran's call — extracted from the scene's OWN real "
            "baseline screenshot pixels, not guessed: this project's color choice was flip-flopping "
            "warm/cold run to run on the identical scene/mood, because nothing grounded it in what's "
            "actually IN the room): "
            f"dominant={_fmt_color(palette.dominant)}, secondary={_fmt_color(palette.secondary)}, "
            f"accent={_fmt_color(palette.accent)}. DEFAULT: pick your key/fill/rim colors FROM or NEAR "
            "this palette (e.g. an arcade room whose dominant color is cyan should get a cyan-leaning "
            "key, not an arbitrary warm or cold pick) — this makes the lighting feel native to the "
            "scene's real content instead of an unrelated color laid on top of it. A mood that "
            "deliberately wants to CLASH with the scene's own palette for contrast is a real, valid "
            "idea, but not implemented yet — match the palette for now, every time."
        )
    else:
        palette_section = "SCENE COLOR PALETTE: not available (no baseline captured yet, or it predates this field)."

    baseline_brightness = get_baseline_brightness()
    brightness_section = (
        f"Scene's baseline render brightness (measured once, untouched scene, before any mood edits): "
        f"mean={baseline_brightness.mean_brightness}/255, p90={baseline_brightness.p90}/255. "
        "Use this as your calibration anchor for 'how bright is bright' in THIS scene's own units — "
        "for a genuinely dominant dramatic key light, the ATTEMPT's own rendered p90 should end up "
        "clearly, measurably above this baseline p90, not just relatively brighter than your other "
        "lights. An intensity number alone means nothing without this reference; this works even on "
        "a scene with no existing lights, where baseline would simply measure near-black."
        if baseline_brightness is not None
        else ""
    )

    return f"{transforms_section}\n\n{bounds_section}\n\n{camera_section}\n\n{palette_section}\n\n{post_processing_section}\n\n{spatial_section}\n\n{brightness_section}"
