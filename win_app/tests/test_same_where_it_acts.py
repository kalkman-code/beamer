"""Acceptance checks for Same controls in the modules whose settings they govern."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea

import kvm_bridge_win
import theme
from core import crossing_state, profiles, settings_sync, protocol
from core.tests import responder_harness as harness
from test_qtport_pages import settle

PEER = protocol.id_text(harness.B)


class SameWhereItActsTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        watcher = mock.patch.object(theme, "watch_system")
        watcher.start()
        self.addCleanup(watcher.stop)
        self.enterContext(mock.patch.object(kvm_bridge_win, '_NATIVE_PLATFORM', 'offscreen'))
        # mkdtemp, as test_same_on_both: on Windows the window still holds its files at cleanup.
        self.folder = Path(tempfile.mkdtemp())
        self.path = self.folder / "settings.json"
        # A legacy config.json migrates to one paired peer, as test_same_on_both builds it.
        (self.folder / "config.json").write_text(json.dumps({
            "host": "192.0.2.20", "port": harness.free_port(), "auth_token": "synthetic", "paired_with": "Desktop PC",
            "mac_host": "192.0.2.10", "mac_return_edge": "left", "edge_glow": True,
        }))
        self.window = kvm_bridge_win.WindowsApplication(self.path)
        self.addCleanup(self.dispose)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.show()
        self.app.processEvents()
        self.sent = []
        self.window._peer_caps = lambda: {harness.B: {"settings"}, harness.C: {"settings"}}
        self.window._send_to = lambda peer, message: self.sent.append((peer, message["data"])) or True
        self.window._refresh_window()
        self.window._select_page("crossing")
        self.app.processEvents()

    def dispose(self):
        self.window._apply_serial += 1
        self.window._closing = True
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        self.window.update_checker.stop()
        if self.window.pairing is not None:
            self.window.pairing.stop()
        self.window.server.stop()
        self.window.sender.stop()
        self.window.hooks.stop()
        self.window.tray.hide()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def click(self, widget):
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(widget)
            parent = parent.parentWidget()
        self.app.processEvents()
        self.assertTrue(widget.isVisible())
        self.assertTrue(widget.isEnabled())
        self.assertFalse(widget.visibleRegion().isEmpty())
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=widget.rect().center())
        # Section cues queue layout and scroll work across event turns.
        settle(self.app)

    def pair(self):
        from app_config import load_settings, write_settings
        settings = load_settings(self.path)
        settings["peers"][0]["id"] = PEER
        settings["peers"][0]["name"] = "Desktop PC"
        settings["peers"][0]["label"] = "Desktop PC"
        write_settings(self.path, settings)
        self.window.settings_watcher.fileChanged.emit(str(self.path))
        self.app.processEvents()

    def follow(self, group, key):
        self.pair()
        cfg = self.window._config
        if group == "names":
            from app_config import load_settings, write_settings
            settings = load_settings(self.path)
            peer = next(peer for peer in settings["peers"] if peer["id"] == PEER)
            peer.update(label="Desktop PC", label_set_at=100, label_by=PEER)
            write_settings(self.path, settings)
            cfg.same_on_both, cfg.same_groups = True, [group]
            self.window._same_controls_seen = None
            self.window._show_same()
            self.app.processEvents()
            return
        held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
        held[key] = (100, PEER)
        cfg.same_on_both = True
        cfg.same_groups = [group]
        cfg.same_stamps = settings_sync.stored_stamps(held)
        self.window._same_controls_seen = None
        self.window._show_same()
        self.app.processEvents()

    def state_source(self, group, by):
        from app_config import load_settings, save_config, write_settings
        cfg = self.window._config
        if group == "names":
            settings = load_settings(self.path)
            own = cfg.machine_id
            if by == PEER:
                peer = next(peer for peer in settings["peers"] if peer["id"] == PEER)
                peer.update(label="Desktop PC", label_set_at=101, label_by=PEER)
            else:
                settings.update(name_set_at=101, name_by=own)
            write_settings(self.path, settings)
            self.window._same_controls_seen = None
            self.window._show_same()
            self.app.processEvents()
            return
        held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
        held[settings_sync.GROUP_KEYS[group][0]] = (101, by)
        cfg.same_stamps = settings_sync.stored_stamps(held)
        save_config(self.path, cfg)
        self.window._same_controls_seen = None
        self.window._show_same()
        self.app.processEvents()

    def assert_marker_states(self, group, key):
        if key or group == "names":
            self.follow(group, key)
        else:
            self.pair()
            cfg = self.window._config
            cfg.same_on_both, cfg.same_groups = True, [group]
            self.window._same_controls_seen = None
            self.window._show_same()
        self.window._select_page({"design": "design", "names": "computers"}.get(group, "crossing"))
        self.app.processEvents()
        marker = self.window.same_markers[group]
        if group == "design":
            self.assertTrue(marker.detail.isVisible())
        else:
            self.assertTrue(marker.isVisible())
        self.assertEqual(marker.chip_text.text(), "Following Desktop PC")
        self.assertIn(f"background: {theme.colour('signal_dim')}", marker.chip.styleSheet())
        self.assertIn(f"border: 1px solid {theme.colour('rule')}", marker.chip.styleSheet())
        self.assertIn(f"color: {theme.colour('ink')};", marker.chip_text.styleSheet())
        self.assertEqual(marker.detail.text(), "Shared value comes from this paired computer")
        if key or group == "names":
            self.state_source(group, self.window._config.machine_id)
            self.assertEqual(marker.chip_text.text(), "Set here")
        self.window._config.same_on_both = False
        self.window._same_controls_seen = None
        self.window._show_same()
        self.assertFalse(marker.chip.isVisible())
        self.assertIn("Turning on copies", marker.detail.text())

    def test_S01_crossing_marker_tracks_the_newest_stamp(self):
        self.assert_marker_states("crossing", "resistance_px")

    def test_S02_shortcut_marker_tracks_the_newest_stamp(self):
        self.assert_marker_states("shortcut", "shortcut")

    def test_S03_design_marker_tracks_the_newest_stamp(self):
        self.assert_marker_states("design", "effect_length")

    def test_S04_names_marker_tracks_the_newest_stamp(self):
        self.assert_marker_states("names", None)

    def test_search_expands_grouped_disclosures_on_the_target_page(self):
        self.window._select_page("crossing")
        page = self.window._page_ledgers["crossing"]
        disclosure = page.ways_disclosure
        self.assertFalse(disclosure.is_open)
        search = self.window.settings_filter
        entry = next(entry for entry in search.entries()
                     if entry.page == "crossing" and entry.key == "crossing:ways")
        search.open_result(entry)
        self.app.processEvents()
        self.assertTrue(disclosure.is_open)

    def assert_module_switch(self, group):
        self.pair()
        self.window._set_same_groups([])
        self.window._show_same()
        self.window._select_page({"crossing": "crossing", "shortcut": "crossing",
                                  "design": "design", "names": "computers"}[group])
        settle(self.app)
        switch = self.window.same_switches[group]
        self.click(switch)
        self.assertEqual(self.window._config.same_groups, [group])
        self.assertTrue(switch.isChecked())
        self.assertTrue(self.sent)
        self.click(switch)
        self.assertNotIn(group, self.window._config.same_groups)

    def test_S05_crossing_switch_toggles_only_crossing(self):
        self.assert_module_switch("crossing")

    def test_S06_shortcut_switch_toggles_only_shortcut(self):
        self.assert_module_switch("shortcut")

    def test_S07_design_switch_toggles_only_design(self):
        self.assert_module_switch("design")

    def test_S08_names_switch_toggles_only_names(self):
        self.assert_module_switch("names")

    def test_S09_master_switch_uses_real_click_for_off_some_and_all(self):
        self.pair()
        self.window._select_page("computers")
        self.app.processEvents()
        master = self.window.same_master_switch
        self.window._set_same_groups([])
        self.window._show_same()
        self.click(master)
        self.assertEqual(set(self.window._selected_same_groups()), set(settings_sync.MASTER_GROUPS))
        self.assertEqual(self.window.same_count.text(), "5 of 5 groups shared.")
        self.window._set_same_groups(["crossing"])
        self.window._show_same()
        self.click(master)
        self.assertEqual(set(self.window._selected_same_groups()), set(settings_sync.MASTER_GROUPS))
        self.click(master)
        self.assertEqual(self.window._selected_same_groups(), ())
        self.assertEqual(self.window.same_count.text(), "0 of 5 groups shared.")

    def test_S10_warning_tracks_off_some_all_and_names_peer(self):
        self.pair()
        self.window._select_page("computers")
        self.app.processEvents()
        for groups in ((), ("crossing",), settings_sync.MASTER_GROUPS):
            self.window._set_same_groups([g for g in groups if g != "ways"])
            self.window._profile_event(crossing_state.set_same_ways, "ways" in groups)
            self.window._same_controls_seen = None
            self.window._show_same()
            selected = self.window._selected_same_groups()
            labels = kvm_bridge_win.peerlist.labels(kvm_bridge_win.peerlist.desktops(self.window._peer_entries))
            machines = settings_sync.machine_list([self.window._shown(label) for label in labels.values()])
            self.assertEqual(self.window.same_warning.text(), settings_sync.master_warning(selected, machines))
            if settings_sync.master_level(selected) != "all":
                self.assertIn(machines, self.window.same_warning.text())

    def test_S11_table_states_and_home_links_navigate_to_their_pages(self):
        self.pair()
        self.follow("crossing", "resistance_px")
        self.assertEqual(self.window.same_state_labels["crossing"].text(), "Following Desktop PC")
        self.state_source("crossing", self.window._config.machine_id)
        self.assertEqual(self.window.same_state_labels["crossing"].text(), "Set here")
        self.window._set_same_groups([])
        self.window._show_same()
        self.assertEqual(self.window.same_state_labels["crossing"].text(), "Off")
        self.window._select_page("computers")
        self.window.sharing_more.set_open(True)
        settle(self.app)
        self.click(self.window.same_home_buttons["crossing"])
        self.assertEqual(self.window._page, "crossing")
        # Grouped settings (6a6b28799) shows Resistance as a row of the Getting back section;
        # its retained module is no longer mounted, so the row's own controls must show.
        self.assertTrue(self.window.resistance_strip.isVisible())
        self.assertTrue(self.window.same_switches["crossing"].isVisible())
        self.window._select_page("computers")
        self.window.sharing_more.set_open(True)
        settle(self.app)
        self.click(self.window.same_home_buttons["design"])
        self.assertEqual(self.window._page, "design")
        ledger = self.window._page_ledgers["design"]
        ledger.scroll.verticalScrollBar().setValue(ledger.scroll.verticalScrollBar().maximum())
        self.app.processEvents()
        self.window._select_page("computers")
        self.window.sharing_more.set_open(True)
        settle(self.app)
        self.click(self.window.same_home_buttons["design"])
        sharing = ledger.sharing
        target_origin = sharing.mapTo(ledger.scroll.viewport(), QPoint())
        self.assertTrue(ledger.scroll.viewport().rect().intersects(sharing.rect().translated(target_origin)))
        self.assertFalse(sharing.visibleRegion().isEmpty())
        self.assertTrue(self.window.same_switches["design"].isVisible())
        for group in settings_sync.MASTER_GROUPS:
            if group == "ways":
                self.window._profile_event(crossing_state.set_same_ways, True)
            else:
                self.window._set_same_groups([group])
                self.state_source(group, self.window._config.machine_id)
            self.window._same_controls_seen = None
            self.window._show_same()
            self.assertEqual(self.window.same_state_labels[group].text(), "Set here")
            if group == "ways":
                self.window._profile_event(crossing_state.set_same_ways, False)
            else:
                self.window._set_same_groups([])
            self.window._same_controls_seen = None
            self.window._show_same()
            self.assertEqual(self.window.same_state_labels[group].text(), "Off")

    def test_design_same_home_reveals_sharing_after_scroll_bottom(self):
        self.pair()
        self.window._select_page("design")
        self.app.processEvents()
        ledger = self.window._page_ledgers["design"]
        ledger.scroll.verticalScrollBar().setValue(ledger.scroll.verticalScrollBar().maximum())
        self.app.processEvents()
        self.window._select_page("computers")
        self.window.sharing_more.set_open(True)
        settle(self.app)
        self.click(self.window.same_home_buttons["design"])
        sharing = ledger.sharing
        target_origin = sharing.mapTo(ledger.scroll.viewport(), QPoint())
        target = sharing.rect().translated(target_origin)
        self.assertTrue(ledger.scroll.viewport().rect().intersects(target))
        self.assertFalse(sharing.visibleRegion().isEmpty())
        self.assertTrue(self.window.same_switches["design"].isVisible())

    def test_S12_following_resistance_key_change_is_sent_and_offers_undo(self):
        self.follow("crossing", "resistance_px")
        before = self.window._config.crossing_resistance_px
        self.sent.clear()
        self.window.resistance_strip.setFocus()
        QTest.keyClick(self.window.resistance_strip, Qt.Key.Key_Right)
        QTest.qWait(kvm_bridge_win.SETTLE_MS + 200)
        self.app.processEvents()
        self.assertTrue(self.sent)
        marker = self.window.same_markers["crossing"]
        self.assertEqual(marker.chip_text.text(), "Set here just now")
        self.assertTrue(marker.undo.isVisible())
        self.assertNotEqual(self.window._config.crossing_resistance_px, before)

    def test_S13_undo_restores_value_and_expires_or_clears_on_navigation(self):
        self.follow("crossing", "resistance_px")
        old = self.window._config.crossing_resistance_px
        self.window.resistance_strip.setFocus()
        QTest.keyClick(self.window.resistance_strip, Qt.Key.Key_Right)
        QTest.qWait(kvm_bridge_win.SETTLE_MS + 200)
        self.app.processEvents()
        self.assertNotEqual(self.window._config.crossing_resistance_px, old)
        marker = self.window.same_markers["crossing"]
        self.click(marker.undo)
        self.assertEqual(self.window._config.crossing_resistance_px, old)
        shared = [data for _peer, data in self.sent if isinstance(data, dict) and "crossing" in data]
        self.assertEqual(shared[-1]["crossing"]["resistance_px"], old)
        clock = mock.Mock(return_value=10.0)
        self.window.same_undo = settings_sync.UndoSlot(clock)
        self.window.same_undo.offer("crossing", {"resistance_px": old})
        self.window._same_controls_seen = None
        self.window._show_same()
        clock.return_value += settings_sync.UNDO_SECONDS
        self.window._same_controls_seen = None
        self.window._show_same()
        self.assertFalse(marker.undo.isVisible())
        self.window.same_undo.offer("crossing", {"resistance_px": old})
        self.window._select_page("design")
        self.assertIsNone(self.window.same_undo.group)

    def test_S14_match_design_banner_uses_matching_wording(self):
        self.pair()
        self.window._config.design_follow_peer = PEER
        self.window._design_states[PEER] = {"set_at": 100, "by": PEER, "values": {"effect_length": "long"}}
        self.window._refresh_design_follow()
        self.assertEqual(self.window.follow_banner_label.text(), "Matching Desktop PC's design")

    def test_S15_controls_fit_and_optional_offscreen_renders(self):
        self.pair()
        widths = (self.window.minimumWidth(), 1100)
        render_root = os.environ.get("BEAMER_RENDERS")
        for appearance in ("light", "dark"):
            theme.set_dark(appearance == "dark")
            for width in widths:
                self.window.resize(width, max(700, self.window.minimumHeight()))
                self.window.setProperty("appearance", appearance)
                self.app.processEvents()
                for page in ("crossing", "design", "readiness", "computers"):
                    self.window._select_page(page)
                    if page == "computers":
                        self.window.sharing_more.set_open(True)
                        QTest.qWait(250)
                    for _ in range(5):
                        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                        self.app.processEvents()
                    for child in (self.window.same_warning_frame, self.window.same_table,
                                  self.window.same_switches.get("crossing"),
                                  self.window.same_switches.get("shortcut"),
                                  self.window.same_switches.get("design"),
                                  self.window.same_switches.get("names"),
                                  self.window.same_master_switch):
                        if child is not None and child.isVisible() and child.parentWidget() is not None:
                            self.assertTrue(child.parentWidget().rect().contains(child.geometry()),
                                            (page, width, appearance, child.objectName(), type(child).__name__,
                                             child.geometry().getRect(), child.parentWidget().rect().getRect()))
                    for label in self.window.findChildren(QLabel):
                        if label.isVisible() and label.text():
                            self.assertTrue(label.wordWrap() or label.sizeHint().width() <= label.width() + 2,
                                            label.text())
                if render_root:
                    Path(render_root).mkdir(parents=True, exist_ok=True)
                    for surface, page, group in (("crossing", "crossing", "crossing"),
                                                 ("design", "design", "design"),
                                                 ("sharing", "readiness", "crossing"),
                                                 ("names", "computers", "names")):
                        for state in ("following", "set-here-just-now", "off"):
                            self.window._select_page(page)
                            if state == "off":
                                self.window._config.same_on_both = False
                                self.window._set_same_groups([])
                            else:
                                self.window._config.same_on_both = True
                                self.window._set_same_groups([group])
                                if state == "following":
                                    self.state_source(group, PEER)
                                else:
                                    self.state_source(group, self.window._config.machine_id)
                                    self.window.same_undo.offer(group, {})
                            self.window._same_controls_seen = None
                            self.window._show_same()
                            self.app.processEvents()
                            self.window.grab().save(str(Path(render_root) / f"win-{surface}-{state}-{appearance}-{width}.png"))


if __name__ == "__main__":
    unittest.main()
