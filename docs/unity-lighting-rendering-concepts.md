# Unity lighting & rendering concepts — reference

Captured 2026-11-20 from a live discussion with Eran, working out what
actually matters for this project (vs. general Unity trivia). This is a
reference doc, not a build log entry — see README.md for the actual
build history and decisions.

## Why this matters for THIS product specifically

The product's core promise is "change an existing scene's mood from one
prompt, quickly." That promise can be **silently broken** by a scene's
rendering configuration, independent of whether the agent's light/
skybox/post-processing logic is correct. A scene set up for Baked
lighting will not visually update no matter what the agent changes,
until someone re-runs a lightmap bake (seconds to hours). This is the
single most important thing the readiness check (README v6) exists to
catch.

## Lighting Mode — per LIGHT, not just per scene

Each `Light` component has its own mode (`Light.lightmapBakeType`):

- **Realtime** — both direct hit AND bounced/indirect light recalculated
  live, every frame, for both static and dynamic objects. This is what
  we need. The "expensive" part is specifically the bounced-light
  recalculation, not lighting in general.
- **Baked** — the light's ENTIRE contribution (direct + indirect) is
  pre-computed once into a lightmap texture, for STATIC objects only.
  Changing this light after baking does nothing visually until a
  rebake. Cheap at runtime, completely frozen otherwise.
- **Mixed** — direct hit/shadow stays realtime (updates instantly), but
  the indirect/bounce contribution is baked once. So part of the look
  updates live, part stays stale until rebake — a trap for us, looks
  like it's working but isn't fully.

There's also a scene-wide "Lighting Mode" setting (`LightingSettings.
mixedBakeMode`: Baked Indirect / Shadowmask / Subtractive) that only
matters for how Mixed lights behave — irrelevant if every light is
Realtime.

## Our decision: Realtime-only for the live agent loop

Baking takes real time. If the agent had to wait on a bake after every
single mood attempt, the "quick" part of the product promise is dead.
**Realtime for everything the agent might touch, always, during
iteration.** Baked/Mixed only makes sense as a separate, deliberate
"finalize for shipping/performance" step outside the live mood loop —
not something v6's readiness check should try to support yet.

## Skybox / environment (ambient) lighting

Skybox swaps feed into ambient lighting, which has the same baked-vs-
realtime split as individual lights. If environment lighting is set to
bake its ambient/reflection contribution, a skybox swap won't propagate
live either — same underlying trap, different system.
`DynamicGI.UpdateEnvironment()` (already called by `set_skybox()`) forces
a live refresh of ambient/reflection data regardless, which is why our
skybox swaps already worked visually without a formal bake step.

## Reflection Probes — correction to a common assumption

A Reflection Probe does **not** "only catch static objects" — it
captures a 360° snapshot of whatever is around it and projects that
onto nearby reflective surfaces, static or dynamic alike. The real
split, same pattern as lights:

- **Baked probe**: one frozen snapshot. Won't reflect movement, won't
  pick up a skybox/mood change until rebaked.
- **Realtime probe**: re-renders live (like a small extra camera),
  reflects movement and picks up skybox/environment changes instantly.

If a scene has reflective surfaces (water, metal, glass) and mood swaps
should show up in them, those probes need to be Realtime too.

## Light Probes / Adaptive Probe Volumes (APV)

Lightmaps only work on static meshes (baked onto their UVs). Dynamic
objects (player, NPCs, anything that moves) can't have a lightmap, so
they borrow lighting data from **Light Probes** — sample points
scattered through the scene storing what the bounced/ambient light
looks like there; a moving object interpolates from the probes around
its current position. **APV** (Adaptive Probe Volumes) automates the
placement: define a volume, Unity fills it with a probe grid at a
chosen density, instead of hand-placing individual probe groups.

Deferred past v6 (see README) — these affect visual quality (GI on
dynamic objects), not whether the product works at all, and auto-
placing a correctly-bounded probe setup is a real standalone feature,
not a quick add-on.

## The Static flag

A checkbox next to the name/tag/layer row in the Inspector. Checking it
flips several sub-flags at once: Contribute GI, Occluder Static,
Occludee Static, Batching Static, Navigation Static, Reflection Probe
Static. The one that matters for lighting specifically is **Contribute
GI** — you can toggle just that one via the dropdown arrow instead of
all of them.

## Emissive materials

A material whose surface itself glows (a lightbulb's glass, campfire
embers, a screen), set via the Emission property on the shader, no
separate invisible Light GameObject needed for the glow itself. Catch:
by default an emissive material only makes *itself* look bright — it
does NOT automatically light up nearby objects unless GI is configured
to pick up emissive surfaces (baked, or realtime GI with emissive
support, which has its own cost). Sits closer to a material/content
edit than pure lighting — a judgment call for later, not v6.

## Finding things: by component, never by hardcoded name

Already learned the hard way once (step 33: `GameObject.Find("Global
Volume")` broke on a pack that named it `UNS_Global_Volume`). Every
lookup in this project now queries by COMPONENT TYPE
(`FindObjectsByType<Light>()`, `FindObjectsByType<ReflectionProbe>()`,
the `isGlobal` Volume filter), never by GameObject name. The Unity
Editor's own "Light Explorer" window (Window > Rendering > Light
Explorer) is a human-facing GUI built on exactly these same component
queries — we don't drive that window, we query the same data directly
via `script eval`, which is more reliable and scriptable.

## World position vs. local position — a real bug this caused (2026-11-24)

Every `Transform` carries TWO separate coordinate representations at
once, not one:

- **World position** (`transform.position`, `transform.eulerAngles`) —
  measured from the scene's single shared origin (0,0,0), the same
  anchor for every object regardless of where it sits in the hierarchy.
  This is "where am I, period."
- **Local position** (`transform.localPosition`,
  `transform.localEulerAngles`) — measured relative to the object's own
  PARENT, not the scene origin. This is "how far am I from my parent,"
  meaningless on its own without knowing what the parent is doing.

If an object has no parent, local and world are numerically identical
(the "parent" is effectively the scene root itself) — this is why a
local/world mix-up can sit completely invisible for a long time: it
only produces a wrong result once an object actually HAS a parent with
a non-identity position/rotation/scale.

**The composition is not simple addition in general.** `world =
parent.TransformPoint(local)`, which accounts for the parent's own
rotation and scale, not just its position — think of a seat bolted
inside a train car: the seat's position relative to the car (local)
never changes, but where it actually sits in the real world depends on
both where the car is AND which way the car is facing. It only
collapses to plain vector addition when the parent's rotation is
identity and scale is 1 (the specific case this project's bug happened
to hit).

**You never need to do that composition by hand.** `Transform` exposes
both spaces as properties, and ASSIGNING to the world ones
(`transform.position = worldVec`, `transform.eulerAngles = worldEuler`)
makes Unity compute and store the correct underlying local values for
whatever parent exists, automatically, in both directions (get and
set). Same principle as this project's rotation guardrail already
using `Quaternion.Euler` instead of reimplementing that trig in Python
— never hand-roll math Unity already does correctly for you.

**The actual bug, found live via a spatial-placement eval test**:
`unity_bridge.set_object_transform()` originally called the Unity
CLI's own `gameobject set_transform --position/--rotation`, which (per
its own `--help` text) writes `localPosition`/`localEulerAngles`. Every
OTHER read in this project (`list_scene_transforms`, `get_scene_bounds`)
reports `transform.position`/`eulerAngles` — WORLD space. The two
original scene lights had no parent all session, so this was invisible
the entire time; the first real test of position-setting (the spatial
eval, see docs/mood-test-results.md) exposed it immediately, after
something in the long-running unsaved Editor session gave both lights
a parent. Confirmed with a live repro: requested absolute position
(1,2,3), the CLI applied it as local, the light actually landed at
parent_world_position + (1,2,3) — nowhere near what was asked for.

**Fix**: `set_object_transform()` no longer calls the CLI command at
all for this. It writes its own `script eval` that assigns directly to
`t.position`/`t.eulerAngles` (world-space setters), correct regardless
of whatever parent an object has now or gains later — no manual
composition, no dependency on the CLI's (undocumented-to-us) choice of
local space.

## Camera near-clip plane — the real root cause of "black rendering" (2026-11-26)

**The single most expensive lesson this project has produced.** An
entire multi-session saga ("horror/thriller keep ending in black or
capped at 5/10") — the corrupted-baseline finding, the grading-
compounding finding, the p90-vs-baseline guardrail, all real, all
correctly fixed — turned out to be chasing symptoms downstream of a
completely different, far more mundane bug: the scene's **Main
Camera's near clipping plane was `0.01`**, and the camera happened to
sit right at the room's geometry boundary (confirmed: its position
exactly matched the scene's bounding-box max corner — i.e. right in
the corner, likely touching or just inside a wall/ceiling mesh).

**Why a TINY near-clip value causes BLACKNESS, not more visibility
(counterintuitive, read twice):** the near clipping plane is "how
close to the lens before Unity stops drawing it" — a small value means
MORE gets drawn, not less. With the camera touching a wall and
near=0.01, Unity faithfully rendered that wall's own interior/back
face at a few centimeters' distance, filling the ENTIRE frame with an
unlit surface. Visually indistinguishable from "the whole scene is
black" — it isn't a crushed render, it's a wall a centimeter from the
lens. Raising near-clip to ~12 made Unity ignore anything closer than
that, clipping the wall out of the frustum and finally revealing the
actual lit room behind the camera's near plane.

**Why nothing about this project's lighting/grading/guardrail work
could ever have caught it:**
- Clipping happens at the geometry stage of the render pipeline,
  strictly BEFORE the post-processing Volume stack runs. Disabling
  every post-processing effect (grading, vignette, fog) changes
  nothing, because none of it is reachable yet when a near-camera wall
  is already filling the frame. Confirmed live by Eran — the decisive
  clue that ruled out the entire grading/lighting investigation line.
- Unity's Scene view (the Editor's own free-roam camera) does **not**
  use a scene Camera *component's* clip planes or exposure settings at
  all — it has its own independent preview camera. This is exactly why
  Scene view looked properly lit the whole time while Game view (which
  renders through the actual `Main Camera` GameObject) was black. A
  "looks fine in Scene view" check is NOT a substitute for checking
  Game view — they can disagree completely and both be internally
  consistent.
- None of this project's tools (`set_light_properties`,
  `set_color_adjustments`, `set_vignette`, `set_fog`, `set_ambient`,
  etc.) touch the Camera component at all — camera transform/clip
  planes are completely out of scope for the agent, so no amount of
  mood-tuning could ever have self-corrected this.

**Red herring investigated along the way, for the record:** the Main
Camera also has "Physical Camera" exposure fields serialized (ISO 200,
f/16 aperture, 1/200s shutter — a bright-daylight exposure profile that
would plausibly crush an indoor scene too, and also wouldn't be
affected by toggling post-processing). This looked like a strong
candidate and matched the symptom just as well on paper. It was NOT
the actual fix — Physical Camera stayed checked ON in Eran's own
before/after screenshots, and the real fix was the clip plane. Lesson:
two independent explanations can both fit the same symptom; don't stop
investigating once you find A plausible cause, verify the one you fix
is actually the one that moves the needle.

**Practical takeaway for this project going forward:** when a scene
renders black/near-black and disabling post-processing doesn't change
it, check (in this order, cheapest first): (1) Camera near/far clip
planes vs. camera position relative to nearby geometry, (2) whether
Physical Camera is on with implausible exposure values for the scene,
(3) light bake mode (see "Lighting Mode" section above). Don't assume
it's a lighting/grading calibration problem just because that's what
the agent's own levers control — the camera itself is a real, silent
failure point this product has never had a tool or guardrail for.

## Surface Cache Global Illumination (SCGI) — real-time indirect lighting

Captured 2026-12-02 from a live discussion with Eran, working through
the concept and the full project-settings/scene-settings tree for
SCGI, Unity 6.7 Beta's new real-time GI system for URP. Written as a
technical-artist reference, not a build log — see
`docs/mood-test-results.md`'s "SCGI properly wired..." section for the
actual bugs found/fixed and the live A/B test results.

### The problem SCGI solves

Normal real-time lighting only computes **direct light**: a light hits
a surface, that surface gets lit, done. Anything not directly facing a
light source stays dark, even sitting right next to a brightly lit
wall. **Indirect/bounced light** is light that hits a surface and then
bounces onto nearby surfaces (a red wall tinting the floor beside it,
a lamp softly lighting the whole corner it sits in, not just the one
spot the beam hits) — it's what makes a space read as one physically
connected room instead of disconnected spotlit patches.

Before SCGI, URP had three ways to approximate this, none of them
real-time:

- **Baked lightmaps** — offline precompute (minutes to hours), locked
  in once baked; move a light or object after and the bounce light is
  simply wrong until a re-bake. Only usable once a scene's lighting is
  basically final, not during live iteration.
- **Ambient / flat fill light** — a cheap, directionless brightness
  floor. Not real bounced light at all, just "make shadows less
  black."
- **Light Probes / Adaptive Probe Volumes** — a middle ground: bakes
  indirect lighting into a sparse grid of sample points so moving
  OBJECTS can pick up roughly-correct bounce light as they move
  through the scene, but the light SOURCES and static geometry still
  need a re-bake if they change.

All three share the same core gap: none of them compute bounce light
live, in response to a light changing right now. **SCGI is the first
real-time option** — no bake step, reacts the instant a light's
intensity/color/position/the skybox changes, by tracing rays from
surfaces to see what light they'd actually catch from their
surroundings, every frame.

### Project-settings tree — what controls what

Four separate requirements, each solving a different technical
problem, confirmed via Unity's own official docs
(`docs.unity.com/.../surface-cache-gi/set-up`,
`.../surface-cache-gi/tune`):

1. **Static Batching: OFF (project-wide, Player settings).** Static
   Batching merges multiple objects' meshes into one combined mesh to
   cut draw calls (a performance trick) — the side effect is it
   destroys each object's individual mesh boundaries, leaving one
   blob with no "this triangle belongs to this object" information.
   SCGI's ray tracer needs the opposite: real, standalone per-object
   geometry to trace against and compute bounce off of correctly. The
   two are structurally incompatible, not just a performance tradeoff.
2. **Default Mesh Buffer Target = Raw (Project Settings → Graphics →
   Mesh Settings).** Ray tracing runs via compute shaders, which can
   only read mesh data if it's exposed in a specific raw, readable
   buffer format. By default Unity only gives this to meshes that
   already need it for some other reason (skinned/animated meshes,
   etc) — everything else is optimized in a format the ray tracer
   can't read at all. `Raw` forces every mesh in the project to expose
   this buffer, so SCGI can trace against anything in the scene, not a
   lucky subset. Skip this and GI silently computes to zero, no error
   logged.
3. **Renderer Feature added to the URP Renderer asset (e.g.
   `PC_Renderer.asset`).** See "The render pipeline tree" below — this
   is the "install the capability into the pipeline" step. Project/
   renderer-wide, not per-scene.
4. **Volume Override added to the scene's Global Volume.** The
   opposite of #3: not "does the capability exist" but "is it turned
   on and configured FOR THIS SCENE, and how" (Size, Sample Count,
   Intensity, etc all live here). Without this, the Renderer Feature
   is installed but idling with no instructions — exactly the real bug
   found on this project's Mess Hall scene: the Renderer Feature was
   active the whole time, but the scene's Volume had zero SCGI
   override, so GI never actually ran there despite "looking" set up.

### The render pipeline tree

Two genuinely separate, parallel systems, easy to conflate:

```
PC_RPAsset (Universal Render Pipeline Asset)
  — the top-level pipeline config: quality tier, which Renderer(s)
    to use, global lighting/shadow/HDR/render-scale settings.
  — "which recipe book am I using."
  — PROJECT-WIDE. Tweak only for genuine optimization/target-device
    decisions (e.g. a separate Mobile_RPAsset vs PC_RPAsset with
    different quality tiers) — not per scene, not per mood.
    │
    └── PC_Renderer (Universal Renderer Data)
          — ONE specific recipe: the actual ordered sequence of
            rendering passes (opaque → transparent → post-processing
            → ...), the Rendering Path (Forward+), and the plug-in
            slots for extra passes: Renderer Features.
          — "the instructions for how to actually draw a frame."
          — Also PROJECT-WIDE (same Renderer used by every scene that
            references this pipeline). This is where SCGI's Renderer
            Feature lives — Inspector → Renderer Features list →
            "Add Renderer Feature" → Surface Cache Global
            Illumination. One click, no settings on the feature
            itself, it's purely an on/off install.

Global Volume (a GameObject, per-scene)
  — a COMPLETELY SEPARATE, parallel layer. Does NOT reach into or
    override anything in PC_RPAsset/PC_Renderer — those stay fixed
    regardless. Only controls a distinct category of "Volume
    Components" specifically designed to be tunable this way
    (ColorAdjustments, Bloom, Vignette, and SCGI's own override).
  — "the per-scene (or even per-area) dial for whatever the pipeline
    chose to expose this way."
  — Not every Renderer Feature has a matching Volume Override (Screen
    Space Ambient Occlusion configures itself differently) — SCGI
    happens to use this pattern: Renderer Feature = capability exists,
    Volume Override = how it behaves in THIS scene.
```

**Practical rule of thumb**: RPAsset and Renderer are rare, deliberate,
project-wide changes (performance/platform tuning). Volumes are the
everyday, per-scene, per-mood dial. This project's lighting agent only
ever touches Volumes and individual Lights, never the Renderer/
RPAsset — correctly treated as fixed infrastructure, not something an
automated mood-tuning loop should reach into.

### Volumes can be local, not just global

No hard limit on how many Volumes a scene can have (practical limit is
just per-frame evaluation cost). A scene can have one Global Volume
(always active, scene-wide baseline) PLUS any number of **Local**
Volumes, each gated by a trigger collider and a blend distance —
Unity blends the overridden fields between whichever Volumes the
camera is currently near/inside, weighted by distance and priority.
This means different ROOMS in one scene could have different SCGI/
grading/contrast settings, not just one setting for the whole scene.

**When it's actually worth it vs. not**: Local Volumes earn their keep
when a scene has genuinely distinct spatial zones worth different
treatment (e.g. `Demo_Interior.unity`'s multiple rooms). In a single
small, compact room (this project's Mess Hall scene, diagonal ~9
units), there's no real spatial separation for a blend to read as two
different places — it would likely feel like inconsistent lighting
rather than deliberate zoning. For contrast within one small room, the
better lever is the existing KEY/FILL/RIM light system (range,
spot_angle, shadow_strength per light) — spatial contrast controlled
per-light, no blending math, no extra moving parts, and it's the
lever this project's whole guardrail/lever system is already built
around.

### SCGI's own tunable parameters (Volume Override)

Full field list confirmed against official docs (only a few have
published numeric defaults — most are qualitative-only in Unity's own
reference, don't report a number as fact unless verified live):

| Parameter | What it controls |
|---|---|
| Intensity | Overall contribution of indirect light (post-multiplies total GI output) |
| Multi Bounce | Whether light can bounce between multiple surfaces (>1 bounce) |
| Size | World-space region SCGI covers — safe to change at runtime, no perf spike |
| Resolution | Patches per cascade — runtime change causes a perf spike (buffer reallocation); lower only as a last resort |
| Cascade Count | Distributes patch detail by camera distance — runtime change also causes a perf spike |
| Sample Count | Rays per patch per frame — **the main noise lever**; confirmed live this project's build silently clamps it to a max of 32, values above that are rejected with no error |
| Temporal Smoothing | Blend with previous frames — more = stable but laggier; per official docs, raise Sample Count BEFORE relying on this |
| Spatial Filtering | Blurs across neighboring patches — reduces noise but can increase light leaking; also raise Sample Count first |
| Rendering Layer Mask | Which renderers contribute to GI — can exclude specific geometry |
| Focus Target | Recenter cascades on a GameObject instead of the camera (scene-Volume only, not on a Volume Profile asset) |
| Denoising Pass Count | Passes on final upsample to screen resolution — more = cleaner, costs more per frame |

**Official tuning order** (`docs.unity.com/.../surface-cache-gi/tune`,
"Reduce ray tracing noise"): push Sample Count as high as perf allows
FIRST (measured in a build, not the Editor), THEN reduce Temporal/
Spatial Filtering down from wherever it is until the result just
starts to look unstable — not the reverse.

**Real caveat found live on this project**: with the Volume set up
correctly, SCGI needs several consecutive frames of continuous redraw
to converge — a single on-demand screenshot can catch it mid-
accumulation (noisy/incomplete). There's also a known open Unity
Editor bug (confirmed in this project's exact build range,
`6000.7.0b11`) where SCGI misbehaves if Scene view and Game view are
both visible at once. To verify a result is actually converged rather
than guessing from one screenshot: `Window > Analysis > Rendering
Debugger > Surface Cache > View Mode = Stable Irradiance` shows the
real, filtered result the game actually uses.

