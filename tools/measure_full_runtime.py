"""Measure the whole Linux Qt app, not a settings fixture: launch it with a synthetic HOME, sample
CPU and resident memory of its whole process family from /proc, and hold it to a budget.

Linux only (guests and disposable machines). It starts its own Beamer and stops only that process
group; it never reads or changes a real Beamer's settings. Example, in a Lima guest:

    QT_QPA_PLATFORM=offscreen python tools/measure_full_runtime.py --mode both --seconds 600 \
        --budget tools/full_runtime_budgets.json --output /tmp/full.json
"""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

TICK = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")


def family(root):
    """The root and every live descendant, read from /proc."""
    parents = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            parents.setdefault(int(fields[1]), []).append(int(entry.name))
    found, queue = [], [root]
    while queue:
        pid = queue.pop()
        found.append(pid)
        queue.extend(parents.get(pid, ()))
    return found


def reading(root):
    ticks = rss = 0
    pids = family(root)
    for pid in pids:
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            # utime, stime, and cutime/cstime: CPU of children this process has already reaped,
            # so a worker that exits mid-run keeps counting.
            ticks += sum(int(value) for value in fields[11:15])
            rss += int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * PAGE
        except OSError:
            continue
    return ticks, rss, len(pids)


def group_alive(group):
    try:
        os.killpg(group, 0)
        return True
    except ProcessLookupError:
        return False


def stop_group(process):
    """Stops the session this tool started, members that outlive the leader included."""
    group = process.pid
    if group_alive(group):
        os.killpg(group, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (process.poll() is None or group_alive(group)):
        time.sleep(0.2)
    if group_alive(group):
        os.killpg(group, signal.SIGKILL)
    process.wait()


def measure(root, mode, seconds, sample_seconds, warmup):
    home = Path(tempfile.mkdtemp(prefix=f"beamer-full-{mode}-"))
    config = home / ".config" / "Beamer" / "settings.json"
    config.parent.mkdir(parents=True)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_DATA_HOME=str(home / ".local/share"), XDG_RUNTIME_DIR=str(home / "run"),
               PYTHONDONTWRITEBYTECODE="1")
    (home / "run").mkdir(mode=0o700)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    command = [sys.executable, str(root / "win_app" / "kvm_bridge_win.py"), "--config", str(config)]
    if mode == "hidden":
        command.append("--hidden")
    log = open(home / "beamer.log", "wb")
    process = subprocess.Popen(command, cwd=root / "win_app", env=env, stdout=log, stderr=subprocess.STDOUT,
                               start_new_session=True)
    try:
        time.sleep(warmup)
        if process.poll() is not None:
            raise RuntimeError(f"Beamer exited during warm-up with {process.returncode}; log {home / 'beamer.log'}")
        start_ticks, start_rss, _count = reading(process.pid)
        started = time.monotonic()
        samples = [(0.0, start_ticks, start_rss)]
        processes = 1
        while time.monotonic() - started < seconds:
            time.sleep(sample_seconds)
            if process.poll() is not None:
                raise RuntimeError(f"Beamer exited after {time.monotonic() - started:.0f} s with {process.returncode}")
            ticks, rss, count = reading(process.pid)
            processes = max(processes, count)
            samples.append((time.monotonic() - started, ticks, rss))
    finally:
        stop_group(process)
        log.close()
    elapsed = samples[-1][0]
    cpu = (samples[-1][1] - start_ticks) / TICK / elapsed * 100
    rss_values = [rss for _t, _ticks, rss in samples]
    # Growth compares the last minute with the first, so one allocation spike is not a leak.
    window = max(1, int(60 / sample_seconds))
    growth = min(rss_values[-window:]) - min(rss_values[:window])
    return {"mode": mode, "seconds": round(elapsed, 3), "cpu_one_core_percent": round(cpu, 5),
            "rss_max_bytes": max(rss_values), "rss_growth_bytes": growth, "max_processes": processes,
            "log": str(home / "beamer.log"), "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--mode", choices=("hidden", "shown", "both"), default="both")
    parser.add_argument("--seconds", type=float, default=600)
    parser.add_argument("--sample-seconds", type=float, default=5)
    # The whole app loads about 12 MiB once within ~150 s of launch, then stays flat.
    # Measure growth after that.
    parser.add_argument("--warmup-seconds", type=float, default=180)
    parser.add_argument("--budget", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    if not sys.platform.startswith("linux"):
        raise SystemExit("Linux only: the Mac and Windows apps take real input when they start")
    modes = ("hidden", "shown") if arguments.mode == "both" else (arguments.mode,)
    results = [measure(arguments.root, mode, arguments.seconds, arguments.sample_seconds,
                       arguments.warmup_seconds) for mode in modes]
    failures = []
    if arguments.budget:
        budget = json.loads(arguments.budget.read_text())["linux/qt"]
        for result in results:
            if result["seconds"] < budget["min_seconds"]:
                failures.append(f"{result['mode']}: ran {result['seconds']} s")
            for key in ("cpu_one_core_percent", "rss_max_bytes", "rss_growth_bytes"):
                if result[key] > budget[key]:
                    failures.append(f"{result['mode']}: {key} {result[key]} > {budget[key]}")
    arguments.output.write_text(json.dumps({"results": results, "failures": failures}, indent=1) + "\n")
    for result in results:
        print(f"{result['mode']}: {result['seconds']:.0f} s, CPU {result['cpu_one_core_percent']:.4f}% of one core, "
              f"RSS max {result['rss_max_bytes'] / 2**20:.1f} MiB, growth {result['rss_growth_bytes'] / 2**20:.2f} MiB, "
              f"{result['max_processes']} processes")
    for failure in failures:
        print("OVER BUDGET", failure)
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
