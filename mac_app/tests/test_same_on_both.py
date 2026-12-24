"""Same on all machines in the real window: the Overview switch, a PC's settings arriving, and a
change here going out. Built as test_appearance builds it, never put on screen; the two links'
sends are recorded instead."""

import copy
import gc
import json
import logging
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import AppKit  # noqa: E402
import objc  # noqa: E402

AppKit.NSApplication.sharedApplication()

import kvm_bridge_app  # noqa: E402
import pages  # noqa: E402
import settings_store  # noqa: E402
from bridge_fakes import PAIRED_TOKEN, stop_controller  # noqa: E402
from core import peerlist, profiles, protocol, settings_sync, ways  # noqa: E402
from fake_link import FakeLink, bring_up  # noqa: E402
from wake import WakingController  # noqa: E402
from window_teardown import release_window  # noqa: E402

PEER = protocol.id_text(bytes(range(1, 17)))
LOW = protocol.id_text(bytes(15) + b"\x01")
HIGH = protocol.id_text(b"\xff" * 16)


def pc_message(on, set_at, by="", **values):
    base = dict(shortcut=False, resistance_px=60,
                block_while_dragging=False, trigger_key="cmd_r", trigger_style="hold", double_tap_ms=400,
                glow_style="beam", glow_colour="ocean", effect_length="long", shortcut_arrival=False,
                shortcut_arrival_style="locator")
    base.update(values)
    return settings_sync.message_data(on, set_at, base, by=by,
                                      groups=settings_sync.ALL_GROUPS if on else [])


class SameOnBothTests(unittest.TestCase):
    def test_idle_same_ticks_keep_one_native_follow_picker(self):
        import gc
        import objc
        import weakref

        owners = []
        original = self.window.follow_select
        for _ in range(200):
            with objc.autorelease_pool():
                self.window._show_same()
                owners.append(weakref.ref(self.window.follow_select))
        gc.collect()
        self.assertIs(self.window.follow_select, original)
        self.assertEqual(len({id(owner()) for owner in owners if owner() is not None}), 1)
        self.assertEqual(len(self.window.follow_host.arrangedSubviews()), 1)

    def test_follow_picker_recovers_when_a_peer_announces_design(self):
        self.pair_sources(PEER)
        self.window._design_peer_caps = lambda: {PEER: frozenset({"settings", "design_sync"})}
        self.window._refresh_design_follow()
        choice = self.window.follow_select
        cell = next(cell for value, cell in choice.items if value == PEER)
        self.assertFalse(cell.isEnabled())
        self.window._design_states[PEER] = {"set_at": 100, "by": PEER,
                                          "values": {"effect_length": "long"}}
        self.window._refresh_design_follow()
        self.assertIsNot(self.window.follow_select, choice)
        recovered = next(cell for value, cell in self.window.follow_select.items if value == PEER)
        self.assertTrue(recovered.isEnabled())
        self.assertEqual(recovered.toolTip(), recovered.title())

    def setUp(self):
        # Nothing else drains a unittest process, so each test's window would stay until it exits.
        self.addCleanup(gc.collect)
        self.enterContext(objc.autorelease_pool())
        capture = mock.patch.object(WakingController, "start_input_capture")
        capture.start()
        self.addCleanup(capture.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "config.json"
        raw = settings_store.config_to_raw(settings_store.editable_default_config())
        raw.update(
            host="192.0.2.20",
            auth_token=PAIRED_TOKEN,
            files_destination=str(Path(self.directory.name) / "Downloads" / "Beamer"),
        )
        raw["crossing"]["hold_full_screen"] = True
        raw["crossing"]["methods"] = ["shortcut", "edge", "notch"]
        path.write_text(json.dumps(raw))
        self.store = settings_store.SettingsStore(path)
        logger = logging.getLogger("test-same-on-both")
        from mac_app.tests import tcc_guard
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup, shell_windows=[])
        with objc.autorelease_pool():
            self.controller = WakingController(self.store.load(), logger=logger, link_factory=FakeLink,
                                               book=self.store.book())
            self.addCleanup(stop_controller, self.controller)
            self.window = kvm_bridge_app.ControlWindow.alloc().initWithController_settingsStore_logger_(
                self.controller, self.store, logger
            )
            from test_window_geometry import preload_pages
            preload_pages(self.window)
        # Registered first so it runs last, after dispose; release_window empties what dispose leaves.
        self.addCleanup(release_window, self.window)
        built = self.window

        def _dispose_window(win=built):
            with objc.autorelease_pool():
                win.dispose()
                if getattr(self, "window", None) is win:
                    self.window = None
                if getattr(self, "control", None) is win:
                    self.control = None
            gc.collect()

        self.addCleanup(_dispose_window)
        self.sent = []
        self.sources = []
        self.window.controller.send_settings = lambda data, source=None: self.sent.append(data) or self.sources.append(source) or True
        self.window._show_same()

    def pair_sources(self, *ids):
        for ident in ids:
            self.store.add_peer({**settings_store.PEER_DEFAULTS, "id": ident, "token": f"test-{ident}",
                                 "name": "Paired test PC", "host": "192.0.2.20", "platform": "windows",
                                 "port": protocol.DEFAULT_PORT})

    def follow_group(self, group, value_key):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw.update(same_on_both=True, same_groups=[group])
        held = settings_sync.held_stamps(self.window.controller.cfg.same_stamps,
                                         self.window.controller.cfg.same_set_at,
                                         self.window.controller.cfg.same_by)
        held[value_key] = (100, PEER)
        raw["same_stamps"] = settings_sync.stored_stamps(held)
        self.window.controller.apply_settings(self.store.save(raw))
        self.window._show_same()

    def take_over_design(self):
        self.follow_group("design", "effect_length")
        self.sent.clear()
        self.window.length_select.value = "short"
        self.window._apply_settings()

    def test_a_corrected_clock_is_settled_when_a_peer_sends_its_settings(self):
        self.pair_sources(PEER)
        now, ahead = int(time.time()), int(time.time()) + 400 * 86400
        own = self.window.own_id()
        settings = self.store.current()
        settings.update(name_set_at=ahead, name_by=own)
        self.store.save_settings(settings)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw.update(same_on_both=True, same_groups=list(settings_sync.ALL_GROUPS), same_set_at=ahead,
                   same_by=own, same_stamps={"resistance_px": [ahead, own]})
        self.window.controller.apply_settings(self.store.save(raw))
        self.sent.clear()
        message = pc_message(True, now - 50, by=PEER)
        message["stamps"] = {}
        self.window.apply_same(message, PEER)
        cfg = self.window.controller.cfg
        for stamp in (self.store.current()["name_set_at"], cfg.same_set_at, cfg.same_stamps["resistance_px"][0]):
            self.assertLessEqual(abs(stamp - now), 60)
        self.assertTrue(any(abs(data["set_at"] - now) <= 60 for data in self.sent))

    def test_off_by_default_with_each_page_its_own(self):
        self.assertFalse(self.window.same_checks["everything"].value)
        self.assertEqual(set(self.window.same_checks), {"crossing", "design", "shortcut", "names", "ways", "everything"})
        self.assertEqual(self.window.scope_labels["design"].text, pages.SCOPE["design"])
        self.assertTrue(all(note.view.isHidden() for note in self.window.own_notes))

    def test_module_switches_are_mounted_where_their_groups_act(self):
        crossing_owner = getattr(self.window.crossing_page, "resistance_sharing_row", None)
        crossing_module = crossing_owner.view if crossing_owner is not None else self.window.resistance_module.view
        for group, module in (("crossing", crossing_module),
                              ("shortcut", self.window.crossing_modules["shortcut"]),
                              ("design", self.window.design_shared_heading),
                              ("names", self.window.panel.own_name_module_view)):
            self.assertTrue(self.window.same_checks[group].view.isDescendantOf_(module))
            self.assertIsNotNone(self.window.same_markers[group].detail.view.superview())
        self.assertIsNotNone(self.window.crossing_same_switch.view.superview())
        self.assertIsNotNone(self.window.shortcut_same_switch.view.superview())
        self.assertIsNotNone(self.window.design_shared_heading.superview())
        self.assertIsNotNone(self.window.panel.own_name_module_view)

    def test_each_module_switch_changes_only_its_group(self):
        self.pair_sources(PEER)
        for group in ("crossing", "design", "shortcut", "names"):
            self.window._set_same_groups([])
            switch = self.window.same_checks[group]
            switch.value = False
            switch._toggle()
            self.assertEqual(self.window.controller.cfg.same_groups, [group])

    def test_ways_switch_is_shared_from_the_crossing_module(self):
        ways = self.window.same_checks["ways"]
        self.assertIs(ways, self.window.ways_switch)
        self.assertIsNotNone(ways.view.superview())

    def test_master_from_off_and_some_selects_all_and_from_all_selects_none(self):
        self.pair_sources(PEER)
        master = self.window.same_master_switch
        master.on_change(True)
        self.assertEqual(set(self.window.controller.cfg.same_groups), set(settings_sync.ALL_GROUPS))
        self.assertTrue(profiles.same_ways_on(self.store.current()))
        master.on_change(False)
        self.assertEqual(self.window.controller.cfg.same_groups, [])
        self.assertFalse(profiles.same_ways_on(self.store.current()))
        self.window._set_same_groups(["design"])
        master.on_change(False)
        self.assertEqual(set(self.window.controller.cfg.same_groups), set(settings_sync.ALL_GROUPS))
        self.assertTrue(profiles.same_ways_on(self.store.current()))

    def test_markers_follow_stamps_and_show_set_here_and_off(self):
        self.follow_group("crossing", "resistance_px")
        marker = self.window.same_markers["crossing"]
        self.assertEqual(marker.words.text, "Following Paired test PC")
        self.assertEqual(marker.detail.text, "Shared value comes from this paired computer")

        held = settings_sync.held_stamps(self.window.controller.cfg.same_stamps,
                                         self.window.controller.cfg.same_set_at,
                                         self.window.controller.cfg.same_by)
        held["resistance_px"] = (101, self.window.own_id())
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["same_stamps"] = settings_sync.stored_stamps(held)
        self.window.controller.apply_settings(self.store.save(raw))
        self.window._show_same()
        self.assertEqual(marker.words.text, "Set here")

        raw["same_groups"] = []
        raw["same_on_both"] = False
        self.window.controller.apply_settings(self.store.save(raw))
        self.window._show_same()
        self.assertTrue(marker.chip.isHidden())
        self.assertIn("Turning on copies this Mac's crossing", marker.detail.text)

    def test_local_change_to_following_design_sends_and_offers_undo(self):
        self.take_over_design()

        marker = self.window.same_markers["design"]
        self.assertEqual(marker.words.text, "Set here just now")
        self.assertFalse(marker.undo_button.view.isHidden())
        self.assertEqual(self.sent[-1]["design"]["effect_length"], "short")

    def test_undo_restores_previous_design_value_and_sends_it(self):
        self.take_over_design()
        self.window._undo_same("design")
        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "normal")
        self.assertEqual(self.sent[-1]["design"]["effect_length"], "normal")
        self.assertEqual(self.window.same_markers["design"].words.text, "Set here")

    def test_undo_offer_expires_using_injected_clock(self):
        self.window._set_same_groups(["design"])
        clock = mock.Mock(return_value=5.0)
        self.window._same_undo = settings_sync.UndoSlot(clock)
        self.window._same_undo.offer("design", {"effect_length": "normal"})
        self.window._show_same()
        marker = self.window.same_markers["design"]
        self.assertFalse(marker.undo_button.view.isHidden())
        clock.return_value += settings_sync.UNDO_SECONDS
        self.window._show_same()
        self.assertTrue(marker.undo_button.view.isHidden())

    def test_undo_offer_ends_when_leaving_its_page(self):
        self.window._set_same_groups(["design"])
        self.window._same_undo.offer("design", {"effect_length": "normal"})
        target = next(key for key in self.window.pages if key != self.window.page)
        self.window._select_page(target)
        self.assertIsNone(self.window._same_undo.group)

    def test_arriving_design_change_clears_its_undo_offer(self):
        self.pair_sources(PEER)
        self.window._set_same_groups(["design"])
        self.window._same_undo.offer("design", {"effect_length": "normal"})
        data = settings_sync.message_data(True, 200, {"effect_length": "long"}, by=PEER,
                                          groups=["design"])
        self.window.apply_same(data, peer=PEER)
        self.assertIsNone(self.window._same_undo.group)
        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "long")

    def test_revert_restores_the_saved_values_and_announces_them(self):
        self.pair_sources(PEER)
        data = settings_sync.message_data(True, 100, {"resistance_px": 60}, by=PEER,
                                          groups=["crossing"])
        self.window.apply_same(data, peer=PEER)
        self.assertTrue(settings_sync.snapshot_available(self.store.current().get("same_before_sync")))

        self.window.revertSame_(None)

        self.assertEqual(self.window.controller.cfg.crossing["resistance_px"], 120)
        self.assertEqual(self.window.controller.cfg.same_groups, ["crossing"])
        self.assertEqual(self.sent[-1]["crossing"]["resistance_px"], 120)

    def test_revert_restores_shortcut_in_the_canonical_settings_field(self):
        self.pair_sources(PEER)
        data = settings_sync.message_data(True, 100, {"shortcut": False}, by=PEER,
                                          groups=["shortcut"])
        self.window.apply_same(data, peer=PEER)
        self.assertFalse(self.store.current()["shortcut"])

        self.window.revertSame_(None)

        self.assertTrue(self.store.current()["shortcut"])

    def test_revert_clears_a_first_remote_label_with_a_new_stamp(self):
        self.pair_sources(PEER)
        data = settings_sync.message_data(True, 100, by=PEER, groups=["names"], names={
            PEER: {"label": "Named here", "set_at": 100, "by": PEER},
        })
        self.window.apply_same(data, peer=PEER)
        entry = next(item for item in self.store.current()["peers"] if item["id"] == PEER)
        self.assertEqual(entry["label"], "Named here")

        self.window.revertSame_(None)

        restored = next(item for item in self.store.current()["peers"] if item["id"] == PEER)
        self.assertEqual(restored["label"], "")
        self.assertGreater(restored["label_set_at"], 100)

    def test_legacy_off_state_stays_off_when_announced_to_a_group_peer(self):
        self.window.controller.cfg.same_groups = ["design"]
        self.window.apply_same({"on": False, "set_at": 100, "by": PEER}, peer=None)

        self.assertFalse(self.window.same_state()["on"])
        self.assertEqual(self.window.same_state()["groups"], ["design"])

    def test_revert_keeps_the_current_trigger_when_a_jump_chord_now_uses_it(self):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["trigger_key"] = "alt_r"
        self.window.controller.apply_settings(self.store.save(raw))
        original_groups = list(self.window.controller.cfg.same_groups)
        data = settings_sync.message_data(True, 100, {"trigger_key": "f13"}, by=PEER,
                                          groups=["shortcut"])
        self.window.apply_same(data, peer=PEER)
        settings = self.store.current()
        settings["peers"][0]["jump_key"] = "alt+cmd+3"
        self.store.save_settings(settings)

        self.window.revertSame_(None)

        self.assertEqual(self.window.controller.cfg.trigger_key, "f13")
        self.assertEqual(self.window.controller.cfg.same_groups, ["shortcut"])

    def test_older_settings_peer_without_layout_capability_shows_group_note(self):
        self.window._design_peer_caps = lambda: {PEER: {"settings"}}

        self.window._show_same()

        self.assertFalse(self.window.same_old_note.view.isHidden())

    def test_full_screen_hold_switch_names_this_macs_edges(self):
        self.assertEqual(self.window.hold_box.words.text, "Hold this Mac's edges while an app on it is full screen")
    def test_this_machines_design_state_is_sent_even_when_same_is_off(self):
        data = self.window.same_state()

        self.assertFalse(data["on"])
        self.assertEqual(set(data["design_sync"]["values"]), set(settings_sync.FOLLOW_KEYS))
        self.assertEqual(data["design_sync"]["values"]["effect_size"], "medium")

    def test_a_followed_machine_changes_this_design_and_this_mac_announces_its_own_state(self):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["design_follow_peer"] = PEER
        self.window.controller.apply_settings(self.store.save(raw))
        received = settings_sync.message_data(
            False, 50, by=PEER,
            design_state={"set_at": 100, "by": PEER,
                          "values": {"effect_length": "long", "effect_size": "large"}},
        )

        self.window.apply_same(received, peer=PEER)

        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "long")
        self.assertEqual(self.window.size_select.value, "large")
        self.assertGreater(self.window.controller.cfg.design_set_at, 100)
        self.assertEqual(self.window.controller.cfg.design_by, self.window.own_id())
        self.assertTrue(self.sent)
        self.assertEqual(self.sent[-1]["design_sync"]["values"]["effect_length"], "long")
        self.assertEqual((self.sent[-1]["design_sync"]["set_at"], self.sent[-1]["design_sync"]["by"]),
                         (self.window.controller.cfg.design_set_at, self.window.own_id()))

    def test_a_design_state_in_a_malformed_settings_envelope_is_dropped_whole(self):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["design_follow_peer"] = PEER
        self.window.controller.apply_settings(self.store.save(raw))
        state = {"set_at": 100, "by": PEER, "values": {"effect_length": "long"}}

        for outer in ({"on": "no"}, {"set_at": True}, {"by": "not an id"}):
            data = settings_sync.message_data(False, 50, by=PEER, design_state=state)
            data.update(outer)
            self.window.apply_same(data, peer=PEER)

        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "normal")
        self.assertNotIn(PEER, self.window._design_states)
        self.assertEqual(self.sent, [])

    def test_follow_accepts_the_leaders_next_change_after_this_mac_reannounces(self):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["design_follow_peer"] = PEER
        raw["design_set_at"] = 50
        raw["design_by"] = PEER
        self.window.controller.apply_settings(self.store.save(raw))

        self.window._receive_design(settings_sync.message_data(
            False, 50, by=PEER,
            design_state={"set_at": 100, "by": PEER, "values": {"effect_length": "long"}},
        ), PEER)
        self.window._receive_design(settings_sync.message_data(
            False, 51, by=PEER,
            design_state={"set_at": 101, "by": PEER, "values": {"effect_length": "short"}},
        ), PEER)

        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "short")
        self.assertGreater(self.window.controller.cfg.design_set_at, 101)
        self.assertEqual(self.window.controller.cfg.design_by, self.window.own_id())
        self.assertEqual(self.sent[-1]["design_sync"]["values"]["effect_length"], "short")
        self.assertEqual((self.sent[-1]["design_sync"]["set_at"], self.sent[-1]["design_sync"]["by"]),
                         (self.window.controller.cfg.design_set_at, self.window.own_id()))

    def test_same_on_design_change_is_announced_with_a_new_local_design_stamp(self):
        self.pair_sources(HIGH)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["same_on_both"] = True
        raw["same_groups"] = list(settings_sync.ALL_GROUPS)
        raw["same_set_at"] = 10
        raw["same_by"] = PEER
        raw["design_set_at"] = 20
        raw["design_by"] = self.window.own_id()
        raw["crossing"]["effect_length"] = "short"
        self.window.controller.apply_settings(self.store.save(raw))
        incoming = settings_sync.message_data(
            True, 11, values={"effect_length": "long"}, by=HIGH,
            design_state={"set_at": 100, "by": HIGH, "values": {"effect_length": "long"}},
        )

        self.window.apply_same(incoming, peer=HIGH)

        cfg = self.window.controller.cfg
        self.assertEqual(cfg.crossing["effect_length"], "long")
        self.assertGreater(cfg.design_set_at, 100)
        self.assertEqual(cfg.design_by, self.window.own_id())
        self.assertEqual(self.sent[-1]["design_sync"]["set_at"], cfg.design_set_at)
        self.assertNotEqual(self.sent[-1]["design_sync"]["by"], HIGH)

    def test_same_off_from_another_machine_resumes_the_cached_followed_design(self):
        self.pair_sources(PEER, HIGH)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["same_on_both"] = True
        raw["same_groups"] = list(settings_sync.ALL_GROUPS)
        raw["same_set_at"] = 10
        raw["same_by"] = HIGH
        raw["design_follow_peer"] = PEER
        raw["crossing"]["effect_length"] = "short"
        self.window.controller.apply_settings(self.store.save(raw))
        self.window._design_states[PEER] = {
            "set_at": 100, "by": PEER, "values": {"effect_length": "long"},
        }
        incoming = settings_sync.message_data(False, 11, by=HIGH)

        self.window.apply_same(incoming, peer=HIGH)

        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "long")
        self.assertEqual(self.sent[-1]["design_sync"]["values"]["effect_length"], "long")
        self.assertEqual((self.sent[-1]["design_sync"]["set_at"], self.sent[-1]["design_sync"]["by"]),
                         (self.window.controller.cfg.design_set_at, self.window.own_id()))

    def test_same_on_all_machines_takes_precedence_without_clearing_following(self):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw.update(design_follow_peer=PEER, same_on_both=True, same_set_at=100,
                   same_groups=list(settings_sync.ALL_GROUPS))
        self.window.controller.apply_settings(self.store.save(raw))
        received = settings_sync.message_data(
            True, 101, settings_sync.mac_values(raw), by=PEER,
            design_state={"set_at": 202, "by": PEER, "values": {"effect_length": "long"}},
        )

        self.window.apply_same(received, peer=PEER)

        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "normal")
        self.assertEqual(self.window.controller.cfg.design_follow_peer, PEER)

    def follow(self, **crossing):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["design_follow_peer"] = PEER
        # A preset set alone would lose to the held slider value when the store resolves them.
        raw["crossing"].update(settings_sync._with_continuous(crossing))
        self.window.controller.apply_settings(self.store.save(raw))
        self.window._load_shared(raw)
        self.window._refresh_design_follow()

    def followed_controls(self):
        w = self.window
        return [w.length_select, w.size_select, w.frame_rate_select, w.landing_box, w.glow_style_select,
                w.switch_style_select]

    def test_following_locks_the_followed_design_controls_under_a_banner(self):
        self.follow()

        self.assertFalse(any(control.enabled for control in self.followed_controls()))
        self.assertFalse(self.window.glow_colour_select.enabled)
        self.assertTrue(self.window.glow_box.enabled)
        self.assertFalse(self.window.follow_banner.isHidden())
        self.assertEqual(self.window.follow_banner_label.text, "Matching Paired test PC's design")

    def test_a_click_on_a_locked_control_changes_nothing_and_keeps_following(self):
        self.follow(effect_length="long")
        self.sent.clear()
        slider = self.window.length_select.slider
        slider.keyDown_(mock.Mock(keyCode=lambda: 124))
        self.window.landing_box.view.press()

        self.assertEqual(self.window.length_select.value, "long")
        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "long")
        self.assertEqual(self.window.controller.cfg.design_follow_peer, PEER)
        self.assertEqual(self.sent, [])

    def test_stop_following_unlocks_the_controls_and_keeps_the_shown_design(self):
        self.follow(effect_length="long", glow_colour="ocean")

        self.window.stopFollowing_(None)

        cfg = self.window.controller.cfg
        self.assertEqual(cfg.design_follow_peer, "")
        self.assertTrue(all(control.enabled for control in self.followed_controls()))
        self.assertTrue(self.window.glow_colour_select.enabled)
        self.assertTrue(self.window.follow_banner.isHidden())
        self.assertEqual((self.window.length_select.value, cfg.crossing["effect_length"]), ("long", "long"))
        self.assertEqual((self.window.glow_colour_select.value, cfg.crossing["glow_colour"]), ("ocean", "ocean"))
        self.assertEqual(self.sent[-1]["design_sync"]["values"]["effect_length"], "long")

    def rapid_choices(self, rounds=50):
        """Native cell presses with event processing, including the debounced save."""
        import Foundation

        w = self.window
        groups = [(w.glow_style_select, lambda: w.glow_style_select.keys, w.glow_style_select.radio_cells),
                  (w.switch_style_select, lambda: w.switch_style_select.keys, w.switch_style_select.radio_cells),
                  (w.glow_colour_select, w.glow_colour_select.visible_values, w.glow_colour_select.grid_cells)]
        for i in range(rounds):
            group, values, cells = groups[i % 3]
            values = [value for value in values() if not value.startswith("custom")]
            value = values[(i // 3 + i) % len(values)]
            if group is w.glow_colour_select:
                self.assert_colours_follow_animation()
                if not group.enabled:
                    continue
            cells[value].press()
            self.assertEqual(group.value, value)
            Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
                Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.002))
        Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
            Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.6))
        crossing = w.controller.cfg.crossing
        self.assertEqual(crossing["glow_style"], w.glow_style_select.value)
        self.assertEqual(crossing["glow_colour"], w.glow_colour_select.value)
        self.assertEqual(crossing["shortcut_arrival_style"], w.switch_style_select.value)

    def assert_colours_follow_animation(self):
        """Colours grey exactly when the chosen animation takes none, with the way back shown."""
        from core.colour_catalogue import colour_role

        w = self.window
        style = w.glow_style_select.value
        supported, _note = colour_role("crossing", style, style)
        self.assertEqual(w.glow_colour_select.enabled, supported, style)
        self.assertEqual(w.colour_unlock_button.view.isHidden(), supported, style)

    def assert_design_live(self):
        self.assertTrue(all(control.enabled for control in self.followed_controls()))
        self.assert_colours_follow_animation()
        self.assertTrue(self.window.follow_banner.isHidden())
        self.assertEqual(self.window.controller.cfg.design_follow_peer, "")

    def test_rapid_style_and_colour_choices_never_lock_or_follow(self):
        self.assert_design_live()
        self.rapid_choices()
        self.assert_design_live()
        self.window._set_same_groups(["design"])
        self.assert_design_live()
        self.window._set_same_groups([])
        self.rapid_choices()
        self.assert_design_live()

    def test_rapid_choices_after_stop_following_stay_live_through_same_design_toggles(self):
        self.follow(effect_length="long")
        self.assertFalse(any(control.enabled for control in self.followed_controls()))
        self.window.stopFollowing_(None)
        self.assert_design_live()
        for _ in range(3):
            self.rapid_choices(20)
            self.assert_design_live()
            self.window._set_same_groups(["design"])
            self.assert_design_live()
            self.rapid_choices(20)
            self.window._set_same_groups([])
            self.assert_design_live()

    def test_removing_the_followed_machine_resets_the_local_selection(self):
        entry = {**settings_store.PEER_DEFAULTS, "id": PEER, "token": "peer-token", "name": "Peer",
                 "platform": "windows", "port": protocol.DEFAULT_PORT}
        self.store.add_peer(entry)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["design_follow_peer"] = PEER
        self.window.controller.apply_settings(self.store.save(raw))

        self.store.remove_peer("peer-token")
        self.window.peers_changed()

        self.assertEqual(self.window.controller.cfg.design_follow_peer, "")

    def test_a_connected_peer_that_has_not_sent_a_design_state_is_disabled(self):
        entry = {**settings_store.PEER_DEFAULTS, "id": PEER, "token": "peer-token", "name": "Old PC",
                 "platform": "windows", "port": protocol.DEFAULT_PORT}
        self.store.add_peer(entry)
        self.window._design_peer_caps = lambda: {PEER: frozenset({"settings", "design_sync"})}

        self.window._refresh_design_follow()

        cell = next(cell for value, cell in self.window.follow_select.items if value == PEER)
        self.assertFalse(cell.isEnabled())
        self.assertEqual(next(title for value, title in self.window.follow_select.choices if value == PEER), "Old PC")
        self.assertEqual(cell.toolTip(), "Design unavailable. Connect this computer and update Beamer on it.")
        self.assertEqual(self.window.follow_note.text, cell.toolTip())

    def test_status_refresh_keeps_focus_on_unchanged_design_choices(self):
        self.pair_sources(PEER)
        self.window._refresh_design_follow()
        self.window._select_page("design")
        section = next((s for s in self.window.design_sections if s.key in ("follow-design", "sharing")), None)
        if section is not None and hasattr(section, "set_open"):
            section.set_open(True)
        self.window.window.contentView().layoutSubtreeIfNeeded()
        selector = self.window.follow_select
        cell = selector.popup
        self.assertIs(cell.window(), self.window.window)
        self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
        self.assertTrue(self.window.window.makeFirstResponder_(cell))

        self.window._show_same()
        self.window._show_same()

        self.assertIs(self.window.follow_select, selector)
        self.assertEqual(self.window.window.firstResponder(), cell)

    def test_a_design_choice_becomes_enabled_when_its_state_arrives(self):
        entry = {**settings_store.PEER_DEFAULTS, "id": PEER, "token": "peer-token", "name": "Peer",
                 "platform": "windows", "port": protocol.DEFAULT_PORT}
        self.store.add_peer(entry)
        self.window._design_peer_caps = lambda: {PEER: frozenset({"settings", "design_sync"})}
        self.window._refresh_design_follow()
        before = next(cell for value, cell in self.window.follow_select.items if value == PEER)
        self.assertFalse(before.isEnabled())

        self.window._design_states[PEER] = {}
        self.window._refresh_design_follow()

        after = next(cell for value, cell in self.window.follow_select.items if value == PEER)
        self.assertTrue(after.isEnabled())

    def test_design_machine_names_follow_hide_addresses_in_choices_and_notes(self):
        entry = {**settings_store.PEER_DEFAULTS, "id": PEER, "token": "peer-token", "name": "Desk 192.0.2.70",
                 "platform": "windows", "port": protocol.DEFAULT_PORT}
        self.store.add_peer(entry)
        self.window.controller.cfg.design_follow_peer = PEER

        for hide in (False, True, False):
            with self.subTest(hide=hide):
                self.window.controller.cfg.hide_addresses = hide
                self.window._refresh_design_follow()
                title = next(title for value, title in self.window.follow_select.choices if value == PEER)
                cell = next(cell for value, cell in self.window.follow_select.items if value == PEER)
                expected = peerlist.label_for(self.store.current()["peers"], peer_id=PEER, hide=hide)
                self.assertEqual(title, expected)
                self.assertEqual(cell.title(), expected)
                self.assertEqual(self.window.follow_select.popup.accessibilityValue(), expected)
                self.assertIn(expected, self.window.follow_banner_label.text)
                if hide:
                    self.assertNotIn("192.0.2.70", self.window.follow_note.text)

    def test_design_choice_tooltip_tracks_why_a_peer_is_unavailable(self):
        entry = {**settings_store.PEER_DEFAULTS, "id": PEER, "token": "peer-token", "name": "Peer",
                 "platform": "windows", "port": protocol.DEFAULT_PORT}
        self.store.add_peer(entry)

        for caps, expected in (({PEER: {"settings", "design_sync"}}, settings_sync.DESIGN_UNAVAILABLE),
                               ({PEER: set()}, settings_sync.NEEDS_DESIGN_SYNC),
                               ({PEER: {"settings", "design_sync"}}, settings_sync.DESIGN_UNAVAILABLE)):
            with self.subTest(caps=caps), mock.patch.object(self.window, "_design_peer_caps", return_value=caps):
                self.window._refresh_design_follow()
                cell = next(cell for value, cell in self.window.follow_select.items if value == PEER)
                self.assertFalse(cell.isEnabled())
                self.assertEqual(cell.toolTip(), expected)

    def test_same_settings_notes_and_scopes_follow_hide_addresses(self):
        settings = self.store.current()
        self.store.save_settings({**settings, "peers": [{**peer, "name": "Desk 192.0.2.70"}
                                                       for peer in settings["peers"]]})
        raw = settings_store.config_to_raw(self.store.load())
        raw["same_on_both"] = True
        raw["same_groups"] = list(settings_sync.ALL_GROUPS)
        self.window.controller.apply_settings(self.store.save(raw))

        for hide in (False, True, False):
            with self.subTest(hide=hide):
                self.window.controller.cfg.hide_addresses = hide
                self.window._show_same()
                expected = next(iter(peerlist.labels(self.store.current()["peers"], hide=hide).values()))
                groups = settings_sync.normalise_groups(self.window.controller.cfg.same_groups)
                self.assertEqual(self.window.same_note.text, settings_sync.group_note(groups, True))
                for page in ("design", "crossing"):
                    self.assertEqual(self.window.scope_labels[page].text,
                                     settings_sync.scope(page, expected, True, pages.SCOPE[page], "mac", groups=groups))
                if hide:
                    self.assertNotIn("192.0.2.70", self.window.same_note.text)
                    self.assertTrue(all("192.0.2.70" not in label.text for label in self.window.scope_labels.values()))

    def test_the_pcs_settings_arrive_and_this_macs_own_stay(self):
        legacy = self.store.current()["peers"][0]
        self.store.add_peer({**settings_store.PEER_DEFAULTS, "id": PEER, "token": PAIRED_TOKEN,
                             "name": "Paired test PC", "host": "192.0.2.20", "platform": "windows",
                             "port": protocol.DEFAULT_PORT, "side": "left", "linked": True,
                             "jump_key": "ctrl+shift+f8"}, replaced=legacy)
        self.store.set_ways(PEER, methods=["edge", "notch"], parts=list(ways.PARTS), corner="top_left")
        self.window.controller.apply_settings(self.store.load())
        before = self.store.current()
        own_row = copy.deepcopy(profiles.in_force(before)[0])
        self.assertFalse(profiles.same_ways_on(before))
        self.assertTrue(own_row[PEER]["ways"]["edge"])
        self.assertTrue(own_row[PEER]["ways"]["notch"])
        self.assertEqual(self.window.controller.cfg.crossing["methods"], ["shortcut", "edge", "notch"])
        local_ways = {peer["id"]: (copy.deepcopy(peer.get("ways")), peer.get("jump_key"))
                      for peer in before["peers"]}
        self.window.apply_same(pc_message(True, 100), peer=PEER)
        cfg = self.window.controller.cfg
        self.assertTrue(cfg.same_on_both)
        self.assertEqual(cfg.crossing["methods"], ["edge", "notch"])
        self.assertFalse(profiles.same_ways_on(self.store.current()))
        self.assertEqual(profiles.in_force(self.store.current())[0], own_row)
        self.assertFalse(self.store.current()["shortcut"])
        self.assertEqual((cfg.crossing["glow_style"], cfg.crossing["effect_length"]), ("beam", "long"))
        self.assertEqual((cfg.trigger_key, cfg.trigger_style, cfg.double_tap_ms), ("cmd_r", "hold", 400))
        self.assertEqual(self.store.load().crossing["glow_colour"], "ocean")
        self.assertEqual(self.window.glow_style_select.value, "beam")
        self.assertEqual(self.window.resistance_ruler.value, 60)
        self.assertTrue(self.window.same_checks["crossing"].value)
        self.assertEqual({peer["id"]: (peer.get("ways"), peer.get("jump_key"))
                          for peer in self.store.current()["peers"]}, local_ways)

    def test_arriving_settings_leave_a_half_typed_address_and_the_pairing_card(self):
        self.window.host_field.setStringValue_("192.0.2.99")
        self.window.panel._say("That code was not accepted.", "fault")
        self.window.apply_same(pc_message(True, 100))
        self.assertEqual(self.window.host_field.stringValue(), "192.0.2.99")
        self.assertEqual(self.window.panel.pair_status.text, "That code was not accepted.")

    def test_the_hold_switch_reaches_the_controller_before_the_debounce(self):
        self.window.hold_box.value = True
        self.window.controller.full_screen_app = "Game"
        self.window.hold_box._toggle()
        self.assertIs(self.window.controller.cfg.crossing["hold_full_screen"], False)
        self.assertIsNone(self.window.controller.full_screen_app)
        self.window.hold_box._toggle()
        self.assertEqual(self.window.controller.full_screen_app, "Game")

    def test_settings_arriving_from_the_pc_leave_the_hold_switch_as_chosen(self):
        self.window.hold_box.value = True
        self.window.hold_box._toggle()
        self.window.apply_same(pc_message(True, 100))
        self.assertFalse(self.window.hold_box.value)
        self.window._apply_settings()
        self.assertFalse(self.store.load().crossing["hold_full_screen"])

    def test_an_older_message_changes_nothing(self):
        self.window.apply_same(pc_message(True, 100))
        self.window.apply_same(pc_message(True, 90, glow_style="glow"))
        self.assertEqual(self.window.controller.cfg.crossing["glow_style"], "beam")

    def test_turning_it_on_here_sends_this_macs_values(self):
        self.window._set_same(True)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0]["on"])
        self.assertIs(self.sent[0]["crossing"]["shortcut"], True)

    def test_a_change_here_while_on_is_sent_and_one_to_this_macs_own_is_not(self):
        self.window._set_same(True)
        self.sent.clear()
        self.window.notch_after_select.value = 3000
        self.window._apply_settings()
        self.assertEqual(self.sent, [])
        self.window.length_select.value = "short"
        self.window._apply_settings()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["design"]["effect_length"], "short")

    def test_a_shared_change_here_stamps_only_that_value_and_sends_the_stamps(self):
        self.window._set_same(True)
        own = self.store.current()["machine_id"]
        before = dict(self.window.controller.cfg.same_stamps)
        self.assertEqual(set(before), set(settings_sync.STAMPED_KEYS), "the seed is stored when Same changes")
        self.sent.clear()
        self.window.length_select.value = "short"
        self.window._apply_settings()
        stamps = self.store.load().same_stamps
        changed = {key for key in stamps if stamps[key] != before[key]}
        self.assertEqual(changed, {"effect_length", "effect_pace"})
        self.assertEqual(stamps["effect_length"][1], own)
        self.assertGreater(stamps["effect_length"][0], max(stamp for stamp, _by in before.values()))
        sent = self.sent[-1]
        self.assertEqual(sent["stamps"]["effect_length"], stamps["effect_length"])
        self.assertEqual(sent["stamps"]["glow_colour"], before["glow_colour"])
        self.assertGreaterEqual(sent["set_at"], stamps["effect_length"][0])

    def test_a_change_here_while_off_is_stamped_and_kept_over_an_older_group_value(self):
        self.window.length_select.value = "short"
        self.window._apply_settings()
        stamp = self.window.controller.cfg.same_stamps["effect_length"]
        self.assertEqual(stamp[1], self.store.current()["machine_id"])
        self.sent.clear()
        self.window.apply_same(pc_message(True, 100))
        cfg = self.window.controller.cfg
        self.assertTrue(cfg.same_on_both)
        self.assertEqual(cfg.crossing["effect_length"], "short")
        self.assertEqual(cfg.crossing["glow_style"], "beam")
        self.assertEqual(cfg.same_stamps["effect_length"], stamp)
        self.assertEqual(cfg.same_stamps["glow_style"], [100, ""])
        self.assertEqual(self.sent[-1]["design"]["effect_length"], "short", "the newer value is answered")

    def test_a_design_change_while_off_announces_its_local_design_state(self):
        self.window.length_select.value = "short"
        self.window._apply_settings()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.sent[0]["on"])
        self.assertEqual(self.sent[0]["design_sync"]["values"]["effect_length"], "short")

    def test_changing_size_redraws_the_shared_design_preview(self):
        from unittest import mock

        stills = [mock.Mock() for _ in self.window.effect_stills]
        self.window.effect_stills = stills
        with mock.patch.object(self.window.previews, "repaint") as repaint:
            self.window.size_select.value = "small"
            self.window._reflect()
        self.assertTrue(stills)
        for still in stills:
            still.setNeedsDisplay_.assert_called_once_with(True)
        repaint.assert_called_once_with()

    def test_an_old_pc_keeps_the_picker_enabled_and_shows_the_compatibility_note(self):
        self.window._set_same(True)
        bring_up(self.window.controller, caps=("clipboard",))
        self.assertIs(self.window.controller.peer_settings, False)
        self.window._show_same()
        self.assertTrue(self.window.same_checks["crossing"].value)
        self.assertTrue(self.window.same_checks["crossing"].enabled)
        self.assertFalse(self.window.same_old_note.view.isHidden())

    def test_names_only_keeps_design_following_and_local_scope(self):
        self.pair_sources(PEER)
        local_resistance = self.window.controller.cfg.crossing["resistance_px"]
        local_drag_guard = self.window.controller.cfg.crossing["block_while_dragging"]
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw.update(same_on_both=True, same_groups=["names"], design_follow_peer=PEER)
        self.window.controller.apply_settings(self.store.save(raw))
        self.window._design_states[PEER] = {"set_at": 100, "by": PEER, "values": {"effect_length": "long"}}
        self.window._apply_followed_design(force=True)
        self.window._show_same()
        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "long")
        self.assertEqual(self.window.controller.cfg.crossing["resistance_px"], local_resistance)
        self.assertEqual(self.window.controller.cfg.crossing["block_while_dragging"], local_drag_guard)
        self.assertEqual(self.window.resistance_ruler.value, local_resistance)
        self.assertEqual(self.window.scope_labels["design"].text, pages.SCOPE["design"])
        self.assertEqual("Shares names with compatible paired computers.", self.window.same_note.text)

    def test_revert_restores_this_machines_name_and_shares_it(self):
        self.pair_sources(PEER)
        own = self.window.own_id()
        original = self.store.current()["name"]
        data = settings_sync.message_data(True, 100, by=PEER, groups=["names"],
            names={own: {"label": "Remote name", "set_at": 100, "by": PEER}})
        self.window.apply_same(data, peer=PEER)
        self.assertEqual(self.store.current()["name"], "Remote name")
        self.window.revertSame_(None)
        self.assertEqual(self.store.current()["name"], original)
        self.assertTrue(self.window.controller.cfg.same_on_both)
        self.assertEqual(self.sent[-1]["names"][own]["label"], original)

    def test_stale_names_policy_cannot_rename_after_names_was_deselected(self):
        self.pair_sources(PEER)
        self.window.apply_same(settings_sync.message_data(True, 200, by=PEER, groups=["crossing"]), peer=PEER)
        self.window.apply_same(settings_sync.message_data(True, 100, by=PEER, groups=["names"],
            names={PEER: {"label": "Delayed", "set_at": 300, "by": PEER}}), peer=PEER)
        entry = next(item for item in self.store.current()["peers"] if item["id"] == PEER)
        self.assertNotEqual(entry.get("label"), "Delayed")

    def test_a_remote_selection_that_drops_design_resumes_the_cached_leader(self):
        self.pair_sources(PEER, HIGH)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw.update(same_on_both=True, same_groups=["design"], same_set_at=10,
                   design_follow_peer=PEER)
        self.window.controller.apply_settings(self.store.save(raw))
        self.window._design_states[PEER] = {"set_at": 100, "by": PEER, "values": {"effect_length": "long"}}
        self.window._followed_version = (PEER, 100, PEER)
        self.window.apply_same(settings_sync.message_data(True, 11, by=HIGH, groups=["names"]), peer=HIGH)
        self.assertEqual(self.window.controller.cfg.crossing["effect_length"], "long")

    def test_selection_only_revert_keeps_a_later_local_design_edit(self):
        self.pair_sources(PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw.update(same_on_both=True, same_groups=["crossing"], same_set_at=10)
        self.window.controller.apply_settings(self.store.save(raw))
        self.window.apply_same(settings_sync.message_data(True, 11, by=PEER, groups=["design"]), peer=PEER)
        raw = settings_store.config_to_raw(self.window.controller.cfg)
        raw["crossing"]["glow_colour"] = "ocean"
        self.window.controller.apply_settings(self.store.save(raw))
        self.window.revertSame_(None)
        self.assertEqual(self.window.controller.cfg.same_groups, ["crossing"])
        self.assertEqual(self.window.controller.cfg.crossing["glow_colour"], "ocean")

    def test_a_peers_same_state_is_forwarded_with_this_macs_own_design_state(self):
        self.pair_sources(PEER)
        data = pc_message(True, 100, by=PEER)
        self.window.apply_same(data, peer=PEER)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual({key: value for key, value in self.sent[0].items() if key != "design_sync"}, data)
        self.assertNotEqual(self.sent[0]["design_sync"]["by"], PEER)
        self.assertEqual(self.sources, [PEER])

    def test_who_made_the_change_is_kept_with_it(self):
        self.pair_sources(PEER)
        self.window.apply_same(pc_message(True, 100, by=PEER), peer=PEER)
        self.assertEqual(self.window.controller.cfg.same_by, PEER)
        self.assertEqual(self.store.load().same_by, PEER)

    def test_a_change_made_here_says_it_was_made_by_this_mac(self):
        self.window._set_same(True)
        own = self.store.current()["machine_id"]
        self.assertEqual(self.sent[0]["by"], own)
        self.assertEqual(self.window.controller.cfg.same_by, own)

    def test_the_same_second_from_a_larger_id_is_taken_and_from_a_smaller_is_not(self):
        self.pair_sources(PEER, LOW, HIGH)
        self.window.apply_same(pc_message(True, 100, by=PEER, glow_style="beam"), peer=PEER)
        self.window.apply_same(pc_message(True, 100, by=LOW, glow_style="glow"), peer=LOW)
        self.assertEqual(self.window.controller.cfg.crossing["glow_style"], "beam")
        self.window.apply_same(pc_message(True, 100, by=HIGH, glow_style="glow"), peer=HIGH)
        self.assertEqual(self.window.controller.cfg.crossing["glow_style"], "glow")
        self.assertEqual(self.window.controller.cfg.same_by, HIGH)

    def test_the_copy_that_arrives_over_the_second_link_changes_nothing_and_is_not_sent_on(self):
        self.pair_sources(PEER)
        data = pc_message(True, 100, by=PEER)
        self.window.apply_same(data, peer=PEER)
        self.window.apply_same(data, peer=PEER)
        self.assertEqual(len(self.sent), 1)

    def test_an_unpaired_source_cannot_change_or_forward_settings(self):
        before = settings_store.config_to_raw(self.window.controller.cfg)
        self.window.apply_same(pc_message(True, 100, by=HIGH), peer=HIGH)
        self.assertEqual(settings_store.config_to_raw(self.window.controller.cfg), before)
        self.assertEqual(self.sent, [])
        self.assertNotIn(HIGH, self.window._design_states)

    def test_master_table_lists_all_groups_and_explains_its_override(self):
        self.window._show_same()
        self.assertEqual(tuple(self.window.same_table_states), settings_sync.MASTER_GROUPS)
        self.assertEqual(self.window.same_count.text, "0 of 5 groups shared.")
        self.assertIn("Overrides every page's own choice", self.window.same_warning_text.text)
        self.assertEqual(self.window.same_table_states["ways"][1].text, "Off")

    def test_same_controls_fit_the_minimum_window_width(self):
        self.window.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        for page in ("readiness", "crossing", "design", "computers"):
            self.window._select_page(page)
            self.window.window.contentView().layoutSubtreeIfNeeded()
        content = self.window.window.contentView()
        content_width = content.bounds().size.width
        views = [self.window.same_master_switch.view, self.window.same_warning,
                 self.window.same_table, self.window.crossing_same_marker.view,
                 self.window.shortcut_same_marker.view, self.window.design_shared_heading,
                 self.window.design_same_marker.view, self.window.names_same_marker.view]
        for view in views:
            rect = view.convertRect_toView_(view.bounds(), content)
            self.assertGreaterEqual(rect.origin.x, -1)
            self.assertLessEqual(rect.origin.x + rect.size.width, content_width + 1)


if __name__ == "__main__":
    unittest.main()
