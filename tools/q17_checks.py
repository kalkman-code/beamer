"""Run one Q17 module with isolated HOME and a DiagnosticReports filename gate."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

parser = argparse.ArgumentParser()
parser.add_argument("--python", required=True)
parser.add_argument("module")
args = parser.parse_args()
repo = Path(__file__).resolve().parents[1]
reports = Path.home() / "Library/Logs/DiagnosticReports"
before = {p.name for p in reports.iterdir()} if reports.exists() else set()
print(json.dumps({"diagnostic_before": sorted(before), "newest_before": max(
    reports.iterdir(), key=lambda p: p.stat().st_mtime).name if before else None}), flush=True)
with tempfile.TemporaryDirectory(prefix="q17-home-") as home:
    env = dict(os.environ, HOME=home, CFFIXED_USER_HOME=home, QT_QPA_PLATFORM="offscreen",
               PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=os.pathsep.join((str(repo / "win_app/tests"), str(repo / "win_app"), str(repo))))
    result = subprocess.run([args.python, "-B", "-m", "unittest", args.module], cwd=repo / "win_app", env=env)
after = {p.name for p in reports.iterdir()} if reports.exists() else set()
print(json.dumps({"diagnostic_added": sorted(after - before), "newest_after": max(
    reports.iterdir(), key=lambda p: p.stat().st_mtime).name if after else None}), flush=True)
raise SystemExit(1 if after - before else result.returncode)
