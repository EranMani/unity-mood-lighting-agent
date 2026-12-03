"""unity_scene.py — which scene is open, switching it, saving it. History
(the silent-wrong-scene bug, the deliberate no-auto-save decision) lives in
docs/unity-bridge-history.md."""

import json

from pydantic import BaseModel, Field

from unity_mood_lighting_agent.unity_cli_utils import _run_unity_script

_GET_ACTIVE_SCENE_SCRIPT = """
var s = UnityEditor.SceneManagement.EditorSceneManager.GetActiveScene();
return new { name = s.name, path = s.path };
""".strip()


class ActiveScene(BaseModel):
    name: str
    path: str = Field(description="Project-relative path, e.g. 'Assets/Scenes/TestRoom.unity'.")


def get_active_scene() -> ActiveScene:
    """Read which scene is CURRENTLY open in the Editor."""
    result = _run_unity_script(_GET_ACTIVE_SCENE_SCRIPT)
    return ActiveScene(**json.loads(result.stdout))


def open_scene(scene_path: str) -> None:
    """Force-load the given scene by project-relative path, discarding
    unsaved changes to whatever's currently open."""
    script = f'UnityEditor.SceneManagement.EditorSceneManager.OpenScene("{scene_path}"); return new {{ ok = true }};'
    _run_unity_script(script)


def save_scene(scene_path: str | None = None) -> dict:
    """Explicitly save the CURRENT scene to disk — a deliberate user
    action, never called automatically by anything in this pipeline (see
    unity-bridge-history.md). scene_path is accepted for API symmetry but
    isn't required to match."""
    script = (
        "var s = UnityEditor.SceneManagement.EditorSceneManager.GetActiveScene(); "
        "bool ok = UnityEditor.SceneManagement.EditorSceneManager.SaveScene(s); "
        "return new { ok = ok, path = s.path };"
    )
    result = _run_unity_script(script)
    return json.loads(result.stdout)
