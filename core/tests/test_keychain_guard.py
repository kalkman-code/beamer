import ctypes
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import group_store
from core.tests import keychain_guard

ROOT = Path(__file__).resolve().parents[2]

CHECK = textwrap.dedent(f"""
    import sys
    from pathlib import Path
    root = Path({str(ROOT)!r})
    sys.path.append(str(root))
    from core import group_store
    guard = sys.modules.get("beamer_keychain_guard") or sys.modules.get("core.tests.keychain_guard")
    assert guard is not None and guard.installed(), "key store guard is not installed"
    assert guard.stand_in_installed(group_store), "group identity stand-in is not installed"
    seed = group_store.protected_seed("route-check", str(root / "route-check.json"))
    assert seed == guard.stand_in_seed("route-check"), "real group identity was reached"
    assert not guard.attempts(), guard.attempts()
    print("stand-in ok")
""")

SCRIPTS = (
    "mac_app/tests/trayapp_startup_probe.py", "win_app/tests/render_qtport4_audio_group.py",
    "win_app/tests/render_settings_layout.py", "win_app/tests/run_display_map.py",
    "tools/beam_live_offscreen.py", "tools/measure_colour_packs.py", "tools/measure_idle_resources.py",
    "tools/page_switch_profile.py", "tools/probe_idle_pages.py", "tools/probe_mac_entrypoint.py",
    "tools/profile_linux_memory.py", "tools/profile_mac_idle.py", "tools/render_colour_choices.py",
    "tools/startup_probe.py", "tools/startup_qt_probe.py", "tools/wide_window_matrix.py",
    "tools/run_installed_mac.py", "tools/settings_review_mac.py", "tools/profile_mac_memory.py",
)
APP_IMPORT = re.compile(r"^\s*(from|import) (core|kvm_bridge_app|pages|pages_win|win_app|mac_app|tools\.)\b")
GUARD_IMPORT = re.compile(r"^(import keychain_guard|from tools import keychain_guard|from core\.tests import keychain_guard)\b")


class FakeLibrary(ctypes.CDLL):
    def __init__(self, name, result=0):
        self._name = name
        self.native = Mock(return_value=result)
        self._FuncPtr = Mock(return_value=self.native)


class StandInTests(unittest.TestCase):
    def tearDown(self):
        keychain_guard.attempts().clear()

    def test_every_platform_seed_is_the_stand_in(self):
        self.assertTrue(keychain_guard.installed())
        self.assertTrue(keychain_guard.stand_in_installed(group_store))
        for platform in ("darwin", "win32", "linux"):
            with self.subTest(platform=platform), patch.object(group_store.sys, "platform", platform):
                seed = group_store.protected_seed("synthetic-one", "unused.json")
                self.assertEqual(seed, keychain_guard.stand_in_seed("synthetic-one"))
                self.assertEqual(len(seed), 32)
        self.assertNotEqual(keychain_guard.stand_in_seed("synthetic-one"), keychain_guard.stand_in_seed("synthetic-two"))
        keychain_guard.assert_no_requests()

    def test_a_test_with_its_own_fake_library_still_reaches_the_seed_code(self):
        api = Mock()
        api.SecKeychainGetUserInteractionAllowed.return_value = 0
        api.SecKeychainSetUserInteractionAllowed.return_value = 0
        api.SecKeychainFindGenericPassword.return_value = -25293
        with patch.object(group_store.ctypes, "CDLL", return_value=api):
            with self.assertRaises(group_store.ProtectedIdentityError):
                group_store._mac_seed("synthetic")
        api.SecKeychainFindGenericPassword.assert_called_once()
        service = SimpleNamespace(dbus_init=Mock(side_effect=TimeoutError("synthetic")))
        with patch.dict(sys.modules, {"secretstorage": service}), self.assertRaises(TimeoutError):
            group_store._linux_seed("synthetic")

    def test_real_security_keychain_calls_fail_at_once(self):
        for name in ("/System/Library/Frameworks/Security.framework/Security", None):
            library = FakeLibrary(name)
            for symbol in ("SecKeychainFindGenericPassword", "SecItemCopyMatching", b"SecKeychainAddGenericPassword"):
                with self.subTest(library=name, symbol=symbol):
                    function = library[symbol]
                    function.argtypes = [ctypes.c_void_p]
                    with self.assertRaises(keychain_guard.KeychainBlocked) as raised:
                        function(None)
                    self.assertIn("blocked in Beamer tests", str(raised.exception))
            library._FuncPtr.assert_not_called()
        self.assertEqual(len(keychain_guard.attempts()), 6)

    def test_other_libraries_and_symbols_resolve_normally(self):
        library = FakeLibrary("/usr/lib/libSystem.B.dylib")
        self.assertIs(library["SecKeychainFindGenericPassword"], library.native)
        security = FakeLibrary("/System/Library/Frameworks/Security.framework/Security")
        self.assertIs(security["SecTrustEvaluateWithError"], security.native)
        keychain_guard.assert_no_requests()

    def test_dpapi_may_not_show_a_prompt(self):
        crypt32 = FakeLibrary("crypt32", result=1)
        with self.assertRaises(keychain_guard.KeychainBlocked):
            crypt32.CryptUnprotectData(None, None, None, None, None, 0, None)
        crypt32.native.assert_not_called()
        self.assertEqual(crypt32.CryptProtectData(None, None, None, None, None, 5, None), 1)
        crypt32.native.assert_called_once()

    def test_the_security_tool_may_not_read_or_store_passwords(self):
        program = "/nonexistent/security"
        for verb in ("find-generic-password", "add-generic-password", "find-internet-password"):
            with self.subTest(verb=verb), self.assertRaises(keychain_guard.KeychainBlocked):
                subprocess.run([program, verb, "-s", "synthetic"])
        if hasattr(os, "posix_spawn"):
            with self.assertRaises(keychain_guard.KeychainBlocked):
                os.posix_spawn(program, [program, "dump-keychain"], {})
        self.assertEqual(keychain_guard.attempts()[0], "security find-generic-password")
        keychain_guard.attempts().clear()
        with self.assertRaises(FileNotFoundError):
            subprocess.run([program, "find-identity"])
        keychain_guard.assert_no_requests()

    def test_real_secret_service_import_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "secretstorage.py").write_text("raise SystemExit('real Secret Service reached')\n")
            sys.path.insert(0, folder)
            try:
                with patch.dict(sys.modules):
                    sys.modules.pop("secretstorage", None)
                    with self.assertRaises(ImportError) as raised:
                        import secretstorage  # noqa: F401
            finally:
                sys.path.remove(folder)
        self.assertIn("blocked in Beamer tests", str(raised.exception))


class StartingRouteTests(unittest.TestCase):
    def run_route(self, arguments, cwd, pythonpath=()):
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        if pythonpath:
            environment["PYTHONPATH"] = os.pathsep.join(str(part) for part in pythonpath)
        environment["QT_QPA_PLATFORM"] = "offscreen"
        completed = subprocess.run([sys.executable, "-B", *arguments], cwd=cwd, env=environment,
                                   capture_output=True, text=True, timeout=120)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("stand-in ok", completed.stdout + completed.stderr)

    def test_core_test_package(self):
        self.run_route(["-c", "import core.tests\n" + CHECK], ROOT)

    def test_offscreen_qt_runner(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "keychain_route_probe.py").write_text(
                "import unittest\n\nclass Route(unittest.TestCase):\n    def test_route(self):\n"
                + textwrap.indent(f"exec({CHECK!r})", " " * 8) + "\n")
            self.run_route([str(ROOT / "win_app" / "tests" / "run_offscreen.py"), "keychain_route_probe"],
                           ROOT, [folder])

    def test_windows_module_path(self):
        self.run_route(["-c", CHECK], ROOT, [ROOT / "win_app", ROOT, ROOT / "win_app" / "tests"])

    def test_mac_test_package(self):
        self.run_route(["-c", "import tests\n" + CHECK], ROOT / "mac_app")

    def test_mac_top_level_modules(self):
        for pythonpath in (["tests"], ["tests", ".", ".."]):
            with self.subTest(pythonpath=pythonpath):
                self.run_route(["-c", CHECK], ROOT / "mac_app", pythonpath)

    def test_scripts_install_the_guard_before_the_app(self):
        for name in SCRIPTS:
            with self.subTest(script=name):
                lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
                guard = next((i for i, line in enumerate(lines) if GUARD_IMPORT.match(line)), None)
                self.assertIsNotNone(guard)
                first_app = next((i for i, line in enumerate(lines) if APP_IMPORT.match(line)), len(lines))
                self.assertLess(guard, first_app)


if __name__ == "__main__":
    unittest.main()
