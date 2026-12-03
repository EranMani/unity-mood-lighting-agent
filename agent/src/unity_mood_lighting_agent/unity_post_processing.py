"""unity_post_processing.py — Global Volume (ColorAdjustments/Vignette) and
RenderSettings (Fog/Ambient) scene-wide render state. History (why these go
through script eval, not component get_fields) lives in
docs/unity-bridge-history.md."""

import json

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import _run_unity_script

_GET_COLOR_ADJUSTMENTS_SCRIPT = """
UnityEngine.Rendering.Volume vol = null;
foreach (var v in UnityEngine.Object.FindObjectsByType<UnityEngine.Rendering.Volume>(UnityEngine.FindObjectsSortMode.None)) { if (v.isGlobal) { vol = v; break; } }
if (vol == null) return new { post_exposure = 0f, contrast = 0f, saturation = 0f, color_filter_r = 1f, color_filter_g = 1f, color_filter_b = 1f };
UnityEngine.Rendering.Universal.ColorAdjustments ca;
bool exists = vol.profile.TryGet(out ca);
if (!exists) return new { post_exposure = 0f, contrast = 0f, saturation = 0f, color_filter_r = 1f, color_filter_g = 1f, color_filter_b = 1f };
return new { post_exposure = ca.postExposure.value, contrast = ca.contrast.value, saturation = ca.saturation.value, color_filter_r = ca.colorFilter.value.r, color_filter_g = ca.colorFilter.value.g, color_filter_b = ca.colorFilter.value.b };
""".strip()


class ColorAdjustments(BaseModel):
    """Global Volume's ColorAdjustments override — grading for the whole scene."""

    post_exposure: float = Field(description="Exposure offset in EV, 0 = unchanged.")
    contrast: float = Field(description="-100 to 100.")
    saturation: float = Field(description="-100 to 100, -100 = grayscale.")
    color_filter_r: float = Field(description="Tint color, 0-1.")
    color_filter_g: float
    color_filter_b: float


def get_color_adjustments() -> ColorAdjustments:
    """Read the Global Volume's current ColorAdjustments values."""
    result = _run_unity_script(_GET_COLOR_ADJUSTMENTS_SCRIPT)
    return ColorAdjustments(**json.loads(result.stdout))


def set_color_adjustments(
    post_exposure: float | None = None,
    contrast: float | None = None,
    saturation: float | None = None,
    color_filter: tuple[float, float, float] | None = None,
) -> None:
    """Set any subset of the Global Volume's ColorAdjustments. Omit a field
    to leave it unchanged."""
    assignments = []
    if post_exposure is not None:
        assignments.append(f"ca.postExposure.overrideState = true; ca.postExposure.value = {post_exposure}f;")
    if contrast is not None:
        assignments.append(f"ca.contrast.overrideState = true; ca.contrast.value = {contrast}f;")
    if saturation is not None:
        assignments.append(f"ca.saturation.overrideState = true; ca.saturation.value = {saturation}f;")
    if color_filter is not None:
        assignments.append(
            f"ca.colorFilter.overrideState = true; ca.colorFilter.value = new UnityEngine.Color({color_filter[0]}f, {color_filter[1]}f, {color_filter[2]}f, 1f);"
        )
    if not assignments:
        return
    script = (
        "UnityEngine.Rendering.Volume vol = null;\n"
        "foreach (var v in UnityEngine.Object.FindObjectsByType<UnityEngine.Rendering.Volume>(UnityEngine.FindObjectsSortMode.None)) { if (v.isGlobal) { vol = v; break; } }\n"
        "if (vol == null) return new { ok = false, error = \"No global Volume found in the active scene.\" };\n"
        "UnityEngine.Rendering.Universal.ColorAdjustments ca;\n"
        "bool exists = vol.profile.TryGet(out ca);\n"
        "if (!exists) ca = vol.profile.Add<UnityEngine.Rendering.Universal.ColorAdjustments>(true);\n"
        + "\n".join(assignments)
        + "\nreturn new { ok = true };"
    )
    _run_unity_script(script)


_GET_VIGNETTE_SCRIPT = """
UnityEngine.Rendering.Volume vol = null;
foreach (var v in UnityEngine.Object.FindObjectsByType<UnityEngine.Rendering.Volume>(UnityEngine.FindObjectsSortMode.None)) { if (v.isGlobal) { vol = v; break; } }
if (vol == null) return new { exists = false, intensity = 0f, smoothness = 0f };
UnityEngine.Rendering.Universal.Vignette vig;
bool exists = vol.profile.TryGet(out vig);
if (!exists) return new { exists = false, intensity = 0f, smoothness = 0f };
return new { exists = true, intensity = vig.intensity.value, smoothness = vig.smoothness.value };
""".strip()


class VignetteState(BaseModel):
    exists: bool = Field(description="False if Vignette has never been added to the profile.")
    intensity: float = Field(description="0-1, 0 = no vignette.")
    smoothness: float = Field(description="0-1, how gradual the falloff is.")


def get_vignette() -> VignetteState:
    """Read the Global Volume's current Vignette state."""
    result = _run_unity_script(_GET_VIGNETTE_SCRIPT)
    return VignetteState(**json.loads(result.stdout))


def set_vignette(intensity: float, smoothness: float = 0.4) -> None:
    """Set the Global Volume's Vignette intensity/smoothness, adding the
    override to the profile first if it isn't there yet."""
    script = f"""
UnityEngine.Rendering.Volume vol = null;
foreach (var v in UnityEngine.Object.FindObjectsByType<UnityEngine.Rendering.Volume>(UnityEngine.FindObjectsSortMode.None)) {{ if (v.isGlobal) {{ vol = v; break; }} }}
if (vol == null) return new {{ ok = false, error = "No global Volume found in the active scene." }};
UnityEngine.Rendering.Universal.Vignette vig;
bool exists = vol.profile.TryGet(out vig);
if (!exists) vig = vol.profile.Add<UnityEngine.Rendering.Universal.Vignette>(true);
vig.intensity.overrideState = true;
vig.intensity.value = {intensity}f;
vig.smoothness.overrideState = true;
vig.smoothness.value = {smoothness}f;
return new {{ ok = true }};
""".strip()
    _run_unity_script(script)


_GET_FOG_SCRIPT = """
return new { enabled = UnityEngine.RenderSettings.fog, color_r = UnityEngine.RenderSettings.fogColor.r, color_g = UnityEngine.RenderSettings.fogColor.g, color_b = UnityEngine.RenderSettings.fogColor.b, mode = UnityEngine.RenderSettings.fogMode.ToString(), density = UnityEngine.RenderSettings.fogDensity, start_distance = UnityEngine.RenderSettings.fogStartDistance, end_distance = UnityEngine.RenderSettings.fogEndDistance };
""".strip()


class FogState(BaseModel):
    enabled: bool
    color_r: float
    color_g: float
    color_b: float
    mode: str = Field(description="Linear, Exponential, or ExponentialSquared.")
    density: float = Field(description="Used by Exponential/ExponentialSquared modes.")
    start_distance: float = Field(description="Used by Linear mode.")
    end_distance: float = Field(description="Used by Linear mode.")


def get_fog() -> FogState:
    """Read the scene's current RenderSettings fog state (separate from
    the Volume profile)."""
    result = _run_unity_script(_GET_FOG_SCRIPT)
    return FogState(**json.loads(result.stdout))


def set_fog(
    enabled: bool | None = None,
    color: tuple[float, float, float] | None = None,
    density: float | None = None,
    start_distance: float | None = None,
    end_distance: float | None = None,
) -> None:
    """Set any subset of the scene's fog settings. Omit a field to leave it
    unchanged. Mode is left as whatever it already is."""
    assignments = []
    if enabled is not None:
        assignments.append(f"UnityEngine.RenderSettings.fog = {'true' if enabled else 'false'};")
    if color is not None:
        assignments.append(
            f"UnityEngine.RenderSettings.fogColor = new UnityEngine.Color({color[0]}f, {color[1]}f, {color[2]}f, 1f);"
        )
    if density is not None:
        assignments.append(f"UnityEngine.RenderSettings.fogDensity = {density}f;")
    if start_distance is not None:
        assignments.append(f"UnityEngine.RenderSettings.fogStartDistance = {start_distance}f;")
    if end_distance is not None:
        assignments.append(f"UnityEngine.RenderSettings.fogEndDistance = {end_distance}f;")
    if not assignments:
        return
    script = "\n".join(assignments) + "\nreturn new { ok = true };"
    _run_unity_script(script)


_GET_AMBIENT_SCRIPT = """
return new { intensity = UnityEngine.RenderSettings.ambientIntensity };
""".strip()


class AmbientState(BaseModel):
    intensity: float = Field(
        description="0-1+, scene-wide uniform ambient fill applied to EVERY "
        "surface regardless of any individual light. Unity's default is 1.0."
    )


def get_ambient() -> AmbientState:
    """Read the scene's current ambient light intensity (RenderSettings,
    not a Volume override)."""
    result = _run_unity_script(_GET_AMBIENT_SCRIPT)
    return AmbientState(**json.loads(result.stdout))


def set_ambient(intensity: float) -> None:
    """Set the scene's ambient light intensity. Low (near 0) for
    high-contrast/dramatic moods; higher for soft/diffuse moods."""
    script = f"UnityEngine.RenderSettings.ambientIntensity = {intensity}f; return new {{ ok = true }};"
    _run_unity_script(script)
