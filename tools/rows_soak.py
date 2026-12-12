"""Run one synthetic settings-row soak module for a fixed duration."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import signal
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
REPORTS = Path(os.environ.get("BEAMER_DIAGNOSTIC_REPORTS",
                             str(Path.home() / "Library/Logs/DiagnosticReports")))


def report_names() -> set[str]:
    if not REPORTS.is_dir():
        return set()
    return {path.name for path in REPORTS.iterdir() if path.is_file()}


def classify_report(name: str, owned_pids: set[int]) -> dict | bool | None:
    """Classify a report by its process identity and this run's recorded PIDs."""
    path = REPORTS / name
    try:
        data = path.read_bytes()
        raw = data.decode("utf-8")
        report = json.loads(raw[raw.index("\n") + 1:])
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    process = report.get("procName")
    process_path = report.get("procPath")
    parent = report.get("parentProc")
    parent_pid = report.get("parentPid")
    process_pid = report.get("pid")
    bundle_ids = []
    strings = []

    def collect(value, key=""):
        if isinstance(value, dict):
            for child_key, child in value.items():
                collect(child, child_key)
        elif isinstance(value, list):
            for child in value:
                collect(child, key)
        elif isinstance(value, str):
            strings.append(value)
            lowered = key.casefold()
            if "bundle" in lowered and ("id" in lowered or "identifier" in lowered):
                bundle_ids.append(value)

    collect(report)
    beamer_identity = re.compile(
        r"uk\.co\.kalkman\.beamer|/Beamer(?:[^/]*)?\.app(?:/|$)", re.IGNORECASE)
    is_beamer = any(beamer_identity.search(value) for value in strings)
    is_python = isinstance(process, str) and process.casefold().startswith("python")
    try:
        owned_identity = ((int(process_pid) in owned_pids if process_pid is not None else False)
                          or (int(parent_pid) in owned_pids if parent_pid is not None else False))
    except (TypeError, ValueError):
        owned_identity = False
    named_non_beamer = (isinstance(process, str) and bool(process.strip())
                        and ((isinstance(process_path, str) and bool(process_path.strip()))
                             or bool(bundle_ids))
                        and isinstance(parent, str) and bool(parent.strip())
                        and process_pid is not None and parent_pid is not None)
    if is_beamer or (is_python and owned_identity) or not named_non_beamer:
        return False
    return {"name": name, "sha256": hashlib.sha256(data).hexdigest(),
            "classification": "foreign_named_non_beamer",
            "procName": process, "procPath": process_path, "bundleIDs": bundle_ids,
            "parentProc": parent, "parentPid": parent_pid,
            "responsibleProc": report.get("responsibleProc"),
            "responsiblePid": report.get("responsiblePid"), "pid": process_pid,
            "beamer_identity": is_beamer, "owned_python_identity": bool(is_python and owned_identity)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("mac", "qt"))
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--cycles", type=int, default=2)
    args = parser.parse_args()
    if args.seconds <= 0 or args.cycles <= 0:
        parser.error("--seconds and --cycles must be positive")

    if args.platform == "mac":
        module = "mac_app.tests.test_asks3_rows"
        test = "RoomyRowsTests.test_every_disclosable_row_repeatedly_keeps_values"
    else:
        module = "win_app.tests.test_asks3_rows"
        test = "Asks3Rows.test_every_row_repeatedly_keeps_values_and_emergency_shortcut"

    env = os.environ.copy()
    env["BEAMER_ROW_SOAK_SECONDS"] = str(args.seconds)
    env["BEAMER_ROW_CYCLES"] = str(args.cycles)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    app = "mac_app" if args.platform == "mac" else "win_app"
    paths = [str(ROOT / app), str(ROOT / app / "tests"), str(ROOT)]
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    if args.platform == "qt":
        env["QT_QPA_PLATFORM"] = "offscreen"
    if args.platform == "mac":
        os.nice(19)

    before = report_names() if sys.platform == "darwin" else set()
    allowed_reports: dict[str, dict] = {}
    pending_reports: dict[str, float] = {}
    started = time.monotonic()
    started_utc = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with tempfile.TemporaryDirectory(prefix="beamer-rows-soak-home-") as synthetic_home:
        env["HOME"] = synthetic_home
        env["USERPROFILE"] = synthetic_home
        for name, suffix in (("APPDATA", "AppData/Roaming"),
                             ("LOCALAPPDATA", "AppData/Local"),
                             ("TEMP", "tmp"), ("TMP", "tmp"), ("TMPDIR", "tmp")):
            folder = Path(synthetic_home) / suffix
            folder.mkdir(parents=True, exist_ok=True)
            env[name] = str(folder)
        command = [sys.executable, "-m", "unittest", "--failfast", f"{module}.{test}"]
        options = {"start_new_session": True} if os.name != "nt" else {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        inherited_pids = {int(value) for value in os.environ.get("BEAMER_ROW_ADMISSION_PIDS", "").split(",")
                          if value.isdigit()}
        result = subprocess.Popen(command, cwd=ROOT / app, env=env,
                                  stdout=sys.stdout, stderr=sys.stderr, **options)
        nice_values = None
        if sys.platform == "darwin":
            nice_values = {"runner": os.nice(0),
                           "unittest": os.getpriority(os.PRIO_PROCESS, result.pid)}
        owned_pids = {os.getpid(), result.pid, os.getppid(), *inherited_pids}
        process_record = {"runner_pid": os.getpid(), "unittest_pid": result.pid,
                          "parent_pid": os.getppid(), "owned_pids": sorted(owned_pids),
                          "started_utc": started_utc,
                          "runner_nice": None if nice_values is None else nice_values["runner"],
                          "unittest_nice": None if nice_values is None else nice_values["unittest"]}
        record_path = os.environ.get("BEAMER_ROW_PROCESS_RECORD")
        if record_path:
            Path(record_path).write_text(json.dumps(process_record, sort_keys=True) + "\n")
        print(f"ROWSOAK_PROCESS runner_pid={os.getpid()} unittest_pid={result.pid} "
              f"runner_nice={process_record['runner_nice']} "
              f"unittest_nice={process_record['unittest_nice']}", flush=True)
        while result.poll() is None:
            added = sorted(report_names() - before) if sys.platform == "darwin" else []
            unclassified = []
            pending_reports = {name: seen for name, seen in pending_reports.items() if name in added}
            for name in added:
                proof = classify_report(name, owned_pids)
                if proof is None:
                    seen = pending_reports.setdefault(name, time.monotonic())
                    if not name.endswith(".ips") or time.monotonic() - seen >= 30:
                        unclassified.append(name)
                elif proof is False:
                    unclassified.append(name)
                else:
                    pending_reports.pop(name, None)
                    allowed_reports[name] = proof
            timed_out = time.monotonic() - started > args.seconds + 180
            if unclassified or timed_out:
                print(f"ROWSOAK_ABORT reports={unclassified} timed_out={timed_out}", flush=True)
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(result.pid), "/T", "/F"], check=False)
                else:
                    os.killpg(result.pid, signal.SIGTERM)
                result.wait()
                return 125 if added else 124
            time.sleep(1)
    elapsed = time.monotonic() - started
    process_record["finished_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    record_path = os.environ.get("BEAMER_ROW_PROCESS_RECORD")
    if record_path:
        Path(record_path).write_text(json.dumps(process_record, sort_keys=True) + "\n")
    print(f"ROWSOAK_RUN platform={args.platform} exit={result.returncode} "
          f"seconds={elapsed:.2f}", flush=True)
    if result.returncode == 0:
        print("ROWSOAK_TEARDOWN complete", flush=True)
    if sys.platform == "darwin":
        added = sorted(report_names() - before)
        owned_pids = set(process_record["owned_pids"])
        for name in added:
            proof = classify_report(name, owned_pids)
            if not isinstance(proof, dict):
                print(f"ROWSOAK_DIAGNOSTIC_REPORTS_ADDED {added}", flush=True)
                return 125
            allowed_reports[name] = proof
        if allowed_reports:
            print("ROWSOAK_FOREIGN_REPORTS_CLASSIFIED " +
                  json.dumps(list(allowed_reports.values()), sort_keys=True), flush=True)
        if added and len(allowed_reports) != len(added):
            return 125
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
