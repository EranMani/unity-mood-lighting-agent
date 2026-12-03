"""unity_cli_utils.py — generic Unity CLI plumbing, no mood/lighting domain
logic. Every other unity_*.py module imports from here.

Detailed history (the WinError 206 command-length bug, the GetEntityId()
precision story) lives in docs/unity-bridge-history.md, not inline.
"""

import base64
import os
import subprocess
import tempfile

UNITY_EXE = r"C:\Users\eranm\AppData\Local\Unity\bin\unity.exe"
PROJECT_PATH = r"D:\AI\MyProjects\unity-mood-lighting-agent\MoodLightingScene"


def image_to_data_url(path: str) -> str:
    """Base64-encode a PNG into a data URL for the Agents SDK's input_image
    content block."""
    with open(path, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("utf-8")
    return f"data:image/png;base64,{encoded}"


def _run_unity_script(script: str) -> subprocess.CompletedProcess:
    """Run a C# script through the Unity CLI's `script eval`, always via a
    temp .cs file (--file), never inline (--code) — see unity-bridge-history.md
    for why (Windows command-line length limit)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".cs", delete=False, encoding="utf-8") as f:
        f.write(script)
        script_path = f.name
    try:
        return subprocess.run(
            [UNITY_EXE, "command", "script", "eval", "--file", script_path, "--result-only", "--project-path", PROJECT_PATH],
            capture_output=True,
            text=True,
            check=True,
        )
    finally:
        os.unlink(script_path)
