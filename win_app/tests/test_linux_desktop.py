import unittest
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import linux_desktop


class DesktopTests(unittest.TestCase):
    def test_desktop_tokens_are_case_insensitive_and_colon_separated(self):
        for value in ("KDE", "kde", "KDE:Plasma", "plasma", "Something:KDE"):
            with self.subTest(value=value):
                self.assertEqual(linux_desktop.desktop({"XDG_CURRENT_DESKTOP": value}), "kde")
        for value in ("GNOME", "ubuntu:GNOME", "GNOME-Classic:GNOME"):
            with self.subTest(value=value):
                self.assertEqual(linux_desktop.desktop({"XDG_CURRENT_DESKTOP": value}), "gnome")

    def test_session_desktop_is_a_fallback_not_an_override(self):
        self.assertEqual(linux_desktop.desktop({"XDG_SESSION_DESKTOP": "KDE"}), "kde")
        self.assertEqual(linux_desktop.desktop({"XDG_CURRENT_DESKTOP": "GNOME", "XDG_SESSION_DESKTOP": "KDE"}), "gnome")
        self.assertEqual(linux_desktop.desktop({"XDG_CURRENT_DESKTOP": "Xfce"}), "")
        self.assertEqual(linux_desktop.desktop({}), "")
        self.assertEqual(linux_desktop.desktop({"XDG_CURRENT_DESKTOP": "not-kde"}), "")

    def test_hyprland_is_detected_only_from_its_desktop_token(self):
        self.assertEqual(linux_desktop.desktop({'XDG_CURRENT_DESKTOP': 'Hyprland'}), 'hyprland')
        self.assertEqual(linux_desktop.desktop({'XDG_SESSION_DESKTOP': 'hyprland'}), 'hyprland')
        self.assertEqual(linux_desktop.desktop({'XDG_CURRENT_DESKTOP': 'not-hyprland'}), '')


class CrossingGuidanceTests(unittest.TestCase):
    def test_plasma_has_kwin_guidance_and_gnome_keeps_its_extension_note(self):
        from PySide6.QtWidgets import QApplication, QComboBox, QVBoxLayout, QWidget
        import kvm_bridge_win as bridge

        app = QApplication.instance() or QApplication([])

        def painted_editor(*_args):
            editor = QWidget()
            editor.canvas = SimpleNamespace(on_tool_reset=None, padlockToggled=SimpleNamespace(connect=lambda *_: None))
            return editor

        for name, shown, included, excluded in (
            ("KDE", True, "KWin", "AppIndicator"),
            ("ubuntu:GNOME", True, "AppIndicator", "KWin"),
            ("Xfce", False, "", "KWin"),
        ):
            local_actions = QWidget()
            for field in ("selection", "display", "action", "destination"):
                setattr(local_actions, field, QComboBox())
            with self.subTest(desktop=name), mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": name}), mock.patch.object(bridge.sys, "platform", "linux"), \
                    mock.patch("virtual_desktop_controls.LocalActionsModule", return_value=local_actions), \
                    mock.patch("display_peer_controls.DisplayPeerModule", return_value=QWidget()), \
                    mock.patch("zone_painter.PaintedZoneEditor", side_effect=painted_editor):
                host = QWidget()
                layout = QVBoxLayout(host)
                view = SimpleNamespace(
                    _ways_module=lambda _: QWidget(), _pointer_module=lambda _: QWidget(), _resistance_module=lambda _: QWidget(),
                    _shortcut_module=lambda _: QWidget(), _profile_override_module=lambda: QWidget(),
                    _profile_ledger_module=lambda: QWidget(), _way_home_module=lambda: QWidget(),
                    _mouse_shortcuts_module=lambda _: QWidget(),
                    _headless_viewer_module=lambda _: QWidget(),
                    _own_screens_module=lambda _: QWidget(),
                    _rename_selected_crossing=mock.Mock(), _toggle_selected_crossing=mock.Mock(),
                    _set_local_wrap=mock.Mock(), _zone_editor_context=mock.Mock(),
                    _save_zone_document=mock.Mock(), _toggle_screen_lock=mock.Mock(),
                    _reflect_ways=lambda: None, _reflect_other_name=lambda: None,
                )
                bridge.WindowsApplication._crossing_page(view, layout, bridge.default_config())
                self.assertTrue(callable(view.crossing_zone_editor.canvas.on_tool_reset))
                self.assertEqual(not view.linux_tray_note.isHidden(), shown)
                self.assertIn(included, view.linux_tray_note.text())
                self.assertNotIn(excluded, view.linux_tray_note.text())
                host.deleteLater()
