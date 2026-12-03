"""unity_camera.py — reads the scene's main camera."""

import json

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import _run_unity_script


class CameraInfo(BaseModel):
    """The main camera's real projection data. A light does NOT need to sit
    inside this camera's frustum to be correct — only its illumination
    effect needs to be visible on surfaces the camera sees. focus_distance
    is a single raycast down the camera's forward vector, independent of
    FOV/zoom. None if that center ray hit nothing (open sky, empty space)."""

    pos_x: float
    pos_y: float
    pos_z: float
    rot_x: float
    rot_y: float
    rot_z: float
    field_of_view: float
    aspect: float
    near_clip: float
    far_clip: float
    orthographic: bool
    orthographic_size: float
    focus_distance: float | None = Field(description="Distance to whatever the camera's center is pointed at, or None if that ray hit nothing.")


_GET_CAMERA_INFO_SCRIPT = """
var cam = UnityEngine.Camera.main;
if (cam == null) {
  return new { found = false, pos_x = 0f, pos_y = 0f, pos_z = 0f, rot_x = 0f, rot_y = 0f, rot_z = 0f,
    field_of_view = 0f, aspect = 0f, near_clip = 0f, far_clip = 0f, orthographic = false,
    orthographic_size = 0f, focus_distance = -1f };
}
var t = cam.transform;
var euler = t.eulerAngles;
float maxDist = cam.farClipPlane > 0f ? cam.farClipPlane : 500f;
float focusDist = -1f;
UnityEngine.RaycastHit hit;
if (UnityEngine.Physics.Raycast(t.position, t.forward, out hit, maxDist)) { focusDist = hit.distance; }
return new {
  found = true,
  pos_x = t.position.x, pos_y = t.position.y, pos_z = t.position.z,
  rot_x = euler.x, rot_y = euler.y, rot_z = euler.z,
  field_of_view = cam.fieldOfView, aspect = cam.aspect,
  near_clip = cam.nearClipPlane, far_clip = cam.farClipPlane,
  orthographic = cam.orthographic, orthographic_size = cam.orthographicSize,
  focus_distance = focusDist
};
""".strip()


def get_camera_info() -> CameraInfo | None:
    """Returns None if there's no main camera in the scene at all."""
    result = _run_unity_script(_GET_CAMERA_INFO_SCRIPT)
    raw = json.loads(result.stdout)
    if not raw.pop("found"):
        return None
    focus_distance = raw.pop("focus_distance")
    return CameraInfo(**raw, focus_distance=None if focus_distance < 0 else focus_distance)
