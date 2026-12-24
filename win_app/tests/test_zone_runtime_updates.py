"""Projected profile zones reach the local engine without another settings save."""

import copy
import threading
import time
import unittest
from unittest import mock

from PySide6.QtCore import QThread

import app_config
import kvm_bridge_win as kvm
from core import crossing_state, desk_zones, feature_flags, profiles
from core.tests import waiting
import test_pages_win as fixture


class ZoneRuntimeUpdatesTests(unittest.TestCase):
    def setUp(self):
        # All four scenarios project wrap actions into the running engine.
        self.enterContext(mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True))
        fixture.CrossingPageTest.setUp(self)

    def document(self, identity="local-wrap", side="left"):
        # A zone on a display this PC lacks is dropped at runtime: Windows numbers its displays from
        # "1", Linux from "0", so paint on this machine's own first display.
        machine = self.page._config.machine_id
        own = (self.page._config.layout.get(machine) or {}).get("displays") or {"1": None}
        return {"version": desk_zones.VERSION, "zones": [
            {"id": identity, "computer": machine, "display": min(own),
             "path": [{"side": side, "span": [0.0, 1.0]}], "job": {"kind": "wrap"}},
        ], "notches": []}

    def enable_shared_ways(self):
        self.assertTrue(self.page._profile_event(crossing_state.set_same_ways, True))

    def assert_actions(self, *identities):
        expected = set(identities)
        self.assertEqual({row["id"] for row in self.page._config.virtual_desktops["actions"]}, expected)
        self.assertEqual({row["id"] for row in self.page.local_actions.config["actions"]}, expected)

    def test_first_painted_local_zone_reaches_the_config_engine_and_editor(self):
        self.enable_shared_ways()
        self.assertTrue(self.page._save_zone_document(self.document()))
        self.assert_actions("local-wrap")
        self.assertEqual(self.page.local_actions_module.config, self.page.local_actions.config)

    def test_switching_to_a_profile_without_zones_removes_the_old_runtime_actions(self):
        self.enable_shared_ways()
        self.assertTrue(self.page._profile_event(crossing_state.new_profile, "Empty"))
        settings = app_config.load_settings(self.path)
        empty = next(item["id"] for item in profiles.profile_list(settings) if item["name"] == "Empty")
        self.assertTrue(self.page._save_zone_document(self.document()))
        self.assert_actions("local-wrap")
        self.assertTrue(self.page._profile_event(crossing_state.switch_profile, empty))
        self.assert_actions()
        self.assertEqual(self.page.local_actions_module.config["actions"], [])

    def remote_zone_outcome(self, document):
        settings = app_config.load_settings(self.path)
        remote = copy.deepcopy(settings)
        profile_id = remote["crossing_desk"]["active"]["value"]
        profile = remote["crossing_desk"]["profiles"][profile_id]
        stamp = int(time.time()) + 100
        paths = profiles.put_zone_document(profile, profile_id, document, stamp, self.peer)
        profiles.sync_legacy_zone_snapshot(profile)
        outcome = crossing_state.desk_arrived(
            settings, profiles.desk_message(remote, paths), source=self.peer,
            platform=app_config.CROSSING_PLATFORM, now=stamp + 1)
        self.assertTrue(outcome["accepted"], outcome["reason"])
        self.assertTrue(outcome["changed"])
        return outcome

    def test_a_remote_edit_replaces_actions_and_an_unchanged_relay_does_not_reset_them(self):
        self.enable_shared_ways()
        self.assertTrue(self.page._save_zone_document(self.document()))
        outcome = self.remote_zone_outcome(self.document("remote-wrap", "right"))
        with mock.patch.object(self.page.local_actions, "replace", wraps=self.page.local_actions.replace) as replace:
            self.page._carry_crossing(outcome, source=self.peer, redraw=False)
            self.assert_actions("remote-wrap")
            replace.assert_called_once()
            replace.reset_mock()
            self.page._carry_crossing(dict(outcome, changed=False), source=self.peer, redraw=False)
            replace.assert_not_called()

    def test_socket_thread_updates_the_engine_before_gui_refresh_without_resaving(self):
        self.enable_shared_ways()
        outcome = self.remote_zone_outcome(self.document("remote-wrap", "right"))
        gui_threads = []
        original_load = self.page.local_actions_module.load_external

        def load(config):
            gui_threads.append(QThread.currentThread())
            original_load(config)

        errors = []

        def receive():
            try:
                with app_config.SETTINGS_LOCK:
                    self.page._carry_crossing(outcome, source=self.peer, redraw=False, phase="persist")
                self.page._carry_crossing(outcome, source=self.peer, redraw=False, phase="notify")
            except BaseException as error:
                errors.append(error)

        with mock.patch.object(self.page.local_actions_module, "load_external", side_effect=load), \
                mock.patch.object(self.page, "_persist") as persist, \
                mock.patch.object(self.page, "_save_local_actions") as save, \
                mock.patch.object(app_config, "write_settings", wraps=app_config.write_settings) as write:
            thread = threading.Thread(target=receive)
            thread.start()
            waiting.ended(thread)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assert_actions("remote-wrap")
            self.assertEqual(gui_threads, [])
            self.app.processEvents()
            self.assertEqual(gui_threads, [self.app.thread()])
            self.assertEqual(self.page.local_actions_module.config, self.page.local_actions.config)
            write.assert_called_once()
            persist.assert_not_called()
            save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
