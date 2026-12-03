"""unity_emissive.py — a prop's own self-illuminating material (NOT a Light
component). History (the MaterialPropertyBlock-vs-static-color bug) lives
in docs/unity-bridge-history.md."""

import json

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import _run_unity_script


class EmissiveMaterialInfo(BaseModel):
    """One renderer using a material with real-time emission actually
    enabled (_EMISSION keyword on AND the shader has _EmissionColor) — a
    candidate the lighting agent could select via set_emissive_properties."""

    instance_id: str
    name: str
    material_index: int = Field(description="Which material slot on this renderer (sharedMaterials[i]).")
    material_name: str
    emission_r: float
    emission_g: float
    emission_b: float


_LIST_EMISSIVE_MATERIALS_SCRIPT = """
var results = new System.Collections.Generic.List<object>();
foreach (var r in UnityEngine.Object.FindObjectsByType<UnityEngine.Renderer>(UnityEngine.FindObjectsSortMode.None)) {
    var mats = r.sharedMaterials;
    for (int i = 0; i < mats.Length; i++) {
        var m = mats[i];
        if (m == null || !m.HasProperty("_EmissionColor")) continue;
        if (m.IsKeywordEnabled("_EMISSION")) {
            // Check the renderer's own PropertyBlock first (see unity-bridge-history.md
            // for why — m.GetColor() alone is blind to per-renderer overrides).
            var mpb = new UnityEngine.MaterialPropertyBlock();
            r.GetPropertyBlock(mpb, i);
            UnityEngine.Color c = mpb.HasColor("_EmissionColor") ? mpb.GetColor("_EmissionColor") : m.GetColor("_EmissionColor");
            results.Add(new {
                instance_id = r.gameObject.GetEntityId().GetRawData().ToString(),
                name = r.gameObject.name,
                material_index = i,
                material_name = m.name,
                emission_r = c.r, emission_g = c.g, emission_b = c.b
            });
        }
    }
}
return results;
""".strip()


def list_emissive_materials() -> list[EmissiveMaterialInfo]:
    """Deterministic scan of every Renderer for a material with the
    _EMISSION keyword actually on — a raw candidate pool, not a mood
    judgment call."""
    result = _run_unity_script(_LIST_EMISSIVE_MATERIALS_SCRIPT)
    return [EmissiveMaterialInfo(**item) for item in json.loads(result.stdout)]


class EmissiveProperties(BaseModel):
    """Current effective emission color on one renderer's material slot —
    the MaterialPropertyBlock override if one is set, otherwise the
    underlying shared material's own value."""

    emission_r: float
    emission_g: float
    emission_b: float
    has_override: bool = Field(description="True if a MaterialPropertyBlock override is active on this renderer/slot.")


def get_emissive_properties(target: str, material_index: int = 0) -> EmissiveProperties:
    """Read a renderer's EFFECTIVE emission color by instance_id."""
    script = f"""
    var go = UnityEngine.Resources.FindObjectsOfTypeAll<UnityEngine.GameObject>();
    UnityEngine.Renderer target = null;
    foreach (var g in go) {{
        if (g.GetEntityId().GetRawData().ToString() == "{target}") {{
            target = g.GetComponent<UnityEngine.Renderer>();
            break;
        }}
    }}
    if (target == null) throw new System.Exception("No renderer found on instance_id {target}");
    var mpb = new UnityEngine.MaterialPropertyBlock();
    target.GetPropertyBlock(mpb, {material_index});
    bool hasOverride = mpb.HasColor("_EmissionColor");
    UnityEngine.Color c = hasOverride ? mpb.GetColor("_EmissionColor") : target.sharedMaterials[{material_index}].GetColor("_EmissionColor");
    return new {{ emission_r = c.r, emission_g = c.g, emission_b = c.b, has_override = hasOverride }};
    """
    result = _run_unity_script(script)
    return EmissiveProperties(**json.loads(result.stdout))


def set_emissive_properties(
    target: str,
    color: tuple[float, float, float],
    intensity: float = 1.0,
    material_index: int = 0,
) -> None:
    """Set a renderer's emission color via MaterialPropertyBlock — scoped to
    ONLY this renderer, never the shared Material asset. intensity is a
    separate HDR multiplier (can exceed 1.0 for a genuine brighter glow)."""
    r, g, b = color[0] * intensity, color[1] * intensity, color[2] * intensity
    script = f"""
    var go = UnityEngine.Resources.FindObjectsOfTypeAll<UnityEngine.GameObject>();
    UnityEngine.Renderer target = null;
    foreach (var g2 in go) {{
        if (g2.GetEntityId().GetRawData().ToString() == "{target}") {{
            target = g2.GetComponent<UnityEngine.Renderer>();
            break;
        }}
    }}
    if (target == null) throw new System.Exception("No renderer found on instance_id {target}");
    var mpb = new UnityEngine.MaterialPropertyBlock();
    target.GetPropertyBlock(mpb, {material_index});
    mpb.SetColor("_EmissionColor", new UnityEngine.Color({r}f, {g}f, {b}f, 1f));
    target.SetPropertyBlock(mpb, {material_index});
    return new {{ ok = true }};
    """
    _run_unity_script(script)
