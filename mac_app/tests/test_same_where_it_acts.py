"""Check settings sharing where the setting acts:
each switch on the module it governs, the Following marker, the master on Settings sharing, and a
take-over with Undo, proved by real clicks and keys in the window built offscreen, never put on screen.
BEAMER_RENDERS=<folder> also writes the window in each state, in both appearances, at 640 and 1100 pt."""

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import AppKit  # noqa: E402

AppKit.NSApplication.sharedApplication()

import kvm_bridge_app  # noqa: E402
import settings_store  # noqa: E402
import theme  # noqa: E402
from bridge_fakes import PAIRED_TOKEN, stop_controller  # noqa: E402
from core import crossing_state, profiles, protocol, settings_sync  # noqa: E402
from design_offscreen import settle  # noqa: E402
from fake_link import FakeLink  # noqa: E402
from test_click_focus import key  # noqa: E402
import test_row_interaction as row_interaction  # noqa: E402
from wake import WakingController  # noqa: E402

PEER = protocol.id_text(bytes(range(1, 17)))
PAGES = {"crossing": "crossing", "shortcut": "crossing", "design": "design", "names": "computers"}


class SameWhereItActsTests(unittest.TestCase):
    click = row_interaction.RowInteractionTests.click
    wait = row_interaction.RowInteractionTests.wait

    def setUp(self):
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
        raw["crossing"]["methods"] = ["shortcut", "edge"]
        path.write_text(json.dumps(raw))
        self.store = settings_store.SettingsStore(path)
        logger = logging.getLogger("test-same-where-it-acts")
        from mac_app.tests import tcc_guard
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup, shell_windows=[])
        controller = WakingController(self.store.load(), logger=logger, link_factory=FakeLink,
                                      book=self.store.book())
        self.addCleanup(stop_controller, controller)
        self.control = kvm_bridge_app.ControlWindow.alloc().initWithController_settingsStore_logger_(
            controller, self.store, logger)
        from test_window_geometry import preload_pages
        preload_pages(self.control)
        self.window = self.control.window
        self.addCleanup(self.control.appearance_watch.stop)
        self.addCleanup(self.window.setContentView_, None)
        self.addCleanup(self.window.close)
        self.addCleanup(self.control.previews.stop)
        self.window.setFrame_display_(((100000, 100000), (1100, 980)), False)
        self.sent = []
        self.control.controller.send_settings = lambda data, source=None: self.sent.append(data) or True
        self.store.add_peer({**settings_store.PEER_DEFAULTS, "id": PEER, "token": "test-peer",
                             "name": "Desktop PC", "host": "192.0.2.21", "platform": "windows",
                             "port": protocol.DEFAULT_PORT})
        self.control._show_same()
        settle(self.window)

    def cfg(self):
        return self.control.controller.cfg

    def save(self, **fields):
        raw = settings_store.config_to_raw(self.cfg())
        raw.update(fields)
        self.control.controller.apply_settings(self.store.save(raw))
        self.control._show_same()
        settle(self.window)

    def stamp(self, group, by):
        if group == "names":
            settings = self.store.current()
            if by == PEER:
                peer = next(entry for entry in settings["peers"] if entry["id"] == PEER)
                peer.update(label="Desktop PC", label_set_at=100, label_by=PEER)
            else:
                settings.update(name_set_at=200, name_by=self.control.own_id())
            self.store.save_settings(settings)
            self.control._show_same()
            settle(self.window)
            return
        held = settings_sync.held_stamps(self.cfg().same_stamps, self.cfg().same_set_at, self.cfg().same_by)
        for item in settings_sync.GROUP_KEYS[group]:
            held[item] = (100 if by == PEER else 200, by)
        self.save(same_stamps=settings_sync.stored_stamps(held))

    def follow(self, group):
        self.save(same_on_both=True, same_groups=[group])
        self.stamp(group, PEER)

    def selected(self):
        ways = ("ways",) if profiles.same_ways_on(self.store.current()) else ()
        return tuple(settings_sync.normalise_groups(self.cfg().same_groups)) + ways

    def resistance(self):
        return self.cfg().crossing["resistance_px"]

    def visible(self, view):
        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertIs(view.window(), self.window)

    def press_right(self, view):
        self.window.makeFirstResponder_(view)
        right = AppKit.NSRightArrowFunctionKey
        view.keyDown_(key(self.window, right, 124))
        # A ruler saves once it has been still for a moment (ControlWindow._changed).
        self.wait(0.6)
        settle(self.window)

    def assert_marker_states(self, group):
        self.follow(group)
        self.control._select_page(PAGES[group])
        settle(self.window)
        marker = self.control.same_markers[group]
        self.visible(marker.detail.view if group == "design" else marker.chip)
        self.assertEqual(marker.words.text, "Following Desktop PC")
        self.assertEqual(marker.words.ink, "ink")
        self.assertTrue(marker.chip.layer().backgroundColor().isEqual_(theme.cg("signal_dim")))
        self.assertTrue(marker.chip.layer().borderColor().isEqual_(theme.cg("rule")))
        self.assertEqual(marker.detail.text, "Shared value comes from this paired computer")
        self.stamp(group, self.control.own_id())
        self.assertEqual(marker.words.text, "Set here")
        self.save(same_on_both=False, same_groups=[])
        self.assertTrue(marker.chip.isHidden())
        self.assertIn("Turning on copies", marker.detail.text)
        self.assertIn("Desktop PC", marker.detail.text)

    def test_S01_crossing_marker_follows_the_newest_stamp(self):
        self.assert_marker_states("crossing")

    def test_S02_shortcut_marker_follows_the_newest_stamp(self):
        self.assert_marker_states("shortcut")

    def test_S03_design_marker_follows_the_newest_stamp(self):
        self.assert_marker_states("design")

    def test_S04_names_marker_follows_the_newest_stamp(self):
        self.assert_marker_states("names")

    def test_search_expands_grouped_disclosures_on_the_target_page(self):
        control = self.control
        control._select_page("crossing")
        help_row = control.crossing_page.grouped_help
        search = control.settings_filter
        entry = next(entry for entry in search.entries()
                     if entry.page == "crossing" and entry.key == "crossing:ways")
        if hasattr(help_row, "is_open"):
            self.assertFalse(help_row.is_open)
            search.open_result(entry)
            self.assertTrue(help_row.is_open)
        else:
            # Short help is fine print in place: search lands on it already shown.
            search.open_result(entry)
            self.assertFalse(help_row.view.isHiddenOrHasHiddenAncestor())

    def assert_module_switch(self, group):
        self.control._select_page(PAGES[group])
        settle(self.window)
        switch = self.control.same_checks[group]
        self.visible(switch.view)
        self.assertTrue(switch.enabled)
        self.sent.clear()
        self.click(switch.view)
        self.assertEqual(list(self.cfg().same_groups), [group])
        self.assertTrue(switch.value)
        self.assertTrue(self.sent)
        self.click(switch.view)
        self.assertEqual(list(self.cfg().same_groups), [])
        self.assertFalse(switch.value)

    def test_S05_crossing_switch_changes_only_crossing(self):
        self.assert_module_switch("crossing")

    def test_S06_shortcut_switch_changes_only_shortcut(self):
        self.assert_module_switch("shortcut")

    def test_S07_design_switch_changes_only_design(self):
        self.assert_module_switch("design")

    def test_S08_names_switch_changes_only_names(self):
        self.assert_module_switch("names")

    def test_S09_master_selects_everything_from_off_and_some_and_nothing_from_all(self):
        self.control._select_page("computers")
        settle(self.window)
        count = self.control.same_count.view
        row = count.superview()
        for width in (640, 900):
            with self.subTest(width=width):
                self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(self.window)
                count_frame = count.alignmentRectForFrame_(count.frame())
                self.assertGreater(count_frame.size.width, 0)
                self.assertGreater(count_frame.size.height, 0)
                self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(row.bounds(), -.5, -.5), count_frame))
                # Grouped Readiness places the count below the header, beside no switch.
                header = row.arrangedSubviews()[0]
                self.assertTrue(self.control.same_master_switch.view.isDescendantOf_(header))
                self.assertFalse(AppKit.NSIntersectsRect(count_frame, header.frame()))
        self.window.setFrame_display_(((100000, 100000), (1100, 980)), False)
        settle(self.window)
        master = self.control.same_master_switch
        self.visible(master.view)
        self.assertEqual(self.control.same_count.text, "0 of 5 groups shared.")
        self.click(master.view)
        self.assertEqual(set(self.selected()), set(settings_sync.MASTER_GROUPS))
        self.assertEqual(self.control.same_count.text, "5 of 5 groups shared.")
        self.assertTrue(master.value)
        self.click(master.view)
        self.assertEqual(self.selected(), ())
        self.save(same_on_both=True, same_groups=["crossing"])
        self.assertEqual(self.control.same_count.text, "1 of 5 groups shared.")
        self.assertFalse(master.value)
        self.click(master.view)
        self.assertEqual(set(self.selected()), set(settings_sync.MASTER_GROUPS))

    def test_S10_master_warning_names_what_a_tap_does(self):
        self.control._select_page("computers")
        settle(self.window)
        for groups in ((), ("crossing",), settings_sync.ALL_GROUPS):
            self.save(same_on_both=bool(groups), same_groups=list(groups))
            if groups == settings_sync.ALL_GROUPS:
                self.control._profile_event(crossing_state.set_same_ways, True)
                self.control._show_same()
            text = self.control.same_warning_text.text
            self.visible(self.control.same_warning)
            self.assertEqual(text, settings_sync.master_warning(self.selected(), "Desktop PC", "mac"))
            self.assertTrue(text.startswith("Overrides every page's own choice."))
            if settings_sync.master_level(self.selected()) != "all":
                self.assertIn("Desktop PC", text)
                self.assertIn("Revert", text)

    def home_link(self, group):
        self.control.sharing_more.set_open(True)
        settle(self.window)
        return self.control.same_group_rows[group].home_link.view

    def test_S11_table_names_where_each_choice_lives_and_its_state(self):
        self.follow("crossing")
        self.control._select_page("computers")
        settle(self.window)
        self.assertEqual(self.control.same_table_states["crossing"][1].text, "Following Desktop PC")
        self.assertEqual(self.control.same_table_states["design"][1].text, "Off")
        self.click(self.home_link("crossing"))
        self.assertEqual(self.control.page, "crossing")
        self.visible(self.control.crossing_same_switch.view)
        self.control._select_page("computers")
        settle(self.window)
        self.click(self.home_link("design"))
        self.assertEqual(self.control.page, "design")
        self.visible(self.control.design_same_switch.view)
        self.control._select_page("computers")
        settle(self.window)
        self.click(self.home_link("ways"))
        self.assertEqual(self.control.page, "crossing")
        self.visible(self.control.ways_switch.view)

    def take_over(self):
        self.follow("crossing")
        self.control._select_page("crossing")
        settle(self.window)
        before = self.resistance()
        self.sent.clear()
        self.press_right(self.control.push_strip)
        # The save lands once the ruler is still; the first one after a page build can be slow.
        for _ in range(5):
            if self.resistance() != before:
                break
            self.wait(0.6)
        self.assertNotEqual(self.resistance(), before)
        return before

    def test_S12_a_change_to_a_following_value_is_sent_and_offers_undo(self):
        self.take_over()
        self.assertTrue(any(data.get("crossing", {}).get("resistance_px") == self.resistance() for data in self.sent))
        marker = self.control.same_markers["crossing"]
        self.assertEqual(marker.words.text, "Set here just now")
        self.visible(marker.undo_button.view)

    def test_S13_undo_restores_and_sends_and_its_offer_ends(self):
        old = self.take_over()
        marker = self.control.same_markers["crossing"]
        self.sent.clear()
        self.click(marker.undo_button.view)
        self.assertEqual(self.resistance(), old)
        self.assertTrue(any(data.get("crossing", {}).get("resistance_px") == old for data in self.sent))
        self.assertTrue(marker.undo_button.view.isHidden())
        clock = mock.Mock(return_value=10.0)
        self.control._same_undo = settings_sync.UndoSlot(clock)
        self.control._same_undo.offer("crossing", {"resistance_px": old})
        self.control._show_same()
        self.assertFalse(marker.undo_button.view.isHidden())
        clock.return_value += settings_sync.UNDO_SECONDS
        self.control._show_same()
        self.assertTrue(marker.undo_button.view.isHidden())
        self.control._same_undo.offer("crossing", {"resistance_px": old})
        self.control._select_page("design")
        self.assertIsNone(self.control._same_undo.group)

    def test_S14_match_design_with_says_matching(self):
        self.assertEqual(settings_sync.following_banner("Desktop PC"), "Matching Desktop PC's design")
        source = Path(kvm_bridge_app.__file__).read_text()
        self.assertNotIn('f"Following {name}, paused', source)
        self.assertIn('f"Matching {name}, paused while Same on all computers is on."', source)

    def test_S15_controls_fit_in_both_appearances_and_both_widths(self):
        render_root = os.environ.get("BEAMER_RENDERS")
        surfaces = (("resistance", "crossing", "crossing", lambda: self.control.resistance_module.view),
                    ("shortcut", "crossing", "shortcut", lambda: self.control.shortcut_module.view),
                    ("design", "design", "design", lambda: self.control.design_shared_heading.superview()),
                    ("names", "computers", "names", lambda: self.control.panel.own_name_module_view),
                    ("sharing", "computers", "crossing", lambda: self.control.same_table.superview()))
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            for width in (640, 1100):
                self.window.setFrame_display_(((100000, 100000), (width, 980)), False)
                settle(self.window)
                for name, page, group, surface in surfaces:
                    for state in ("following", "just-now", "here", "off"):
                        if state == "off":
                            self.save(same_on_both=False, same_groups=[])
                        else:
                            self.save(same_on_both=True,
                                      same_groups=["crossing", "shortcut", "names"] if name == "sharing" else [group])
                            self.stamp(group, PEER if state == "following" else self.control.own_id())
                            if state == "just-now":
                                self.control._same_undo.offer(group, {})
                                self.control._show_same()
                        self.control._select_page(page)
                        if name == "sharing":
                            self.control.sharing_more.set_open(True)
                        settle(self.window)
                        view = surface()
                        view.scrollRectToVisible_(view.bounds())
                        settle(self.window)
                        window_frame = view.convertRect_toView_(view.bounds(), self.window.contentView())
                        self.assertLessEqual(window_frame.origin.x + window_frame.size.width,
                                             self.window.contentView().bounds().size.width + 0.5, (name, state, width))
                        marker = self.control.same_markers.get(group)
                        for child in ([marker.detail.view if group == "design" else marker.view]
                                      if marker is not None and name != "sharing" else
                                      [self.control.same_warning, self.control.same_table,
                                       self.control.same_master_switch.view]):
                            if child.isHiddenOrHasHiddenAncestor():
                                continue
                            parent = child.superview()
                            frame = (child.alignmentRectForFrame_(child.frame()) if isinstance(child, AppKit.NSTextField)
                                     else child.convertRect_toView_(child.bounds(), parent))
                            self.assertGreaterEqual(frame.origin.x, -0.5, (name, state, width))
                            self.assertLessEqual(frame.origin.x + frame.size.width,
                                                 parent.bounds().size.width + 0.5, (name, state, width))
                        if render_root:
                            root = Path(render_root)
                            root.mkdir(parents=True, exist_ok=True)
                            # Cropped from the content view, so the window's own ground is under it.
                            content = self.window.contentView()
                            rect = view.convertRect_toView_(view.bounds(), content)
                            rep = content.bitmapImageRepForCachingDisplayInRect_(rect)
                            content.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
                            data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
                            (root / f"mac-{name}-{state}-{appearance}-{width}.png").write_bytes(bytes(data))
                        self.control._same_undo.clear()


if __name__ == "__main__":
    unittest.main()
