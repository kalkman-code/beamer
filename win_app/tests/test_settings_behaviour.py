"""Windows settings decisions with in-memory configuration and no Qt window."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.tests.settings_behaviour import SettingsBehaviourTests as _SettingsBehaviourTests
from core.tests.app_methods import load_methods
from core import peerlist, profiles, settings_sync

import pages_win
from PySide6.QtGui import QColor


class WindowsSettingsBehaviourTests(_SettingsBehaviourTests):
    platform = "win"

    def setUp(self):
        super().setUp()
        self.app.parts_choice = SimpleNamespace(view=SimpleNamespace(refresh_metrics=lambda: None))


del _SettingsBehaviourTests


class InputModeSettingsTests(TestCase):
    def test_split_status_names_only_the_device_sent(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_on_redirecting"], {})
        app = cls()
        app._config = SimpleNamespace(input_mode="both")
        app.sender = SimpleNamespace(owner="peer", status="Home", input_mode="both")
        app._label_of = lambda peer: "Studio"
        app._refresh_tray_state = Mock()
        app._refresh_tray_machines = Mock()
        app._refresh_redirect_controls = Mock()
        for mode, phrase in (("keyboard", "keyboard is"), ("mouse", "mouse is"),
                             ("both", "keyboard and mouse are")):
            app.sender.input_mode = mode
            app._on_redirecting(True)
            self.assertEqual(app._sending_detail, f"This PC's {phrase} on Studio")
        app._on_redirecting(False)
        self.assertEqual(app._sending_detail, "Home")

    def test_choice_saves_and_updates_the_sender(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_set_input_mode"],
                           {"platform_parts": SimpleNamespace(WAYLAND=False)})
        app = cls()
        app._config = SimpleNamespace(input_mode="both", mouse_only=False)
        app._persist = Mock(return_value=True)
        app.sender = SimpleNamespace(update_config=Mock())

        app._set_input_mode("keyboard")

        self.assertEqual(app._config.input_mode, "keyboard")
        self.assertFalse(app._config.mouse_only)
        app._persist.assert_called_once_with()
        app.sender.update_config.assert_called_once_with(app._config)


class SameCompatibilityTests(TestCase):
    def test_old_peer_shows_legacy_note_without_disabling_group_choices(self):
        namespace = dict(
            settings_sync=settings_sync,
            peerlist=peerlist,
            profiles=profiles,
            pages_win=pages_win,
            theme=SimpleNamespace(colour=lambda _name: "#808080"),
            QColor=QColor,
            tr=lambda text: text,
            widgets=SimpleNamespace(set_role=lambda note, role: setattr(note, "role", role)),
        )
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                           ["_show_same", "_sync_same_undo_timer"], namespace)

        class Control:
            def __init__(self, checked=False):
                self.checked = checked
                self.enabled = None

            def blockSignals(self, _blocked):
                pass

            def setChecked(self, checked):
                self.checked = checked

            def setEnabled(self, enabled):
                self.enabled = enabled

            def setToolTip(self, text):
                self.tool_tip = text

        class Label:
            def setText(self, text):
                self.text = text

            def setToolTip(self, text):
                self.tool_tip = text

            def setVisible(self, visible):
                self.visible = visible

            def setStyleSheet(self, style):
                self.style = style

            def setToolTip(self, text):
                self.tool_tip = text

        class Dot:
            def setVisible(self, visible):
                self.visible = visible

            def hide(self):
                self.setVisible(False)

        class Marker:
            def __init__(self):
                self.undo = Label()

            def set_state(self, *_args):
                pass

        app = cls()
        groups = ("crossing", "names")
        app._config = SimpleNamespace(same_groups=groups, same_on_both=True, same_stamps={},
                                      same_set_at=0, same_by="", machine_id="own")
        app._paired = True
        app._peer_caps = lambda: {"legacy": set()}
        app._settings_file_signature = lambda: None
        app._same_settings_signature = None
        app._window_settings = lambda: {}
        app._peer_entries = []
        app._shown = lambda text: text
        app._refresh_design_follow = lambda: None
        app.same_note = Label()
        app.same_old_note = Label()
        app.same_count = Label()
        app.same_warning = Label()
        app.same_warning_frame = Label()
        app.same_revert = Label()
        app.same_checks = {key: Control() for key in (*settings_sync.ALL_GROUPS, "ways", "everything")}
        app.same_switches = {key: app.same_checks[key] for key in settings_sync.ALL_GROUPS}
        app.same_markers = {key: Marker() for key in settings_sync.ALL_GROUPS}
        app.same_undo = SimpleNamespace(group=None, live=lambda *_args: False)
        app.same_undo_timer = None
        app.same_state_labels = {key: Label() for key in settings_sync.MASTER_GROUPS}
        app.same_state_dots = {key: Dot() for key in settings_sync.MASTER_GROUPS}
        app.scope_labels = {}
        app.own_notes = []

        app._show_same()

        self.assertTrue(app.same_old_note.visible)
        self.assertEqual({key for key in settings_sync.ALL_GROUPS if app.same_checks[key].checked}, set(groups))
        self.assertTrue(all(check.enabled for check in app.same_checks.values()))
