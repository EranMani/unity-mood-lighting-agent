# Unity Bridge — History

Relocated 2026-12-03 when `unity_bridge.py` (one 2,575-line file) was split into
topic modules (`unity_cli_utils.py`, `unity_geometry.py`, `unity_camera.py`,
`unity_capture.py`, `frame_metrics.py`, `unity_lights.py`, `unity_emissive.py`,
`unity_post_processing.py`, `unity_skybox.py`, `unity_scene.py`,
`unity_scene_baseline.py` — `unity_bridge.py` itself is now a thin re-export
shell so no other file's imports had to change). Each new file keeps a short
docstring per function; the real history — bugs found, calibration numbers,
live debugging — lives here instead, organized by the module it now belongs
to. Nothing below is new information, it's the same reasoning that used to
sit inline as giant comments, just moved so the code is scannable.

## unity_cli_utils.py

- `_run_unity_script()` always writes the C# to a temp `.cs` file and calls
  `--file`, never inline `--code`. Found live: a long inline script argument
  blew Windows' ~32K command-line length limit on a scene with many lights
  (`WinError 206`, "filename or extension is too long") restoring a baseline
  against the Synty Demo_Interior scene — the project's original sparse test
  scenes never had enough objects to hit this.
- `GetInstanceID()` is obsolete in this Unity version (hard compile error).
  `GetEntityId()` replaces it, but the raw struct has no public fields —
  `.ToString()` alone isn't enough, `.GetRawData().ToString()` is required
  for a usable, precise value. `gameobject create`'s own CLI JSON response
  truncates large instance IDs (float precision loss in its JSON encoder,
  e.g. returned `...755000` for a real ID of `...755038`) — never trust a
  CLI command's own returned instanceId for a large number, only script
  eval's `GetEntityId()` path.

## unity_geometry.py

- `list_scene_transforms()`'s collider/light-walk rule (locked in with Eran
  after finding "Wall" had zero colliders anywhere, only its individual prop
  children did — aiming/raycasting at root-only objects silently missed real
  geometry): for each root, if it or any descendant has a Collider, walk down
  each branch and emit the FIRST collider-bearing node found (stop
  descending once found). An earlier version only checked one level below
  root, which silently emitted zero entries for real geometry sitting 2+
  levels deep behind a collider-less grouping transform — confirmed via
  `Physics.RaycastAll` hitting nested props (`SM_Prop_Console_03`) that the
  listing never surfaced. Same shape for Light components: a root named
  "Light" had no Light component itself, just 2 Point Light children —
  `set_light_properties` failed on it ("no component of type 'Light'")
  until the walk was taught to emit light-bearing children instead of a
  collider-less, light-less container.
- `in_view` (2026-11-28): frustum via `GeometryUtility.TestPlanesAABB`
  against the object's real `Renderer.bounds`, falls back to
  `WorldToViewportPoint` for objects with no renderer nearby (lights, Global
  Volume). Occlusion was tried TWICE more (multi-sample raycast with a
  minimum-occluder-thickness filter, a Splinter-Cell-style line-of-sight
  pattern) and abandoned: this Synty pack's real wall panels are themselves
  as thin as decorative clutter (`minExtent≈0.11` for both), geometry size
  alone can't separate them. The real fix (a LayerMask separating structural
  geometry from clutter) needs hand-authoring on a purchased asset pack, not
  something to guess from code — parked, frustum-only (validated 35/84
  objects) is what shipped.
- `bounds_volume` (2026-11-29): real furniture/structural props cluster at
  volume 5-200+, decorative clutter (name tags, sticky notes) at 0.001-0.01
  — a continuous curve, not a clean gap, so `BOUNDS_VOLUME_PROMPT_FLOOR=0.5`
  is a deliberate judgment-call cutoff (measured live, not guessed), keeping
  ~130 distinct in-view props (down from 1,583 raw).
- `light_fields` inlined into the same transform walk (2026-12-03, per-attempt
  loop timing pass): previously every light's intensity/color/range/etc.
  needed a SEPARATE `get_light_properties()` subprocess round-trip per light,
  called from `agent.py`'s `get_scene_context()` every attempt. The C# walk
  already calls `GetComponent<Light>()` to set `is_light` — reading the
  Light's own properties while already there eliminates N round-trips down
  to zero extra calls.
- `set_object_transform()` deliberately does NOT use the Unity CLI's own
  `gameobject set_transform --position/--rotation` — confirmed live,
  2026-11-24: that CLI command writes `transform.localPosition` (relative to
  parent), while every READ in this project (`list_scene_transforms`,
  `get_scene_bounds`) reports `transform.position` (WORLD space, parent
  already baked in). Any object with a non-identity parent silently landed
  somewhere completely different from what was requested. Fixed by assigning
  directly to `transform.position`/`eulerAngles` (Unity's own world-space
  setters) via script eval.
- `check_rotation_aims_at_geometry()` computes a CANDIDATE rotation's forward
  vector via Unity's own `Quaternion.Euler` (never reimplemented in Python —
  getting Unity's real rotation convention wrong by hand is exactly the bug
  class this guardrail exists to catch) and raycasts from there, without
  ever touching the real object — `origin`/`rot`/`direction` are just
  numbers computed in memory, a pure "what if" query against existing
  colliders.
- `get_scene_bounds()`: Eran caught the agent setting fog `end_distance=35`
  in a room whose real diagonal is ~22.8 — fog extending well past the far
  wall reads as flat haze, not atmospheric depth. The diagonal is what
  `set_fog`'s guardrail checks distances against.
- `get_camera_view_bounds()` (2026-11-30): a production camera's FOV/zoom
  changes constantly, and the room-size estimate must be robust to that, not
  derived FROM it. Originally cast rays via `cam.ViewportPointToRay`, which
  bakes in the camera's LIVE FOV/aspect — zooming in tightened the probe
  cone and crushed the resulting bounding box (confirmed live: diagonal
  22.8 → 4.6 off a camera move alone, zero scene change). Fixed: rays anchor
  at the camera's real position/rotation but cast at a FIXED 50° reference
  half-angle, independent of the camera's live lens.
- `check_position_within_bounds()`'s `BOUNDS_PADDING_FRACTION=0.10`
  (2026-11-27): the function's own original docstring flagged "no padding
  margin... if this rejects too eagerly, that's the first thing to loosen"
  months before it actually bit (`post_apocalyptic`'s no-transform-change
  loop). Bounds are computed from object PIVOT positions, not mesh surfaces,
  so a placement slightly past the measured box can still be visually
  inside the room — padding is a FRACTION of each axis's extent so it scales
  with scene size instead of being tuned per-scene.

## unity_camera.py

- `CameraInfo` (2026-11-30): in production a producer adjusts the camera's
  position/rotation/FOV/lens constantly — the lighting agent needs to reason
  about scale/distance from THIS, not assume it can see the whole room.
  `focus_distance` is one raycast down the camera's forward vector,
  independent of FOV/zoom — a practical "how far away is whatever's centered
  in frame" number used to scale range/intensity decisions to the actual
  shot distance.

## unity_capture.py

- `GI_SETTLE_FRAMES=60` (2026-12-02): Surface Cache GI is a progressive,
  ray-traced + temporally-filtered renderer — it needs several frames after
  any change before its patches reflect the new state. Verified live, twice
  independently: capturing immediately after a `bounce_intensity` change vs.
  after 60 settle-renders showed a ~28% mean-brightness shift and 35-44% of
  pixels differing by >10/255 on the IDENTICAL scene state — pure settle-
  time noise contaminating every past GI measurement in this project. Tried
  cheaper numbers first (10/20/40) — flat/non-monotonic, short windows are
  dominated by the renderer's own per-frame noise, not real signal. 60 is
  the only value actually verified end-to-end. Known cost: ~1.4s per
  settle-render (CLI subprocess overhead) = ~85s added per real capture on a
  GI scene — Eran's explicit call: correctness over this eval loop's speed.
- `_capture_game_view_once()` never gets replaced with a raw
  `Camera.Render()` loop to fake extra settle frames: that re-enters URP's
  RenderGraph outside its normal per-frame sequencing and corrupts its
  pooled render-pass state (confirmed live, 2026-12-02: 720 silent "not
  inside a Renderpass" / render-target-size-mismatch console errors from
  exactly that). Driving settling through N repeats of the project's own
  proven-clean capture command is slower but has zero corruption risk.
- `UnityShellSession`/`_settle_gi()` (2026-12-03): the "~1.4s per
  settle-render" cost above turned out to be almost entirely OS
  process-spawn/connect overhead, not render time — measured live, a
  no-op `script eval: return 1;` cold call costs the same ~1.3s as a real
  `capture game_view` cold call. Fixed the transport, not the frame
  count: `unity shell --protocol ndjson` (documented in the CLI's own
  vendored skill, `integration-advanced.md` → "Machine/agent mode") is a
  persistent, already-connected Editor session that many commands can
  share without re-paying process-spawn cost each time. Verified live:
  ~0.33s/call warm vs ~1.3s/call cold (~4x), same 60 real settle frames,
  same GI correctness, nothing about the Eran's "correctness over speed"
  call from 2026-12-02 changed.
  - Real limitation, confirmed 3 separate ways (wrong request framing
    fixed, then `--code` vs. a bare positional arg fixed, then a
    raw-bytes stdout capture to rule out a hidden second response line):
    `command <subcommand>` dispatch through this ndjson protocol never
    threads the Editor's own result value back — `envelope.data` comes
    back `null` every time, even on success, regardless of
    `--result-only`/`--format json`/`--code` vs `--file`. A plain
    top-level command (`status --format json`) populates `data`
    correctly through the same channel; only the nested
    `command <subcommand>` dispatch path doesn't. This blocks moving any
    OTHER Unity CLI call (every scene-read: `get_light_properties`,
    `list_agent_lights`, `scene_has_active_scgi`, etc.) onto a warm
    session, since those need the returned value, not just a
    side-effect. `capture game_view --output-path <path>` doesn't need
    the returned value (the path is already known), so it's the one call
    shape safe to move today.
  - `UnityShellSession` (`unity_cli_utils.py`) is used ONLY inside
    `_settle_gi()` (`unity_capture.py`) for exactly this reason, and
    falls back to the proven cold per-frame loop on ANY warm-session
    problem (won't start, dies mid-loop, a single command fails) — a
    transport optimization must never risk silently missing a settle
    frame.
  - Verified end to end on a real case, not just the capture in
    isolation: a settled capture dropped to 22.5s (from ~85s). A full
    3-attempt `horror` case: 5m16s wall-clock, PASS 6/10 — the remaining
    time is now dominated by LLM call latency (3 lighting-agent calls + 1
    judge call), not Unity-side cost. That's the actual "a user wont
    wait 5 minutes for a single attempt" complaint this work started
    from, mostly resolved; LLM latency is a different problem, not
    tackled this session.

## frame_metrics.py

All five thresholds here were recalibrated once already, 2026-11-26, after a
camera near-clip-plane fix (see unity-lighting-rendering-concepts.md)
changed what "normal" brightness looks like for this scene entirely —
genuinely good, legible eval results started measuring in a range the old
thresholds flagged as near-black. Root cause deeper than stale numbers:
whole-frame percentile stats structurally can't see a small, salient,
correctly-contained highlight (a tight dramatic key light's pool, by design,
covers a small fraction of the frame) — confirmed by two frames (one
genuinely good, one a forced flat-crush) measuring numerically almost
identical. This is a real metric limitation, not a threshold-tuning problem,
and the judge is trusted for the "does this actually look dramatic" call
these stats used to gatekeep.

- `VISIBILITY_MEAN_BRIGHTNESS_FLOOR=1.0` / `VISIBILITY_NEAR_BLACK_PCT_CEILING=99.0`:
  only catches the unambiguous forced-crush case (mean=0.4); real confirmed-
  good dark moods measured mean=2.2-10.6.
- `CONTRAST_SPREAD_FLOOR=3.0`: confirmed-legible results measured spread as
  low as 2 (eerie_lab); `P10_CEILING=30.0` stays the meaningful half of this
  check (no false positives observed), calibrated against real reference
  images Eran provided vs. this project's own flat failures (wide, clean gap
  between the two populations).
- `extract_scene_palette()` (2026-11-30): built after `color_story_execution`
  swung 4/7/3/8 across 4 runs of the IDENTICAL case under a warm/cold
  heuristic — real pixel-derived dominant/secondary/accent color from the
  scene's own baseline screenshot replaced guessing.

## unity_lights.py

- `LIGHT_INTENSITY_REAL_PER_NICE=10.0` (2026-11-26): the project's whole-
  history "nice" 0-20ish intensity scale (inherited from Unity's old
  Built-in-RP convention) is NOT what this scene's URP `Light.intensity`
  actually responds to. Confirmed empirically: switching a light's
  `lightUnit` tag (Candela/Lumen) at fixed intensity produced byte-identical
  renders — URP ignores that tag entirely, it's HDRP-only, no legacy/
  physical toggle exists to flip. Calibrated via two live intensity sweeps,
  isolating one light at a time: real=200 alone (zero ambient) reproduces
  the project's historical "good baseline" mean brightness (84.8) almost
  exactly, and 200 = 20 (old sane ceiling) × 10 — a clean anchor. This is an
  empirically-fit multiplier for THIS scene's geometry/scale, not a
  universal physical conversion. Applied ONLY at the two agent-facing
  boundary functions (`set_light_properties` writes, `get_light_properties`
  reads), never in baseline capture/restore (raw native units there).
  Directional lights are explicitly excluded (`_is_falloff_light`,
  Point/Spot only) — confirmed live the x10 conversion does NOT generalize:
  Directional has no inverse-square falloff at all, and the Forest scene's
  sun already worked fine at its native raw value; applying the conversion
  there would've made the agent see a falsely tiny number and push toward
  blowout chasing drama.
- Shadow type display-name mapping: Unity's `Light.LightShadows` enum
  displays human names ("No Shadows"/"Hard Shadows"/"Soft Shadows") via
  `component get_fields` but accepts raw ints (0/1/2) via `component
  set_field` — confirmed live by setting `m_Shadows.m_Type=2` and reading
  back "Soft Shadows".
- `create_light()` creates the GameObject + sets position via script eval
  (ONE call, precise `GetEntityId()`) rather than the `gameobject create` CLI
  command, for the ID-truncation reason noted under `unity_cli_utils.py`
  above. New lights default to `shadow_type='soft'` (Unity's own Light
  default is "No Shadows", silently making real directional shadow shape
  impossible regardless of intensity/range) and always force
  `m_UseColorTemperature=true` (Unity's own default is `false`, meaning
  every `color_temperature` value this project ever set across its entire
  history, including on the scene's ORIGINAL 2 lights, rendered through
  `m_Color` alone until this was found and fixed, 2026-11-26).
- `count_agent_lights()` vs `count_lights()` (2026-11-29): the `MAX_LIGHTS`
  guardrail's real purpose is stopping the agent from spamming its OWN
  lights without bound, but counting EVERY light (including the scene's
  pre-existing fixtures) made `create_light` permanently, unconditionally
  rejected on the 77-light Synty scene — confirmed live as the actual reason
  the agent "never created new lights," not a reasoning/behavioral failure
  as first suspected.

## unity_emissive.py

- `list_emissive_materials()`'s PropertyBlock check (2026-11-30): a real bug
  found live — `Material.GetColor()` reads the SHARED MATERIAL ASSET's own
  static color, completely blind to any per-renderer
  `MaterialPropertyBlock` override `set_emissive_properties()` applies.
  Confirmed live: a genuinely-executed, confirmed-mutating
  `set_emissive_properties` call produced ZERO diff in the before/after
  lever-usage comparison, because both reads came from this same dead
  static query. Fixed to check the renderer's own PropertyBlock FIRST,
  batched across every renderer in ONE eval call. On the Cosmic Retro Mesa
  scene, ALL 37 renderers share ONE atlas material — material color alone
  can't tell you which object visibly glows, the agent must cross-reference
  against what it actually sees in its own camera screenshot.
- `set_emissive_properties()` is scoped to ONLY the target renderer (via
  `MaterialPropertyBlock`), never the shared Material asset — confirmed live
  this leaves every other object sharing that material completely
  unaffected.

## unity_post_processing.py

- Volume component (`ColorAdjustments`/`Vignette`) parameters are NOT plain
  serialized fields readable via `component get_fields` the way Light
  fields are — confirmed live, that command resolves to the wrong thing for
  a `Volume` component. They live inside a `VolumeProfile` asset, accessed
  via `profile.TryGet<T>(out t)`, each parameter a `VolumeParameter<T>`
  wrapper (`.value`, `.overrideState`) — hence script eval for all of these,
  not the Light-style `component get_fields`/`set_field` path.
- `Vignette` did not exist in this project's imported profile by default —
  `set_vignette()` adds the override (`profile.Add<Vignette>(true)`) before
  setting it, confirmed live visually (real edge darkening after the first
  call).

## unity_skybox.py

- `set_skybox()`'s `tint` parameter: Unity's Skybox/Panoramic shader
  multiplies `_Tint` by 2 internally, so `(0.5, 0.5, 0.5)` is the no-op
  midpoint, not 0 or 1 — this was previously a hardcoded dead parameter on
  the exact same shader already in use (2026-11-26). Since `RenderSettings.
  ambientMode` is Skybox on this scene (confirmed live), swapping the
  skybox genuinely changes indoor ambient light color/intensity too, not
  just a visible backdrop through windows — a real, nearly-free color lever
  (red for ominous, green for toxic/alien) layered on top of whichever HDRI
  is chosen.

## unity_scene.py

- `get_active_scene()`/`open_scene()` (added after Eran caught it live): an
  outdoor forest test case actually ran against the wrong scene (TestRoom)
  after a manual switch, because nothing in the pipeline tracked or
  controlled which scene was active. "Is the right scene loaded" has exactly
  one correct answer — deterministic, not the LLM's job.
- `save_scene()` is deliberately NOT wired into `agent.py`'s tool list — the
  agent never decides to persist its own work. Nothing in this pipeline
  auto-saves to disk; confirmed live via `git status` showing zero changes
  to a `.unity` file despite a full mood test run visibly changing lights/
  probes/skybox/post-processing. This was a deliberate decision (2026-11-20),
  not a gap: the user controls when a result is worth keeping, not every
  attempt including failed ones.

## unity_scene_baseline.py

- `capture_scene_baseline()`'s baseline corruption (the big one, 2026-11-25):
  the "baseline" every attempt was restoring to was itself near-black
  (light intensities 0.001/0.02 vs. the real original 2.17/0.81 read
  directly off the untouched `.unity` file; ambient 0.0 vs. real 1.0). The
  live Editor had been running unsaved for hours across many earlier
  sessions, and the one-time baseline capture had grabbed that drifted,
  already-dark state as if it were the scene's true original. This explains
  a large fraction of several previous sessions' findings (ambient tuning,
  contrast-floor calibration, a long-standing "capped at 5/10" plateau) —
  all downstream of testing against a broken starting point. Fixed by
  reading true values off the scene file + Volume asset, pushing them into
  the live Editor, recapturing, and saving the scene to lock it in.
- `capture_scene_baseline()` NEVER overwrites an existing baseline — the
  whole point is capturing truth before anything touches it; capturing
  again later would save already-mutated values as if they were original
  (the exact mistake that already happened once to a different scene's real
  artist-tuned values).
- Emissive state is captured/restored explicitly (2026-11-30) because
  `MaterialPropertyBlock` overrides are NOT part of the serialized scene —
  nothing else in the restore path would ever reset them between cases on
  the same scene.
- `ensure_scene_ready()`'s Tonemapping A/B test (2026-11-26): this project's
  Volume profile had NO Tonemapping override at all (URP falls back to
  "None", no filmic curve). Measured live on the real clean baseline:
  None (mean=83.4, p90=97.0) and Neutral (mean=84.8, p90=98.0) are nearly
  identical; ACES (mean=52.9, p90=66.0) measured MEANINGFULLY darker from
  its characteristic filmic shadow-crushing toe. Given this project's single
  most recurring problem has been scenes accidentally crushing to black,
  Neutral was chosen deliberately over ACES specifically to avoid making
  that problem worse, not because it "sounds more cinematic."
- `disable_baseline_lights()` (2026-11-29): the scene's ~77 original lights
  are disabled wholesale, once per case, in ONE batched script-eval call —
  the agent builds lighting entirely from scratch via `create_light`/
  `create_light_near` now. This replaced an old per-attempt selective-
  disable path that was also one of the N+1 per-light cost sources behind
  this project's ~20-minute/attempt slowdown (see Status.md's 2026-11-29
  entry for the full timing investigation).

## main.py (the attempt loop)

Relocated 2026-12-03 when `main.py`'s 1,460-line `run()` function was broken
into named step functions (readability pass, Eran's call) and the module's
giant inline comments were moved here. Each function in `main.py` now keeps
a short docstring; the real "why" for every guardrail/mechanism below lives
in this section instead.

### Guardrail constants (KEY_LIGHT_P90_LIFT_FLOOR, RANGE_DIAGONAL_FRACTION_FLOOR, HORROR_RANGE_DIAGONAL_FRACTION_CEILING, GRADING_SEVERITY_FLOOR)

- `KEY_LIGHT_P90_LIFT_FLOOR=0.15`: found live that a horror attempt scored
  4/10 as "underexposed... reads like dimmed, not deliberately lit" while
  STILL passing the contrast-spread/p10 check (spread + dark-zone darkness
  were both fine) — its own p90 measured 44 against baseline p90=112, i.e.
  the "dominant key light" never actually got brighter than the room's own
  unlit ambient highlight. Spread/p10 catch "too flat" and "not dark
  enough"; neither catches "the supposedly dominant light never actually
  dominates," a third, independent failure mode. Originally 1.05 (5% over
  baseline), recalibrated to 0.15 after the camera-near-clip-plane fix (see
  unity-bridge-history.md's frame_metrics section) changed baseline p90 to
  145 — every confirmed-good high-contrast result (horror p90=10, eerie_lab
  p90=3, noir p90=15, post_apocalyptic p90=24) measured nowhere close to the
  old ratio's new requirement (152.2). Root cause deeper than a stale
  number: whole-frame p90 requires 10% of ALL pixels to be that bright, a
  tight, contained dramatic key light's pool (by design, covering a small
  fraction of the frame) essentially never moves a 90th-percentile stat
  computed over the WHOLE frame, even when it's exactly the right look.
  Skipped entirely for HORROR (same blind spot, HORROR's pool is meant to
  be even smaller).
- `RANGE_DIAGONAL_FRACTION_FLOOR=0.25`: found via the full eval suite — every
  "restrained"-archetype failure shared the identical judge complaint
  (isolated bright dots, no real shadow-shaping key) while the agent's own
  reasoning used the exact right vocabulary, it understood the concept, it
  just picked a `range` disconnected from the room's real physical scale.
  Checks the claimed KEY's real range against `get_camera_view_bounds()`'s
  diagonal (not the whole-scene bounds — a sprawling multi-room scene's
  whole-scene box isn't "the room" the camera is looking at, see
  unity-bridge-history.md's unity_geometry section for that fix). Bumped
  0.20 -> 0.25 after a passing attempt landed its key range EXACTLY at the
  old ceiling with zero headroom for the judge's own "slightly widen"
  feedback to land.
- `HORROR_RANGE_DIAGONAL_FRACTION_CEILING=0.45`: HORROR gets the OPPOSITE
  rule from every other archetype — 3 independent research passes (ASC
  interviews, Dead Space's own GDC talks, Darkwood/Outlast postmortems)
  converged on horror's correct key being a SMALL, contained pool (5-15% of
  the room diagonal), not a room-shaping one. Before this, the single
  shared `RANGE_DIAGONAL_FRACTION_FLOOR` (a floor requiring >=25%) was
  actively REJECTING the structurally correct horror behavior. Bumped
  0.25 -> 0.45 after Eran's own read of a result ("awful... looks like a
  flashlight") — confirmed via debug that camera `focus_distance=3.82` and
  the resulting key range landed at 3.0, almost exactly equal to
  focus_distance, meaning the light's falloff sphere barely reached PAST
  the subject with zero spill onto surrounding geometry.
- `GRADING_SEVERITY_FLOOR=3.9`: pure arithmetic on the decision's own
  numbers (no render cost) catching a likely crush BEFORE paying for a
  render/vision guardrail call at all. Calibrated against one measured
  case (not a validated formula across scenes): neutral grading measured
  mean=38.4; stacking post_exposure/contrast/saturation/color_filter
  (severity~2.5) cut it to ~9.9 with NO vignette involved yet; adding
  vignette on top (severity~3.25) crushed it to ~0.4 (near-total black).
  Recalibrated twice more after the camera-clip-plane fix changed baseline
  brightness (3.3 was still too tight, real attempts were being
  pre-render-rejected without ever finding out if they'd render fine), and
  once more after a genuinely good full-B&W noir frame
  (`saturation=-100`) got rejected anyway — root cause: URP's saturation is
  luma-preserving (doesn't scale luminance), so now only OVER-saturation
  (positive values) counts toward the severity score.

### `_snapshot_lever_state()` / `_diff_levers()`

Deterministic scene-state diffing (2026-11-25, Eran's call) — the agent's
own self-reported `lever_accounting` has been caught diverging from
reality before, so every attempt's real before/after state is diffed in
code instead of trusted from the model's own account. Scoped to
agent-created lights only (2026-11-29): this was found live as a THIRD
redundant per-light `get_light_properties()` loop (after
`get_scene_context()` and the real_light_state loop), on the 77-light
Synty scene this alone was ~230s of pure Unity CLI round-trip overhead
every attempt, called twice per attempt. The scene's original lights are
disabled wholesale and never touched again this case, so there's nothing
to diff there anyway. A newly created light counts as a position/rotation
change too (fixed same day it was found live) — placing a brand new light
IS a spatial decision, it shouldn't need a redundant separate move of an
existing light just to satisfy the transform guardrail.

### The judge->agent rotation feedback loop (`rotation_fix_not_applied` guardrail)

Direct judge<->agent wiring per Eran's explicit design (2026-12-02): when a
judge call recommends `lever=ROTATION` for a specific light, that light's
instance_id is tracked for exactly the NEXT attempt. If that next attempt's
REAL aim (verified via `check_rotation_aims_at_geometry`, not the agent's
own claim) still hits the same object as last attempt, this guardrail
fires. First real trigger burned the FINAL attempt of a case, demonstrating
the project's own cost concern live — explicitly decided NOT to fix this
with more attempts/calls (Eran's call: against the project's cheap/
code-orchestrated positioning), stayed inside the existing 3-attempt budget
and fixed the underlying compliance problem instead.

### `no_transform_change` / `no_emissive_change` / `no_bounce_intensity_change` guardrails — the cumulative-vs-per-attempt bug class

All three share one bug shape, found and fixed at different times:
checking THIS ATTEMPT's own diff (`attempt_levers`) demands the lever
change EVERY single attempt forever, even after it's already been set
correctly once — a run that set bounce_intensity=11 then 12.5, then
correctly left it alone on attempt 3 to fix position/rotation instead, got
wrongly rejected. Real data confirmed this for `no_emissive_change`
specifically: it fired on 8 of 8 eval runs, always on attempt 1, because it
was still checking the per-attempt shape its two siblings had already been
fixed to use `levers_touched_this_run` (accumulated across the WHOLE case)
instead. `no_transform_change` itself exists because a 5-attempt full-trace
diagnostic proved the agent never once touched light position/rotation
across a whole run no matter how many times prose told it to try something
different (2026-11-25) — the `range_only_fix_expected` one-shot exemption
(2026-11-29) waives this requirement for exactly ONE following attempt when
the previous attempt was correctly, minimally responding to a range-only
guardrail rejection (narrowing `falloff_range`, nothing else) — found live
that a correct attempt-3 doing exactly that got wrongly bounced here before
reaching the exemption.

### `no_real_key_light` guardrail

2026-11-29: a completely unlit scene (zero real KEY light) could previously
sail straight to the judge — the range guardrail only ever ran
`if key_assignments:`, so claiming NO key at all skipped it entirely.
Cheap, early, no screenshot needed — requires at least one `role=KEY`
assignment to resolve to a REAL light that actually exists this attempt
(verified against `real_light_state`, not self-report), for EVERY
archetype, not just high-contrast ones. Also serves as a backstop for the
placeholder-instance_id bug (agent describes a plan without ever calling
`create_light`) now that `tool_choice="required"` (agent.py) should mostly
prevent it at the source.

### Visibility / contrast / key-light-p90-lift / range guardrails

Found live that a "post-apocalyptic" attempt went to a near-pure-black
frame (mean_brightness=4.1/255, 98.8% near-black) after 3 attempts of
pushing exposure/vignette/fog further in the same direction with no signal
it had crossed into "unreadable" — this CANNOT be caught by clamping any
single field's value, it was the COMPOUND effect of several individually-
reasonable changes stacking together. The only reliable check is on the
actual RENDERED pixels, run BEFORE the (expensive) judge LLM call so a
genuinely blank frame never costs a model call at all. The contrast
guardrail is the OPPOSITE failure mode (visible but flat, no real
brightness spread) — only meaningful for moods that call for high
contrast, gated on the agent's own `requires_high_contrast`. The p90-lift
and range checks are nested AFTER contrast passes because they're each
checking a different, independent failure mode on top of "has real
contrast" (see their own constant entries above).

### HORROR-specific guardrails (`horror_key_not_directional`, `horror_key_range_too_large`, `horror_rim_competing_with_key`, `horror_grading_exceeds_post_gi_ceiling`, `horror_key_color_value_too_dim`)

- **light_type**: 2026-12-02, REVERTED a 2026-11-30 pivot to force
  Directional — that pivot created an undocumented structural contradiction
  with the range-ceiling guardrail right below it (a Directional light has
  NO range/falloff at all, so that guardrail explicitly SKIPS Directional —
  meaning horror's key could never form a pool once forced Directional).
  Score history confirms this was a real regression: horror hit 8/10 under
  the old Spot/Point void-framing key, then plateaued at 5-6/10 across every
  run since the Directional pivot, with the judge repeatedly complaining the
  key reads "too pool-like and under-shaped."
- **rim competing with key** (2026-11-29): the single most-repeated specific
  complaint across 4 separate passing/near-passing horror runs ("the rim is
  competing with the key," "too present for a subordinate cue") — prose
  alone wasn't enough (same "concept right, no number to check against" gap
  as the KEY range guardrail), so this became a real verified check: rim
  intensity must stay under ~35% of the key's real intensity.
- **grading-exceeds-post-GI-ceiling** (2026-11-30): the very first post-GI
  horror run immediately regressed by stacking ambient-near-zero + heavy
  post_exposure/contrast/fog/vignette all at once — each lever individually
  under its own old ceiling, but together crushing a genuinely GI-lit room
  back to "soft cyan haze... not a convincing carved pool." The ambient
  floor half of this guardrail was DROPPED 2026-12-02 after being
  root-caused as a leftover from the Directional-key era, directly
  contradicting this project's own existing FILL guidance (ambient near 0
  for dramatic moods) — the 4 remaining post_exposure/contrast/fog/vignette
  ceilings are genuine whole-frame-crush prevention, independent of GI.
- **key color-value too dim** (2026-11-30): found live immediately after the
  grading-ceiling guardrail above started working — intensity climbed
  4.2 -> 6.2 -> 8.5 across 3 whole attempts while the KEY's own color stayed
  a near-black navy (0.09, 0.19, 0.23) the entire time. Unity multiplies
  intensity BY each color channel, so a dark color is a second, hidden
  intensity knob the agent wasn't accounting for. Updated the same day to
  fold in `bounce_intensity` once real-time GI changed the correct recipe
  (direct intensity meant to stay LOW while bounce_intensity carries real
  dominance) — without factoring bounce in, this guardrail would wrongly
  reject the correct new low-direct-intensity recipe.

### The judge call and MUST_FIX feedback formatting

The judge is handed the SAME real scene state the agent's own
`attempt_history` gets (2026-11-27) — role assignments, real per-light
values, global grading, the agent's own committed `target_key_fill_ratio`/
`shadow_strength`/`target_effective_brightness` (so a gap between stated
intent and real numbers is itself visible to score), its own
`atmosphere_plan.reasoning` for THIS attempt, and
`judge_feedback_acknowledgments` (verified against the real diff, not taken
on faith) — all per-attempt data the agent just produced, never the judge's
own memory of anything (the judge itself stays stateless, a deliberate
anti-sycophancy guardrail from 2026-11-26: a judge with memory of its own
past verdicts would be tempted to score "trying to improve" generously).
`MUST_FIX` (2026-12-02): rotation recommendations specifically get pulled
out of the recommendation list into their own top-priority block, not
buried as one bullet among several — backed by real multi-constraint-
compliance research (compliance drops as the number of competing
constraints in one instruction rises, models default to whichever is
cheapest to satisfy), confirmed as exactly this project's own symptom (the
judge asks for rotation, the agent "fixes" intensity/color instead because
it's the cheaper lever).
