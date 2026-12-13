"""With Beam and desktop actions off, no screen offers them and saved data stays as it is.

feature_flags.BEAM_ENABLED is False for every test here. The saved Beam settings, desktop actions and
zone jobs of the action kinds are written into the profile first, then the window is built on it.
"""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QLabel

import action_gate
import app_config
import diagram
import easy_edge_popover
import kvm_bridge_win
import theme
from core import crossing_state, desk_zones, feature_flags, profiles, protocol
from core.tests import responder_harness as harness

ACTION_ROWS = ("desktop-actions", "desktop-permissions")
BEAM_ROWS = ("beam", "beam-library", "beam-draft")
ACTION_TEXTS = ("Runs an action", "Wrap round to opposite side", "Next desktop", "Previous desktop",
                "Go to desktop…", "Switch to an open terminal…", "Desktop actions", "Desktop action permissions",
                "Check desktop destinations")


def saved_state(path):
    """The saved Beam settings, desktop actions and zone document, exactly as the profile holds them."""
    settings = app_config.load_settings(path)
    return copy.deepcopy({
        "beam": [settings.get("beam_capture_enabled"), settings.get("beam_trigger"), settings.get("beam_source")],
        "virtual_desktops": settings.get("virtual_desktops"),
        "zones": profiles.effective_zone_document(settings),
    })


def setUpModule():
    unittest.enterModuleContext(mock.patch.object(feature_flags, "BEAM_ENABLED", False))


class BeamActionsOff(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.enterContext(mock.patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(mock.patch.object(kvm_bridge_win.capture_win.Hooks, "start",
                                            side_effect=AssertionError("native capture forbidden")))
        theme.init_fonts()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "settings.json"
        settings = app_config.migrate(None, machine_id=protocol.id_text(harness.HERE))
        self.peer = protocol.id_text(harness.B)
        settings["peers"] = [harness.entry(harness.B, "Mac", side="right")]
        settings["port"] = harness.free_port()
        settings["beam_capture_enabled"] = True
        settings["beam_trigger"] = "button:forward"
        app_config.write_settings(self.path, settings)
        self.window = None

    def build(self, available=False):
        with mock.patch.object(kvm_bridge_win.platform_parts, "BEAM_GESTURE_CAPTURE_AVAILABLE", available):
            self.window = kvm_bridge_win.WindowsApplication(self.path, input_controller_available=False)
        self.window._send_to = lambda peer, message: True
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.quit)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(1300, 900)
        self.window.show()
        self.app.processEvents()
        return self.window

    def next_desktop_document(self, side="left", kind="next"):
        machine = self.window._config.machine_id
        own = (self.window._config.layout.get(machine) or {}).get("displays") or {"1": None}
        return {"version": desk_zones.VERSION, "zones": [
            {"id": "saved-action", "computer": machine, "display": min(own),
             "path": [{"side": side, "span": [0.0, 1.0]}], "job": {"kind": kind}}], "notches": []}

    def save_action_zone(self, side="left", kind="next"):
        self.assertTrue(self.window._profile_event(crossing_state.set_same_ways, True))
        document = self.next_desktop_document(side, kind)
        self.assertTrue(self.window._save_zone_document(document))
        machine = self.window._config.machine_id
        display = document["zones"][0]["display"]
        return machine, display

    def texts(self, root):
        return [label.text() for label in root.findChildren(QLabel) if label.isVisibleTo(root)]

    def test_no_screen_registers_the_beam_or_action_rows(self):
        window = self.build()
        keys = {cap.key for _row, cap in window.features_page._records}
        keys |= {cap.key for _row, cap in window.crossing_page._records}
        for key in ACTION_ROWS + BEAM_ROWS:
            self.assertNotIn(key, keys)
        self.assertNotIn("desktop-actions", window.crossing_page.sections)
        self.assertNotIn("desktop-permissions", window.crossing_page.sections)
        self.assertNotIn(("crossing", "desktop-actions"), window.settings_destinations)
        self.assertFalse(hasattr(window, "beam_settings_page") and window.beam_settings_page.isVisible())
        self.assertIsNone(window.beam_endpoint)

    def test_the_built_modules_stay_hidden_and_out_of_search(self):
        window = self.build()
        for page in ("crossing", "features"):
            window._select_page(page)
            self.app.processEvents()
            self.assertFalse(window.local_actions_module.isVisibleTo(window))
            self.assertFalse(window.local_actions_module.permissions_module.isVisibleTo(window))
            self.assertFalse(window.local_actions_module.shortcuts_module.isVisibleTo(window))
        window._select_page("crossing")
        window.crossing_page.show_extras(True)
        self.app.processEvents()
        self.assertFalse(window.local_actions_module.isVisibleTo(window))
        self.assertFalse(window.local_actions_module.accept_remote.isVisibleTo(window))
        # The support comparison's platform notes are core text (support_matrix), checked by its own owner.
        titles = " | ".join(entry.title for entry in window.settings_filter.entries()
                            if not entry.key.startswith("label:"))
        for text in ("Desktop actions", "Desktop action permissions", "Check desktop", "Go to desktop",
                     "Beam activation", "Beam action", "Wrap round"):
            self.assertNotIn(text, titles)
        import re
        self.assertEqual(re.findall(r".{20}\bBeam\b.{20}", titles), [], "search entries that name Beam")

    def test_paired_and_one_computer_views_never_reshow_the_modules(self):
        window = self.build()
        for peers in (True, False):
            with mock.patch.object(window, "_peer_entries", window._peer_entries if peers else []):
                window._reflect_ways() if hasattr(window, "_reflect_ways") else None
                self.app.processEvents()
                self.assertFalse(window.local_actions_module.isVisibleTo(window))
        view = {"one_computer": True, "shortcut_only": False}
        window._reflect_local_wrap(window._profile_settings(), view)
        self.assertFalse(window.crossing_wrap_module.isVisibleTo(window))
        self.assertFalse(window.crossing_wrap_summary.isVisibleTo(window))
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            window._reflect_local_wrap(window._profile_settings(), view)
            self.assertFalse(window.crossing_wrap_module.isHidden())

    def test_the_legend_has_no_action_item_and_keeps_blocked(self):
        window = self.build()
        window._select_page("crossing")
        self.app.processEvents()
        legend = [label.text() for label in window.crossing_page.findChildren(QLabel)]
        self.assertNotIn("Runs an action", legend)
        self.assertIn("Blocked", legend)
        self.assertIn("Crosses to the other computer", legend)
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            from grouped_crossing_pages import GroupedCrossingPage
            built = GroupedCrossingPage._build_easy_legend()
            self.assertIn("Runs an action", [label.text() for label in built.findChildren(QLabel)])

    def test_the_more_deck_is_relabelled_and_never_empty(self):
        window = self.build()
        window._select_page("crossing")
        page = window.crossing_page
        self.assertEqual(window.crossing_extra_button.text(), "More")
        self.assertEqual(window.crossing_extra_button.toolTip(), "More crossing settings")
        page.show_extras(True)
        self.app.processEvents()
        extra = [key for key, (panel, *_rest) in page.sections.items()
                 if page.extras.isAncestorOf(panel) and not panel.isHidden()]
        self.assertTrue(extra, "the deck must keep content")
        self.assertIn("desktop-shortcuts", extra)
        for key in extra:
            self.assertNotIn("action", key.replace("shortcuts", ""))

    def test_the_more_deck_keeps_content_on_a_single_computer(self):
        settings = app_config.load_settings(self.path)
        settings["peers"] = []
        app_config.write_settings(self.path, settings)
        window = self.build()
        window._select_page("crossing")
        page = window.crossing_page
        page.show_extras(True)
        self.app.processEvents()
        panels = [panel for key, (panel, *_rest) in page.sections.items()
                  if page.extras.isAncestorOf(panel) and panel.isVisibleTo(window)]
        self.assertTrue(panels, "the deck is empty on a single computer: remove the deck and its button")
        self.assertFalse(window.local_actions_module.isVisibleTo(window))

    def test_the_shortcut_customiser_lists_no_desktop_actions(self):
        window = self.build()
        window.shortcut_customiser.refresh()
        keys = set(window.shortcut_customiser.rows)
        self.assertTrue(keys, "the other shortcuts stay")
        self.assertFalse([key for key in keys if key.startswith(("desktop:", "numbered:", "action:"))])
        self.assertTrue(window.shortcut_customiser.desktop_note.isHidden())
        self.assertTrue(window.shortcut_verification.isHidden())
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            window.shortcut_customiser._signature = None
            window.shortcut_customiser.refresh()
            self.assertTrue([key for key in window.shortcut_customiser.rows if key.startswith("desktop:")])

    def test_the_zone_editor_offers_no_action_jobs(self):
        window = self.build()
        job = window.crossing_zone_editor.job
        kinds = [job.itemData(index) for index in range(job.count())]
        self.assertEqual(kinds, ["hold", "cross"])

    def test_the_edge_popover_has_no_action_rows_and_shows_a_saved_action_as_blocked(self):
        window = self.build()
        machine, display = self.save_action_zone("left", "next")
        saved = profiles.effective_zone_document(window._profile_settings())
        self.assertEqual(desk_zones.easy_part_job(saved, machine, display, "left")["job"], {"kind": "next"})
        window.atlas_canvas.tiles.setdefault(machine, {})
        window._open_easy_edge_popover(display, "edge", "left", "whole", QPoint(50, 50))
        popover = window._easy_edge_popover
        self.addCleanup(popover.close)
        for key in ("wrap", "next", "previous", "desktop", "shell"):
            self.assertNotIn(key, popover.item_buttons)
        self.assertEqual(popover.item_buttons["hold"].property("easy_item"), "selected")
        for key, button in popover.item_buttons.items():
            if key != "hold":
                self.assertEqual(button.property("easy_item"), "normal", key)
        shown = " | ".join(self.texts(popover))
        for text in ACTION_TEXTS:
            self.assertNotIn(text, shown)
        # The saved zone is not erased by looking at it.
        after = profiles.effective_zone_document(window._profile_settings())
        self.assertEqual(desk_zones.easy_part_job(after, machine, display, "left")["job"], {"kind": "next"})
        popover.on_closed = None
        popover.close()

    def test_a_corner_saved_as_an_action_is_the_blocked_row(self):
        popover_state = {"status": "override", "job": {"kind": "desktop", "number": 3}}
        for kind in ("edge", "corner"):
            popover = easy_edge_popover.EasyEdgePopover(
                None, kind=kind, target_id="top_left" if kind == "corner" else "left", display="1",
                display_label="", computer_label="This PC",
                current_for_scope=lambda _scope: popover_state,
                shell_options=[("A terminal", {"kind": "x"})])
            self.addCleanup(popover.close)
            self.assertEqual(popover.item_buttons["hold"].property("easy_item"), "selected", kind)
            self.assertFalse({"wrap", "next", "previous", "desktop", "shell"} & set(popover.item_buttons))

    def test_the_popover_still_offers_actions_when_they_return(self):
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            popover = easy_edge_popover.EasyEdgePopover(
                None, kind="edge", target_id="left", display="1", display_label="", computer_label="This PC",
                current_for_scope=lambda _scope: {"status": "override", "job": {"kind": "next"}})
            self.addCleanup(popover.close)
            self.assertEqual(popover.item_buttons["next"].property("easy_item"), "selected")
            self.assertEqual(popover.item_buttons["hold"].property("easy_item"), "normal")

    def tones_painted(self, canvas):
        tones = []
        real = diagram._colour
        image = QImage(canvas.width() or 600, canvas.height() or 400, QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        try:
            with mock.patch.object(diagram, "_colour", side_effect=lambda name, *a: tones.append(name) or real(name, *a)):
                canvas._paint_zone_paths(painter)
        finally:
            painter.end()
        return tones

    def test_the_map_draws_a_saved_action_zone_in_the_blocked_colour(self):
        window = self.build()
        self.save_action_zone("left", "next")
        canvas = window.atlas_canvas
        canvas.resize(600, 400)
        self.app.processEvents()
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            on = self.tones_painted(canvas)
        off = self.tones_painted(canvas)
        self.assertIn("amber", on, "the zone must be drawn for this check to mean anything")
        self.assertNotIn("amber", off)
        self.assertIn("ink_3", off)

    def test_saved_data_loads_and_is_not_altered(self):
        settings = app_config.load_settings(self.path)
        machine = settings["machine_id"]
        settings["virtual_desktops"] = {"actions": [
            {"id": "saved-wrap", "action": "wrap", "enabled": True, "shape": "edge", "edge": "left"},
            {"id": "saved-next", "action": "next", "enabled": True, "shape": "hotkey", "hotkey": "ctrl+alt+j"}],
            "accept_remote": True}
        app_config.write_settings(self.path, settings)
        window = self.build()
        self.save_action_zone("left", "shell" if False else "previous")
        before = saved_state(self.path)
        self.assertEqual(before["beam"][:2], [True, "button:forward"])
        self.assertTrue(any(zone["job"] == {"kind": "previous"} for zone in before["zones"]["zones"]))
        for page in ("crossing", "features", "overview", "crossing"):
            window._select_page(page)
            self.app.processEvents()
        window.crossing_page.show_extras(True)
        window.shortcut_customiser.refresh()
        window._reflect_local_wrap(window._profile_settings(), {"one_computer": True, "shortcut_only": False})
        window._persist()
        self.assertEqual(saved_state(self.path), before)
        # A plain load and write of the saved file keeps every saved action.
        loaded = app_config.load_settings(self.path)
        app_config.write_settings(self.path, loaded)
        self.assertEqual(saved_state(self.path), before)

    def test_saved_beam_capture_stays_off_at_runtime(self):
        window = self.build(available=True)
        self.assertTrue(window._config.beam_capture_enabled)
        self.assertFalse(window._beam_capture.enabled)
        self.assertEqual(window._config.beam_trigger, "button:forward")
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            window.quit()
            self.window = None
            on = self.build(available=True)
            self.assertTrue(on._beam_capture.enabled)
            self.assertIsNotNone(on.beam_endpoint)
            on._select_page("crossing")
            on.crossing_page.show_extras(True)
            self.app.processEvents()
            self.assertTrue(on.local_actions_module.isVisibleTo(on))
            self.assertTrue(on.local_actions_module.permissions_module.isVisibleTo(on))

    def test_saved_actions_do_not_ask_for_input_capture(self):
        window = self.build()
        config = window._config
        self.assertTrue(self.window.local_actions is not None)
        config.virtual_desktops = {**config.virtual_desktops, "actions": [
            {**row, "enabled": True} for row in config.virtual_desktops.get("actions", [])]}
        with mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", False), \
                mock.patch.object(window, "_any_send", return_value=False), \
                mock.patch.object(kvm_bridge_win.QApplication, "screens", return_value=[object()]):
            config.own_screens_hold_full_screen = False
            config.virtual_desktops = {"actions": [{"id": "x", "action": "next", "enabled": True}]}
            self.assertFalse(window._needs_capture())
            config.virtual_desktops = {"actions": [{"id": "x", "action": "escape", "enabled": True}]}
            self.assertTrue(window._needs_capture())

    def test_overview_names_no_beam_or_action_row(self):
        window = self.build()
        window._select_page("overview")
        self.app.processEvents()
        rows = " ".join(str(key) for key in window.overview_page.rows)
        self.assertNotIn("beam", rows.lower())
        self.assertNotIn("action", rows.lower())


class ActionGate(unittest.TestCase):
    def test_a_saved_action_job_reads_as_blocked_and_the_rest_is_unchanged(self):
        for kind in ("wrap", "next", "previous", "desktop", "shell"):
            self.assertIsNone(action_gate.shown_job({"kind": kind}))
        for job in (None, {"kind": "cross", "target": "a"}, {"kind": "escape"}):
            self.assertEqual(action_gate.shown_job(job), job)
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            self.assertEqual(action_gate.shown_job({"kind": "next"}), {"kind": "next"})


if __name__ == "__main__":
    unittest.main()
