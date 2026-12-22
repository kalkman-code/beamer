"""Tests for Beamer 1.6.0 Package P18: Windows & Linux app_config, runtime hooks, and grouped Qt UI."""

import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "win_app") not in sys.path:
    sys.path.insert(0, str(ROOT / "win_app"))

import app_config
from core import (
    clipboard as clipboard_core,
    crossing_gate,
    feature_flags,
    file_transfer,
    local_control,
    protocol,
    return_edge,
    settings_sync,
    ui_font,
)
from core.tests import responder_harness as harness

try:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtWidgets import QApplication, QComboBox
    import kvm_bridge_win
    import theme
except ImportError:
    kvm_bridge_win = None
    QApplication = QComboBox = QPointF = Qt = theme = None


def _write_minimal_settings(folder: Path, **overrides) -> Path:
    path = folder / "settings.json"
    settings = app_config.migrate(None, machine_id=protocol.id_text(harness.HERE))
    settings.update(overrides)
    app_config.write_settings(path, settings)
    return path


class AppConfig16Tests(unittest.TestCase):
    """Pure-Python persistence and validation tests for every new 1.6.0 config field."""

    def test_migrates_legacy_app_pause_list(self):
        with tempfile.TemporaryDirectory() as folder:
            path = _write_minimal_settings(Path(folder))
            raw = json.loads(path.read_text())
            raw.pop("crossing_excluded_apps", None)
            raw["pause_while_frontmost"] = [r"C:\Games\Game.exe"]
            path.write_text(json.dumps(raw))
            cfg = app_config.load_config(path, unpaired_ok=True)
            self.assertEqual(cfg.crossing_excluded_apps, [r"C:\Games\Game.exe"])
            app_config.save_config(path, cfg)
            saved = json.loads(path.read_text())
            self.assertEqual(saved["crossing_excluded_apps"], cfg.crossing_excluded_apps)
            self.assertNotIn("pause_while_frontmost", saved)

    def test_defaults_match_16_contract(self):
        cfg = app_config.default_config()
        self.assertIs(cfg.escape_home, False)
        self.assertIs(cfg.local_control_enabled, True)
        self.assertIs(cfg.sync_keyboard_layout, False)
        self.assertEqual(cfg.crossing_excluded_apps, [])
        self.assertEqual(cfg.cursor_centering, return_edge.CURSOR_CENTERING_DEFAULT)
        self.assertEqual(cfg.ui_font, ui_font.DEFAULT)
        self.assertIs(cfg.shared_pointer_mode, False)
        self.assertIs(cfg.clipboard_file_paste, False)
        self.assertEqual(cfg.clipboard_file_paste_max_mb, file_transfer.DEFAULT_CLIPBOARD_PASTE_MAX_MB)
        self.assertIs(cfg.own_screens_drag_bypass, True)

    def test_all_new_fields_round_trip_through_settings_json(self):
        with tempfile.TemporaryDirectory(prefix="beamer-p18-cfg-") as folder:
            path = _write_minimal_settings(Path(folder))
            cfg = app_config.load_config(path, unpaired_ok=True)
            cfg.escape_home = True
            cfg.local_control_enabled = False
            cfg.sync_keyboard_layout = True
            cfg.crossing_excluded_apps = ["Steam", "Overwatch.exe"]
            cfg.cursor_centering = "shortcut"
            cfg.ui_font = "system"
            cfg.shared_pointer_mode = True
            cfg.clipboard_file_paste = True
            cfg.clipboard_file_paste_max_mb = 250
            cfg.own_screens_drag_bypass = False

            app_config.save_config(path, cfg)
            reloaded = app_config.load_config(path, unpaired_ok=True)
            raw = json.loads(path.read_text(encoding="utf-8"))

            self.assertIs(reloaded.escape_home, True)
            self.assertIs(reloaded.local_control_enabled, False)
            self.assertIs(reloaded.sync_keyboard_layout, True)
            self.assertEqual(reloaded.crossing_excluded_apps, ["Steam", "Overwatch.exe"])
            self.assertEqual(reloaded.cursor_centering, "shortcut")
            self.assertEqual(reloaded.ui_font, "system")
            self.assertIs(reloaded.shared_pointer_mode, True)
            self.assertIs(reloaded.clipboard_file_paste, True)
            self.assertEqual(reloaded.clipboard_file_paste_max_mb, 250)
            self.assertIs(reloaded.own_screens_drag_bypass, False)
            self.assertEqual(raw["ui_font"], "system")
            self.assertEqual(raw["cursor_centering"], "shortcut")
            self.assertEqual(raw["clipboard_file_paste_max_mb"], 250)

    def test_keyboard_sync_alias_and_ui_font_normalisation(self):
        base = app_config.config_to_dict(app_config.default_config())
        base.pop("sync_keyboard_layout")
        base["keyboard_sync"] = True
        base["ui_font"] = "UNKNOWN-FONT"
        loaded = app_config.config_from_dict(base)
        self.assertIs(loaded.sync_keyboard_layout, True)
        self.assertEqual(loaded.ui_font, ui_font.DEFAULT)

    def test_validation_rejects_invalid_values(self):
        for field_name in (
            "escape_home",
            "local_control_enabled",
            "sync_keyboard_layout",
            "shared_pointer_mode",
            "clipboard_file_paste",
            "own_screens_drag_bypass",
        ):
            with self.subTest(field=field_name):
                cfg = app_config.default_config()
                setattr(cfg, field_name, "yes")
                with self.assertRaises(app_config.ConfigError):
                    app_config.validate_config(cfg)

        cfg = app_config.default_config()
        cfg.cursor_centering = "bogus"
        with self.assertRaises(app_config.ConfigError):
            app_config.validate_config(cfg)

        cfg = app_config.default_config()
        cfg.ui_font = "comic-sans"
        with self.assertRaises(app_config.ConfigError):
            app_config.validate_config(cfg)

        for bad_limit in (0, -5, 65537, True, "50"):
            with self.subTest(limit=bad_limit):
                cfg = app_config.default_config()
                cfg.clipboard_file_paste_max_mb = bad_limit
                with self.assertRaises(app_config.ConfigError):
                    app_config.validate_config(cfg)

        cfg = app_config.default_config()
        cfg.crossing_excluded_apps = ["bad\nname"]
        with self.assertRaises(app_config.ConfigError):
            app_config.validate_config(cfg)

    def test_settings_sync_shares_cursor_centering_and_keeps_local_fields_local(self):
        cfg = app_config.default_config()
        cfg.cursor_centering = "always"
        cfg.escape_home = True
        cfg.sync_keyboard_layout = True
        cfg.ui_font = "readable"
        cfg.shared_pointer_mode = True
        cfg.crossing_excluded_apps = ["Steam"]
        cfg.own_screens_drag_bypass = False
        shared = settings_sync.pc_values(cfg)
        self.assertEqual(shared["cursor_centering"], "always")
        for local_only in (
            "escape_home",
            "sync_keyboard_layout",
            "ui_font",
            "shared_pointer_mode",
            "crossing_excluded_apps",
            "own_screens_drag_bypass",
        ):
            self.assertNotIn(local_only, shared)


class RuntimeWiring16PureTests(unittest.TestCase):
    """Pure-Python checks on local control, file drag wiring, and static UI wiring."""

    def test_local_control_v1_and_pr27_shorthand_dispatch(self):
        class FakeSender:
            def __init__(self):
                self.redirecting = True
                self.crossing_paused = False
                self.owner = harness.B
                self.links = mock.Mock(up=lambda _peer: True)

            def set_redirecting(self, value):
                self.redirecting = bool(value)

            def toggle_pause(self):
                self.crossing_paused = not self.crossing_paused

            def go(self, _peer):
                self.redirecting = True
                return True

        centred = []
        sender = FakeSender()
        peers = [{"id": protocol.id_text(harness.B), "name": "Studio Mac", "platform": "macos", "port": 24820}]
        backend = local_control.DesktopBackend(sender, lambda: peers, center_pointer=lambda: centred.append(True))

        self.assertTrue(local_control.is_control_request({"command": "status"}))
        self.assertTrue(local_control.is_control_request({"version": 1, "op": "control", "command": "status"}))

        status = local_control.handle_request({"command": "status"}, backend)
        self.assertTrue(status["ok"])
        self.assertTrue(status["away"])
        self.assertEqual(status["on"], "Studio Mac")

        toggled = local_control.handle_request({"command": "toggle_pause"}, backend)
        self.assertTrue(toggled["ok"])
        self.assertTrue(toggled["paused"])

        home = local_control.handle_request({"command": "center_home"}, backend)
        self.assertTrue(home["ok"])
        self.assertFalse(home["away"])
        self.assertEqual(centred, [True])

    def test_kvm_bridge_win_enables_linux_file_drag_and_extension_capabilities(self):
        source = (ROOT / "win_app" / "kvm_bridge_win.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        self.assertIn("from file_drag_linux import NativeFileDrag, DragInjector", source)
        self.assertIn("protocol.CAPS_CASE_CAPABILITY", source)
        self.assertIn("protocol.INPUT_LANGUAGE_CAPABILITY", source)
        self.assertIn("protocol.CLIPBOARD_FILE_PASTE_CAPABILITY", source)
        self.assertIn("protocol.SHARED_POINTER_CAPABILITY", source)
        self.assertIn("_is_local_control_request", source)
        self.assertIn("rearm_for_mode", source)
        self.assertIn("_notify_audio_focus", source)
        self.assertIn("clipboard_file_paste", source)
        self.assertIsNotNone(tree)


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class GroupedUi16QtTests(unittest.TestCase):
    """Offscreen Qt UI tests covering every new P18 control and runtime callback."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def _window(self, **overrides):
        folder = tempfile.TemporaryDirectory(prefix="beamer-p18-qt-")
        self.addCleanup(folder.cleanup)
        path = _write_minimal_settings(Path(folder.name), **overrides)
        if sys.platform == "win32":
            self.enterContext(
                mock.patch(
                    "file_drag_win.NativeFileDrag",
                    return_value=mock.Mock(handing_off=False, native_running=threading.Event()),
                )
            )
        elif sys.platform.startswith("linux"):
            self.enterContext(
                mock.patch(
                    "file_drag_linux.NativeFileDrag",
                    return_value=mock.Mock(handing_off=False, native_running=threading.Event()),
                )
            )
        window = kvm_bridge_win.WindowsApplication(path)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.server.stop)
        self.addCleanup(window.quit)
        self.addCleanup(window.full_screen_timer.stop)
        return window, path

    def test_grouped_crossing_controls_persist_and_update_runtime(self):
        window, path = self._window()
        self.app.processEvents()

        # Triple-Esc (#24 / PR #27)
        self.assertFalse(window.escape_home_switch.isChecked())
        window.escape_home_switch.setChecked(True)
        self.app.processEvents()
        self.assertTrue(app_config.load_config(path, unpaired_ok=True).escape_home)
        self.assertIsNotNone(window.sender._escape_taps)

        # Cursor centring (#77)
        self.assertEqual(window.cursor_centering_choice.value, "off")
        window._set_cursor_centering("shortcut")
        self.assertEqual(app_config.load_config(path, unpaired_ok=True).cursor_centering, "shortcut")
        self.assertEqual(window.server._cursor_centering_mode(), "shortcut")
        self.assertFalse(window.centre_pointer_on_leave_switch.isChecked())
        window.centre_pointer_on_leave_switch.setChecked(True)
        self.app.processEvents()
        self.assertTrue(app_config.load_config(path, unpaired_ok=True).centre_pointer_on_leave)
        self.assertTrue(window.server._centre_pointer_on_leave_enabled())

        # Crossing excluded apps (#76)
        window.crossing_exclusions.setText("Steam, Overwatch.exe")
        self.assertTrue(window._save_crossing_excluded_apps())
        self.assertEqual(
            app_config.load_config(path, unpaired_ok=True).crossing_excluded_apps,
            ["Steam", "Overwatch.exe"],
        )

        window.sender.foreground_app = ("Steam", "Steam.exe")
        window._refresh_crossing_exclusion_status()
        self.assertEqual(window.crossing_exclusions_status.text(), "Crossing paused while Steam is in front.")
        self.assertFalse(window.crossing_exclusions_status.isHidden())
        window.sender.foreground_app = ("Other", "Other.exe")
        window._refresh_crossing_exclusion_status()
        self.assertTrue(window.crossing_exclusions_status.isHidden())

        # Own-screens drag bypass (#31 / PR #40)
        self.assertTrue(window.own_screens_drag_bypass_switch.isChecked())
        window.own_screens_drag_bypass_switch.setChecked(False)
        self.app.processEvents()
        self.assertFalse(app_config.load_config(path, unpaired_ok=True).own_screens_drag_bypass)

    def test_grouped_input_controls_persist_and_update_runtime(self):
        window, path = self._window()
        self.app.processEvents()

        # Keyboard layout sync (#47 / PR #53)
        self.assertFalse(window.keyboard_sync_switch.isChecked())
        self.assertFalse(window.server._keyboard_sync_enabled())
        window.keyboard_sync_switch.setChecked(True)
        self.app.processEvents()
        self.assertTrue(app_config.load_config(path, unpaired_ok=True).sync_keyboard_layout)
        self.assertTrue(window.server._keyboard_sync_enabled())

        # Shared pointer mode (#37)
        self.assertFalse(window.shared_pointer_switch.isChecked())
        self.assertFalse(window.server._shared_pointer_enabled())
        window.shared_pointer_switch.setChecked(True)
        self.app.processEvents()
        self.assertTrue(app_config.load_config(path, unpaired_ok=True).shared_pointer_mode)
        self.assertTrue(window.server._shared_pointer_enabled())

    def test_live_ui_font_switching_and_wheel_protection(self):
        window, path = self._window()
        self.app.processEvents()
        self.assertIsInstance(window.ui_font_choice, QComboBox)
        self.assertNotEqual(window.ui_font_choice.focusPolicy(), Qt.FocusPolicy.WheelFocus)
        self.assertIn("Interface font", window.app_setting_rows)

        try:
            idx = window.ui_font_choice.findData("system")
            self.assertGreaterEqual(idx, 0)
            window.ui_font_choice.setCurrentIndex(idx)
            self.app.processEvents()
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).ui_font, "system")
            self.assertEqual(theme.ui_font_choice(), "system")

            idx_readable = window.ui_font_choice.findData("readable")
            window.ui_font_choice.setCurrentIndex(idx_readable)
            self.app.processEvents()
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).ui_font, "readable")
            self.assertEqual(theme.ui_font_choice(), "readable")
        finally:
            theme.apply_ui_font(ui_font.DEFAULT)

    def test_identity_advertises_new_capabilities_and_linux_file_drag(self):
        window, _path = self._window()
        window.file_drag = mock.Mock()
        caps = set(window._identity()["caps"])
        self.assertIn(protocol.CAPS_CASE_CAPABILITY, caps)
        self.assertIn(protocol.INPUT_LANGUAGE_CAPABILITY, caps)
        self.assertIn(protocol.CLIPBOARD_FILE_PASTE_CAPABILITY, caps)
        self.assertIn(protocol.SHARED_POINTER_CAPABILITY, caps)
        self.assertIn("file_drag_v1", caps)

    def test_linux_identity_advertises_caps_case_on_x11_and_wayland(self):
        # GitHub #64: a Linux receiver says caps_case as Windows and the Mac do, and each of its
        # injectors (X11, portal, Hyprland) have inject_cased_key, so core/receiver.py takes the cased path.
        import inject_portal
        import inject_hyprland
        import inject_x11
        window, _path = self._window()
        for wayland in (False, True):
            with self.subTest(wayland=wayland), \
                    mock.patch.object(kvm_bridge_win, "OWN_PLATFORM", "linux"), \
                    mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", wayland):
                identity = window._identity()
                self.assertEqual(identity["platform"], "linux")
                self.assertIn(protocol.CAPS_CASE_CAPABILITY, identity["caps"])
        for module in (inject_x11, inject_portal, inject_hyprland):
            self.assertTrue(callable(getattr(module, "inject_cased_key", None)), module.__name__)

    def test_redirect_rearms_hooks_and_notifies_audio_focus(self):
        window, _path = self._window()
        rearm = mock.Mock(return_value=True)
        audio = mock.Mock()
        window.hooks = mock.Mock(rearm_for_mode=rearm)
        window.audio_service = audio
        # Patch the owner only for the redirect calls: a Mock owner left in place breaks
        # sender.stop() when the window quits during cleanup.
        with (
            mock.patch.object(window.sender, "_owner", mock.Mock(on=harness.B, away=True, input_mode="both")) as owner,
            mock.patch.object(window, "_set_driving_pointer"),
        ):
            window._on_sender_redirecting(True)
            owner.on = None
            owner.away = False
            window._on_sender_redirecting(False)
        rearm.assert_called_once_with(True, "both")
        self.assertEqual(audio.on_focus_changed.call_count, 2)
        self.assertEqual(audio.on_focus_changed.call_args_list[0].args, (protocol.id_text(harness.B),))
        self.assertEqual(audio.on_focus_changed.call_args_list[1].args, (None,))

    def test_own_screens_pressure_does_not_trigger_crossing_effect(self):
        window, _path = self._window()
        captured = []
        with mock.patch.object(
            window,
            "_on_pressure",
            side_effect=lambda edge, pressure, crossed, part=None, monitor=None, cursor=None: captured.append(
                (edge, pressure, crossed, monitor, cursor)
            ),
        ):
            window._on_own_screens_pressure("right", 0.5, False, display=None, position=(1920, 420))
            window._on_own_screens_pressure("right", 1.0, True, display=None, position=(1920, 420))
        self.assertEqual(captured, [])

    def test_clipboard_toggle_flushes_and_file_paste_routes_offers(self):
        window, _path = self._window(clipboard_file_paste=True)
        with (
            mock.patch.object(window.sender, "clipboard_settings_changed") as sender_flush,
            mock.patch.object(window.server, "clipboard_settings_changed") as server_flush,
            mock.patch.object(window.clipboard_file_paste, "forget") as paste_forget,
        ):
            window._clipboard_settings_changed()
        sender_flush.assert_called_once()
        server_flush.assert_called_once()
        paste_forget.assert_called_once()

        with (
            mock.patch.object(window, "_mobile_file_allowed", return_value=True),
            mock.patch.object(
                window,
                "_file_peer_caps",
                return_value={harness.B: frozenset(("files_v1", protocol.CLIPBOARD_FILE_PASTE_CAPABILITY))},
            ),
            mock.patch.object(window.files, "offer_clipboard") as offer_clip,
            mock.patch.object(window.files, "offer") as offer_regular,
        ):
            window.clipboard_files(harness.B, ["/tmp/demo.txt"])
        offer_clip.assert_called_once_with(harness.B, ["/tmp/demo.txt"])
        offer_regular.assert_not_called()

    def test_local_control_listener_accepts_v1_and_shorthand_respecting_toggle(self):
        window, _path = self._window(local_control_enabled=True)
        seen = []

        class FakeConn:
            def __init__(self, payload):
                self._buf = json.dumps(payload).encode("utf-8") + b"\n"

            def bytesAvailable(self):
                return len(self._buf)

            def canReadLine(self):
                return b"\n" in self._buf

            def readLine(self):
                line = self._buf
                self._buf = b""
                return line

            def write(self, data):
                seen.append(json.loads(data.decode("utf-8")))
                return len(data)

            def disconnectFromServer(self):
                pass

        sock_name = (
            f"beamer-test-p18-{os.getpid()}"
            if sys.platform == "win32"
            else str(_path.parent / "control.sock")
        )
        sig = kvm_bridge_win.InstanceSignal(
            window.show_window,
            name=sock_name,
            control=window.research_control,
            control_enabled=window.local_control_enabled,
        )
        self.addCleanup(sig.close)

        sig._read(FakeConn({"command": "status"}))
        self.assertTrue(seen[-1]["ok"])

        window._config.local_control_enabled = False
        sig._read(FakeConn({"command": "status"}))
        self.assertFalse(seen[-1]["ok"])


if __name__ == "__main__":
    unittest.main()
