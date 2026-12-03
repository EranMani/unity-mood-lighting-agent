"""unity_bridge.py — back-compat re-export shim.

The original ~2,575-line monolith was split into topic modules grouped by
responsibility (geometry, lights, camera, capture, pixel-metrics,
post-processing, emissive, skybox, scene, baseline-orchestration). This
file re-exports every public name from each so existing imports keep
working during the migration — history of the split (and every real bug
found along the way) lives in docs/unity-bridge-history.md.

New code should import directly from the topic module a function/class
actually lives in (e.g. `from unity_mood_lighting_agent.unity_lights import
get_light_properties`) rather than from this shim — see the direct-import
migration that follows this commit.
"""

from unity_mood_lighting_agent.unity_cli_utils import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_geometry import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_camera import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_capture import *  # noqa: F401,F403
from unity_mood_lighting_agent.frame_metrics import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_lights import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_emissive import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_post_processing import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_skybox import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_scene import *  # noqa: F401,F403
from unity_mood_lighting_agent.unity_scene_baseline import *  # noqa: F401,F403
