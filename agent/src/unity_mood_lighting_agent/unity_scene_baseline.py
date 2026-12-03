"""unity_scene_baseline.py — capture/restore the scene's TRUE original
state, and scene-readiness bootstrapping. Sits on top of unity_lights,
unity_post_processing, unity_emissive, unity_capture, frame_metrics,
unity_scene. History (the baseline-corruption finding, the Tonemapping
A/B test) lives in docs/unity-bridge-history.md — read that before
touching this file, it explains WHY each step exists."""

import json
import os

from unity_mood_lighting_agent.frame_metrics import FrameBrightness, ScenePalette, extract_scene_palette, measure_frame_brightness
from unity_mood_lighting_agent.unity_capture import capture_game_view
from unity_mood_lighting_agent.unity_cli_utils import _run_unity_script
from unity_mood_lighting_agent.unity_emissive import list_emissive_materials, set_emissive_properties
from unity_mood_lighting_agent.unity_post_processing import (
    get_ambient,
    get_color_adjustments,
    get_fog,
    get_vignette,
    set_ambient,
    set_color_adjustments,
    set_fog,
    set_vignette,
)
from unity_mood_lighting_agent.unity_scene import get_active_scene

_BASELINE_DIR = os.path.join(os.path.dirname(__file__), "data", "scene_baselines")
# Must match tools.py's AGENT_LIGHT_PREFIX. Duplicated (not imported) because
# that would be circular (tools.py imports FROM this package).
_AGENT_LIGHT_PREFIX = "AgentLight_"

_CAPTURE_BASELINE_SCRIPT = """
var lights = UnityEngine.Object.FindObjectsByType<UnityEngine.Light>(UnityEngine.FindObjectsSortMode.None);
var lightInfo = new System.Collections.Generic.List<object>();
foreach (var l in lights) {
    lightInfo.Add(new {
        instance_id = l.gameObject.GetEntityId().GetRawData().ToString(),
        name = l.gameObject.name,
        mode = l.lightmapBakeType.ToString(),
        type = l.type.ToString(),
        intensity = l.intensity,
        color_r = l.color.r, color_g = l.color.g, color_b = l.color.b,
        range = l.range,
        spot_angle = l.spotAngle,
        color_temperature = l.colorTemperature,
        bounce_intensity = l.bounceIntensity,
        shadow_type_int = (int)l.shadows,
        shadow_strength = l.shadowStrength,
        use_color_temperature = l.useColorTemperature,
        enabled = l.enabled,
        pos_x = l.transform.position.x, pos_y = l.transform.position.y, pos_z = l.transform.position.z,
        rot_x = l.transform.eulerAngles.x, rot_y = l.transform.eulerAngles.y, rot_z = l.transform.eulerAngles.z
    });
}
var probes = UnityEngine.Object.FindObjectsByType<UnityEngine.ReflectionProbe>(UnityEngine.FindObjectsSortMode.None);
var probeInfo = new System.Collections.Generic.List<object>();
foreach (var p in probes) {
    probeInfo.Add(new { instance_id = p.gameObject.GetEntityId().GetRawData().ToString(), name = p.gameObject.name, mode = p.mode.ToString() });
}
string skyboxPath = UnityEngine.RenderSettings.skybox != null ? UnityEditor.AssetDatabase.GetAssetPath(UnityEngine.RenderSettings.skybox) : null;
bool realtimeGI = false, bakedGI = false;
try {
    var ls = UnityEditor.Lightmapping.lightingSettings;
    if (ls != null) { realtimeGI = ls.realtimeGI; bakedGI = ls.bakedGI; }
} catch { }
return new {
    lights = lightInfo,
    reflection_probes = probeInfo,
    skybox_material_path = skyboxPath,
    realtime_gi = realtimeGI,
    baked_gi = bakedGI
};
""".strip()


def _baseline_path_for_scene(scene_path: str) -> str:
    safe_name = "".join(c if c.isalnum() else "_" for c in scene_path)
    return os.path.join(_BASELINE_DIR, f"{safe_name}.json")


_DISABLE_BASELINE_LIGHTS_SCRIPT = """
var lights = UnityEngine.Object.FindObjectsByType<UnityEngine.Light>(UnityEngine.FindObjectsSortMode.None);
int disabledCount = 0;
foreach (var l in lights) {
    if (!l.gameObject.name.StartsWith("__PREFIX__")) {
        l.enabled = false;
        disabledCount++;
    }
}
return new { disabled_count = disabledCount, total_lights = lights.Length };
""".strip()


def disable_baseline_lights() -> dict:
    """Disable every ORIGINAL scene light wholesale, once per case, in ONE
    batched call — the agent builds lighting entirely from scratch via
    create_light/create_light_near. Never touches an agent-created light
    (name prefix AGENT_LIGHT_PREFIX). Re-enabled for free by
    restore_scene_baseline() at case end. See unity-bridge-history.md."""
    script = _DISABLE_BASELINE_LIGHTS_SCRIPT.replace("__PREFIX__", _AGENT_LIGHT_PREFIX)
    result = _run_unity_script(script)
    return json.loads(result.stdout)


def get_baseline_light_summary(scene_path: str | None = None) -> dict | None:
    """Reads the already-captured baseline JSON and returns an AGGREGATE
    summary of the scene's ORIGINAL lighting style (counts by type,
    intensity/color-temp spread, a few highlights) — not a per-light dump.
    Returns None if no baseline has been captured yet for this scene."""
    if scene_path is None:
        scene_path = get_active_scene().path
    path = _baseline_path_for_scene(scene_path)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    lights = data.get("lights", [])
    if not lights:
        return {"light_count": 0}
    intensities = [l["intensity"] for l in lights]
    color_temps = [l["color_temperature"] for l in lights if l.get("use_color_temperature")]
    type_counts: dict[str, int] = {}
    for l in lights:
        type_counts[l["type"]] = type_counts.get(l["type"], 0) + 1
    highlights = sorted(lights, key=lambda l: l["intensity"], reverse=True)[:5]
    return {
        "light_count": len(lights),
        "type_counts": type_counts,
        "intensity_min": min(intensities),
        "intensity_max": max(intensities),
        "intensity_avg": round(sum(intensities) / len(intensities), 2),
        "color_temperature_min": min(color_temps) if color_temps else None,
        "color_temperature_max": max(color_temps) if color_temps else None,
        "highlights": [
            {"name": l["name"], "intensity": l["intensity"], "type": l["type"], "color_temperature": l.get("color_temperature")}
            for l in highlights
        ],
    }


def capture_scene_baseline(scene_path: str | None = None) -> dict:
    """Snapshot the CURRENT scene's real original state to a JSON file
    keyed by scene path — ONLY if no baseline exists yet. Never overwrites
    an existing baseline (see unity-bridge-history.md for why that matters)."""
    if scene_path is None:
        scene_path = get_active_scene().path
    path = _baseline_path_for_scene(scene_path)
    if os.path.exists(path):
        return {"status": "already_captured", "path": path}

    result = _run_unity_script(_CAPTURE_BASELINE_SCRIPT)
    data = json.loads(result.stdout)
    data["scene_path"] = scene_path
    color = get_color_adjustments()
    vignette = get_vignette()
    fog = get_fog()
    data["color_adjustments"] = color.model_dump()
    data["vignette"] = vignette.model_dump()
    data["fog"] = fog.model_dump()
    data["ambient"] = get_ambient().model_dump()
    # Emission is a MaterialPropertyBlock override, not part of the serialized
    # scene — capture it explicitly so restore_scene_baseline can put it back.
    data["emissive"] = [m.model_dump() for m in list_emissive_materials()]
    _baseline_shot_path = capture_game_view().path
    data["baseline_brightness"] = measure_frame_brightness(_baseline_shot_path).model_dump()
    data["scene_palette"] = extract_scene_palette(_baseline_shot_path).model_dump()

    os.makedirs(_BASELINE_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return {"status": "captured", "path": path, "light_count": len(data["lights"]), "probe_count": len(data["reflection_probes"])}


_ENSURE_READY_SCRIPT = """
var report = new System.Collections.Generic.Dictionary<string, object>();

// 1. Global Volume — find by component (isGlobal), create if missing entirely.
UnityEngine.Rendering.Volume vol = null;
foreach (var v in UnityEngine.Object.FindObjectsByType<UnityEngine.Rendering.Volume>(UnityEngine.FindObjectsSortMode.None)) { if (v.isGlobal) { vol = v; break; } }
bool volumeCreated = false;
if (vol == null) {
    var go = new UnityEngine.GameObject("Global Volume");
    vol = go.AddComponent<UnityEngine.Rendering.Volume>();
    vol.isGlobal = true;
    var profile = UnityEngine.ScriptableObject.CreateInstance<UnityEngine.Rendering.VolumeProfile>();
    string dir = "Assets/_GeneratedVolumes";
    if (!UnityEditor.AssetDatabase.IsValidFolder(dir)) UnityEditor.AssetDatabase.CreateFolder("Assets", "_GeneratedVolumes");
    UnityEditor.AssetDatabase.CreateAsset(profile, dir + "/AutoGlobalVolumeProfile.asset");
    vol.sharedProfile = profile;
    volumeCreated = true;
}
report["volume_created"] = volumeCreated;

// 1b. Tonemapping override — Neutral chosen over ACES/None, see unity-bridge-history.md.
UnityEngine.Rendering.Universal.Tonemapping tonemapping;
bool tonemappingExists = vol.profile.TryGet<UnityEngine.Rendering.Universal.Tonemapping>(out tonemapping);
bool tonemappingAdded = false;
if (!tonemappingExists) {
    tonemapping = vol.profile.Add<UnityEngine.Rendering.Universal.Tonemapping>(true);
    tonemapping.mode.overrideState = true;
    tonemapping.mode.value = UnityEngine.Rendering.Universal.TonemappingMode.Neutral;
    tonemappingAdded = true;
}
report["tonemapping_added"] = tonemappingAdded;
report["tonemapping_mode"] = tonemapping.mode.value.ToString();

// 2. Every light -> Realtime mode (Baked/Mixed would silently freeze mood changes until a rebake).
var lights = UnityEngine.Object.FindObjectsByType<UnityEngine.Light>(UnityEngine.FindObjectsSortMode.None);
int lightsFixed = 0;
foreach (var l in lights) {
    if (l.lightmapBakeType != UnityEngine.LightmapBakeType.Realtime) { l.lightmapBakeType = UnityEngine.LightmapBakeType.Realtime; lightsFixed++; }
}
report["light_count"] = lights.Length;
report["lights_fixed"] = lightsFixed;

// 3. Zero lights -> create one baseline directional light so the agent has something to adjust.
bool lightCreated = false;
if (lights.Length == 0) {
    var go = new UnityEngine.GameObject("Directional Light");
    var l = go.AddComponent<UnityEngine.Light>();
    l.type = UnityEngine.LightType.Directional;
    l.lightmapBakeType = UnityEngine.LightmapBakeType.Realtime;
    l.intensity = 1.0f;
    go.transform.rotation = UnityEngine.Quaternion.Euler(50f, -30f, 0f);
    lightCreated = true;
}
report["baseline_light_created"] = lightCreated;

// 4. Every reflection probe -> Realtime mode.
var probes = UnityEngine.Object.FindObjectsByType<UnityEngine.ReflectionProbe>(UnityEngine.FindObjectsSortMode.None);
int probesFixed = 0;
foreach (var p in probes) {
    if (p.mode != UnityEngine.Rendering.ReflectionProbeMode.Realtime) { p.mode = UnityEngine.Rendering.ReflectionProbeMode.Realtime; probesFixed++; }
}
report["probe_count"] = probes.Length;
report["probes_fixed"] = probesFixed;

return report;
""".strip()


def ensure_scene_ready(scene_path: str | None = None) -> dict:
    """Bootstrap the CURRENT scene so mood changes will actually be visible
    in real time: captures the baseline FIRST, then creates a missing
    Global Volume, adds a Tonemapping override if none exists, forces every
    Light/ReflectionProbe to Realtime mode, and creates one baseline light
    if the scene has none at all. See unity-bridge-history.md."""
    baseline = capture_scene_baseline(scene_path)
    result = _run_unity_script(_ENSURE_READY_SCRIPT)
    report = json.loads(result.stdout)
    report["baseline"] = baseline
    return report


def get_baseline_brightness(scene_path: str | None = None) -> FrameBrightness | None:
    """Read the scene's captured baseline render brightness — the lighting
    agent's calibration anchor. Returns None if no baseline exists yet."""
    if scene_path is None:
        scene_path = get_active_scene().path
    path = _baseline_path_for_scene(scene_path)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if "baseline_brightness" not in data:
        return None
    return FrameBrightness(**data["baseline_brightness"])


def get_scene_palette(scene_path: str | None = None) -> ScenePalette | None:
    """Read the scene's captured baseline color palette. Returns None if
    no baseline exists yet, or it predates this field."""
    if scene_path is None:
        scene_path = get_active_scene().path
    path = _baseline_path_for_scene(scene_path)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if "scene_palette" not in data:
        return None
    return ScenePalette(**data["scene_palette"])


def restore_scene_baseline(scene_path: str | None = None) -> dict:
    """Restore the CURRENT scene to its captured baseline (lights, probes,
    skybox, post-processing, emissive). Returns an error dict if no
    baseline was ever captured for this scene."""
    if scene_path is None:
        scene_path = get_active_scene().path
    path = _baseline_path_for_scene(scene_path)
    if not os.path.exists(path):
        return {"status": "error", "error": f"No baseline captured yet for '{scene_path}'. Call capture_scene_baseline() first."}

    with open(path, "r", encoding="utf-8") as f:
        baseline = json.load(f)

    skybox_path = baseline.get("skybox_material_path")

    # Inline each restore value as a direct C# literal per target, rather than
    # JSON-deserializing inside script eval.
    light_restores = []
    for light in baseline["lights"]:
        has_pos = "pos_x" in light
        pos_restore = (
            f'l.transform.position = new UnityEngine.Vector3({light.get("pos_x")}f, {light.get("pos_y")}f, {light.get("pos_z")}f); '
            f'l.transform.eulerAngles = new UnityEngine.Vector3({light.get("rot_x")}f, {light.get("rot_y")}f, {light.get("rot_z")}f); '
            if has_pos
            else ""  # old baseline predates position/rotation capture — leave untouched
        )
        spot_angle_restore = (
            f'l.spotAngle = {light["spot_angle"]}f; '
            if light.get("spot_angle") is not None
            else ""  # old baseline predates spot_angle capture
        )
        color_temp_restore = (
            f'l.colorTemperature = {light["color_temperature"]}f; '
            if light.get("color_temperature") is not None
            else ""
        )
        bounce_restore = (
            f'l.bounceIntensity = {light["bounce_intensity"]}f; '
            if light.get("bounce_intensity") is not None
            else ""
        )
        shadow_strength_restore = (
            f'l.shadowStrength = {light["shadow_strength"]}f; '
            if light.get("shadow_strength") is not None
            else ""
        )
        use_color_temp_restore = (
            f'l.useColorTemperature = {str(light["use_color_temperature"]).lower()}; '
            if light.get("use_color_temperature") is not None
            else ""
        )
        enabled_restore = (
            f'l.enabled = {str(light["enabled"]).lower()}; '
            if light.get("enabled") is not None
            else ""  # old baseline predates enabled capture — leave untouched (was always True)
        )
        light_restores.append(
            f'foreach (var l in UnityEngine.Object.FindObjectsByType<UnityEngine.Light>(UnityEngine.FindObjectsSortMode.None)) {{ '
            f'if (l.gameObject.GetEntityId().GetRawData().ToString() == "{light["instance_id"]}" || l.gameObject.name == "{light["name"]}") {{ '
            f'l.lightmapBakeType = UnityEngine.LightmapBakeType.{light["mode"]}; '
            f'l.intensity = {light["intensity"]}f; '
            f'l.color = new UnityEngine.Color({light["color_r"]}f, {light["color_g"]}f, {light["color_b"]}f); '
            f'l.range = {light["range"]}f; '
            f'l.shadows = (UnityEngine.LightShadows){light.get("shadow_type_int", 0)}; '
            + spot_angle_restore
            + color_temp_restore
            + bounce_restore
            + shadow_strength_restore
            + use_color_temp_restore
            + enabled_restore
            + pos_restore
            + 'break; } }'
        )
    probe_restores = []
    for probe in baseline["reflection_probes"]:
        probe_restores.append(
            f'foreach (var p in UnityEngine.Object.FindObjectsByType<UnityEngine.ReflectionProbe>(UnityEngine.FindObjectsSortMode.None)) {{ '
            f'if (p.gameObject.GetEntityId().GetRawData().ToString() == "{probe["instance_id"]}" || p.gameObject.name == "{probe["name"]}") {{ '
            f'p.mode = UnityEngine.Rendering.ReflectionProbeMode.{probe["mode"]}; break; }} }}'
        )
    skybox_restore = ""
    if skybox_path:
        skybox_restore = (
            f'var sky = UnityEditor.AssetDatabase.LoadAssetAtPath<UnityEngine.Material>("{skybox_path}"); '
            f'if (sky != null) {{ UnityEngine.RenderSettings.skybox = sky; UnityEngine.DynamicGI.UpdateEnvironment(); }}'
        )

    full_script = "\n".join(light_restores + probe_restores + [skybox_restore, "return new { ok = true };"])
    _run_unity_script(full_script)

    ca = baseline["color_adjustments"]
    set_color_adjustments(
        post_exposure=ca["post_exposure"],
        contrast=ca["contrast"],
        saturation=ca["saturation"],
        color_filter=(ca["color_filter_r"], ca["color_filter_g"], ca["color_filter_b"]),
    )
    vig = baseline["vignette"]
    set_vignette(intensity=vig["intensity"], smoothness=vig["smoothness"])
    fog = baseline["fog"]
    set_fog(
        enabled=fog["enabled"],
        color=(fog["color_r"], fog["color_g"], fog["color_b"]),
        density=fog["density"],
        start_distance=fog["start_distance"],
        end_distance=fog["end_distance"],
    )
    ambient = baseline.get("ambient", {"intensity": 1.0})  # old baselines predate this field
    set_ambient(intensity=ambient["intensity"])

    # Old baselines predate this field entirely — just won't restore emissive.
    emissive_restored = 0
    for m in baseline.get("emissive", []):
        set_emissive_properties(
            target=m["instance_id"],
            color=(m["emission_r"], m["emission_g"], m["emission_b"]),
            intensity=1.0,
            material_index=m["material_index"],
        )
        emissive_restored += 1

    return {
        "status": "restored",
        "scene_path": scene_path,
        "lights_restored": len(baseline["lights"]),
        "probes_restored": len(baseline["reflection_probes"]),
        "emissive_restored": emissive_restored,
    }
