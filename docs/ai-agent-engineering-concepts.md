# AI agent engineering concepts

A reference, not a chronological log (that's `docs/mood-test-results.md`).
Each entry is a general AI-engineering principle this project actually hit,
with what it looked like concretely here and what it measurably changed.
Reread this when starting a new agentic project, not just this one.

This is a broad INDEX across concepts — `docs/agent-output-quality-techniques.md`
already has full mechanism-level deep dives on reasoning-first field
ordering and the model-vs-instructions-vs-architecture diagnostic method;
this doc cross-references those rather than re-explaining them, and covers
everything else that came up across the project.

## 1. Structured output as a forcing function, not just a data format

**Principle:** prose instructions ("please try something different," "follow
key/fill/rim lighting") are *suggestions* — a model can nod along and still
not do them. A required structured field the model must fill in for every
relevant item, every turn, forces the behavior instead of hoping for it.

**Here:** the agent kept reaching for the same 1-2 levers (intensity,
grading) attempt after attempt, ignoring prose telling it to vary approach.
Fixed by adding a `Lever` enum + `LeverUsage` list the agent must fill in
exhaustively (every lever, `changed: bool` + a real reason) every attempt —
not optional, not summarized, every single category accounted for.
Immediately broke the habit. Same pattern applied again later for
`LightRole`/`light_role_assignments` (every light gets an explicit
KEY/FILL/RIM/PRACTICAL/UNUSED role + reasoning, every attempt).

**Effect:** lever-diversity bug fixed on the first retry after the schema
change. Confirmed the model *can* reason correctly about structure
(key/fill/rim) once asked to commit to it explicitly in output.

## 2. Verified state, never self-reported state

**Principle:** an agent's own account of what it did (`changes_summary`,
free-text claims) can diverge from what actually happened in the system —
not because it's lying, but because describing an action and performing
it correctly are different skills. Don't branch logic on self-report when
you can independently measure the real state.

**Here:** `main.py` never trusts `decision.lever_accounting` alone —
every attempt it independently snapshots real scene state before/after and
diffs it (`_snapshot_lever_state`/`_diff_levers`), logging any mismatch
between self-reported and verified. Caught real divergences this way.
Same principle extended to `light_role_assignments`: the serialized
conversation history includes the agent's role *claims* right next to the
REAL light state (`get_light_properties`, not self-report) measured after
the attempt — so the model can see its own claim-vs-reality gap directly.

**Effect:** this is the single most load-bearing principle in the project.
Every guardrail that matters is a check against measured reality, not
against what the model said it did.

## 3. Reasoning-first field ordering in structured output

See `docs/agent-output-quality-techniques.md`'s "Technique 1" for the full
mechanism (autoregressive generation, why field order IS generation order).
Applied here: both `judge.py`'s `MoodJudgement` (`reasoning` before
`mood_match_score`) and `agent.py`'s `LightingDecision` (`mood_breakdown`
→ `reasoning` → `light_role_assignments` → `lever_accounting` →
`changes_summary`) are ordered this way deliberately. Necessary but not
sufficient on its own — see #4.

## 4. "Score must follow reasoning" needs to be an explicit rule, not implied

**Principle:** even with reasoning-first field order, a model can still
write an accurate critique and then assign a disconnected score — the
critique and the number aren't automatically coupled just because they're
adjacent fields. If the scoring contract matters, state outright that the
number must be justified by what was just written, not merely preceded by it.

**Here:** caught live — the judge wrote "extremely dark overall...
collapses to near-black... not especially cinematic" and still scored it
6/10 PASS. Reasoning and score were disconnected despite correct field
order. Fixed by adding an explicit instruction: the score MUST follow from
what the reasoning actually describes; a reasoning full of real problems
cannot score a pass just because the mood direction was roughly right.

**Effect:** re-judged the EXACT SAME saved image, same near-identical
reasoning text, new score 4/10 FAIL. Proved the earlier pass was a scoring
bug, not a disagreement about the image — same evidence, different verdict,
purely from making the score-follows-reasoning contract explicit.

## 5. Persona design measurably changes an evaluator's behavior on identical input

**Principle:** an LLM-as-judge's score is a function of its instructions,
not purely "what's objectively in the image/data." A vague or neutral judge
persona can under- or over-score consistently; a persona with a concrete
domain-expert identity and specific failure modes to watch for changes the
actual numbers it produces, on the exact same input.

**Here:** gave the judge a persona ("elite AAA lighting producer/
cinematographer, zero patience for lazy fake-drama tricks") plus a
concrete, named failure mode to watch for (small self-illuminating props
≠ the room being lit). Re-judged the same saved frame before/after the
persona change.

**Effect:** same image, 6/10 → 4/10. Nothing about the artifact changed;
only the evaluator's framing did. A reminder that "the judge said X" is
never a neutral fact independent of how the judge was built.

## 6. Asymmetric statefulness: give the actor memory, keep the evaluator fresh

**Principle:** conversation continuity helps a model that's iterating
toward a goal (it can notice "I already tried this, it didn't work").
The same continuity HURTS a model that's supposed to independently judge
each new attempt — a judge that remembers its own past verdict is tempted
to grade a "trying to improve" result more favorably regardless of whether
it earned it. Continuity and independence are in tension; decide
deliberately which side of a two-agent system needs which.

**Here:** confirmed the judge is stateless (fresh `Runner.run()` call every
time, no memory of its own past scores) and decided to KEEP it that way —
explicitly discussed and rejected giving it history, for exactly the
anchoring-bias reason above. Instead gave the LIGHTING agent real
conversation history (see #8), since it's the side that actually needs to
notice repeated failed claims.

**Effect:** the judge stayed the reliable, independent signal that caught
the score-disconnect bug in #4; giving it memory would have risked
reintroducing a version of that same bug through a different mechanism.

## 7. Hybrid prose+JSON beats forcing everything into one format

**Principle:** when building agent-facing context (a prompt, a history
turn), don't force narrative/judgment content into structured formats it
gains nothing from, and don't leave precise record-like content as loose
prose where it can be paraphrased ambiguously. Match the format to the
content: free text for judgment, compact structured blocks for facts.

**Here:** `_serialize_decision()`'s conversation-history turns keep
`reasoning`/`changes_summary` as plain prose (nothing structural to
represent) but render `light_role_assignments`, the verified lever diff,
and the real light state as small JSON blocks (specific IDs and measured
numbers that shouldn't be paraphrased loosely). The alternative — one
giant JSON blob including the narrative fields — was considered and
rejected: this history's only consumer is the model's own next turn, not
a database, so model-readability was the actual design goal, not uniform
machine-parseability (there's already a separate structured log,
`mood_test_log.jsonl`, for that need).

**Effect:** avoided unnecessary escaping/verbosity on narrative fields
while keeping precision exactly where ambiguity would have cost something
(which light had which role, across several similarly-named lights).

## 8. Close the claim-vs-reality loop explicitly, in the agent's own context

**Principle:** when a model makes a structured prediction about the effect
of its own action ("this light will shape the room"), the most direct way
to correct a systematic gap between its predictions and reality is to put
the verified outcome back in front of the model, next to its own claim, in
its own words — not to just add a rule trying to prevent the gap in the
abstract.

**Here:** the real conversation-history rebuild (attempt_history as real
assistant/user turns instead of a flattened recap) exists specifically so
a future attempt can see "I called light X my KEY" directly beside "light
X's real intensity was Y" from `get_light_properties`. This is the
concrete mechanism behind #2 and #6 working together.

**Effect:** verified live — the agent's own role claims evolved coherently
attempt to attempt in the same run (fixtures reclassified fill → practical
→ unused as it moved real work onto its own created lights), consistent
with it tracking its prior claims rather than re-deriving them from a
paraphrase each time.

## 9. Guardrails are safety nets on both tails, never a creativity limiter

**Principle:** a guardrail should reject genuinely broken/unsafe output
(crushed to black, zero real change) — it should never narrow the
legitimate creative range by rejecting something merely unusual. When a
guardrail is miscalibrated, the fix is recalibration against real
evidence, not permanently tightening scope to avoid the failure mode.

**Here:** established and re-applied repeatedly — e.g. the grading-severity
formula initially penalized negative saturation (full B&W desaturation,
a legitimate noir technique) the same as a real exposure crush; fixed once
confirmed URP's saturation is luma-preserving and doesn't actually reduce
brightness, so only over-saturation still counts as risk.

**Effect:** a real noir attempt that was wrongly rejected (severity 4.44
vs. floor 3.9, almost entirely from the saturation term) now computes to
2.44 — correctly passes the same guardrail without loosening it for
genuinely risky cases.

## 10. Isolate variables before trusting a calibration measurement

**Principle:** when sweeping one variable to find its real working range,
every OTHER variable that could independently suppress the signal has to
be controlled (zeroed or held at a known-neutral value) first — otherwise
a confound masquerades as the thing you're measuring.

**Here:** an intensity sweep inside a scene state that still had leftover
aggressive grading (contrast=58+, heavy vignette) suggested intensity
needed to reach 50,000 to matter. Re-swept properly isolated (one light,
zero ambient/grading first, then realistic moderate grading) — real=200
alone reproduced the project's whole-history "good baseline" brightness.
The "50,000" number was real artifact of a confounded measurement, not of
the actual intensity scale.

**Effect:** avoided committing to a 250x-too-large conversion factor that
would have been calibrated against a contaminated measurement.

## 11. Verify via official docs AND a live test — neither alone is enough

Related to `docs/agent-output-quality-techniques.md`'s "Technique 2"
(cheapest/most-likely-cause-first diagnostic order) — same discipline,
applied to a platform/library question instead of a model-vs-instructions
question.

**Principle:** when investigating whether a platform/library behaves a
certain way, check authoritative documentation before writing any fix code
(don't guess-then-patch) — but also don't stop at the docs alone, confirm
empirically, since docs can describe an unused/irrelevant code path or be
stale.

**Here:** before touching any code for the intensity-scale bug, searched
Unity's own official URP/HDRP docs to check whether a legacy/physical
light-units toggle existed. Docs showed URP's documented DEFAULT is the
small legacy-style scale (not forced physical units) — which could have
been read as "nothing to fix here." Instead of stopping there, tested
empirically: switched the scene's own `lightUnit` tag (Candela↔Lumen) at a
fixed intensity and measured a byte-identical render — proving the tag is
inert in URP regardless of what the docs imply about defaults.

**Effect:** confirmed, not assumed, that no toggle existed to flip and a
real code-level conversion was the only path — avoided both an impulsive
code change based on a hunch AND a false "docs say it's fine" dead end.

## 12. Boundary-only conversion layers instead of a system-wide rewrite

**Principle:** when a scale/unit mismatch is found deep in a dependency
(here: Unity's real light-intensity math needing ~10x the project's
assumed numbers), the lower-risk fix is a conversion at the smallest
possible number of I/O boundary points — not propagating the new scale
through every guardrail, instruction, and historical reference that
assumes the old one.

**Here:** `LIGHT_INTENSITY_REAL_PER_NICE` + `nice_to_real_intensity()`/
`real_to_nice_intensity()`, applied ONLY at the two agent-facing boundary
functions (`set_light_properties` write, `get_light_properties` read).
Every guardrail, instruction, and doc that reasons in the familiar 0-20
scale needed zero changes.

**Effect:** the entire fix was two functions and two call sites, not a
rewrite of every number in the codebase — and it's reversible/adjustable
in one place if the real multiplier ever needs revisiting.

## 13. A structural fix can silently corrupt data that predates it — audit, don't just add

**Principle:** when changing what a stored value MEANS (not just how it's
produced going forward), anything already on disk in the old meaning needs
an explicit migration check — a "the field is just a number" assumption
will silently misinterpret old data under the new rule.

**Here:** the original scene's baseline-captured light intensities (0.81,
2.17) predated the intensity-scale conversion — plain small numbers, never
meant to be divided by anything. The new read-side conversion
unconditionally divides by 10 on every read, so these pre-existing numbers
started reporting as 0.081/0.217 — double-dividing values that were never
"real"-scaled to begin with.

**Effect:** caught before it did real damage (the original fixtures would
have looked permanently, silently negligible) by explicitly re-migrating
the baseline (re-writing the true historical values through the new write
path, recapturing). General lesson: a "fix the read/write path" change is
incomplete without an audit of already-stored values under the new
contract.

## 14. Split code-decided guardrails from LLM-judged quality, by cost and reliability

**Principle:** reserve the expensive, subjective LLM judge call for
genuinely holistic quality questions. Catch cheap, objective, or
arithmetic-checkable failure classes with deterministic code first — it's
faster, free, and more reliable than hoping an LLM notices the same thing
every time.

**Here:** the pre-render `_grading_severity` arithmetic guardrail, the
pixel-stat visibility/contrast checks, and the transform-mandate guardrail
all run BEFORE any render or judge call, rejecting likely-crushed or
clearly-non-compliant attempts for free. The judge is only ever called on
an attempt that already passed every deterministic check.

**Effect:** several real crush bugs this project chased across multiple
sessions were caught and fixed at this cheap layer, without ever needing
the judge to reliably notice "this is basically black" — which pixel
statistics do far more reliably than an LLM glancing at an image.

## 15. The escalation ladder: match a failure to the cheapest level that fits, don't skip rungs

**Principle:** a bug or capability gap in an agentic system isn't automatically
"add a new agent." There's a ladder, cheapest and most falsifiable first, and
each rung should only be reached for once the one above it is actually proven
insufficient on real evidence, not assumed insufficient from a hunch:

1. **Missing fact/rule in code.** No reasoning or guardrail needed — just a
   correctness bug. (Example: the GI settle-frame bug below — "wait for
   convergence before scoring" isn't a judgment call.)
2. **Deterministic guardrail.** The agent's reasoning is fine; the *output*
   needs checking against a known numeric line (a floor/ceiling on measured
   reality), because self-report can diverge from what actually happened.
   See #2 and #14 above.
3. **Instruction/system-prompt fix, same agent.** The agent has the right
   tool and the right information, but the *order of events* or priority is
   wrong — teach it the correct flow, don't add machinery.
4. **New tool, same agent.** The agent is reasoning correctly in prose but
   has no dial to act on it — wire a new tool so it can actually do the
   thing, instead of hoping prose substitutes for capability. See #1 above
   (`Lever`, `LightRole`) — new tools/fields for the SAME agent, not a new one.
5. **New agent.** Only once 1-4 are shown, on real evidence, not to hold —
   and the remaining gap is a genuinely different KIND of judgment the
   existing agent's frame can't express, not just "more stuff to reason
   about." Scope the new agent to one narrow question.
6. **Orchestration across agents.** Only once you have multiple agents AND
   have observed real coordination failures (bad handoffs, conflicting
   retries) — decide code-driven vs. LLM-driven orchestration from that
   evidence, not preemptively.

**Here:** surfaced exactly this way, live (2026-12-02). Fixing SCGI's
settle-frame bug (rung 1) flipped a previously "confirmed non-monotonic"
bounce_intensity A/B result back to a clean monotonic one — the earlier
finding was noise from an unmeasured convergence gap, not a real signal.
Separately, Eran proposed splitting a "rendering agent" (GI + post-processing)
out of the lighting agent, reasoning that the two responsibilities could
fight each other. Pushed back: the one historical case of this exact conflict
(global_grading crushing the lighting agent's own key light, 2026-11-25) was
already fixed at rung 2 (a grading-severity guardrail) and rung 3 (an
instruction on render-pipeline order), inside the SAME agent — proving the
architecture can already absorb this failure class without a new agent.
Recommendation: re-run the eval with the settle fix in place first (confirm
the failure is still real, not a stale hypothesis), then only escalate rung
by rung if guardrails/instructions genuinely can't hold.

**Effect:** avoided a premature architecture split (a new agent, a new
sequencing problem between it and the lighting agent's retry loop, and a new
single point of failure with no guardrail to catch a bad upstream call) for
a problem that hadn't been shown to survive the actual bug fix yet. General
lesson for any future agentic project: the ladder's cost increases
monotonically down each rung (more prompt surface, more failure modes, more
latency/cost to maintain) — optimized engineering is knowing which rung a
given failure actually belongs to, not defaulting to the most expensive one
because it feels like the "real" fix.

## 16. Atmosphere-before-lights: project a real-world sequencing decision into field ORDER, not just prose

**Principle:** when a human expert would reason about a problem in a specific
sequence (establish the room's baseline atmosphere before deciding where to
put lights), the most reliable way to make an LLM agent follow that same
sequence is the mechanism this project already proved in #3 — field order IS
generation order, autoregressively — not a prose instruction asking it to
"think about X before Y." Prose can be nodded along and ignored; order
actually conditions what tokens come next.

**Here:** the horror eval run surfaced two real problems at once: (1) the
agent's own `bounce_intensity` choices (11.0 -> 11.0 -> 12.5) kept drifting
toward a stale, now-disproven target because the instructions still said
"~11x" (fixed separately, see #15's case study and the bounce_intensity
guidance rewrite in `agent.py`); (2) the agent satisfied the
`no_emissive_change` guardrail's letter by editing an object (`Projector`)
that was never visible in the actual camera frame, while a genuinely bright,
camera-visible prop in the SAME frame got no credit — the agent had never
been forced to commit to "what's already glowing in this room" before it
started planning where to put NEW lights. Restructured `LightingDecision`'s
field order: `mood_breakdown -> judge_feedback_acknowledgments ->
camera_awareness -> atmosphere_plan -> light_role_assignments ->
lever_accounting`. The new `AtmospherePlan` class (own `reasoning` +
`emissive_adjustments`) is filled BEFORE `light_role_assignments`, forcing
the agent to commit to atmosphere (what's glowing, what grading this mood
needs) before it ever plans a light's role. Also removed the standalone
top-level `reasoning` field entirely — every sub-model that makes a real
decision now carries its OWN scoped reasoning next to that decision
(`atmosphere_plan.reasoning`, `camera_awareness.reasoning`, each
`light_role_assignments[].reasoning`), consistent with how every other
decision field in this schema already works (`LeverUsage.note`,
`JudgeFeedbackAcknowledgment.note`). A vague top-level field disconnected
from either domain was never pulling its weight.

**A schema fix alone doesn't catch a wrong-but-present answer, though** —
`EmissiveAdjustment` also got a new required `in_camera_view: bool` field,
forcing the agent to cross-reference the scene context's own `[IN VIEW]`/
`[off-camera]` tag before picking a target, directly targeting the
"technically changed something, nobody can see it" loophole. This is the
field-forcing-presence layer (see #17) catching a real content problem that
field order alone only makes less likely, not impossible.

**Effect:** not yet measured at scale (one re-run in progress as of this
writing) — recorded here for the mechanism and reasoning, re-visit once
there's a real before/after score to cite.

## 17. Instructions and structured output enforce different things — know which one you need

**Principle:** prose instructions and structured output schemas are not
interchangeable enforcement mechanisms, they operate on different axes, and
conflating them leads to fixing the wrong layer.

- **Prose instructions** condition the token distribution, but compliance is
  *soft* — nothing stops the model from acknowledging a rule in its own
  reasoning and then not following it, especially once the prompt is long
  (this project's own "instruction complexity cliff" finding: rules buried
  deep in a long system prompt get dropped). Best for genuine judgment calls
  that can't be reduced to a checkable field ("vignette should feel earned,
  not slapped on").
- **A required structured field** makes *omission* structurally impossible —
  the schema won't validate without it. Proven repeatedly in this project
  (#1): prose "try something different" did nothing, a required `Lever`
  enum with exhaustive per-item accounting broke the habit immediately.
  But a required field does NOT enforce that its *content* is good — see
  #16's emissive bug, the field was dutifully filled with a real, checkable,
  completely unhelpful answer.
- **Field ORDER** is a third, separate mechanism (#3): because generation is
  autoregressive, an earlier field's tokens are genuinely part of the
  context conditioning a later field's generation, not just documentation of
  a sequence a reader follows. This is real enforcement of *what the model
  attends to*, but still probabilistic — the model can still write a
  shallow answer in the earlier field.
- **A deterministic guardrail on measured reality** is the only mechanism
  with zero dependency on the model's cooperation — it doesn't ask the model
  to self-report anything, it diffs real state (#2) or checks a real pixel
  stat, and rejects regardless of what any field claims.

**Net ordering, weakest to strongest enforcement:** prose < field order
(conditions generation) < required/exhaustive field (forces presence) <
deterministic check on real state (forces correctness). Structured output is
strictly more enforcing than prose for the PRESENCE/SHAPE of a decision, but
neither prose nor structured output alone enforces the CORRECTNESS of what
actually happened — only measuring real state does. Pick the mechanism that
matches what you're actually trying to guarantee, not the one that feels
more "structured" or "architectural."

**Here:** this project's whole development history is implicitly organized
around this hierarchy without ever stating it as one framework before now —
every "prose didn't work, added a required field" fix (#1, light roles,
lever accounting, judge feedback acknowledgments) is rung 2 of this list;
every "field was filled correctly but still wrong" fix (#2, #14, #16's
emissive bug) needed rung 3 or 4, not a bigger schema.

**Effect:** gives a concrete diagnostic for future sessions: when a new
failure shows up, ask "is the model not even trying (prose problem), not
being forced to commit (missing required field), committing in the wrong
order (field-order problem), or committing correctly but to something wrong
(needs a guardrail on real state)" — before reaching for a bigger schema or
a longer prompt as a default reflex.

## 18. Self-report-vs-reality fabrication is a named, researched failure mode — don't try to out-prompt it

**Principle:** a model filling a required field with a plausible value instead
of doing the underlying action it describes isn't a one-off quirk of this
project's agent — it's a documented class of failure (OpenAI's "reward-
guessing"/hallucination framing, "overclaiming"/"progress drift" papers,
CRITIC's self-critique-vs-tool-verified ablation) with a consistent finding
across all of it: self-critique and more required fields contribute roughly
zero to negative value; only external, tool-verified grounding closes the gap.

- **Confirmed three times in this project**, same shape each time:
  `shadow_strength` (fixed by promoting to a required field, then verified
  against real scene state), `target_effective_brightness` (committed value
  dropped a whole term of its own stated formula — intensity*color instead of
  intensity*color*bounce — until a single worked numeric example was added),
  `aim_at_instance_id` (claimed a target the real rotation never pointed at,
  closed by cross-checking against a real raycast, same mechanism as #2).
- **A required field alone never closes this gap** — it gives you a legible,
  checkable SURFACE to catch the mismatch on, it does not reduce the base
  rate of the mismatch happening. The deterministic check is doing all the
  real work; the field is bookkeeping.
- **Don't add more LLM calls/agents to fix it either** — this is explicitly
  the wrong rung. A same-model self-critique pass, or a second verifier
  agent, measurably underperforms a cheap deterministic check in the
  literature this project researched (CRITIC's ablation: -0.03 to +2.33 F1
  for self-critique alone vs. +5 to +12 for tool-verified critique) — and
  costs more, directly against this project's own cheap/fast/code-orchestrated
  positioning.

**Effect:** when a new structured field's self-reported value doesn't match
reality, the fix is always "add/extend the deterministic cross-check," never
"ask the model to be more careful" or "add a verifier pass" — those are
proven not to work for this specific failure shape.

## 19. Multi-constraint dilution: isolate the ONE fix that matters, don't bury it among several

**Principle:** when feedback contains several recommendations at once
(several judge recs, several lint errors, several review comments), model
compliance with any SPECIFIC one drops as the total count rises — and the
model disproportionately satisfies whichever is easiest, not whichever is
most important. This is a measured phenomenon (RealInstruct/DECRIM-style
multi-constraint-compliance findings), not a prompting-quality issue.

- **This project's exact symptom**: the judge recommends `rotation`
  alongside `intensity`/`falloff_range`/`global_grading` every attempt; the
  agent reliably "addresses" the easier numeric levers (color, intensity)
  and leaves rotation untouched, attempt after attempt, despite a required
  acknowledgment field asking it to engage with every recommendation.
- **Fix**: don't rely on volume/emphasis in prose to signal priority — pull
  the single highest-leverage recommendation OUT of the list entirely into
  its own clearly labeled block (`MUST_FIX`), separate from the remaining
  (de-emphasized) recommendations. This is a prompt-formatting change only,
  zero new fields, zero added LLM calls.
- **Get the scope right**: the fix belongs at the FIRST point the
  recommendation reaches the model, not at a guardrail that only fires after
  the model already ignored it once. Caught live this session — a MUST_FIX
  block was first added to a guardrail's rejection feedback (reactive, late)
  before being moved to the judge's own `recommendations_text` (the primary,
  proactive channel every failed attempt already goes through).

**Effect:** cheapest possible fix for "the agent keeps fixing the wrong
thing when told multiple things" — try this before any schema or guardrail
change when the actual complaint is "ignored one of several instructions,"
not "fabricated a value."

## 20. A guardrail's blast radius depends entirely on WHOSE state it checks — per-attempt vs. cumulative is not a style choice

**Principle:** two guardrails that look structurally identical (reject if
lever X wasn't touched) can have wildly different real-world cost depending
on whether they check `attempt_levers` (this attempt's own diff) or
`levers_touched_this_run` (accumulated across the whole case). The
per-attempt version silently re-demands the SAME lever be touched on every
single future attempt even after it was already correctly satisfied once —
turning a one-time requirement into a recurring tax.

**Here:** `no_transform_change` and `no_bounce_intensity_change` were both
fixed to the cumulative check on 2026-11-30 after being caught false-
rejecting a correct later attempt that had legitimately already satisfied
the requirement earlier in the case. `no_emissive_change` never got the same
fix and sat unnoticed as a per-attempt check — confirmed via real guardrail-
firing data (concept #18's logging) to fire in 8 of 8 eval runs in a single
session, always on attempt 1, a 100% guaranteed cost rather than the
variable safety net every sibling guardrail is.

**Effect:** whenever a new "require lever X at least once" guardrail is
added, copy the cumulative-check pattern from an existing sibling by
default, not the simpler per-attempt diff — the per-attempt version is a
latent, easy-to-miss cost bug, not a safer default. And when a project
reports "too many guardrails are wasting attempts," check real firing-rate
data before assuming the fix is fewer guardrails — this session's actual
data showed 11 of 14 guardrails never fired once; the cost was one specific,
confirmed bug in a single guardrail, not guardrail count.
