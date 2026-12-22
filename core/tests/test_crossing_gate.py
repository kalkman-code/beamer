import ctypes
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
WIN_APP = ROOT / "win_app"
if str(WIN_APP) not in sys.path:
    sys.path.insert(0, str(WIN_APP))

from core import crossing_gate, profile_preferences, profiles, protocol, settings_catalogue
import desktop_win
import desktop_x11


class CrossingGateTests(unittest.TestCase):
    def test_empty_setting_allows_crossing(self):
        self.assertTrue(crossing_gate.allows("", set()))

    def test_either_physical_side_satisfies_the_selected_modifier(self):
        for name in ("shift", "ctrl", "alt", "cmd"):
            with self.subTest(name=name):
                self.assertFalse(crossing_gate.allows(name, set()))
                self.assertTrue(crossing_gate.allows(name, {name}))
                self.assertTrue(crossing_gate.allows(name, {name + "_r"}))
                self.assertFalse(crossing_gate.allows(name, {"not_a_modifier"}))

    def test_invalid_setting_cannot_silently_enable_crossing(self):
        for value in (None, True, [], "bogus"):
            with self.subTest(value=value):
                self.assertFalse(crossing_gate.allows(value, {"shift"}))


class CrossingExcludedAppsTests(unittest.TestCase):
    def test_validate_exclusions_trims_and_deduplicates_case_insensitively(self):
        cleaned = crossing_gate.validate_exclusions(
            ["  cs2.exe  ", "CS2.EXE", "com.valvesoftware.steam", "steam_app_*"]
        )
        self.assertEqual(cleaned, ["cs2.exe", "com.valvesoftware.steam", "steam_app_*"])
        self.assertEqual(crossing_gate.validate_exclusions(()), [])
        self.assertEqual(settings_catalogue.CONTROL_DEFAULTS["crossing_excluded_apps"], ())

    def test_validate_exclusions_rejects_malformed_values(self):
        for bad in (
            "cs2.exe",
            None,
            123,
            [""],
            ["   "],
            ["bad\x00app"],
            ["line\nbreak"],
            ["a" * 256],
            [f"app{i}" for i in range(129)],
            [42],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    crossing_gate.validate_exclusions(bad)

    def test_case_insensitive_matching_for_process_bundle_and_wm_class(self):
        exclusions = ["EldenRing.exe", "com.blizzard.worldofwarcraft", "steam_app_*", "Vlc"]
        # Windows executable stem vs .exe pattern and vice versa
        self.assertTrue(crossing_gate.app_is_excluded("eldenring", exclusions))
        self.assertTrue(crossing_gate.app_is_excluded("ELDENRING.EXE", exclusions))
        self.assertEqual(crossing_gate.matched_exclusion("eldenring", exclusions), "EldenRing.exe")
        self.assertTrue(crossing_gate.app_is_excluded("cs2.exe", ["CS2"]))
        self.assertFalse(crossing_gate.app_is_excluded("my_eldenring_launcher", ["EldenRing.exe"]))

        # macOS bundle ID and display name tuple
        self.assertTrue(
            crossing_gate.app_is_excluded(
                ("com.Blizzard.WorldOfWarcraft", "World of Warcraft"), exclusions
            )
        )

        # Linux X11 WM_CLASS (instance, class)
        self.assertTrue(crossing_gate.app_is_excluded(("steam_app_730", "steam_app_730"), exclusions))
        self.assertTrue(crossing_gate.app_is_excluded(("vlc", "Vlc"), exclusions))
        self.assertEqual(
            crossing_gate.matched_exclusion(("steam_app_1245620", "Elden Ring"), exclusions),
            "steam_app_*",
        )

        # Non-matching and empty identifiers
        self.assertFalse(crossing_gate.app_is_excluded("firefox", exclusions))
        self.assertFalse(crossing_gate.app_is_excluded("", exclusions))
        self.assertFalse(crossing_gate.app_is_excluded(None, exclusions))
        self.assertFalse(crossing_gate.app_is_excluded(("", None), exclusions))
        self.assertFalse(crossing_gate.app_is_excluded("eldenring", []))

    def test_executable_path_matches_the_selected_installation(self):
        path = r"C:\Games\EldenRing.exe"
        ids = ("EldenRing", "EldenRing.exe", path)
        self.assertTrue(crossing_gate.app_is_excluded(ids, [r"c:/games/ELDENRING.EXE"]))
        self.assertFalse(crossing_gate.app_is_excluded(ids, [r"D:\Games\EldenRing.exe"]))
        self.assertTrue(crossing_gate.app_is_excluded(ids, ["elden*"]))
        self.assertFalse(crossing_gate.app_is_excluded(ids, ["Games"]))
        self.assertEqual(crossing_gate.app_hold_reason(foreground_app=ids, excluded_apps=[path]), "EldenRing")

    def test_legacy_pause_settings_migrate_to_current_list(self):
        for settings in ({"pause_while_frontmost": ["game.exe"]},
                         {"crossing": {"pause_while_frontmost": ["game.exe"]}}):
            crossing_gate.migrate_exclusions(settings)
            self.assertEqual(settings["crossing_excluded_apps"], ["game.exe"])
            self.assertNotIn("pause_while_frontmost", settings)
            self.assertNotIn("pause_while_frontmost", settings.get("crossing", {}))
        settings = {"crossing_excluded_apps": [], "pause_while_frontmost": ["game.exe"]}
        crossing_gate.migrate_exclusions(settings)
        self.assertEqual(settings, {"crossing_excluded_apps": []})

    def test_wildcard_exe_pattern_does_not_match_non_exe_apps(self):
        self.assertFalse(crossing_gate.app_is_excluded("safari", ["*.exe"]))
        self.assertTrue(crossing_gate.app_is_excluded("game.exe", ["*.exe"]))

    def test_app_hold_names_the_reason_for_the_log(self):
        self.assertIsNone(crossing_gate.app_hold(hold_full_screen=False, full_screen_app="Chrome"))
        self.assertEqual(crossing_gate.app_hold(hold_full_screen=True, full_screen_app="Chrome"),
                         ("full_screen", "Chrome"))
        self.assertEqual(crossing_gate.app_hold(
            foreground_app=("com.apple.TextEdit", "TextEdit"), excluded_apps=["com.apple.TextEdit"]),
            ("excluded", "TextEdit"))

    def test_app_hold_reason_combines_full_screen_and_excluded_apps(self):
        # Neither active -> allowed
        self.assertIsNone(
            crossing_gate.app_hold_reason(
                hold_full_screen=False, full_screen_app="Cyberpunk2077",
                foreground_app="Cyberpunk2077", excluded_apps=[],
            )
        )
        # Full-screen hold active
        self.assertEqual(
            crossing_gate.app_hold_reason(
                hold_full_screen=True, full_screen_app="Cyberpunk2077",
                foreground_app="Cyberpunk2077", excluded_apps=[],
            ),
            "Cyberpunk2077",
        )
        # Windowed game matched by per-app exclusion list even with hold_full_screen off
        self.assertEqual(
            crossing_gate.app_hold_reason(
                hold_full_screen=False, full_screen_app=None,
                foreground_app=("com.valvesoftware.cs2", "Counter-Strike 2"),
                excluded_apps=["com.valvesoftware.cs2"],
            ),
            "Counter-Strike 2",
        )
        # Windows foreground_app_ids tuple prefers clean process stem
        self.assertEqual(
            crossing_gate.app_hold_reason(
                hold_full_screen=False, full_screen_app=None,
                foreground_app=("eldenring", "eldenring.exe"),
                excluded_apps=["eldenring.exe"],
            ),
            "eldenring",
        )
        # X11 WM_CLASS tuple prefers class name
        self.assertEqual(
            crossing_gate.app_hold_reason(
                hold_full_screen=False, full_screen_app=None,
                foreground_app=("kate", "Kate"),
                excluded_apps=["kate"],
            ),
            "Kate",
        )
        # Falls back to full_screen_app if foreground_app is omitted
        self.assertEqual(
            crossing_gate.app_hold_reason(
                hold_full_screen=False, full_screen_app="cs2",
                excluded_apps=["cs2.exe"],
            ),
            "cs2",
        )

    def test_profile_preferences_persists_crossing_excluded_apps_and_drops_invalid(self):
        own = protocol.id_text(bytes([1]) * 16)
        for platform, payload in (
            ("pc", {"crossing_excluded_apps": ["  cs2.exe ", "CS2.EXE", "Valorant"]}),
            ("mac", {"crossing_excluded_apps": ["com.valve.steam", "Factorio"]}),
            ("mac", {"crossing": {"crossing_excluded_apps": ["com.valve.steam", "Factorio"]}}),
        ):
            with self.subTest(platform=platform, payload=payload):
                raw = {"schema": 6, "machine_id": own, "peers": [], "zones": [], "layout": {}, **payload}
                loaded, _ = profiles.before_load(raw, now=10)
                settled, _ = profiles.after_load(loaded, platform=platform, now=10)
                snap = profile_preferences.snapshot(settled)
                if "crossing" in payload:
                    self.assertEqual(snap["crossing"]["crossing_excluded_apps"], ["com.valve.steam", "Factorio"])
                elif platform == "pc":
                    self.assertEqual(snap["crossing_excluded_apps"], ["cs2.exe", "Valorant"])
                else:
                    self.assertEqual(snap["crossing_excluded_apps"], ["com.valve.steam", "Factorio"])

        bad_snap = profile_preferences.snapshot({"crossing_excluded_apps": "not-a-list"})
        self.assertNotIn("crossing_excluded_apps", bad_snap)


class WindowsBorderlessFullscreenTests(unittest.TestCase):
    def _mock_win32(
        self,
        *,
        hwnd=101,
        pid=999999,
        quns_result=0,
        quns_state=5,  # QUNS_ACCEPTS_NOTIFICATIONS
        class_name="UnrealWindow",
        visible=True,
        iconic=False,
        style=0x80000000,  # WS_POPUP (borderless)
        window_rect=(0, 0, 1920, 1080),
        monitor_rect=(0, 0, 1920, 1080),
        app_name="EldenRing",
    ):
        def get_pid(_hwnd, value):
            value._obj.value = pid
            return 1

        def get_class(_hwnd, buf, _size):
            buf.value = class_name
            return len(class_name)

        def get_rect(_hwnd, rect_ptr):
            r = rect_ptr._obj
            r.left, r.top, r.right, r.bottom = window_rect
            return 1

        def get_monitor_info(_mon, info_ptr):
            info = info_ptr._obj
            l, t, r, b = monitor_rect
            info.rcMonitor.left, info.rcMonitor.top, info.rcMonitor.right, info.rcMonitor.bottom = l, t, r, b
            return 1

        def query_quns(state_ptr):
            state_ptr._obj.value = quns_state
            return quns_result

        user32 = SimpleNamespace(
            GetForegroundWindow=lambda: hwnd,
            GetWindowThreadProcessId=get_pid,
            GetClassNameW=get_class,
            IsWindowVisible=lambda _h: 1 if visible else 0,
            IsIconic=lambda _h: 1 if iconic else 0,
            GetWindowLongPtrW=lambda _h, _idx: style,
            GetWindowRect=get_rect,
            MonitorFromWindow=lambda _h, _flags: 7,
            GetMonitorInfoW=get_monitor_info,
        )
        shell32 = SimpleNamespace(SHQueryUserNotificationState=query_quns)
        return user32, shell32, app_name

    def test_borderless_fullscreen_game_detected_without_quns_busy(self):
        user32, shell32, app_name = self._mock_win32(quns_state=5)
        with mock.patch.object(desktop_win, "_require"), \
                mock.patch.object(desktop_win, "user32", user32), \
                mock.patch.object(desktop_win.ctypes, "windll", SimpleNamespace(shell32=shell32), create=True), \
                mock.patch.object(desktop_win, "_foreground_app_name", return_value=app_name):
            self.assertEqual(desktop_win.full_screen_app(), "EldenRing")
            self.assertEqual(desktop_win.foreground_app(), "EldenRing")
            with mock.patch.object(desktop_win, "_foreground_app_path", return_value=r"C:\Games\EldenRing.exe"):
                self.assertEqual(desktop_win.foreground_app_ids(),
                                 ("EldenRing", "EldenRing.exe", r"C:\Games\EldenRing.exe"))

    def test_borderless_fullscreen_detected_when_quns_call_fails(self):
        user32, shell32, app_name = self._mock_win32(quns_result=-1, window_rect=(-1920, 0, 1920, 1080))
        with mock.patch.object(desktop_win, "_require"), \
                mock.patch.object(desktop_win, "user32", user32), \
                mock.patch.object(desktop_win.ctypes, "windll", SimpleNamespace(shell32=shell32), create=True), \
                mock.patch.object(desktop_win, "_foreground_app_name", return_value=app_name):
            self.assertEqual(desktop_win.full_screen_app(), "EldenRing")

    def test_decorated_maximised_window_is_not_borderless_fullscreen(self):
        for style in (0x00C00000, 0x00040000, 0x00CF0000):  # WS_CAPTION, WS_THICKFRAME, WS_OVERLAPPEDWINDOW
            with self.subTest(style=hex(style)):
                user32, shell32, app_name = self._mock_win32(quns_state=5, style=style)
                with mock.patch.object(desktop_win, "_require"), \
                        mock.patch.object(desktop_win, "user32", user32), \
                        mock.patch.object(desktop_win.ctypes, "windll", SimpleNamespace(shell32=shell32), create=True), \
                        mock.patch.object(desktop_win, "_foreground_app_name", return_value=app_name):
                    self.assertIsNone(desktop_win.full_screen_app())

    def test_shell_minimised_hidden_and_partial_windows_are_ignored(self):
        cases = (
            dict(class_name="Progman"),
            dict(class_name="WorkerW"),
            dict(class_name="Shell_TrayWnd"),
            dict(class_name="Shell_SecondaryTrayWnd"),
            dict(iconic=True),
            dict(visible=False),
            dict(window_rect=(0, 0, 1920, 1040)),  # stops at taskbar
            dict(pid=os.getpid()),
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                user32, shell32, app_name = self._mock_win32(**overrides)
                with mock.patch.object(desktop_win, "_require"), \
                        mock.patch.object(desktop_win, "user32", user32), \
                        mock.patch.object(desktop_win.ctypes, "windll", SimpleNamespace(shell32=shell32), create=True), \
                        mock.patch.object(desktop_win, "_foreground_app_name", return_value=app_name):
                    self.assertIsNone(desktop_win.full_screen_app())


class _FakeProp:
    def __init__(self, value):
        self.value = value


class _FakeX11Window:
    def __init__(
        self,
        wid,
        *,
        props=None,
        wm_class=("steam_app_730", "cs2"),
        map_state=2,
        override_redirect=False,
        rect=(0, 0, 1920, 1080),
        parent=None,
    ):
        self.id = wid
        self.props = dict(props or {})
        self.wm_class = wm_class
        self.attrs = SimpleNamespace(map_state=map_state, override_redirect=override_redirect)
        self.rect = rect
        self._parent = parent

    def get_full_property(self, atom, _kind):
        val = self.props.get(atom)
        return _FakeProp(list(val)) if val is not None else None

    def get_wm_class(self):
        return self.wm_class

    def get_attributes(self):
        return self.attrs

    def get_geometry(self):
        return SimpleNamespace(width=self.rect[2], height=self.rect[3])

    def query_tree(self):
        return SimpleNamespace(parent=self._parent)


class _FakeX11Display:
    ATOMS = {
        "_NET_ACTIVE_WINDOW": 1,
        "_NET_WM_STATE": 2,
        "_NET_WM_STATE_FULLSCREEN": 3,
        "_NET_WM_WINDOW_TYPE": 4,
        "_NET_WM_WINDOW_TYPE_DESKTOP": 5,
        "_NET_WM_WINDOW_TYPE_DOCK": 6,
        "_NET_WM_WINDOW_TYPE_SPLASH": 7,
        "_NET_WM_WINDOW_TYPE_NOTIFICATION": 8,
        "_NET_WM_WINDOW_TYPE_TOOLTIP": 9,
        "_MOTIF_WM_HINTS": 10,
        "_NET_WM_PID": 11,
    }

    def __init__(self, monitors=None):
        self.windows = {}
        self.active = None
        self.focus = None
        self.monitor_list = monitors or [
            SimpleNamespace(x=0, y=0, width_in_pixels=1920, height_in_pixels=1080),
        ]
        self.root = self._make_root()

    def _make_root(self):
        disp = self

        class _Root:
            id = 0

            def get_full_property(self, atom, _kind):
                if atom == disp.ATOMS["_NET_ACTIVE_WINDOW"] and disp.active is not None:
                    return _FakeProp([disp.active])
                return None

            def xrandr_get_monitors(self, is_active=True):
                return SimpleNamespace(monitors=disp.monitor_list)

            def get_geometry(self):
                return SimpleNamespace(width=1920, height=1080)

            def translate_coords(self, window, _x, _y):
                return SimpleNamespace(x=window.rect[0], y=window.rect[1])

        return _Root()

    def has_extension(self, name):
        return name == "RANDR"

    def xrandr_query_version(self):
        return SimpleNamespace(major_version=1, minor_version=5)

    def intern_atom(self, name):
        return self.ATOMS[name]

    def create_resource_object(self, kind, wid):
        assert kind == "window"
        return self.windows[wid]

    def get_input_focus(self):
        return SimpleNamespace(focus=self.focus)

    def close(self):
        pass


class _FakeXError(Exception):
    pass


class X11BorderlessFullscreenTests(unittest.TestCase):
    def setUp(self):
        self.display = _FakeX11Display()
        conn = SimpleNamespace(
            display=self.display, root=self.display.root, x_error=_FakeXError, closed=(OSError,)
        )
        patch = mock.patch.object(desktop_x11, "_connect", return_value=conn)
        patch.start()
        self.addCleanup(patch.stop)
        desktop_x11._reset()
        self.addCleanup(desktop_x11._reset)

    def test_undecorated_motif_window_covering_monitor_detected_without_fullscreen_atom(self):
        atoms = _FakeX11Display.ATOMS
        win = _FakeX11Window(
            55,
            props={
                atoms["_NET_WM_STATE"]: [],
                atoms["_MOTIF_WM_HINTS"]: [2, 0, 0, 0, 0],  # MWM_HINTS_DECORATIONS=2, decorations=0
            },
            wm_class=("steam_app_730", "cs2"),
            rect=(0, 0, 1920, 1080),
        )
        self.display.windows[55] = win
        self.display.active = 55
        self.assertEqual(desktop_x11.full_screen_app(), "cs2")
        self.assertEqual(desktop_x11.foreground_app_ids(), ("steam_app_730", "cs2"))
        self.assertEqual(desktop_x11.foreground_app(), "cs2")

    def test_override_redirect_input_focus_window_detected_even_when_not_active_window(self):
        game = _FakeX11Window(
            88,
            wm_class=("hl2_linux", "HL2"),
            override_redirect=True,
            rect=(0, 0, 1920, 1080),
            parent=self.display.root,
        )
        child = _FakeX11Window(89, override_redirect=False, parent=game)
        self.display.active = None
        self.display.focus = child
        self.assertEqual(desktop_x11.full_screen_app(), "HL2")
        self.assertEqual(desktop_x11.foreground_app_ids(), ("hl2_linux", "HL2"))

    def test_desktop_dock_decorated_unmapped_partial_and_own_pid_are_ignored(self):
        atoms = _FakeX11Display.ATOMS
        cases = (
            # Decorated window covering monitor (no motif borderless / no override_redirect)
            _FakeX11Window(10, props={atoms["_NET_WM_STATE"]: []}, rect=(0, 0, 1920, 1080)),
            # Borderless window smaller than monitor
            _FakeX11Window(
                11,
                props={atoms["_MOTIF_WM_HINTS"]: [2, 0, 0, 0, 0]},
                rect=(0, 0, 1600, 900),
            ),
            # Desktop window covering monitor
            _FakeX11Window(
                12,
                props={
                    atoms["_NET_WM_WINDOW_TYPE"]: [atoms["_NET_WM_WINDOW_TYPE_DESKTOP"]],
                    atoms["_MOTIF_WM_HINTS"]: [2, 0, 0, 0, 0],
                },
                rect=(0, 0, 1920, 1080),
            ),
            # Dock / panel window
            _FakeX11Window(
                13,
                props={atoms["_NET_WM_WINDOW_TYPE"]: [atoms["_NET_WM_WINDOW_TYPE_DOCK"]]},
                override_redirect=True,
                rect=(0, 0, 1920, 1080),
            ),
            # Unmapped window
            _FakeX11Window(14, override_redirect=True, map_state=0, rect=(0, 0, 1920, 1080)),
            # Beamer's own PID
            _FakeX11Window(
                15,
                props={atoms["_NET_WM_PID"]: [os.getpid()]},
                override_redirect=True,
                rect=(0, 0, 1920, 1080),
            ),
        )
        for win in cases:
            with self.subTest(wid=win.id):
                self.display.windows[win.id] = win
                self.display.active = win.id
                self.assertIsNone(desktop_x11.full_screen_app())


if __name__ == "__main__":
    unittest.main()
