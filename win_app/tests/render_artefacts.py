"""Where geometry tests write their render evidence.

The layout harnesses set BEAMER_PAIRUI_RENDERS to collect the JSON and PNG
artefacts. A plain unittest run has no harness, so the evidence goes to a
fresh temporary folder instead of failing the test on a missing variable.
"""
import os
import subprocess
import tempfile
from pathlib import Path

_fallback = None


def render_output():
    global _fallback
    folder = os.environ.get("BEAMER_PAIRUI_RENDERS")
    if folder:
        return Path(folder)
    if _fallback is None:
        _fallback = Path(tempfile.mkdtemp(prefix="beamer-pairui-renders-"))
    return _fallback


def head_sha():
    """The checkout's commit, or "unknown" in a snapshot without .git."""
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                              check=True, capture_output=True, text=True).stdout.strip() or "unknown"
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
