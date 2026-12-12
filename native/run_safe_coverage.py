"""Measure audited GUI-free native tests, without building or launching Beamer."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/COVERAGE-02-11-2026/runtime/native" / sys.argv[1]
OUT.mkdir(parents=True, exist_ok=False)
sources = [*ROOT.glob("native/**/*.mm"), *ROOT.glob("native/**/*.m"), *ROOT.glob("native/**/*.hpp"),
           *ROOT.glob("native/**/*.h"), *ROOT.glob("native/**/*.cpp"), ROOT / "tools/pipwin/test_capture_policy.cpp"]
(OUT / "source-sha256.json").write_text(json.dumps({str(path.relative_to(ROOT)):
    hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(sources)}, indent=2) + "\n")
DIAGNOSTICS = Path.home() / "Library/Logs/DiagnosticReports"
before = set(DIAGNOSTICS.glob("*.ips"))
processes = []


def run(command, **kwargs):
    process = subprocess.Popen(command, cwd=ROOT, start_new_session=True, **kwargs)
    record = {"pid": process.pid, "command": command}
    processes.append(record)
    try:
        status = process.wait(timeout=180)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        record["exit_code"] = "timeout"
        raise
    record["exit_code"] = status
    if status:
        raise RuntimeError(f"{command[0]} exited {status}")


common = ["xcrun", "clang++", "-std=c++17", "-O0", "-g",
          "-fprofile-instr-generate", "-fcoverage-mapping"]
objc = ["-fobjc-arc", "-fblocks", "-framework", "Foundation", "-framework", "CoreGraphics"]
jobs = {
    "viewport": (["native/headless_viewer_mac/test_safe_viewport.cpp"], []),
    "annexb": (["native/headless_viewer_mac/tests/test_annexb_parser.cpp"], []),
    "capture-policy": (["tools/pipwin/test_capture_policy.cpp"], []),
    "spike-config": (["native/headless_mac/test_spike_config.mm", "native/headless_mac/display_provider.mm",
                      "native/headless_mac/mode_measurement.mm"], objc),
    "display-provider": (["native/headless_mac/test_display_provider.mm", "native/headless_mac/display_provider.mm",
                          "native/headless_mac/mode_measurement.mm"], objc),
    "capture-config": (["native/headless_mac/test_source_capture_config.mm",
                        "native/headless_mac/source_capture_config.mm"], objc + ["-framework", "ScreenCaptureKit",
                        "-framework", "CoreMedia", "-framework", "CoreVideo"]),
    "ipc-probe": ([], []),
    "source-encode": (["native/headless_mac/display_provider.mm", "native/headless_mac/mode_measurement.mm",
                       "native/headless_mac/source_capture_config.mm", "native/headless_mac/headless_source.mm",
                       "native/headless_mac/test_source_encode.mm"], objc + ["-DBH_HEADLESS_TEST_SUPPORT",
                       "-framework", "ScreenCaptureKit", "-framework", "VideoToolbox", "-framework",
                       "CoreMedia", "-framework", "CoreVideo"]),
    "texture-orientation": (["native/headless_viewer_mac/test_texture_orientation.mm"],
                            objc + ["-framework", "Metal"]),
}
try:
    for name, (sources, flags) in jobs.items():
        if len(sys.argv) > 2 and name not in sys.argv[2:]:
            continue
        binary = OUT / name
        environment = dict(os.environ, LLVM_PROFILE_FILE=str(OUT / f"{name}-%p.profraw"))
        if name == "ipc-probe":
            environment["BEAMER_NATIVE_COVERAGE_DIR"] = str(OUT)
            run([sys.executable, "-B", "native/beamto_mac/tests/test_ipc.py"], env=environment)
        else:
            run(common + flags + sources + ["-o", str(binary)])
            environment["BEAMER_HEADLESS_FIXTURE_DIR"] = str(OUT)
            arguments = [str(ROOT / "native/headless_viewer_mac/headless_viewer.mm")] if name == "texture-orientation" else []
            run([str(binary), *arguments], env=environment)
        profile = OUT / f"{name}.profdata"
        run(["xcrun", "llvm-profdata", "merge", "-sparse", *map(str, OUT.glob(f"{name}-*.profraw")),
             "-o", str(profile)])
        for action, suffix in (("report", "txt"), ("export", "json")):
            with (OUT / f"{name}.{suffix}").open("w") as output:
                run(["xcrun", "llvm-cov", action, str(binary), f"-instr-profile={profile}"], stdout=output)
        print(f"PASS {name}", flush=True)
finally:
    (OUT / "processes.json").write_text(json.dumps(processes, indent=2) + "\n")
    reports = []
    owned = {entry["pid"] for entry in processes}
    for path in sorted(set(DIAGNOSTICS.glob("*.ips")) - before):
        try:
            header, body = path.read_text().split("\n", 1)
            detail = json.loads(body)
            pid = detail.get("pid")
            reports.append({"name": path.name, "pid": pid,
                            "owned": pid in owned or detail.get("parentPid") in owned})
        except (ValueError, OSError):
            reports.append({"name": path.name, "pid": None, "owned": "unknown"})
    (OUT / "diagnostics.json").write_text(json.dumps(reports, indent=2) + "\n")
