"""unity_capture.py — rendering the Game view to a PNG. History (the
GI_SETTLE_FRAMES calibration, why raw Camera.Render() loops are forbidden)
lives in docs/unity-bridge-history.md."""

import json
import os
import subprocess
import tempfile

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import PROJECT_PATH, UNITY_EXE, UnityShellSession, _run_unity_script

GI_SETTLE_FRAMES = 60  # see unity-bridge-history.md — the only value verified end-to-end


class CaptureResult(BaseModel):
    """Result of a game_view capture — what the judge agent will look at."""

    path: str = Field(description="Absolute path to the saved PNG.")
    width: int
    height: int


def _capture_game_view_once(output_path: str) -> CaptureResult:
    """One real Game-view capture via the Unity CLI — the only render
    entry point this project drives directly. Never replace with a raw
    Camera.Render() loop (see unity-bridge-history.md)."""
    result = subprocess.run(
        [UNITY_EXE, "command", "capture game_view", "--output-path", output_path, "--project-path", PROJECT_PATH, "--result-only"],
        capture_output=True,
        text=True,
        check=True,
    )
    raw = json.loads(result.stdout)
    return CaptureResult(path=raw["savedPath"], width=raw["width"], height=raw["height"])


def capture_game_view(output_path: str | None = None, settle: bool | None = None) -> CaptureResult:
    """Capture the Game view (actual rendered scene) as a PNG. `settle`:
    whether to drive GI_SETTLE_FRAMES extra renders first so a progressive
    GI renderer has converged before the capture that gets scored. None
    (default) auto-detects via scene_has_active_scgi() — non-GI scenes pay
    none of this cost. Pass False explicitly to skip settling even on a GI
    scene (e.g. a cheap mid-reasoning preview, not a scored result)."""
    if output_path is None:
        fd, output_path = tempfile.mkstemp(suffix=".png", prefix="mood_capture_")
        os.close(fd)

    if settle is None:
        settle = scene_has_active_scgi()

    if settle:
        fd, warmup_path = tempfile.mkstemp(suffix=".png", prefix="mood_capture_warmup_")
        os.close(fd)
        try:
            _settle_gi(warmup_path)
        finally:
            os.remove(warmup_path)

    return _capture_game_view_once(output_path)


def _settle_gi(warmup_path: str) -> None:
    """Drive GI_SETTLE_FRAMES renders through one warm `unity shell`
    session instead of GI_SETTLE_FRAMES separate cold subprocess calls —
    same number of real renders (correctness unchanged, Eran's explicit
    call), ~4x less OS process-spawn overhead per render (measured live:
    ~0.33s/call warm vs ~1.3s/call cold). Every call writes to the SAME
    warmup_path on purpose — only the final, already-cold
    _capture_game_view_once(output_path) call result is ever read.

    Falls back to the proven cold-call loop on ANY warm-session problem
    (session won't start, dies mid-loop, a single command fails) — a
    transport optimization must never risk a missed settle frame."""
    try:
        with UnityShellSession() as session:
            argv = ["command", "capture", "game_view", "--output-path", warmup_path,
                    "--project-path", PROJECT_PATH, "--result-only"]
            for _ in range(GI_SETTLE_FRAMES):
                session.run(argv)
        return
    except Exception as e:
        print(f"[warmup] warm shell session failed ({e!r}) — falling back to per-frame cold calls")

    for _ in range(GI_SETTLE_FRAMES):
        _capture_game_view_once(warmup_path)


def scene_has_active_scgi() -> bool:
    """Whether the CURRENT scene's Global Volume has a real, enabled
    Surface Cache GI override right now. Scopes bounce_intensity-related
    guardrails to scenes that actually have GI wired up."""
    script = """
    using UnityEngine;
    using UnityEngine.Rendering;
    using UnityEngine.Rendering.Universal;
    using System.Linq;

    var vols = UnityEngine.Object.FindObjectsByType<Volume>(FindObjectsInactive.Include);
    foreach (var v in vols) {
        var profile = v.sharedProfile;
        if (profile == null) continue;
        SurfaceCacheGIVolumeOverride scgi;
        if (profile.TryGet<SurfaceCacheGIVolumeOverride>(out scgi)) {
            if (scgi.active && scgi.enabled.value) return true;
        }
    }
    return false;
    """
    result = _run_unity_script(script)
    return json.loads(result.stdout) is True
