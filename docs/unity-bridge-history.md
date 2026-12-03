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
