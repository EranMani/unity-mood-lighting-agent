"""unity_skybox.py — reading/listing/swapping the scene's skybox (HDRI).
History (the _Tint*2 shader quirk, skybox-driven ambient) lives in
docs/unity-bridge-history.md."""

import json
import os

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import _run_unity_script

_HDRI_MANIFEST_PATH = os.path.join(os.path.dirname(__file__), "data", "hdri_manifest.json")


class SkyboxState(BaseModel):
    path: str | None = Field(description="Project-relative path to the current skybox material, or None if unset.")


def get_skybox() -> SkyboxState:
    """Read the scene's current skybox material path — a simple
    ground-truth reader, distinct from set_skybox()/list_available_skyboxes()
    below (which the agent actually calls to pick a mood-appropriate HDRI)."""
    script = (
        "string p = UnityEngine.RenderSettings.skybox != null ? "
        "UnityEditor.AssetDatabase.GetAssetPath(UnityEngine.RenderSettings.skybox) : null; "
        "return new { path = p };"
    )
    result = _run_unity_script(script)
    return SkyboxState(**json.loads(result.stdout))


class SkyboxOption(BaseModel):
    """One available HDRI skybox, with the metadata the agent reasons over
    to pick a mood-appropriate one (sourced from polyhaven.com's own
    attribute tagging)."""

    id: str = Field(description="Stable identifier, pass this to set_skybox().")
    filename: str = Field(description="The .hdr file in Assets/HDRIs/.")
    display_name: str
    environment: str | None = Field(default=None, description="'indoor' or 'outdoor'.")
    time_of_day: str | None = None
    weather: str | None = None
    light_type: str | None = Field(default=None, description="'natural', 'artificial', or 'mixed'.")
    contrast: str | None = Field(default=None, description="'low', 'medium', or 'high'.")
    sky_view: str | None = Field(default=None, description="'open' or 'obstructed'.")
    tags: list[str] = Field(default_factory=list)
    description: str | None = None


def list_available_skyboxes() -> list[SkyboxOption]:
    """Read the local HDRI manifest — pure local data, no Unity call."""
    with open(_HDRI_MANIFEST_PATH, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return [SkyboxOption(**entry) for entry in raw]


def set_skybox(skybox_id: str, exposure: float = 1.0, rotation: float = 0.0, tint: tuple[float, float, float] | None = None) -> str:
    """Swap the scene's skybox to one of the HDRIs by id. exposure (default
    1.0) scales overall sky brightness; rotation (0-360 deg) spins the HDRI
    around the vertical axis. tint (r, g, b, each 0-1, default neutral
    (0.5, 0.5, 0.5) — see unity-bridge-history.md for why 0.5 is the no-op
    midpoint) color-shifts the sky AND indoor ambient, since ambient on
    this scene is skybox-driven."""
    options = {opt.id: opt for opt in list_available_skyboxes()}
    if skybox_id not in options:
        valid = ", ".join(sorted(options))
        return f"Error: unknown skybox_id '{skybox_id}'. Valid ids: {valid}"
    filename = options[skybox_id].filename
    tint_r, tint_g, tint_b = tint if tint is not None else (0.5, 0.5, 0.5)

    script = f"""
var texPath = "Assets/HDRIs/{filename}";
var tex = UnityEditor.AssetDatabase.LoadAssetAtPath<UnityEngine.Texture>(texPath);
if (tex == null) return new {{ ok = false, error = "HDRI texture not found at " + texPath }};

string matDir = "Assets/HDRIs/Materials";
if (!UnityEditor.AssetDatabase.IsValidFolder(matDir)) {{
    UnityEditor.AssetDatabase.CreateFolder("Assets/HDRIs", "Materials");
}}
string matPath = matDir + "/{skybox_id}.mat";
var mat = UnityEditor.AssetDatabase.LoadAssetAtPath<UnityEngine.Material>(matPath);
if (mat == null) {{
    var shader = UnityEngine.Shader.Find("Skybox/Panoramic");
    mat = new UnityEngine.Material(shader);
    UnityEditor.AssetDatabase.CreateAsset(mat, matPath);
}}
mat.SetTexture("_MainTex", tex);
mat.SetFloat("_Mapping", 1f);
mat.SetFloat("_ImageType", 0f);
mat.SetFloat("_Exposure", {exposure}f);
mat.SetFloat("_Rotation", {rotation}f);
mat.SetColor("_Tint", new UnityEngine.Color({tint_r}f, {tint_g}f, {tint_b}f, 0.5f));
UnityEditor.EditorUtility.SetDirty(mat);
UnityEngine.RenderSettings.skybox = mat;
UnityEngine.DynamicGI.UpdateEnvironment();
UnityEditor.AssetDatabase.SaveAssets();
return new {{ ok = true, material_path = matPath }};
""".strip()

    result = _run_unity_script(script)
    data = json.loads(result.stdout)
    if not data.get("ok"):
        return f"Error: {data.get('error', 'unknown failure setting skybox')}"
    return f"Skybox set to '{skybox_id}' ({options[skybox_id].display_name}), exposure={exposure}, rotation={rotation}, tint=({tint_r}, {tint_g}, {tint_b})."
