"""unity_cli_utils.py — generic Unity CLI plumbing, no mood/lighting domain
logic. Every other unity_*.py module imports from here.

Detailed history (the WinError 206 command-length bug, the GetEntityId()
precision story) lives in docs/unity-bridge-history.md, not inline.
"""

import base64
import json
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


class UnityShellSession:
    """A warm `unity shell --protocol ndjson` process (2026-12-03): many
    commands over one already-running Editor connection instead of paying
    a fresh OS process spawn + connect per command. Measured live: ~0.33s
    per command warm vs ~1.3s cold — the ~1.3s is almost entirely process
    overhead, not real Unity work (a no-op `script eval` costs the same
    1.3s as a real screenshot capture when both are cold).

    IMPORTANT LIMITATION, confirmed live, not theoretical: `unity command
    <subcommand>` dispatch through this ndjson protocol does NOT thread
    the Editor's own result value back — the response envelope's `data`
    comes back `null` every time, even on success, regardless of
    --result-only/--format json/--code vs --file. Only use this session
    for commands whose result you read some other way (e.g.
    `capture game_view --output-path <path>` — you already named the
    path, you don't need the CLI to hand it back). Never use it for a
    call whose only way to get its answer is the parsed response (every
    scene-read in this project: get_light_properties, list_agent_lights,
    scene_has_active_scgi, etc.) — those still need the cold per-call path.
    """

    def __init__(self) -> None:
        self._proc = subprocess.Popen(
            [UNITY_EXE, "shell", "--protocol", "ndjson"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

    def run(self, argv: list[str]) -> None:
        """Fire one command through the warm connection and wait for its
        response frame. Raises RuntimeError on a dead session or a failed
        command. Returns nothing on purpose — see the class docstring on
        why `data` can't be trusted through this path."""
        assert self._proc.stdin is not None and self._proc.stdout is not None and self._proc.stderr is not None
        self._proc.stdin.write(json.dumps({"argv": argv}) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            stderr = self._proc.stderr.read()
            raise RuntimeError(f"unity shell session died (no response line): {stderr[:2000]}")
        resp = json.loads(line)
        envelope = resp.get("envelope") or {}
        if resp.get("exitCode") != 0 or not envelope.get("success"):
            raise RuntimeError(f"unity shell command failed: {resp}")

    def close(self) -> None:
        """Ask the session to shut down cleanly; kill it if it doesn't."""
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(json.dumps({"type": "shutdown"}) + "\n")
            self._proc.stdin.flush()
        except Exception:
            pass
        try:
            self._proc.wait(timeout=5)
        except Exception:
            self._proc.kill()

    def __enter__(self) -> "UnityShellSession":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
