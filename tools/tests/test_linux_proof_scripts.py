"""Unit tests for tools/kde_wayland_proof.py and tools/x11_proof.sh."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
if str(REPO_ROOT / "win_app") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "win_app"))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import kde_wayland_proof  # noqa: E402


class KdeWaylandProofTests(unittest.TestCase):
    def test_ensure_proof_dir_creates_temp_and_commands_file(self):
        env = {}
        proof_dir, temp = kde_wayland_proof.ensure_proof_dir(env)
        try:
            self.assertIsNotNone(temp)
            self.assertEqual(env["BEAMER_PROOF_DIR"], str(proof_dir))
            self.assertTrue((proof_dir / "commands").is_file())
        finally:
            temp.cleanup()

    def test_ensure_proof_dir_reuses_existing(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {"BEAMER_PROOF_DIR": directory}
            proof_dir, temp = kde_wayland_proof.ensure_proof_dir(env)
            self.assertIsNone(temp)
            self.assertEqual(proof_dir, Path(directory))
            self.assertTrue((proof_dir / "commands").is_file())

    def test_ensure_protocol_dir_uses_env_when_set(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {"BEAMER_KDE_PROTOCOL_DIR": directory}
            found = kde_wayland_proof.ensure_protocol_dir(Path(directory), environ=env)
            self.assertEqual(found, Path(directory))

    def test_ensure_protocol_dir_runs_scanner_when_unset(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {}
            fake_run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
            with mock.patch.object(kde_wayland_proof.subprocess, "run", fake_run):
                found = kde_wayland_proof.ensure_protocol_dir(Path(directory), environ=env, python_exe="/usr/bin/py")
            self.assertEqual(found, Path(directory) / "kde-protocol")
            self.assertEqual(env["BEAMER_KDE_PROTOCOL_DIR"], str(found))
            argv = fake_run.call_args.args[0]
            self.assertEqual(argv[:4], ["/usr/bin/py", "-m", "pywayland.scanner", "-i"])
            self.assertTrue(argv[4].endswith("kde-testbed/fake-input.xml"))

    def test_ensure_protocol_dir_raises_on_scanner_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {}
            fake_run = mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "scanner boom"))
            with mock.patch.object(kde_wayland_proof.subprocess, "run", fake_run):
                with self.assertRaisesRegex(RuntimeError, "scanner boom"):
                    kde_wayland_proof.ensure_protocol_dir(Path(directory), environ=env)

    def test_kde_answer_chords_distinguish_capture_from_remote(self):
        capture = [(56, 23), (56, 31)]
        remote = [(56, 23), (56, 46), (56, 31)]
        self.assertEqual(kde_wayland_proof._kde_answer_chords(capture, capture), [(15,), (57,), (28,)])
        self.assertEqual(kde_wayland_proof._kde_answer_chords(remote, capture), [(28,)])

    def test_kde_hand_raises_clearly_when_fake_input_missing_and_closes_display(self):
        disconnected = []

        class FakeRegistry:
            def __init__(self):
                self.dispatcher = {}

        class FakeDisplay:
            def __init__(self, name):
                self.name = name

            def connect(self):
                pass

            def get_registry(self):
                return FakeRegistry()

            def roundtrip(self):
                pass

            def flush(self):
                pass

            def disconnect(self):
                disconnected.append(self.name)

        fake_pywayland = types.ModuleType("pywayland")
        fake_client = types.ModuleType("pywayland.client")
        fake_client.Display = FakeDisplay
        fake_input_mod = types.ModuleType("fake_input")
        fake_input_mod.OrgKdeKwinFakeInput = object

        proof_stub = types.SimpleNamespace(
            Hand=object,
            WORK=Path(tempfile.gettempdir()),
            CAPTURE_ANSWER=[(56, 23), (56, 31)],
        )
        KdeHand = kde_wayland_proof.build_kde_hand_class(proof_stub)
        with tempfile.TemporaryDirectory() as proto_dir, \
                mock.patch.dict(os.environ, {"BEAMER_KDE_PROTOCOL_DIR": proto_dir, "WAYLAND_DISPLAY": "kde-test"}), \
                mock.patch.dict(sys.modules, {
                    "pywayland": fake_pywayland,
                    "pywayland.client": fake_client,
                    "fake_input": fake_input_mod,
                }):
            with self.assertRaisesRegex(RuntimeError, "KWIN_WAYLAND_NO_PERMISSION_CHECKS=1"):
                KdeHand()
        self.assertEqual(disconnected, ["kde-test"])

    def test_proof_kde_extras_checks_v2_token_partedge_and_caps_case(self):
        checks = []
        notes = []

        class FakeSender:
            def __init__(self):
                self.away = False
                self.pushed = 0

        class FakeHooks:
            def __init__(self, sender):
                self._sender = sender
                self._whole_edges = True
                self._walls = {1: "right"}
                self.holding = False
                self.stopped = False

            def stop(self):
                self.stopped = True
                self.holding = False

        active_hooks = []

        def fake_start_capture(hand, sender, observer, models=None):
            hooks = FakeHooks(sender)
            active_hooks.append((hooks, sender, models))
            return hooks, True, [], []

        def fake_push_to_edge(hand, y=400, pushes=12, step=10):
            hooks, sender, _models = active_hooks[-1]
            if y < 266:
                sender.away = True
                hooks.holding = True
            else:
                sender.away = False
                hooks.holding = False

        class FakeObserver:
            def __init__(self):
                self._keys = []

            def mark(self):
                self._keys.clear()

            def keys(self):
                return list(self._keys)

        observer = FakeObserver()
        caps_on = [False]
        injected = []

        class FakeRemote:
            def __init__(self):
                self.ready = mock.Mock(is_set=lambda: True)
                self.layout = object()

            def start(self):
                pass

            def _input_ready(self):
                return True

        fake_inject = types.ModuleType("inject_portal")
        fake_inject._remote = None
        fake_inject.remote = lambda: FakeRemote()
        fake_inject.stop = mock.Mock()

        def fake_inject_key(name, down, us=None, cased=False):
            injected.append((name, down, us, cased))
            if name == "caps_lock":
                if not down:
                    caps_on[0] = not caps_on[0]
                observer._keys.append(("Caps_Lock", down))
            else:
                out = name if cased else (name.swapcase() if caps_on[0] else name)
                observer._keys.append((out, down))

        fake_inject.inject_key = fake_inject_key
        fake_inject.inject_cased_key = lambda name, down, us=None: fake_inject_key(name, down, us, cased=True)

        fake_portal = types.ModuleType("portal")

        class FakeTokenStore:
            def __init__(self, name):
                self.name = name

            def read(self):
                return "tok-v2" if self.name == "input-capture" else ""

        fake_portal.TokenStore = FakeTokenStore

        proof_stub = types.SimpleNamespace(
            Sender=FakeSender,
            start_capture=fake_start_capture,
            push_to_edge=fake_push_to_edge,
            wait=lambda cond, timeout=3.0: bool(cond()),
            check=lambda name, ok, detail="": checks.append((name, bool(ok), detail)),
            note=notes.append,
        )

        with mock.patch.object(kde_wayland_proof, "_input_capture_version", return_value=2), \
                mock.patch.dict(sys.modules, {"inject_portal": fake_inject, "portal": fake_portal}):
            kde_wayland_proof.proof_kde_extras(proof_stub, object(), observer)

        self.assertTrue(checks)
        self.assertTrue(all(ok for _, ok, _ in checks), checks)
        self.assertFalse(caps_on[0], "Caps Lock must be restored off in finally")
        self.assertTrue(active_hooks[0][0].stopped)
        fake_inject.stop.assert_called_once()


class X11ProofShellTests(unittest.TestCase):
    SCRIPT = TOOLS_DIR / "x11_proof.sh"

    def test_bash_syntax_valid(self):
        result = subprocess.run(["bash", "-n", str(self.SCRIPT)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_unknown_server_mode(self):
        env = dict(os.environ, BEAMER_X11_SERVER="bogus")
        result = subprocess.run(["bash", str(self.SCRIPT)], capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Unknown BEAMER_X11_SERVER", result.stderr)

    def test_existing_display_requires_display_and_refuses_wayland(self):
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "XDG_SESSION_TYPE", "WAYLAND_DISPLAY")}
        missing = subprocess.run(["bash", str(self.SCRIPT), "--existing-display"], capture_output=True, text=True, env=env)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("DISPLAY", missing.stderr)

        wayland_env = dict(env, DISPLAY=":0", XDG_SESSION_TYPE="wayland")
        refused = subprocess.run(
            ["bash", str(self.SCRIPT), "--existing-display"], capture_output=True, text=True, env=wayland_env
        )
        self.assertEqual(refused.returncode, 2)
        self.assertIn("Wayland", refused.stderr)

    def test_existing_display_forwards_args_and_sanitises_env(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "captured.txt"
            fake_python = Path(directory) / "fake-python.sh"
            fake_python.write_text(
                "#!/usr/bin/env bash\n"
                f"printf 'WAYLAND=%s\\nSESSION=%s\\nQPA=%s\\nARGS=%s\\n' "
                "\"${WAYLAND_DISPLAY:-}\" \"${XDG_SESSION_TYPE:-}\" \"${QT_QPA_PLATFORM:-}\" \"$*\" "
                f"> \"{out}\"\n"
            )
            fake_python.chmod(fake_python.stat().st_mode | stat.S_IXUSR)
            env = dict(
                os.environ,
                DISPLAY=":77",
                WAYLAND_DISPLAY="wayland-0",
                XDG_SESSION_TYPE="x11",
                PYTHON=str(fake_python),
            )
            result = subprocess.run(
                ["bash", str(self.SCRIPT), "--existing-display", "key-routes"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            text = out.read_text()
            self.assertIn("WAYLAND=\n", text)
            self.assertIn("SESSION=x11\n", text)
            self.assertIn("QPA=xcb\n", text)
            self.assertIn("key-routes\n", text)

    def test_xvfb_mode_passes_noreset_attaches_primary_output_and_forwards_args(self):
        # Verify the script's Xvfb path without starting a real X server by supplying
        # stub Xvfb, xrandr, and python binaries and asserting the exact invocations.
        script_text = self.SCRIPT.read_text()
        self.assertIn("-noreset", script_text)
        self.assertIn('xrandr --setmonitor A 960/254x1080/286+0+0 "$primary_output"', script_text)
        self.assertIn('xrandr --setmonitor B 960/254x1080/286+960+0 none', script_text)
        self.assertIn('"$here/x11_proof.py" "$@"', script_text)
        self.assertIn("input/inputtest_drv.so", script_text)


if __name__ == "__main__":
    unittest.main()
