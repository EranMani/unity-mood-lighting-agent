# Project organization

Why this repo is laid out the way it is - written down once so it doesn't
need re-explaining every time a new piece gets added. Rewritten
2026-12-03 - the prior version (2026-11-23) was stale again: it still
described `unity_bridge.py` as one monolithic file and `main.py` as one
1,680-line loop, both of which were split apart since.

## Layout

```
unity-mood-lighting-agent/          <- the git repo itself
|-- README.md                        <- project overview, setup, usage
|-- docs/                             <- full documentation (see README's index)
|-- logs/                             <- generated run/eval logs (gitignored, never committed)
|-- screenshots/<case>/               <- baseline.png + result.png per case
|-- .gitignore
|-- .gitattributes                    <- Git LFS tracking (large binary assets)
|-- MoodLightingScene/                <- the Unity project (URP, 6000.5.7f1)
|   `-- Assets/
|       |-- room/...                  <- indoor test scene (sci-fi mess hall)
|       |-- InnerverseInteractive/...  <- outdoor test scene (forest, Asset Store pack)
|       `-- HDRIs/                     <- 8 CC0 skybox HDRIs (polyhaven.com) + generated materials
`-- agent/                            <- the Python agent code (OpenAI Agents SDK)
    |-- pyproject.toml
    |-- uv.lock
    |-- .env.example                   <- real .env (with the API key) stays local, never committed
    `-- src/unity_mood_lighting_agent/
        |-- unity_cli_utils.py         <- shared Unity CLI subprocess/JSON plumbing
        |-- unity_geometry.py          <- transforms, raycasts, list_agent_lights/list_scene_transforms
        |-- unity_camera.py            <- camera reads (view bounds, frustum)
        |-- unity_capture.py           <- game_view screenshot capture (GI-settle wait lives here)
        |-- frame_metrics.py           <- pixel-level checks on a captured screenshot (contrast, visibility)
        |-- unity_lights.py            <- light property reads/writes
        |-- unity_emissive.py          <- emissive material reads/writes
        |-- unity_post_processing.py   <- color adjustments/fog/vignette/ambient reads/writes
        |-- unity_skybox.py            <- skybox reads/writes
        |-- unity_scene.py             <- scene open/active-scene reads
        |-- unity_scene_baseline.py    <- capture/restore the scene's TRUE original state
        |-- tools.py                   <- the lighting agent's tools (thin @function_tool wrappers over the unity_*.py modules)
        |-- agent.py                   <- the lighting agent + get_scene_context()
        |-- judge.py                   <- the separate scoring agent (structured output)
        |-- case_state.py              <- _CaseState, lever-diffing, MAX_ATTEMPTS + guardrail thresholds, run-result logging
        |-- guardrails.py              <- every deterministic (no-LLM) pre-judge/pre-render check
        |-- prompts.py                 <- every prose string fed to the agent/judge, one function per site
        |-- main.py                    <- orchestration only: run(), scene setup, per-attempt steps
        |-- eval.py                    <- eval harness, runs the canonical suite
        |-- eval_suite.json            <- the 10 canonical mood test cases, each with its assigned scene
        |-- data/
        |   |-- hdri_manifest.json     <- skybox metadata (sourced from polyhaven.com's own tags)
        |   `-- scene_baselines/       <- per-scene captured original state, for restore
        `-- learning_steps/            <- steps 1-7, kept as the original build record, no longer imported
```

## Why both the Unity project and the agent live in one repo

Judgment call, not a hard rule: this project IS "an agent that controls a
Unity scene," so the scene and the agent that controls it version together.
If the Unity project and the agent code were two separable, independently
useful things, they'd be two repos. They're not - neither half means
anything without the other.

## Why `MoodLightingScene/` and `agent/` are siblings, not nested

Standard practice for a repo mixing two different language ecosystems.
Unity's project format (C#, `Assets/`, `Packages/`, `ProjectSettings/`) and
Python's project format (`pyproject.toml`, `src/`) don't mix - each gets its
own top-level folder, same reason a typical web project keeps `frontend/`
and `backend/` side by side instead of nesting one inside the other.

## Why `agent/src/unity_mood_lighting_agent/...` and not just `agent/*.py`

Not a choice that was made deliberately - it's `uv init`'s own default
layout, generated automatically by `uv init --name unity-mood-lighting-agent`.
It's the Python packaging convention known as the **"src layout"**: code
lives under `src/<package_name>/` instead of directly in the project root.
This prevents Python from accidentally importing in-progress source code
instead of the properly installed package when running tests or scripts -
`uv` already encodes the convention, no need to design it.

## Why Unity interop is split by subsystem (`unity_*.py`), not one `unity_bridge.py`

Used to be one file holding every Unity interop function - scene reads,
light/post-processing writes, screenshot capture, guardrails, scene
baseline capture/restore. Split on 2026-12-03 once the file passed the
point a human could hold its contents in their head: each `unity_*.py`
owns exactly one Unity subsystem (geometry, camera, capture, lights,
emissive, post-processing, skybox, scene-lifecycle), `frame_metrics.py`
owns pixel-level checks on an already-captured screenshot (no Unity CLI
calls at all), and `unity_cli_utils.py` owns the shared subprocess/JSON
plumbing every other module calls into. History of the individual
functions (why a given guardrail threshold is what it is, bugs that led
to a given check existing) is preserved in `docs/unity-bridge-history.md`,
not duplicated into each new file's docstrings.

## Why `main.py` is orchestration-only, not also state/guardrails/prompts

Also split on 2026-12-03, same motivation: `main.py`'s `run()` had grown
to 1,680 lines mixing four genuinely different concerns. `case_state.py`
owns `_CaseState`/`_GiveUp`/lever-diffing/run-result logging (plus
`MAX_ATTEMPTS` and the guardrail threshold constants, kept here
specifically so `guardrails.py` can import them without a circular
dependency on `main.py`). `guardrails.py` owns every deterministic
pre-judge/pre-render check. `prompts.py` owns every piece of prose fed to
the agent or the judge, as plain parameterized functions (not an enum or
template registry - several messages branch on live data, and all of
them interpolate data their caller already computed). `main.py` itself is
left with only the actual sequence of steps: scene setup, per-attempt
agent call, calling into the other three, the judge call.

## Why `tools.py` is separate from the `unity_*.py` modules

`unity_*.py` are the raw capability layer - plain functions, no agent
awareness, callable from anywhere (eval scripts, one-off terminal checks,
the agent's tools). `tools.py` is the thin `@function_tool`-wrapped layer
the lighting agent actually sees - docstrings written for the LLM, not for
a human reading the implementation. Keeping them separate means the raw
functions stay testable/callable without spinning up an agent at all (used
constantly throughout this project's history for direct verification before
trusting a change).

## Why `main.py` (the loop) is separate from `eval.py` (the harness)

`main.py`'s `run()` is the actual product: one task, one scene, in, result
out. `eval.py` is a layer OUTSIDE that - it doesn't talk to any LLM itself,
it only calls `main.py`'s `run()` once per case in `eval_suite.json` and
aggregates the results. Same distinction as an application vs. its test
suite: the eval harness should never need to duplicate the real run logic,
only drive it repeatedly and record outcomes.

## Why `learning_steps/` is still here, unused

Steps 1-7 are the literal incremental build history - each one still
compiles and runs standalone, demonstrating one proven capability before
the next was added. Nothing in the current pipeline imports them anymore;
they're kept purely as a record of how the project actually got built,
same spirit as `docs/build-log.md` but at the code level instead of prose.

## What's NOT decided yet

- Whether Unity-side code (if this ever needs custom C# for the Unity CLI
  integration, beyond `script eval` calls) gets its own folder under
  `MoodLightingScene/` or a separate top-level folder. Not needed yet -
  nothing has required Unity-side scripting so far, everything goes through
  `script eval`/`component get_fields`/`gameobject create` style CLI calls.
- Whether this project gets an automated test suite (`tests/`, pytest). Every
  verification to date has been a live manual check against a running Unity
  Editor - real, but not CI-able and not repeatable without a human at the
  keyboard. The pure-Python pieces (lever diffing, prompt generation,
  guardrail threshold math) don't need a live Editor and are the obvious
  first candidates if this gets tackled.
