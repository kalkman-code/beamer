"""The offscreen Crossing page: stable per-machine ledger rows."""

import base64
import contextlib
import copy
import gc
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import AppKit
import objc

AppKit.NSApplication.sharedApplication()

import bridge
import diagram
import kvm_bridge_app
import settings_store
from bridge_fakes import FakeClipboard, FakeQuartz, PAIRED_TOKEN, stop_controller
from window_teardown import release_window
import objc
from core import crossing_resistance, i18n, protocol, settings_sync, ways
from fake_link import FakeLink
from wake import WakingController

BEE = protocol.id_text(bytes(range(40, 56)))
SEA = protocol.id_text(bytes(range(70, 86)))
OAK = protocol.id_text(bytes(range(90, 106)))


def token(start):
    return base64.urlsafe_b64encode(bytes(range(start, start + 32))).decode("ascii").rstrip("=")


def entry(ident, secret, name, side="", own="", **extra):
    return {**settings_store.PEER_DEFAULTS, "id": ident, "name": name, "platform": "windows", "token": secret,
            "host": "192.0.2.30", "port": 24820, "paired_at": 1_700_000_000, "linked": True, "side": side,
            "side_set_at": 100 if side else 0, "side_by": own if side else "", **extra}


def press(button):
    button._ledger_target.fire_(button)


class Page(unittest.TestCase):
    release_windows = True
    shell_windows = ()

    def setUp(self):
        self.addCleanup(gc.collect)
        # Nothing else drains a unittest process.
        self.enterContext(objc.autorelease_pool())
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "config.json"
        raw = settings_store.config_to_raw(settings_store.editable_default_config())
        raw.update(host="192.0.2.20", auth_token=PAIRED_TOKEN)
        path.write_text(json.dumps(raw))
        self.store = settings_store.SettingsStore(path)
        self.later = []
        self.addCleanup(self.later.clear)
        patcher = mock.patch.object(kvm_bridge_app.AppHelper, "callLater", lambda _delay, call: self.later.append(call))
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, peers, zones=(), *, first_arrival=False):
        previous = getattr(self, "window", None)
        if previous is not None:
            with objc.autorelease_pool():
                previous.dispose()
                self.window = None
            gc.collect()
        settings = copy.deepcopy(self.store.current())
        own = settings["machine_id"]
        settings["peers"] = [entry(*peer[:3], **{"own": own, **(peer[3] if len(peer) > 3 else {})}) for peer in peers]
        settings["zones"] = list(zones)
        settings["files_destination"] = str(Path(self.directory.name) / "Downloads" / "Beamer")
        self.store.save_settings(settings)
        logger = logging.getLogger("test-crossing-page-machines")
        book, identity = bridge.links_from_store(self.store, "1.5.2")
        self.controller = WakingController(self.store.load(), logger=logger, book=book, identity=identity,
                                           link_factory=FakeLink, quartz=FakeQuartz, clipboard=FakeClipboard(),
                                           desktop_bounds=lambda: (0, 0, 1920, 1080))
        self.addCleanup(stop_controller, self.controller)
        self.controller.start_input_capture = mock.Mock()
        self.controller._set_cursor_follows_mouse = mock.Mock()
        from mac_app.tests import tcc_guard
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup, shell_windows=list(self.shell_windows))
        with objc.autorelease_pool():
            self.window = kvm_bridge_app.ControlWindow.alloc().initWithController_settingsStore_logger_(
                self.controller, self.store, logger)
            from test_window_geometry import preload_pages
            preload_pages(self.window)
        if self.release_windows:
            self.addCleanup(release_window, self.window)
        select_page = self.window._select_page
        legacy_routes = {
            "crossing": ("crossing", "crossing"),
            "keyboard": ("features", "input-mode"),
            "files": ("transfers", "receiving"),
            "design": ("design", None),
        }

        class RoutePages(dict):
            def __missing__(self, key):
                route = legacy_routes.get(key)
                if route is None:
                    raise KeyError(key)
                return self[route[0]]

        def select_current_route(key):
            page, capability = legacy_routes.get(key, (key, None))
            result = select_page(page)
            if capability is not None and page in self.window.capability_ledgers:
                self.window.capability_ledgers[page].select(capability)
            return result

        self.window._select_page = select_current_route
        self.window.pages = RoutePages(self.window.pages)
        built = self.window

        def _dispose_window(win=built):
            with objc.autorelease_pool():
                win.dispose()
                if getattr(self, "window", None) is win:
                    self.window = None
            gc.collect()

        self.addCleanup(_dispose_window)
        self.window.windows_input = mock.Mock(listen_fault="")
        self.window.windows_input.send_arrangement.return_value = True
        self.window.windows_input.server.links.return_value = [protocol.read_id(peer[0]) for peer in peers]
        self.window.windows_input.server.caps_of.return_value = None
        self.window.windows_input.server.reverse_offers.return_value = []  # no phone offers control
        self.window.windows_input.server.response_time_ms.return_value = None
        self.window.windows_input.server.owner = None
        self.sent = []
        self.sent_by = []
        self.controller.send_arrangement = lambda peer, edge, set_at, by=None: (
            self.sent.append((peer, edge, set_at)) or self.sent_by.append(by) or True)
        if first_arrival:
            self.assertEqual(self.window.page, "overview")
            self.assertTrue(self.window.pages["computers"].isHidden())
            with mock.patch.object(self.window.panel, "_build_rows",
                                   wraps=self.window.panel._build_rows) as rebuild:
                self.assertTrue(self.window.sidebar.rows["crossing"][1].accessibilityPerformPress())
                rebuild.assert_not_called()
            self.assertEqual(self.window.page, "crossing")
            self.assertTrue(self.window.pages["computers"].isHidden())
        else:
            select_current_route("crossing")
        self.window._show_arrangement()
        return self.window

    def two(self):
        return self.build(
            [(BEE, token(100), "Bee", {"side": "right"}), (SEA, token(150), "Sea", {"side": "left"})],
            [{"peer": BEE, "kind": "edge"}, {"peer": SEA, "kind": "part", "parts": ["start"]},
             {"peer": SEA, "kind": "corner", "corner": "bottom_left", "edge": "left"}])

    def ways_of(self, peer):
        return ways.ways(self.store.current(), peer)

    def methods(self):
        return self.ways_of(self.window.chosen_peer)["methods"]

    def toggle(self, way):
        peer = self.window.chosen_peer
        if way == "edge":
            press(self.window.crossing_ledger.rows[peer].contact())
        elif way == "corner":
            self.window._ledger_corner(peer, self.ways_of(peer)["corner"])
        elif way == "notch":
            self.window._ledger_notch(peer, "notch" not in self.methods())
        elif way == "shortcut":
            self.window.method_boxes[way]._toggle()
        else:
            raise ValueError(way)

    def pick(self, peer):
        self.window._atlas_selected(peer)


class Machines(Page):
    def test_no_paired_machine_has_no_ledger_rows(self):
        window = self.build([])
        self.assertEqual(window.crossing_ledger.rows, {})
        self.assertIsNotNone(window.own_screens_module)
        self.assertIn("pair", window.own_screens_note.text.lower())

    def test_own_screens_note_keeps_full_screen_settings_independent_of_resistance(self):
        window = self.build([])
        for enabled in (False, True):
            if enabled:
                window.own_screens_resistance_box._toggle()
            self.assertEqual(window.own_screens_resistance_box.value, enabled)
            for names, prefix in (
                    ((), "No pairing needed."),
                    (("Built-in",), "Screens: Built-in. No pairing needed."),
                    (("Built-in", "Display"), "Screens: Built-in · Display. No pairing needed.")):
                with self.subTest(enabled=enabled, screens=len(names)):
                    screens = [mock.Mock(**{"localizedName.return_value": name}) for name in names]
                    with mock.patch.object(AppKit, "NSScreen", screens=lambda: screens):
                        window._refresh_own_screens_note()
                    note = window.own_screens_note.text
                    self.assertIn(prefix, note)
                    self.assertTrue(note.lower().endswith("full-screen settings apply even with resistance off."))

    @contextlib.contextmanager
    def own_screens_switch(self, window):
        with mock.patch.object(window, "_local_wrap_displays",
                               return_value=[("0", "Built-in"), ("1", "Studio")]):
            window._show_local_wrap()
            window._select_page("crossing")
            window.crossing_page.show_advanced_edges(True)
            yield window.own_screens_resistance_box

    def test_own_screens_switch_is_on_the_crossing_page_and_off_by_default(self):
        window = self.build([])
        page = window.crossing_page
        with self.own_screens_switch(window) as switch:
            self.assertEqual(switch.view.accessibilityLabel(), "Add resistance between this computer’s screens")
            self.assertTrue(switch.view.isDescendantOf_(page.advanced_edges))
            self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
            self.assertFalse(switch.value)
            self.assertFalse(self.controller.cfg.crossing["own_screens_resistance"])
            self.assertFalse(crossing_resistance.own_screens_enabled(self.controller.cfg.crossing))
            group = window.own_screens_module.view
            for view in (switch.view, window.own_screens_drag_bypass_box.view, window.local_displays_box.view,
                         window.own_screens_note.view):
                self.assertTrue(view.isDescendantOf_(group))
                self.assertFalse(view.isHiddenOrHasHiddenAncestor())
            page.show_advanced_edges(False)
            self.assertFalse(switch.view.isHidden())
            self.assertTrue(switch.view.isHiddenOrHasHiddenAncestor())

    def test_own_screens_switch_saves_applies_live_and_survives_a_restart(self):
        window = self.build([])
        controller = self.controller
        before = self.store.load().crossing
        with self.own_screens_switch(window) as switch:
            switch._toggle()
            self.assertTrue(switch.value)
            self.assertIs(self.controller, controller)
            self.assertTrue(crossing_resistance.own_screens_enabled(controller.cfg.crossing))
            self.later[-1]()
        saved = self.store.load().crossing
        self.assertIs(saved["own_screens_resistance"], True)
        for key in (crossing_resistance.KEY, "resistance_px", "own_screens_resistance_px",
                    "hold_full_screen", "own_screens_hold_full_screen", "block_while_dragging", "edge"):
            self.assertEqual(saved[key], before[key], key)

        reopened = self.build([])
        self.assertIsNot(self.controller, controller)
        with self.own_screens_switch(reopened) as switch:
            self.assertTrue(switch.value)
            self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(crossing_resistance.own_screens_enabled(self.controller.cfg.crossing))

            switch._toggle()
            self.assertFalse(crossing_resistance.own_screens_enabled(self.controller.cfg.crossing))
            self.later[-1]()
        self.assertIs(self.store.load().crossing["own_screens_resistance"], False)

    def resistance_map(self):
        window = self.build([(BEE, token(100), "Desktop PC", {"side": "right"})])
        own = window.own_id()
        local = crossing_resistance.pair("0", "", "1")
        peer = crossing_resistance.pair("1", BEE, "0")
        settings = copy.deepcopy(self.store.current())
        settings["layout"] = {
            own: dict(x=0, y=0, w=320, h=100, displays={
                "0": dict(x=0, y=0, w=160, h=100), "1": dict(x=160, y=0, w=160, h=100)}),
            BEE: dict(x=320, y=0, w=160, h=100),
        }
        settings[crossing_resistance.KEY] = dict(same=False, distances={local: 73, peer: 95})
        self.store.save_settings(settings)
        window._show_arrangement()
        window.window.contentView().layoutSubtreeIfNeeded()
        return local, peer

    def test_local_off_label_fits_without_covering_screen_numbers(self):
        self.resistance_map()
        self.addCleanup(i18n.install, i18n.language())
        i18n.install("es")
        self.window.window.setFrame_display_(((100000, 100000), (640, 800)), False)
        self.window.window.contentView().layoutSubtreeIfNeeded()
        atlas = self.window.atlas_canvas
        atlas._draw(False)
        label = next(layer for layer in atlas.resistance_layers[1::2] if layer.string() == i18n.tr("Off"))
        self.assertGreaterEqual(label.frame().size.width, diagram._text_width(label.string(), label.font()))
        self.assertTrue(AppKit.NSContainsRect(atlas.bounds(), label.frame()))
        self.assertEqual(len(atlas.display_number_layers[atlas.own_id]), 2)
        for number in atlas.display_number_layers[atlas.own_id]:
            self.assertFalse(AppKit.NSIntersectsRect(label.frame(), number.frame()))

    def test_distance_labels_leave_every_number_clear_on_a_four_screen_desk(self):
        local, peer = self.resistance_map()
        settings = copy.deepcopy(self.store.current())
        settings["layout"][SEA] = dict(x=-160, y=0, w=160, h=100)
        settings["peers"].append(entry(SEA, token(140), "Laptop", "left", self.window.own_id()))
        settings[crossing_resistance.KEY] = dict(same=False, distances={local: 120, peer: 120})
        self.store.save_settings(settings)
        window = self.window
        window._load_ways()
        window._show_arrangement()
        for local_on in (False, True):
            if window.own_screens_resistance_box.value != local_on:
                window.own_screens_resistance_box._toggle()
            for width in (640, 680, 720, 760, 800, 840):
                with self.subTest(local=local_on, width=width):
                    window.window.setFrame_display_(((100000, 100000), (width, 800)), False)
                    window.window.contentView().layoutSubtreeIfNeeded()
                    atlas = window.atlas_canvas
                    atlas._draw(False)
                    labels = atlas.resistance_layers[1::2]
                    self.assertEqual(len(labels), 3)
                    numbers = [number for key in atlas.display_number_layers
                               for number in atlas.display_number_layers[key] if not number.isHidden()]
                    self.assertGreaterEqual(len(numbers), 2)
                    for index, label in enumerate(labels):
                        self.assertTrue(AppKit.NSContainsRect(atlas.bounds(), label.frame()))
                        for number in numbers:
                            self.assertFalse(AppKit.NSIntersectsRect(label.frame(), number.frame()))
                        for other in labels[index + 1:]:
                            self.assertFalse(AppKit.NSIntersectsRect(label.frame(), other.frame()))

    def test_map_local_resistance_switch_keeps_the_distance_and_peer_edits_separate(self):
        local, peer = self.resistance_map()
        window = self.window
        editor = window.crossing_page.resistance_editor
        switch = window.own_screens_resistance_box

        def labels():
            return {str(layer.string()) for layer in window.atlas_canvas.resistance_layers[1::2]}

        self.assertEqual(labels(), {"Off", "95 px"})
        editor.select(local, False)
        self.assertEqual(editor.selection, set())
        self.assertTrue(editor.controls.isHidden())
        self.assertIn("Local resistance is off", editor.caption.text)
        with mock.patch.object(window, "_profile_event") as save:
            editor.distance.setStringValue_("41")
            editor._apply()
            save.assert_not_called()

        switch._toggle()
        self.assertEqual(labels(), {"73 px", "95 px"})
        editor.select(local, False)
        self.assertFalse(editor.controls.isHidden())
        self.assertEqual(editor.distance.stringValue(), "73")
        editor.select(peer, True)
        self.assertEqual(editor.selection, {local, peer})
        switch._toggle()
        self.assertEqual(editor.selection, {peer})
        self.assertEqual(editor.distance.stringValue(), "95")
        editor.distance.setStringValue_("61")
        editor.select(local, True)
        self.assertEqual(editor.selection, {peer})
        editor._apply()
        self.assertEqual(self.store.current()[crossing_resistance.KEY]["distances"], {local: 73, peer: 61})
        switch._toggle()
        self.assertEqual(labels(), {"73 px", "61 px"})

    def test_a_settings_file_without_the_own_screens_switch_loads_it_off_and_a_stored_one_is_kept(self):
        self.build([])
        path = self.store.path

        def holders(node):
            if isinstance(node, dict):
                found = [node] if "own_screens_resistance" in node else []
                return found + [item for child in node.values() for item in holders(child)]
            if isinstance(node, list):
                return [item for child in node for item in holders(child)]
            return []

        def rewrite(value):
            document = json.loads(path.read_text())
            found = holders(document)
            self.assertGreater(len(found), 0)
            for node in found:
                if value is None:
                    del node["own_screens_resistance"]
                else:
                    node["own_screens_resistance"] = value
            path.write_text(json.dumps(document))
            if value is None:
                self.assertEqual(len(holders(json.loads(path.read_text()))), 0)
            return settings_store.SettingsStore(path).load().crossing

        missing = rewrite(None)
        self.assertIs(missing["own_screens_resistance"], False)
        self.assertFalse(crossing_resistance.own_screens_enabled(missing))
        self.assertIs(rewrite(True)["own_screens_resistance"], True)
        self.assertIs(rewrite(False)["own_screens_resistance"], False)

    def test_own_screen_controls_save_locally_without_a_peer(self):
        window = self.build([])
        window.own_screens_resistance_box.value = True
        window._own_screens_resistance_changed(True)
        window.resistance_ruler.value = 175
        window._preview_resistance(175)
        window.hold_box.value = True
        window._hold_changed(True)
        self.later[-1]()
        crossing = self.store.load().crossing
        self.assertTrue(crossing["own_screens_resistance"])
        self.assertEqual(crossing["own_screens_resistance_px"], 175)
        self.assertEqual(crossing["resistance_px"], 175)
        self.assertTrue(crossing["hold_full_screen"])
        self.assertTrue(crossing["own_screens_hold_full_screen"])
        self.assertEqual(self.store.current()["peers"], [])
        shared = settings_sync.mac_values(settings_store.config_to_raw(self.store.load()))
        self.assertNotIn("own_screens_resistance", shared)
        self.assertNotIn("own_screens_resistance_px", shared)
        self.assertNotIn("own_screens_hold_full_screen", shared)

    def test_each_paired_desktop_has_a_named_row_and_phone_has_none(self):
        window = self.build([(BEE, token(100), "Bee", {"side": "right"}),
                             (SEA, token(150), "Phone", {"platform": "ios", "port": 0})])
        self.assertEqual(list(window.crossing_ledger.rows), [BEE])
        self.assertEqual(window.crossing_ledger.rows[BEE].name.text, "Bee")

    def test_selecting_a_row_only_changes_map_and_row_selection(self):
        window = self.two()
        before = copy.deepcopy(self.store.current())
        self.pick(SEA)
        self.assertEqual(window.chosen_peer, SEA)
        self.assertTrue(window.crossing_ledger.rows[SEA].selected)
        self.assertFalse(window.crossing_ledger.rows[BEE].selected)
        self.assertEqual(window.atlas_canvas.selected, SEA)
        self.assertEqual(self.store.current(), before)

    def test_peer_way_change_saves_immediately_and_preserves_other_peers(self):
        window = self.two()
        before = self.ways_of(BEE)
        self.pick(SEA)
        press(window.crossing_ledger.rows[SEA].contact())
        self.assertFalse(set(self.ways_of(SEA)["methods"]) & {"edge", "part"})
        self.assertEqual(self.ways_of(BEE), before)
        self.assertFalse(window._save_pending)

    def test_way_change_rearms_the_engine(self):
        window = self.two()
        with mock.patch.object(self.controller, "zones_changed") as rebuilt:
            press(window.crossing_ledger.rows[BEE].contact())
        rebuilt.assert_called()

    def test_pairing_and_forgetting_add_and_remove_rows(self):
        window = self.two()
        row = window.crossing_ledger.rows[BEE]
        self.store.add_peer(entry(OAK, token(180), "Oak"))
        window.peers_changed()
        self.assertIn(OAK, window.crossing_ledger.rows)
        self.store.remove_peer(token(150))
        window.peers_changed()
        self.assertNotIn(SEA, window.crossing_ledger.rows)
        self.assertIs(window.crossing_ledger.rows[BEE], row)

    def test_link_name_changes_update_the_existing_row(self):
        window = self.two()
        row = window.crossing_ledger.rows[SEA]
        settings = self.store.current()
        next(peer for peer in settings["peers"] if peer["id"] == SEA)["name"] = "Sea Studio"
        self.store.save_settings(settings)
        window._show_arrangement()
        self.assertIs(window.crossing_ledger.rows[SEA], row)
        self.assertEqual(row.name.text, "Sea Studio")

    def test_same_on_both_offers_granular_groups(self):
        window = self.two()
        self.assertEqual(set(window.same_checks), {"crossing", "design", "shortcut", "names", "ways", "everything"})
        self.assertIs(window.same_checks["everything"], window.same_master_switch)


if __name__ == "__main__":
    unittest.main()
