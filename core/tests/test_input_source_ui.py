"""Execute native settings decisions without importing either GUI toolkit."""

from types import SimpleNamespace
import unittest

from core.tests.app_methods import load_methods
from core import input_sources, key_routes, media_key_policy


class SourceSettingsDecisions(unittest.TestCase):
    def test_qt_media_policy_change_reconciles_live_selected_keys(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_save_key_routes"],
                           {"media_key_policy": media_key_policy, "key_routes": key_routes})
        app = cls()
        app._config = SimpleNamespace(media_policy="follow", media_route_mode="", key_routes={}, key_route_sources={})
        app._refresh_key_routes = lambda: events.append("refresh")
        events = []
        app._persist = lambda: events.append("save") or True
        app.sender = SimpleNamespace(update_config=lambda cfg: events.append(cfg.media_policy))
        app.server = SimpleNamespace(key_routes_changed=lambda: events.append("reconcile"))
        app._save_key_routes(media_policy="local")
        self.assertEqual(app._config.media_policy, "local")
        self.assertEqual(events, ["save", "local", "reconcile", "refresh"])

    def qt_app(self, saved=True):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_set_input_sources"], {})
        app = cls()
        app._config = SimpleNamespace(independent_sources=False, keyboard_source="", pointer_source="")
        app.independent_sources_switch = SimpleNamespace(isChecked=lambda: True)
        app.source_choices = {"keyboard": SimpleNamespace(currentData=lambda: "B"),
                              "pointer": SimpleNamespace(currentData=lambda: "local")}
        app.events = []
        app._persist = lambda: app.events.append("save") or saved
        app.server = SimpleNamespace(input_sources_changed=lambda: app.events.append("reconcile"))
        app._refresh_input_sources = lambda: app.events.append("reflect")
        return app

    def test_qt_choice_is_saved_before_receiver_releases_incompatible_lease(self):
        app = self.qt_app()
        app._set_input_sources()
        self.assertEqual((app._config.independent_sources, app._config.keyboard_source, app._config.pointer_source),
                         (True, "B", "local"))
        self.assertEqual(app.events, ["save", "reconcile", "reflect"])

    def test_qt_failed_save_restores_policy_without_ending_current_input(self):
        app = self.qt_app(saved=False)
        app._set_input_sources()
        self.assertEqual((app._config.independent_sources, app._config.keyboard_source, app._config.pointer_source),
                         (False, "", ""))
        self.assertEqual(app.events, ["save", "reflect"])

    def test_mac_listener_reads_current_policy_instead_of_caching_initial_settings(self):
        cls = load_methods("mac_app/windows_input.py", "WindowsInput", ["_input_sources"], {})
        listener = cls()
        cfg = SimpleNamespace(keyboard_source="B", pointer_source="local")
        listener._controller = SimpleNamespace(cfg=cfg)
        self.assertEqual(listener._input_sources(), {"keyboard": "B", "mouse": "local"})
        cfg.keyboard_source = "C"
        self.assertEqual(listener._input_sources(), {"keyboard": "C", "mouse": "local"})

    def test_qt_live_status_names_both_sources_instead_of_last_arrival(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_drive_status"],
                           {"input_sources": input_sources})
        app = cls()
        app.sender = SimpleNamespace(redirecting=False)
        app.server = SimpleNamespace(owner="C", keyboard_owner="B", pointer_owner="C")
        app._config = SimpleNamespace(independent_sources=True)
        app._label_of = lambda peer: {"B": "Laptop", "C": "Desk"}[peer]
        self.assertEqual(app._drive_status(), "Keyboard from Laptop; mouse from Desk")
