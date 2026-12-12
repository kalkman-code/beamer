"""Unattended Linux checks with isolated source, HOME, displays and owned children."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time
import uuid

from linux_proof_process import OwnedProcess, finish


ROOT = Path(__file__).resolve().parents[1]


def run(command, *, env, cwd, log, timeout=300):
    with log.open("w") as stream:
        child = OwnedProcess(command, env=env, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT)
        try:
            return child.wait(timeout=timeout)
        finally:
            finish(child)


def unit_checks(source, output, env, python):
    patterns = {"core/tests": ("test_linux*.py", "test_ghlinux*.py", "test_libei*.py",
                               "test_flatpak_libei_path.py", "test_wayland_scroll_wire.py", "test_audio_linux.py",
                               "test_x11_beam_reconfigure.py"),
                "win_app/tests": ("test_*x11*.py", "test_*wayland*.py", "test_*portal*.py",
                                  "test_libei.py", "test_linux*.py"),
                "tools/tests": ("test_linux*.py",)}
    rows = []
    for directory, globs in patterns.items():
        for path in sorted({path for pattern in globs for path in (source / directory).glob(pattern)}):
            name = path.relative_to(source).as_posix().removesuffix(".py").replace("/", ".")
            home = output / "homes" / name
            home.mkdir(parents=True)
            (home / "tmp").mkdir()
            (home / "runtime").mkdir(mode=0o700)
            local = dict(env, HOME=str(home), XDG_CONFIG_HOME=str(home / "config"),
                         XDG_STATE_HOME=str(home / "state"), XDG_DATA_HOME=str(home / "data"),
                         XDG_CACHE_HOME=str(home / "cache"), XDG_RUNTIME_DIR=str(home / "runtime"),
                         TMPDIR=str(home / "tmp"),
                         PYTHONPATH=os.pathsep.join(str(source / part) for part in ("win_app", "win_app/tests", ".")))
            log = output / (name + ".log")
            report = output / (name + ".json")
            code = run([python, "-B", str(source / "tools/linux_unittest.py"), name, "--result", str(report)],
                       env=local, cwd=source, log=log)
            measured = json.loads(report.read_text()) if report.exists() else {"executed": 0, "skipped": []}
            rows.append({"module": name, "exit": code, "log": str(log), **measured})
            print(json.dumps(rows[-1]), flush=True)
    return rows


def desktop_check(source, output, env, python, mode, layout):
    env = dict(env)
    if mode == "x11":
        number = next(number for number in range(90, 121)
                      if not Path(f"/tmp/.X11-unix/X{number}").exists()
                      and not Path(f"/tmp/.X{number}-lock").exists())
        argv = ["Xvfb", f":{number}", "-screen", "0", "1920x1080x24", "-nolisten", "tcp", "-noreset"]
        env.update(DISPLAY=f":{number}", XDG_SESSION_TYPE="x11", LINUXLEAK_ISOLATED="1",
                   BEAMER_TEST_XVFB="1", QT_QPA_PLATFORM="xcb")
        marker = Path(f"/tmp/.X11-unix/X{number}")
    else:
        runtime = Path(env["XDG_RUNTIME_DIR"])
        socket = "w"  # The runtime folder is already unique to this run.
        if len(os.fsencode(runtime / socket)) >= 108:
            raise RuntimeError("Private Wayland socket path exceeds the Linux Unix-socket limit")
        env.update(XDG_RUNTIME_DIR=str(runtime), WAYLAND_DISPLAY=socket,
                   XDG_SESSION_TYPE="wayland", XDG_CURRENT_DESKTOP="GNOME", XDG_SESSION_DESKTOP="gnome",
                   BEAMER_PROOF_DIR=str(output), SYSTEM_PYTHON="/usr/bin/python3", QT_QPA_PLATFORM="wayland")
        argv = ["gnome-shell", "--headless", "--wayland", "--no-x11", "--wayland-display", socket,
                "--virtual-monitor", "1280x800"]
        if layout != "single":
            argv += ["--virtual-monitor", "1280x800"]
        if mode == "kde":
            env.update(XDG_CURRENT_DESKTOP="KDE", XDG_SESSION_DESKTOP="KDE", KDE_FULL_SESSION="true",
                       KWIN_WAYLAND_NO_PERMISSION_CHECKS="1", QT_QPA_PLATFORM="wayland")
            argv = ["kwin_wayland", "--virtual", "--socket", socket, "--width", "1280", "--height", "800",
                    "--output-count", "1"]
        env["BEAMER_MONITOR_LAYOUT"] = layout
        marker = runtime / socket
    with ExitStack() as streams:
        children = []
        try:
            if mode != "x11":
                run(["dbus-update-activation-environment", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE",
                     "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"],
                    env=env, cwd=source, log=output / "dbus-environment.log")
                if mode == "gnome":
                    version_log = output / "gnome-version.log"
                    if run(["gnome-shell", "--version"], env=env, cwd=source, log=version_log):
                        raise RuntimeError("Could not identify the private GNOME version")
                    version = version_log.read_text().strip().split()[-1]
                    # A fresh HOME otherwise opens Fedora's modal first-run tour over consent.
                    if run(["gsettings", "set", "org.gnome.shell", "welcome-dialog-last-shown-version", version],
                           env=env, cwd=source, log=output / "welcome-dialog.log"):
                        raise RuntimeError("Could not suppress the private GNOME welcome dialog")
                    # Hand.to() homes at (0, 0); a hot corner otherwise opens Overview mid-consent.
                    if run(["gsettings", "set", "org.gnome.desktop.interface", "enable-hot-corners", "false"],
                           env=env, cwd=source, log=output / "hot-corners.log"):
                        raise RuntimeError("Could not suppress the private GNOME hot corner")
                pipewire_log = streams.enter_context((output / "pipewire.log").open("w"))
                children.append(OwnedProcess(["pipewire"], env=env, stdout=pipewire_log, stderr=subprocess.STDOUT))
            log = streams.enter_context((output / "compositor.log").open("w"))
            compositor = OwnedProcess(argv, env=env, stdout=log, stderr=subprocess.STDOUT)
            children.append(compositor)
            deadline = time.monotonic() + 30
            while not marker.exists() and compositor.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if not marker.exists():
                raise RuntimeError("Isolated compositor did not become ready")
            if mode == "x11":
                run(["xrandr", "--setmonitor", "A", "960/254x1080/286+0+0", "screen"],
                    env=env, cwd=source, log=output / "monitor-a.log")
                run(["xrandr", "--setmonitor", "B", "960/254x1080/286+960+0", "none"],
                    env=env, cwd=source, log=output / "monitor-b.log")
                command = [python, "-B", str(source / "tools/x11_proof.py")]
            else:
                if mode == "gnome":
                    ready_by = time.monotonic() + 30
                    while time.monotonic() < ready_by and compositor.poll() is None:
                        run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                             "--object-path", "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.NameHasOwner",
                             "org.gnome.Mutter.RemoteDesktop"], env=env, cwd=source,
                            log=output / "dbus-ready.log", timeout=5)
                        if "true" in (output / "dbus-ready.log").read_text():
                            break
                        time.sleep(0.2)
                    else:
                        run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                             "--object-path", "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames"],
                            env=env, cwd=source, log=output / "dbus-names.log")
                        raise RuntimeError("Headless GNOME did not export its RemoteDesktop test interface")
                if layout != "single":
                    run(["/usr/bin/python3", str(source / "tools/wayland_monitor_layout.py"), layout],
                        env=env, cwd=source, log=output / "layout.log")
                if mode == "kde":
                    protocol_dir = output / "protocol"
                    protocol_dir.mkdir()
                    generated = run([python, "-m", "pywayland.scanner", "-i",
                        str(source / "tools/kde-testbed/fake-input.xml"), "-o", str(protocol_dir)],
                        env=env, cwd=source, log=output / "protocol.log")
                    if generated:
                        raise RuntimeError("KDE fixture protocol generation failed")
                    env["BEAMER_KDE_PROTOCOL_DIR"] = str(protocol_dir)
                command = [python, "-B", str(source / ("tools/kde_wayland_proof.py" if mode == "kde"
                                                      else "tools/wayland_proof.py"))]
            code = run(command, env=env, cwd=source, log=output / "proof.log", timeout=600)
            if mode != "x11":
                unmatched = any("Could not match display" in (output / name).read_text()
                                for name in ("proof.log", "compositor.log"))
                if unmatched:
                    code = code or 1
            extra = []
            if mode == "x11":
                for name in ("test_beam_capture_x11_live", "test_linux_resource_lifetime",
                             "test_pinned_portal_x11", "test_clipboard_x11_selection"):
                    report = output / (name + ".json")
                    status = run([python, "-B", str(source / "tools/linux_unittest.py"), "tests." + name,
                                  "--result", str(report)],
                                 env=env, cwd=source / "win_app", log=output / (name + ".log"))
                    measured = json.loads(report.read_text()) if report.exists() else {"executed": 0, "skipped": []}
                    extra.append({"module": name, "exit": status, **measured})
            return [{"mode": mode, "layout": layout, "exit": code,
                     **({"displayMatch": not unmatched} if mode != "x11" else {})}, *extra]
        finally:
            for child in reversed(children):
                finish(child)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("unit", "x11", "gnome", "kde"), required=True)
    parser.add_argument("--layout", choices=("single", "side-by-side", "stacked"), default="single")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--inner", action="store_true")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("Linux native checks run on Linux")
    if args.mode in ("gnome", "kde") and not args.inner:
        bus_home = args.output.absolute().parent / (args.output.name + "-bus-home")
        bus_home.mkdir(parents=True, mode=0o700, exist_ok=False)
        (bus_home / "runtime").mkdir(mode=0o700)
        (bus_home / "tmp").mkdir()
        env = dict(os.environ, HOME=str(bus_home), XDG_CONFIG_HOME=str(bus_home / "config"),
                   XDG_DATA_HOME=str(bus_home / "data"), XDG_STATE_HOME=str(bus_home / "state"),
                   XDG_CACHE_HOME=str(bus_home / "cache"), XDG_RUNTIME_DIR=str(bus_home / "runtime"),
                   TMPDIR=str(bus_home / "tmp"))
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "PYTHONHOME", "PYTHONSTARTUP"):
            env.pop(key, None)
        return subprocess.call(["dbus-run-session", "--", sys.executable, "-B", __file__,
                                *sys.argv[1:], "--inner"], env=env)
    output = args.output.absolute()
    output.mkdir(parents=True, exist_ok=False)
    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    archive = output / "source.tar"
    with archive.open("wb") as stream:
        subprocess.run(["git", "-C", str(ROOT), "archive", sha, "core", "beamerd", "win_app", "tools",
                        "packaging", "flatpak", "native", "locales", "VERSION", "LICENSE", "Beamer.svg",
                        "THIRD-PARTY-NOTICES.md", "uk.co.kalkman.beamer.json"], stdout=stream, check=True)
    source = output / "source"
    with tarfile.open(archive) as bundle:
        bundle.extractall(source, filter="data")
    archive.unlink()
    home = output / "home"
    home.mkdir()
    (home / "runtime").mkdir(mode=0o700)
    (home / "tmp").mkdir()
    applications = home / "data/applications"
    applications.mkdir(parents=True)
    (applications / "uk.co.kalkman.BeamerProof.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Beamer isolated proof\n"
        f"Exec={args.python} {source / 'tools/wayland_proof.py'}\nNoDisplay=true\n")
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / "config"),
               XDG_STATE_HOME=str(home / "state"), XDG_DATA_HOME=str(home / "data"),
               XDG_CACHE_HOME=str(home / "cache"), XDG_RUNTIME_DIR=str(home / "runtime"),
               TMPDIR=str(home / "tmp"),
               QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1",
               BEAMER_LINUX_PROOF_SCOPE=uuid.uuid4().hex,
               BEAMER_LINUX_PROOF_REGISTRY=str(output / "owned-processes.jsonl"),
               PYTHONPATH=os.pathsep.join((str(source / "win_app"), str(source / "win_app/tests"), str(source))))
    for key in ("DISPLAY", "WAYLAND_DISPLAY", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(key, None)
    if args.mode in ("unit", "x11"):
        env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    rows, errors = [], []
    try:
        rows = (unit_checks(source, output, env, args.python) if args.mode == "unit" else
                desktop_check(source, output, env, args.python, args.mode, args.layout))
    except Exception as error:
        errors.append(str(error))
    incomplete = [row["module"] for row in rows if row.get("skipped")]
    result = {"sourceSHA": sha, "mode": args.mode, "layout": args.layout, "checks": rows, "errors": errors,
              "incomplete": incomplete,
              "passed": bool(rows) and not errors and not incomplete and all(row["exit"] == 0 for row in rows)}
    (output / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"passed": result["passed"], "sourceSHA": sha, "mode": args.mode,
                      "checks": len(rows), "failed": [row for row in rows if row["exit"]],
                      "errors": errors, "summary": str(output / "summary.json")}), flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
