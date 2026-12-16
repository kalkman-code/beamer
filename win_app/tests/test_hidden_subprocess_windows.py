"""Every child process Beamer starts on Windows starts without a window of its own.

A console program started from a GUI app without CREATE_NO_WINDOW opens a console that flashes on
the desktop. This test reads the
source rather than running it, so a new subprocess call fails here, on any platform, until it
passes creationflags (core.windows_tools.run does) or is listed below as unable to run on Windows.
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = sorted([*ROOT.joinpath("win_app").glob("*.py"), *ROOT.joinpath("core").glob("*.py")])
STARTERS = {"Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}

# (file, function): why the call cannot open a window on Windows.
NOT_ON_WINDOWS = {
    ("core/audio_linux.py", "_window_apps"): "Linux xprop",
    ("core/audio_linux.py", "query"): "Linux xprop",
    ("core/audio_linux.py", "_raw_options"): "Linux PipeWire pw-record",
    ("core/audio_linux.py", "_document"): "Linux pw-dump",
    ("core/audio_linux.py", "_start"): "Linux PipeWire",
    ("core/audio_linux.py", "playback_mic"): "Linux PipeWire pw-play and pw-dump",
    ("core/audio_macos.py", "child_identity"): "macOS /bin/ps",
    ("core/audio_macos.py", "__init__"): "macOS audio helper",
    ("core/audio_macos.py", "enumerate_sources"): "macOS audio helper",
    ("core/audio_macos.py", "_preflight"): "macOS audio helper",
    ("core/audio_macos.py", "_run"): "macOS audio helper for built-in speaker mute",
    ("core/audio_native_sender.py", "run"): "passes file descriptors (pass_fds), which Windows refuses",
    ("core/server_actions.py", "_execute"): "POSIX server actions (cwd '/', start_new_session)",
    ("core/update_download.py", "__init__"): "macOS /usr/bin/curl",
    ("win_app/effect_overlay.py", "system_reduced_motion"): "Linux desktop settings readers",
    ("win_app/portal_capture_qt.py", "_linux_safe"): "Linux loginctl",
    ("win_app/beam_native_win.py", "open_app"):
        "starts the reviewed app the user asked Beamer to open, which must appear as it normally does",
    ("win_app/beam_native_win.py", "_launch_object"):
        "opens the user's file or address in its reviewed app, which must appear as it normally does",
}


def _starts_process(func) -> bool:
    if isinstance(func, ast.Attribute) and func.attr in STARTERS:
        return isinstance(func.value, ast.Name) and func.value.id == "subprocess"
    if isinstance(func, ast.BoolOp):  # (runner or subprocess.run)(...)
        return any(_starts_process(value) for value in func.values)
    return False


def unhidden_calls():
    found = []
    for path in SOURCES:
        relative = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if not isinstance(node, ast.Call) or not _starts_process(node.func):
                    continue
                keywords = {keyword.arg for keyword in node.keywords}
                if "creationflags" in keywords or None in keywords:  # None: **options carries them
                    continue
                found.append((relative, function.name, node.lineno))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"
                    and node.func.attr in ("system", "popen")):
                found.append((relative, "os." + node.func.attr, node.lineno))
    return found


class HiddenSubprocessWindowTests(unittest.TestCase):
    def test_every_windows_child_process_starts_without_a_window(self):
        offenders = [f"{path}:{line} in {name}" for path, name, line in unhidden_calls()
                     if (path, name) not in NOT_ON_WINDOWS]
        self.assertEqual(offenders, [], "pass creationflags=CREATE_NO_WINDOW (or use core.windows_tools.run)")

    def test_exemptions_still_name_real_calls(self):
        live = {(path, name) for path, name, _line in unhidden_calls()}
        self.assertEqual(sorted(set(NOT_ON_WINDOWS) - live), [])

    def test_the_shared_runner_hides_console_and_window(self):
        source = ROOT.joinpath("core", "windows_tools.py").read_text(encoding="utf-8")
        self.assertIn('creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)', source)


if __name__ == "__main__":
    unittest.main()
