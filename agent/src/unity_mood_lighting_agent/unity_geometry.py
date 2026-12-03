"""unity_geometry.py — reading/writing scene object transforms, bounds,
camera-relative bounds, raycasts. History (the collider/light-walk rule,
the world-vs-local-space bug, the camera-FOV-independence fix) lives in
docs/unity-bridge-history.md."""

import json
import subprocess

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import PROJECT_PATH, UNITY_EXE, _run_unity_script
from unity_mood_lighting_agent.unity_lights import LightProperties, real_to_nice_intensity

# --- Constants ----------------------------------------------------------
# Minimum real-world bounding-box volume (world units cubed) for a non-light
# object to be worth printing in a per-attempt prompt — see unity-bridge-history.md.
BOUNDS_VOLUME_PROMPT_FLOOR = 0.5
# See unity-bridge-history.md — bounds are padded by a fraction of each
# axis's own extent so a placement guardrail doesn't reject pivot-vs-mesh
# edge cases.
BOUNDS_PADDING_FRACTION = 0.10


_READ_SCRIPT = """
System.Collections.Generic.IEnumerable<UnityEngine.Transform> AllDescendants(UnityEngine.Transform t) {
  foreach (UnityEngine.Transform child in t) {
    yield return child;
    foreach (var grandchild in AllDescendants(child)) yield return grandchild;
  }
}
bool HasColliderAnywhere(UnityEngine.Transform t) {
  if (t.gameObject.GetComponent<UnityEngine.Collider>() != null) return true;
  foreach (var d in AllDescendants(t)) {
    if (d.gameObject.GetComponent<UnityEngine.Collider>() != null) return true;
  }
  return false;
}
void CollectColliderBearers(UnityEngine.Transform t, System.Collections.Generic.List<UnityEngine.Transform> acc) {
  if (t.gameObject.GetComponent<UnityEngine.Collider>() != null) { acc.Add(t); return; }
  foreach (UnityEngine.Transform child in t) CollectColliderBearers(child, acc);
}
// in_view: frustum via GeometryUtility.TestPlanesAABB against a real Renderer.bounds where one
// exists nearby, falls back to WorldToViewportPoint for objects with no renderer (lights, Global
// Volume). Occlusion is a known, parked gap — see unity-bridge-history.md.
var cam = UnityEngine.Camera.main;
UnityEngine.Plane[] frustumPlanes = cam != null ? UnityEngine.GeometryUtility.CalculateFrustumPlanes(cam) : null;

bool InView(UnityEngine.GameObject go, UnityEngine.Vector3 pos) {
  if (frustumPlanes == null) return true;  // no camera found — fail open
  var rend = go.GetComponentInChildren<UnityEngine.Renderer>();
  if (rend == null) rend = go.GetComponentInParent<UnityEngine.Renderer>();
  if (rend != null) return UnityEngine.GeometryUtility.TestPlanesAABB(frustumPlanes, rend.bounds);
  var vp = cam.WorldToViewportPoint(pos);
  return vp.z > 0 && vp.x >= -0.05f && vp.x <= 1.05f && vp.y >= -0.05f && vp.y <= 1.05f;
}
// bounds_volume: real-world bounding-box volume (world units cubed). Used downstream in Python to
// decide prompt-worthiness only — see BOUNDS_VOLUME_PROMPT_FLOOR.
float BoundsVolume(UnityEngine.GameObject go) {
  var rends = go.GetComponentsInChildren<UnityEngine.Renderer>();
  if (rends.Length == 0) return 0f;
  var b = rends[0].bounds;
  foreach (var r in rends) b.Encapsulate(r.bounds);
  return b.size.x * b.size.y * b.size.z;
}
object Entry(UnityEngine.Transform t) {
  var p = t.position; var r = t.eulerAngles;
  // Light fields inlined here (same walk that already calls GetComponent<Light>() to set
  // is_light) — see unity-bridge-history.md for why this replaced a per-light round-trip.
  var light = t.gameObject.GetComponent<UnityEngine.Light>();
  object lightFields = light != null ? new {
    light_type = light.type.ToString(),
    intensity = light.intensity,
    color_r = light.color.r, color_g = light.color.g, color_b = light.color.b,
    color_temperature = light.colorTemperature,
    use_color_temperature = light.useColorTemperature,
    bounce_intensity = light.bounceIntensity,
    range = light.range,
    spot_angle = light.spotAngle,
    shadow_type = light.shadows.ToString().ToLower(),
    shadow_strength = light.shadowStrength
  } : null;
  return new { instance_id = t.gameObject.GetEntityId().GetRawData().ToString(), name = t.gameObject.name, pos_x = p.x, pos_y = p.y, pos_z = p.z, rot_x = r.x, rot_y = r.y, rot_z = r.z, is_light = light != null, in_view = InView(t.gameObject, p), bounds_volume = BoundsVolume(t.gameObject), light_fields = lightFields };
}
var list = new System.Collections.Generic.List<object>();
foreach (var t in UnityEngine.Object.FindObjectsByType<UnityEngine.Transform>()) {
  if (t.parent != null) continue;
  if (HasColliderAnywhere(t)) {
    if (t.gameObject.GetComponent<UnityEngine.Collider>() != null) { list.Add(Entry(t)); continue; }
    var bearers = new System.Collections.Generic.List<UnityEngine.Transform>();
    CollectColliderBearers(t, bearers);
    foreach (var b in bearers) list.Add(Entry(b));
    continue;
  }
  if (t.gameObject.GetComponent<UnityEngine.Light>() != null) { list.Add(Entry(t)); continue; }
  bool anyChildIsLight = false;
  foreach (UnityEngine.Transform child in t) {
    if (child.gameObject.GetComponent<UnityEngine.Light>() != null) { list.Add(Entry(child)); anyChildIsLight = true; }
  }
  if (anyChildIsLight) continue;
  list.Add(Entry(t));
}
return list;
""".strip()


class ObjectTransform(BaseModel):
    """One scene object's identity + where it is. `light` is populated
    inline (any object with a Light component) — no separate
    get_light_properties() round-trip needed. None for non-light objects."""

    instance_id: str = Field(description="GameObject entity ID — pass as --target to gameobject set_transform.")
    name: str
    pos_x: float
    pos_y: float
    pos_z: float
    rot_x: float = Field(description="Rotation around the X axis, in degrees.")
    rot_y: float = Field(description="Rotation around the Y axis, in degrees.")
    rot_z: float = Field(description="Rotation around the Z axis, in degrees.")
    is_light: bool = Field(default=False, description="True if this object has a Light component.")
    in_view: bool = Field(default=True, description="Whether this object is actually visible to the game-view camera right now.")
    bounds_volume: float = Field(default=0.0, description="Real-world bounding-box volume (world units cubed), 0.0 for objects with no renderer.")
    light: LightProperties | None = Field(default=None, description="This object's Light component state, read in the SAME call as the transform above.")


def _light_properties_from_inlined_fields(raw: dict | None) -> LightProperties | None:
    """Build a LightProperties from the `light_fields` block the C# walk
    above inlines per-object. Different raw key names than
    get_light_properties() (direct C# Light property access, not
    component get_fields reflection) — same nice<->real intensity
    conversion, Point/Spot only."""
    if raw is None:
        return None
    is_falloff_light = raw.get("light_type") in ("Point", "Spot")
    raw_intensity = raw.get("intensity")
    return LightProperties(
        intensity=(real_to_nice_intensity(raw_intensity) if is_falloff_light else raw_intensity) if raw_intensity is not None else None,
        color_r=raw.get("color_r"),
        color_g=raw.get("color_g"),
        color_b=raw.get("color_b"),
        color_temperature=raw.get("color_temperature"),
        bounce_intensity=raw.get("bounce_intensity"),
        range=raw.get("range"),
        spot_angle=raw.get("spot_angle"),
        shadow_type=raw.get("shadow_type"),
        shadow_strength=raw.get("shadow_strength"),
        use_color_temperature=raw.get("use_color_temperature"),
        light_type=raw.get("light_type"),
    )


def list_scene_transforms() -> list[ObjectTransform]:
    """Read every scene object's identity + transform + (if a light) its
    properties, from the live Editor. Requires MoodLightingScene open."""
    result = _run_unity_script(_READ_SCRIPT)
    raw = json.loads(result.stdout)
    entries = []
    for entry in raw:
        light_fields = entry.pop("light_fields", None)
        entries.append(ObjectTransform(**entry, light=_light_properties_from_inlined_fields(light_fields)))
    return entries


_LIST_AGENT_LIGHTS_SCRIPT = """
var list = new System.Collections.Generic.List<object>();
foreach (var light in UnityEngine.Object.FindObjectsByType<UnityEngine.Light>(UnityEngine.FindObjectsSortMode.None)) {
  if (!light.gameObject.name.StartsWith("__PREFIX__")) continue;
  var t = light.transform; var p = t.position; var r = t.eulerAngles;
  object lightFields = new {
    light_type = light.type.ToString(),
    intensity = light.intensity,
    color_r = light.color.r, color_g = light.color.g, color_b = light.color.b,
    color_temperature = light.colorTemperature,
    use_color_temperature = light.useColorTemperature,
    bounce_intensity = light.bounceIntensity,
    range = light.range,
    spot_angle = light.spotAngle,
    shadow_type = light.shadows.ToString().ToLower(),
    shadow_strength = light.shadowStrength
  };
  list.Add(new { instance_id = light.gameObject.GetEntityId().GetRawData().ToString(), name = light.gameObject.name, pos_x = p.x, pos_y = p.y, pos_z = p.z, rot_x = r.x, rot_y = r.y, rot_z = r.z, is_light = true, light_fields = lightFields });
}
return list;
""".strip()


def list_agent_lights(name_prefix: str) -> list[ObjectTransform]:
    """Cheap per-attempt alternative to list_scene_transforms() — walks
    ONLY Light components via FindObjectsByType<Light>(), filtered by
    name prefix, skipping the collider/bounds/frustum walk
    list_scene_transforms() pays for every one of the scene's ~4,000
    non-light objects. Use this every attempt instead of re-walking the
    whole scene when only agent lights can have changed (see
    docs/unity-bridge-history.md)."""
    script = _LIST_AGENT_LIGHTS_SCRIPT.replace("__PREFIX__", name_prefix)
    result = _run_unity_script(script)
    raw = json.loads(result.stdout)
    entries = []
    for entry in raw:
        light_fields = entry.pop("light_fields", None)
        entries.append(ObjectTransform(**entry, light=_light_properties_from_inlined_fields(light_fields)))
    return entries


_RAYCAST_CANDIDATE_SCRIPT = """
var origin = new UnityEngine.Vector3(__POS_X__f, __POS_Y__f, __POS_Z__f);
var rot = UnityEngine.Quaternion.Euler(__ROT_X__f, __ROT_Y__f, __ROT_Z__f);
var direction = rot * UnityEngine.Vector3.forward;
var hits = UnityEngine.Physics.RaycastAll(origin, direction, __MAX_DIST__f);
foreach (var h in hits) {
  if (h.collider.gameObject.GetEntityId().GetRawData().ToString() == "__SELF_ID__") continue;
  return new { hit = true, hit_name = h.collider.gameObject.name, distance = h.distance };
}
return new { hit = false, hit_name = (string)null, distance = (float)0 };
""".strip()


class RaycastResult(BaseModel):
    """Result of firing a ray from a candidate position/rotation."""

    hit: bool = Field(description="True if the ray hit any collider other than self.")
    hit_name: str | None = Field(default=None, description="Name of the object hit, if any.")
    distance: float = Field(default=0.0, description="Distance to the hit, if any.")


def check_rotation_aims_at_geometry(
    position: tuple[float, float, float],
    rotation: tuple[float, float, float],
    self_id: str,
    max_distance: float = 100.0,
) -> RaycastResult:
    """Guardrail check for a CANDIDATE position+rotation, before it's ever
    applied to the live object — see unity-bridge-history.md for why this
    computes via Unity's own Quaternion.Euler rather than reimplementing it."""
    script = (
        _RAYCAST_CANDIDATE_SCRIPT.replace("__POS_X__", str(position[0]))
        .replace("__POS_Y__", str(position[1]))
        .replace("__POS_Z__", str(position[2]))
        .replace("__ROT_X__", str(rotation[0]))
        .replace("__ROT_Y__", str(rotation[1]))
        .replace("__ROT_Z__", str(rotation[2]))
        .replace("__SELF_ID__", self_id)
        .replace("__MAX_DIST__", str(max_distance))
    )
    result = subprocess.run(
        [UNITY_EXE, "command", "script", "eval", script, "--result-only", "--project-path", PROJECT_PATH],
        capture_output=True,
        text=True,
        check=True,
    )
    raw = json.loads(result.stdout)
    return RaycastResult(**raw)


def set_object_transform(
    target: str,
    position: tuple[float, float, float] | None = None,
    rotation: tuple[float, float, float] | None = None,
) -> None:
    """Move/rotate a GameObject by its instance_id in WORLD space (not the
    CLI's own localPosition-based command — see unity-bridge-history.md).
    Omit position or rotation to leave that channel unchanged."""
    assignments = []
    if position is not None:
        assignments.append(f"t.position = new UnityEngine.Vector3({position[0]}f, {position[1]}f, {position[2]}f);")
    if rotation is not None:
        assignments.append(f"t.eulerAngles = new UnityEngine.Vector3({rotation[0]}f, {rotation[1]}f, {rotation[2]}f);")
    if not assignments:
        return

    script = (
        "foreach (var t in UnityEngine.Object.FindObjectsByType<UnityEngine.Transform>(UnityEngine.FindObjectsSortMode.None)) { "
        "if (t.gameObject.GetEntityId().GetRawData().ToString() == \"" + str(target) + "\") { "
        + " ".join(assignments) + " break; } }\n"
        "return new { ok = true };"
    )
    _run_unity_script(script)


_GET_SCENE_BOUNDS_SCRIPT = """
var min = new UnityEngine.Vector3(float.MaxValue, float.MaxValue, float.MaxValue);
var max = new UnityEngine.Vector3(float.MinValue, float.MinValue, float.MinValue);
foreach (var t in UnityEngine.Object.FindObjectsByType<UnityEngine.Transform>()) {
  var p = t.position;
  min = UnityEngine.Vector3.Min(min, p);
  max = UnityEngine.Vector3.Max(max, p);
}
var size = max - min;
return new {
  diagonal = size.magnitude,
  min_x = min.x, min_y = min.y, min_z = min.z,
  max_x = max.x, max_y = max.y, max_z = max.z
};
""".strip()


class SceneBounds(BaseModel):
    """The scene's real spatial envelope — every object's position
    rolled into one min/max box."""

    diagonal: float = Field(description="Distance across the whole scene's bounding box, corner to corner.")
    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float


def get_scene_bounds() -> SceneBounds:
    """Compute the scene's real bounding box from every object's position."""
    result = _run_unity_script(_GET_SCENE_BOUNDS_SCRIPT)
    return SceneBounds(**json.loads(result.stdout))


_GET_CAMERA_VIEW_BOUNDS_SCRIPT = """
var cam = UnityEngine.Camera.main;
if (cam == null) { return new { sample_count = 0, diagonal = 0f, min_x = 0f, min_y = 0f, min_z = 0f, max_x = 0f, max_y = 0f, max_z = 0f }; }
// Rays anchor at the camera's real position/rotation but cast at a FIXED reference half-angle,
// independent of the camera's own live FOV/zoom/lens — see unity-bridge-history.md.
float fixedHalfAngleDeg = 50f;
var origin = cam.transform.position;
var fwd = cam.transform.forward;
var right = cam.transform.right;
var up = cam.transform.up;
var offsets = new float[,] {
  {0f, 0f},
  {-1f, -1f}, {1f, -1f}, {-1f, 1f}, {1f, 1f},
  {0f, -1f}, {0f, 1f}, {-1f, 0f}, {1f, 0f},
};
var min = new UnityEngine.Vector3(float.MaxValue, float.MaxValue, float.MaxValue);
var max = new UnityEngine.Vector3(float.MinValue, float.MinValue, float.MinValue);
int hits = 0;
float maxDist = cam.farClipPlane > 0f ? cam.farClipPlane : 500f;
for (int i = 0; i < offsets.GetLength(0); i++) {
  float h = offsets[i, 0];
  float v = offsets[i, 1];
  var yaw = UnityEngine.Quaternion.AngleAxis(h * fixedHalfAngleDeg, up);
  var pitch = UnityEngine.Quaternion.AngleAxis(-v * fixedHalfAngleDeg, right);
  var dir = pitch * yaw * fwd;
  UnityEngine.RaycastHit hit;
  if (UnityEngine.Physics.Raycast(origin, dir, out hit, maxDist)) {
    min = UnityEngine.Vector3.Min(min, hit.point);
    max = UnityEngine.Vector3.Max(max, hit.point);
    hits++;
  }
}
if (hits == 0) {
  return new { sample_count = 0, diagonal = 0f, min_x = 0f, min_y = 0f, min_z = 0f, max_x = 0f, max_y = 0f, max_z = 0f };
}
var size = max - min;
return new {
  sample_count = hits,
  diagonal = size.magnitude,
  min_x = min.x, min_y = min.y, min_z = min.z,
  max_x = max.x, max_y = max.y, max_z = max.z
};
""".strip()


class CameraViewBounds(BaseModel):
    """The bounding box of just what the game-view camera's frustum
    actually hits (9 rays) — NOT the whole scene. sample_count < min_samples
    means this result isn't trustworthy; fall back to get_scene_bounds()."""

    sample_count: int
    diagonal: float
    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float


def get_camera_view_bounds(min_samples: int = 3) -> CameraViewBounds | None:
    """Returns None (caller should fall back to get_scene_bounds()) if
    fewer than min_samples of the 9 probe rays hit real geometry."""
    result = _run_unity_script(_GET_CAMERA_VIEW_BOUNDS_SCRIPT)
    raw = json.loads(result.stdout)
    if raw["sample_count"] < min_samples:
        return None
    return CameraViewBounds(**raw)


class PositionBoundsCheck(BaseModel):
    """Whether a candidate position sits inside the scene's real bounding
    box (every axis, not just distance)."""

    within: bool
    bounds: SceneBounds = Field(description="The scene's current bounding box, for building a useful rejection message.")


def check_position_within_bounds(position: tuple[float, float, float]) -> PositionBoundsCheck:
    """Pure math, no new Unity call beyond get_scene_bounds() — checks a
    candidate position against every axis, padded by BOUNDS_PADDING_FRACTION
    (see unity-bridge-history.md). The returned `bounds` is the real,
    unpadded box."""
    bounds = get_scene_bounds()
    x, y, z = position
    pad_x = (bounds.max_x - bounds.min_x) * BOUNDS_PADDING_FRACTION
    pad_y = (bounds.max_y - bounds.min_y) * BOUNDS_PADDING_FRACTION
    pad_z = (bounds.max_z - bounds.min_z) * BOUNDS_PADDING_FRACTION
    within = (
        bounds.min_x - pad_x <= x <= bounds.max_x + pad_x
        and bounds.min_y - pad_y <= y <= bounds.max_y + pad_y
        and bounds.min_z - pad_z <= z <= bounds.max_z + pad_z
    )
    return PositionBoundsCheck(within=within, bounds=bounds)


_LOOK_AT_SCRIPT = """
var lightPos = new UnityEngine.Vector3(__LIGHT_X__f, __LIGHT_Y__f, __LIGHT_Z__f);
var targetPos = new UnityEngine.Vector3(__TARGET_X__f, __TARGET_Y__f, __TARGET_Z__f);
var dir = (targetPos - lightPos).normalized;
var rot = UnityEngine.Quaternion.LookRotation(dir);
var e = rot.eulerAngles;
return new { rot_x = e.x, rot_y = e.y, rot_z = e.z };
""".strip()


def compute_look_at_rotation(
    light_position: tuple[float, float, float],
    target_position: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Compute the euler rotation that makes an object at light_position
    face target_position, via Unity's own Quaternion.LookRotation. Does
    NOT apply anything — pass the result to set_object_transform's
    rotation arg."""
    script = (
        _LOOK_AT_SCRIPT.replace("__LIGHT_X__", str(light_position[0]))
        .replace("__LIGHT_Y__", str(light_position[1]))
        .replace("__LIGHT_Z__", str(light_position[2]))
        .replace("__TARGET_X__", str(target_position[0]))
        .replace("__TARGET_Y__", str(target_position[1]))
        .replace("__TARGET_Z__", str(target_position[2]))
    )
    result = _run_unity_script(script)
    raw = json.loads(result.stdout)
    return (raw["rot_x"], raw["rot_y"], raw["rot_z"])


def delete_object(target: str) -> None:
    """Delete a GameObject from the scene by instance_id. Deterministic —
    tools.py's delete_light is responsible for deciding WHICH lights are
    safe to delete; this just executes the deletion."""
    subprocess.run(
        [UNITY_EXE, "command", "gameobject delete", "--target", str(target), "--project-path", PROJECT_PATH],
        capture_output=True,
        text=True,
        check=True,
    )
