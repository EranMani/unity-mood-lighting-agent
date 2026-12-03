"""unity_lights.py — everything that reads/writes a Light component.

Calibration history (the x10 intensity unit mismatch, the shadow-type
display-name mapping, the 77-light MAX_LIGHTS bug) lives in
docs/unity-bridge-history.md.
"""

import json
import subprocess

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import PROJECT_PATH, UNITY_EXE, _run_unity_script

# --- Constants --------------------------------------------------------
LIGHT_INTENSITY_REAL_PER_NICE = 10.0  # see unity-bridge-history.md for derivation
_VALID_LIGHT_TYPES = {"Spot", "Directional", "Point", "Rectangle", "Disc", "Pyramid", "Box", "Tube"}
_SHADOW_TYPE_DISPLAY_TO_NAME = {
    "No Shadows": "none",
    "Hard Shadows": "hard",
    "Soft Shadows": "soft",
}
_SHADOW_TYPE_NAME_TO_INT = {"none": 0, "hard": 1, "soft": 2}
# Must match tools.py's AGENT_LIGHT_PREFIX.
_AGENT_LIGHT_PREFIX = "AgentLight_"


def nice_to_real_intensity(nice: float) -> float:
    """Convert the agent-facing 'nice' intensity scale (0-20ish) to the
    real Light.intensity value this scene's URP actually needs."""
    return nice * LIGHT_INTENSITY_REAL_PER_NICE


def real_to_nice_intensity(real: float) -> float:
    """Inverse of nice_to_real_intensity."""
    return real / LIGHT_INTENSITY_REAL_PER_NICE


def _is_falloff_light(target: str) -> bool:
    """True for Point/Spot (real inverse-square falloff — what
    LIGHT_INTENSITY_REAL_PER_NICE was calibrated against), False for
    Directional and anything else."""
    result = subprocess.run(
        [UNITY_EXE, "command", "component get_fields", "--target", str(target), "--component", "Light", "--detail", "value", "--project-path", PROJECT_PATH, "--result-only"],
        capture_output=True,
        text=True,
        check=True,
    )
    raw = json.loads(result.stdout)
    return raw.get("m_Type") in ("Point", "Spot")


class LightProperties(BaseModel):
    """Current/target values for a Light component's mood-relevant fields."""

    intensity: float | None = None
    color_r: float | None = Field(default=None, description="0-1.")
    color_g: float | None = Field(default=None, description="0-1.")
    color_b: float | None = Field(default=None, description="0-1.")
    color_temperature: float | None = Field(default=None, description="Kelvin, e.g. 1800=warm candle, 6500=cool daylight.")
    bounce_intensity: float | None = Field(default=None, description="Indirect/bounce light multiplier.")
    range: float | None = Field(default=None, description="World-space units the light reaches (Point/Spot only).")
    spot_angle: float | None = Field(default=None, description="Degrees, full cone width (Spot only).")
    shadow_type: str | None = Field(default=None, description="'none', 'hard', or 'soft'.")
    shadow_strength: float | None = Field(default=None, description="0-1 — how dark the shadow actually renders.")
    use_color_temperature: bool | None = Field(default=None, description="Whether color_temperature actually affects this light's rendered color — see unity-bridge-history.md, this silently defaults False in Unity.")
    light_type: str | None = Field(default=None, description="'Spot', 'Point', 'Directional', etc. — the REAL light type, read back from Unity. Always trust this field, never the light's name or the model's own reasoning text.")


def get_light_properties(target: str) -> LightProperties:
    """Read a Light component's current mood-relevant fields by instance_id."""
    result = subprocess.run(
        [UNITY_EXE, "command", "component get_fields", "--target", str(target), "--component", "Light", "--detail", "value", "--project-path", PROJECT_PATH, "--result-only"],
        capture_output=True,
        text=True,
        check=True,
    )
    raw = json.loads(result.stdout)
    color = raw.get("m_Color") or {}
    shadows = raw.get("m_Shadows") or {}
    shadow_type_raw = shadows.get("m_Type")
    shadow_type = _SHADOW_TYPE_DISPLAY_TO_NAME.get(shadow_type_raw, shadow_type_raw) if shadow_type_raw else None
    is_falloff_light = raw.get("m_Type") in ("Point", "Spot")
    raw_intensity = raw.get("m_Intensity")
    return LightProperties(
        intensity=(real_to_nice_intensity(raw_intensity) if is_falloff_light else raw_intensity) if raw_intensity is not None else None,
        color_r=color.get("r"),
        color_g=color.get("g"),
        color_b=color.get("b"),
        color_temperature=raw.get("m_ColorTemperature"),
        bounce_intensity=raw.get("m_BounceIntensity"),
        range=raw.get("m_Range"),
        spot_angle=raw.get("m_SpotAngle"),
        shadow_type=shadow_type,
        shadow_strength=shadows.get("m_Strength"),
        use_color_temperature=raw.get("m_UseColorTemperature"),
        light_type=raw.get("m_Type"),
    )


def set_light_properties(
    target: str,
    intensity: float | None = None,
    color: tuple[float, float, float] | None = None,
    color_temperature: float | None = None,
    bounce_intensity: float | None = None,
    range: float | None = None,
    spot_angle: float | None = None,
    shadow_type: str | None = None,
    shadow_strength: float | None = None,
    enabled: bool | None = None,
) -> None:
    """Set a Light component's mood-relevant fields by instance_id. Omit a
    field to leave it unchanged. color_temperature always forces
    m_UseColorTemperature=true in the same call (see unity-bridge-history.md)."""
    calls: list[tuple[str, object]] = []
    if intensity is not None:
        real_intensity = nice_to_real_intensity(intensity) if _is_falloff_light(target) else intensity
        calls.append(("m_Intensity", real_intensity))
    if color is not None:
        calls.append(("m_Color", {"r": color[0], "g": color[1], "b": color[2], "a": 1.0}))
    if color_temperature is not None:
        calls.append(("m_ColorTemperature", color_temperature))
        calls.append(("m_UseColorTemperature", True))
    if bounce_intensity is not None:
        calls.append(("m_BounceIntensity", bounce_intensity))
    if range is not None:
        calls.append(("m_Range", range))
    if spot_angle is not None:
        calls.append(("m_SpotAngle", spot_angle))
    if shadow_type is not None:
        calls.append(("m_Shadows.m_Type", _SHADOW_TYPE_NAME_TO_INT[shadow_type]))
    if shadow_strength is not None:
        calls.append(("m_Shadows.m_Strength", shadow_strength))
    if enabled is not None:
        calls.append(("m_Enabled", enabled))

    for field, value in calls:
        subprocess.run(
            [UNITY_EXE, "command", "component set_field", "--target", str(target), "--component", "Light", "--field", field, "--value", json.dumps(value), "--project-path", PROJECT_PATH],
            capture_output=True,
            text=True,
            check=True,
        )


_CREATE_SCRIPT = """
var go = new UnityEngine.GameObject("__NAME__");
go.transform.position = new UnityEngine.Vector3(__POS_X__f, __POS_Y__f, __POS_Z__f);
return new { instance_id = go.GetEntityId().GetRawData().ToString() };
""".strip()


def create_light(
    name: str,
    position: tuple[float, float, float],
    light_type: str = "Point",
) -> str:
    """Create a new Light GameObject at position (Spot/Directional/Point/
    Rectangle/Disc/Pyramid/Box/Tube). Returns the new object's instance_id.
    Use set_light_properties afterward for intensity/color/etc, and
    set_object_transform for rotation."""
    if light_type not in _VALID_LIGHT_TYPES:
        raise ValueError(f"light_type must be one of {_VALID_LIGHT_TYPES}, got {light_type!r}")

    script = (
        _CREATE_SCRIPT.replace("__NAME__", name)
        .replace("__POS_X__", str(position[0]))
        .replace("__POS_Y__", str(position[1]))
        .replace("__POS_Z__", str(position[2]))
    )
    create_result = _run_unity_script(script)
    instance_id = json.loads(create_result.stdout)["instance_id"]

    subprocess.run(
        [UNITY_EXE, "command", "component add", "--target", instance_id, "--type", "Light", "--project-path", PROJECT_PATH],
        capture_output=True, text=True, check=True,
    )

    if light_type != "Point":  # Point is the Light component's own default
        subprocess.run(
            [UNITY_EXE, "command", "component set_field", "--target", instance_id, "--component", "Light", "--field", "m_Type", "--value", light_type, "--project-path", PROJECT_PATH],
            capture_output=True, text=True, check=True,
        )

    # Unity's own default is "No Shadows" — force a sane 'soft' default.
    subprocess.run(
        [UNITY_EXE, "command", "component set_field", "--target", instance_id, "--component", "Light", "--field", "m_Shadows.m_Type", "--value", str(_SHADOW_TYPE_NAME_TO_INT["soft"]), "--project-path", PROJECT_PATH],
        capture_output=True, text=True, check=True,
    )

    # Force m_UseColorTemperature=true — Unity's own default is false (silent no-op otherwise).
    subprocess.run(
        [UNITY_EXE, "command", "component set_field", "--target", instance_id, "--component", "Light", "--field", "m_UseColorTemperature", "--value", "true", "--project-path", PROJECT_PATH],
        capture_output=True, text=True, check=True,
    )

    return instance_id


def count_lights() -> int:
    """How many Light components currently exist in the scene, total
    (includes disabled/baseline ones). See count_agent_lights() for the
    one the MAX_LIGHTS guardrail actually uses."""
    result = subprocess.run(
        [UNITY_EXE, "command", "gameobject find", "--type", "Light", "--project-path", PROJECT_PATH, "--result-only"],
        capture_output=True, text=True, check=True,
    )
    return len(json.loads(result.stdout))


def count_agent_lights() -> int:
    """How many Light components the AGENT itself created (name prefix
    AGENT_LIGHT_PREFIX) this case — see unity-bridge-history.md for why
    this is distinct from count_lights()."""
    result = subprocess.run(
        [UNITY_EXE, "command", "gameobject find", "--type", "Light", "--project-path", PROJECT_PATH, "--result-only"],
        capture_output=True, text=True, check=True,
    )
    names = json.loads(result.stdout)
    return sum(
        1 for n in names
        if str(n.get("hierarchyPath", "")).rsplit("/", 1)[-1].startswith(_AGENT_LIGHT_PREFIX)
    )
