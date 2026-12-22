"""Shared reporting for the native, offscreen click-to-paint regression tests."""
import json
import os
import platform
import statistics
import sys
import time
from pathlib import Path

# The 50 and 100 ms budgets hold for a quiet machine. Page switching is
# CPU bound: on the PC the switch's own CPU time matched its wall time while other test processes
# used half the machine, yet medians rose about half again and missed 50 ms.
# The census (22 runs) met both budgets in every run with other processes under 46 %, so a miss
# below that line is Beamer's, and only a busier machine's miss is skipped. Load added at most
# about half again (worst 112 ms at 60 %), so a miss beyond 1.5 times its budget fails anyway.
QUIET_OTHER_CPU = 0.45
LOAD_ALLOWANCE = 1.5


def _machine_cpu():
    """(busy, capacity) CPU seconds for the whole machine so far, or None where not read."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        idle, kernel, user = ((item.dwHighDateTime << 32 | item.dwLowDateTime) / 1e7 for item in (idle, kernel, user))
        # Kernel time includes idle time.
        return kernel + user - idle, kernel + user
    if sys.platform.startswith("linux"):
        ticks = [int(value) for value in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
        hertz = os.sysconf("SC_CLK_TCK")
        return (sum(ticks) - ticks[3] - ticks[4]) / hertz, sum(ticks) / hertz
    if sys.platform == "darwin":
        # host_statistics(HOST_CPU_LOAD_INFO): user, system, idle, nice ticks summed over every
        # CPU, at SC_CLK_TCK per second each (measured: 1193/s on the 12-CPU mini).
        import ctypes
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
        libc.mach_host_self.restype = ctypes.c_uint
        ticks, count = (ctypes.c_uint * 4)(), ctypes.c_uint(4)
        if libc.host_statistics(libc.mach_host_self(), 3, ticks, ctypes.byref(count)) != 0:
            return None
        hertz = os.sysconf("SC_CLK_TCK")
        return (ticks[0] + ticks[1] + ticks[3]) / hertz, sum(ticks) / hertz
    return None


def _other_cpu_share(before, own_before):
    after = _machine_cpu()
    if before is None or after is None or after[1] <= before[1]:
        return None
    own = sum(os.times()[:2]) - own_before
    return max(0.0, (after[0] - before[0] - own) / (after[1] - before[1]))


def start_census():
    """Opening reading for other_cpu_share."""
    return _machine_cpu(), sum(os.times()[:2])


def other_cpu_share(census):
    """Share of the machine's CPU that other processes used since start_census, or None."""
    return _other_cpu_share(*census)


def instructions():
    """Instructions this process has retired, or None where the system does not count them. The work
    done, whatever else the machine is doing."""
    if sys.platform != "darwin":
        return None
    import ctypes
    usage = (ctypes.c_uint64 * 64)()
    # rusage_info_v4: a 16-byte UUID, then 64-bit fields; ri_instructions is the thirtieth.
    if ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage(os.getpid(), 4, ctypes.byref(usage)) != 0:
        return None
    return usage[2 + 29] or None


def measure(pages, click_and_paint, idle, *, initial_page=None, startup=None):
    pages = tuple(pages)
    if initial_page is not None and initial_page not in pages:
        raise ValueError("The initial page must be part of the measured pages")
    line_path = os.environ.get("BEAMER_PAGE_SWITCH_LINES")
    finish_lines = None
    if line_path:
        from tools.page_switch_lines import start
        finish_lines = start(line_path)
    profile_path = os.environ.get("BEAMER_PAGE_SWITCH_PROFILE")
    if profile_path:
        import cProfile
        profiler = cProfile.Profile()
        profiler.enable()
    samples = {key: [] for key in pages}
    phases = {key: {} for key in pages}
    census, own_cpu = _machine_cpu(), sum(os.times()[:2])
    visits = ([initial_page] if initial_page is not None else []) + list(pages) * 20
    for key in visits:
        if len(samples[key]) == 20:
            continue
        start = time.perf_counter()
        details = click_and_paint(key) or {}
        samples[key].append((time.perf_counter() - start) * 1000)
        for name, value in details.items():
            phases[key].setdefault(name, []).append(value)
    other_cpu = _other_cpu_share(census, own_cpu)
    if profile_path:
        profiler.disable()
        profiler.dump_stats(profile_path)
    if finish_lines is not None:
        finish_lines()
    idle(1.0)
    idle_profile_path = os.environ.get("BEAMER_PAGE_SWITCH_IDLE_PROFILE")
    if idle_profile_path:
        import cProfile
        idle_profiler = cProfile.Profile()
        idle_profiler.enable()
    idle_samples = []
    for _ in range(max(1, int(os.environ.get("BEAMER_PAGE_SWITCH_IDLE_SAMPLES", "1")))):
        cpu = time.process_time()
        start = time.perf_counter()
        idle(idle_seconds())
        idle_samples.append({"wall_seconds": time.perf_counter() - start,
                             "cpu_ms": (time.process_time() - cpu) * 1000})
    if idle_profile_path:
        idle_profiler.disable()
        idle_profiler.dump_stats(idle_profile_path)
    report = {
        "host": platform.node(),
        "python": platform.python_version(),
        "width": int(os.environ.get("BEAMER_PAGE_SWITCH_WIDTH", "900")),
        "switches_per_page": 20,
        "initial_page": initial_page,
        "startup": startup or {},
        "budget_enforced": os.environ.get("BEAMER_PAGE_SWITCH_BASELINE") != "1",
        "other_cpu_share": other_cpu,
        "pages": {key: {"p50_ms": statistics.median(values), "worst_ms": max(values),
                        "samples_ms": values,
                        "phases_p50_ms": {name: statistics.median(items)
                                          for name, items in phases[key].items()},
                        "phases_samples_ms": phases[key]}
                  for key, values in samples.items()},
        "idle": {"wall_seconds": sum(item["wall_seconds"] for item in idle_samples),
                 "cpu_ms": sum(item["cpu_ms"] for item in idle_samples),
                 "settle_seconds": 1.0, "samples": idle_samples},
    }
    destination = os.environ.get("BEAMER_PAGE_SWITCH_REPORT")
    if destination:
        Path(destination).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return report


def idle_seconds():
    return float(os.environ.get("BEAMER_PAGE_SWITCH_IDLE_SECONDS", "2"))


def assert_budget(test, report, *, median_pages=()):
    if os.environ.get("BEAMER_PAGE_SWITCH_BASELINE") == "1":
        return
    misses = [f"{key} worst {result['worst_ms']:.0f} ms" for key, result in report["pages"].items()
              if result["worst_ms"] >= 100]
    misses += [f"{key} median {result['p50_ms']:.0f} ms" for key, result in report["pages"].items()
               if key in median_pages and result["p50_ms"] >= 50]
    other = report.get("other_cpu_share")
    # Contention only adds time, so a busy machine's pass stands; its miss measured the other
    # processes, not Beamer, and is reported with the figures instead of failing.
    within_load = all(result["worst_ms"] < 100 * LOAD_ALLOWANCE
                      and (key not in median_pages or result["p50_ms"] < 50 * LOAD_ALLOWANCE)
                      for key, result in report["pages"].items())
    if misses and within_load and other is not None and other > QUIET_OTHER_CPU:
        test.skipTest(f"other processes used {other:.0%} of this machine's CPU while pages switched "
                      f"(quiet is at most {QUIET_OTHER_CPU:.0%}), so these misses are not a measurement: "
                      + ", ".join(misses))
    for key, result in report["pages"].items():
        with test.subTest(page=key):
            test.assertLess(result["worst_ms"], 100, f"{key}: click to full offscreen paint")
            if key in median_pages:
                test.assertLess(result["p50_ms"], 50, f"{key}: median click to full offscreen paint")
