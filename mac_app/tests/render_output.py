"""Output folders for render-writing tests.

The capture harnesses (COMPLAYOUT2, BUILD2 pair-UI renders) point these tests at a folder through
an environment variable so they can keep the files. The plain suite runner sets none of them, so a
test then writes into a temporary folder that is removed afterwards. Either way, the geometry and
pixel assertions run: only where the files end up changes.
"""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def output_dir(name, cleanup):
    """The folder named by environment variable `name`, else a temporary one removed by `cleanup`
    (a TestCase's addCleanup or addClassCleanup)."""
    configured = os.environ.get(name)
    if configured:
        path = Path(configured)
        path.mkdir(parents=True, exist_ok=True)
        return path
    path = Path(tempfile.mkdtemp(prefix=name.lower() + '-'))
    cleanup(shutil.rmtree, path, ignore_errors=True)
    return path


def source_sha(repo=None):
    """The checkout's HEAD for the files' provenance, or 'unknown' in a source snapshot without
    .git (git archive exports and suite snapshots), so the measurements still run there."""
    repo = Path(repo) if repo else Path(__file__).resolve().parents[2]
    try:
        return subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], check=True,
                              capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return os.environ.get('BEAMER_SOURCE_SHA', 'unknown')
