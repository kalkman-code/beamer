"""With BEAM_ENABLED off, no screen offers Beam or the edge, corner and desktop actions.

Saved data stays untouched, and an edge saved as an action reads as Blocked (macOS).
"""

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import AppKit

AppKit.NSApplication.sharedApplication()

import Quartz
import diagram
import easy_edge_popover
import pages
import settings_ledger
import support_page
import theme
from core import beam_source, crossing_state, desk_zones, feature_flags, profiles, support_matrix
from core import virtual_desktops as vd
from core.feature_panels import PANELS
from test_crossing_page_machines import BEE, SEA, Page, token
from wake import WakingController

ACTION_PANELS = ("desktop-actions", "desktop-permissions")
BEAM_PANELS = ("beam", "beam-library", "beam-draft")
SHELL_TARGET = dict(platform="mac", app="com.apple.Terminal", pid=42, started="123", window="7",
                    session="synthetic-session", title="Work shell")
SAVED_JOBS = (
    ("bottom", {"kind": "wrap"}, [0.25, 0.75]), ("top", {"kind": "next"}, [0.25, 0.75]),
    ("left", {"kind": "previous"}, [0.25, 0.75]), ("right", {"kind": "desktop", "number": 3}, [0.25, 0.75]),
    ("bottom", {"kind": "shell", "shell": SHELL_TARGET}, [0.8, 0.95]),
)


def drain(steps):
    try:
        while True:
            next(steps)
    except StopIteration as stop:
        return stop.value


def legend_texts(page):
    return [str(item.arrangedSubviews()[1].stringValue()) for item in page.easy_legend.arrangedSubviews()]


def saved_zone_document(own):
    document = desk_zones.empty()
    for side, job, span in SAVED_JOBS:
        document = desk_zones.paint(document, own, "0", [{"side": side, "span": span}], job,
                                    zone_id="saved-" + job["kind"])
    return document


class ActionsOffTests(Page):
    def setUp(self):
        self.enterContext(mock.patch.object(feature_flags, "BEAM_ENABLED", False))
        super().setUp()
        capture = mock.patch.object(WakingController, "start_input_capture")
        capture.start()
        self.addCleanup(capture.stop)

    def _window(self, document=None):
        window = self.build([
            (BEE, token(100), "Studio PC", {"side": "right"}),
            (SEA, token(150), "Mac Mini", {"side": "left"}),
        ])
        if document is not None:
            self.assertTrue(window._profile_event(crossing_state.set_zone_document, document))
            window.refresh()
        window._select_page("crossing")
        window.window.contentView().layoutSubtreeIfNeeded()
        return window

    def test_crossing_page_offers_no_action_entry_points(self):
        window = self._window()
        page = window.crossing_page
        self.assertEqual(legend_texts(page), ["Crosses to the other computer", "Blocked"])
        for key in ACTION_PANELS:
            self.assertNotIn(key, page.sections)
            self.assertNotIn(key, window.crossing_modules)
        self.assertIn("profiles", page.sections)
        self.assertEqual(str(window.crossing_extra_button.view.title()), "More crossing settings")
        # The deck still holds the saved crossing routes, so its button stays.
        self.assertFalse(page.extras.arrangedSubviews() == [])
        self.assertNotIn("Wrap the pointer on this screen", [
            str(view.stringValue()) for view in self._text_views(window.page_bodies["crossing"])])
        self.assertNotIn(window.local_wrap_switch.view, window.own_screens_module.body.arrangedSubviews())
        self.assertNotIn("wrap", [key for key, _label in window._zone_job_choices(window.settings_store.current())])
        self.assertEqual([key for key, _label in window._zone_job_choices(window.settings_store.current())
                          if not key.startswith("cross:")], ["hold"])
        self.assertEqual(window._easy_shell_options(), [])

    def _text_views(self, root):
        found = []
        stack = [root]
        while stack:
            view = stack.pop()
            if isinstance(view, AppKit.NSTextField):
                found.append(view)
            stack.extend(view.subviews())
        return found

    def test_search_finds_no_action_entries(self):
        window = self._window()
        entries = window.settings_filter.entries()
        keys = {(entry.page, entry.key) for entry in entries}
        for page, key in keys:
            self.assertFalse(key.startswith(ACTION_PANELS + BEAM_PANELS), key)
            self.assertFalse(key.startswith(("shortcut:desktop:", "shortcut:numbered:", "shortcut:action:")), key)
            self.assertNotEqual(key, "crossing:desktop-actions")
        titles = " ".join(str(entry.title) for entry in entries)
        self.assertNotIn("Desktop action", titles)
        self.assertNotIn("Beam gesture", titles)
        self.assertNotIn("Check desktop destinations", titles)
        self.assertEqual(window.shortcut_customiser.destination("desktop:next"), None)
        self.assertEqual(window.shortcut_customiser.destination("action:abc"), None)

    def test_the_same_screens_offer_them_when_the_flag_is_on(self):
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            window = self._window()
            page = window.crossing_page
            self.assertEqual(legend_texts(page),
                             ["Crosses to the other computer", "Runs an action", "Blocked"])
            for key in ACTION_PANELS:
                self.assertIn(key, page.sections)
            self.assertEqual(str(window.crossing_extra_button.view.title()), "More crossing settings")
            self.assertIn("wrap", [key for key, _label in window._zone_job_choices(window.settings_store.current())])

    def test_capability_ledgers_leave_out_action_and_beam_rows(self):
        def keys(page, modules):
            panels = [key for key in modules]
            views = {key: AppKit.NSView.alloc().init() for key in panels}
            window = mock.Mock()
            ledger = settings_ledger.CapabilityLedger(window, page, views, grouped_body=object())
            return {item[0] for item in ledger.capabilities}

        everything = [key for key in PANELS]
        for page, expected in (("crossing", ACTION_PANELS), ("features", BEAM_PANELS)):
            self.assertFalse(set(expected) & keys(page, everything))
            with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
                self.assertTrue(set(expected) & keys(page, everything))

    def test_the_support_comparison_has_no_action_rows(self):
        titles = [str(support_page.matrix_row(index)[0]) for index in range(len(support_matrix.MATRIX))
                  if support_page.matrix_row(index) is not None]
        self.assertEqual(len(titles), len(support_matrix.MATRIX) - len(support_matrix.ACTION_ROWS))
        for title in titles:
            self.assertNotIn("Beam gestures", title)
            self.assertNotIn("Virtual desktop actions", title)
            self.assertNotIn("Wrap round local", title)

    def _popover(self, kind, job, target="top_right"):
        return easy_edge_popover.EasyEdgePopover(
            kind=kind, target_id=target, display="0", display_label="", computer_label="This Mac",
            current_for_scope=lambda _scope: {"status": "override", "job": job}, zoom=1.0)

    def test_the_edge_popover_has_no_action_rows_and_shows_a_saved_action_as_blocked(self):
        for kind, target in (("edge", "bottom"), ("corner", "top_right")):
            for job in ({"kind": "wrap"}, {"kind": "next"}, {"kind": "previous"},
                        {"kind": "desktop", "number": 4}, None):
                with self.subTest(kind=kind, job=job):
                    popover = self._popover(kind, job, target)
                    for key in ("wrap", "next", "previous", "desktop", "shell"):
                        self.assertNotIn(key, popover.item_buttons)
                    self.assertIn("hold", popover.item_buttons)
                    self.assertTrue(popover.item_buttons["hold"].view.isAccessibilitySelected())
                    self.assertEqual(str(popover.item_buttons["hold"].view.accessibilityLabel()),
                                     "Keep pointer here (Active)")
        # A job that is not an action is not touched.
        popover = self._popover("edge", {"kind": "cross", "target": SEA}, "bottom")
        self.assertFalse(popover.item_buttons["hold"].view.isAccessibilitySelected())
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            popover = self._popover("edge", {"kind": "next"}, "bottom")
            self.assertTrue(popover.item_buttons["next"].view.isAccessibilitySelected())
            self.assertFalse(popover.item_buttons["hold"].view.isAccessibilitySelected())
            for key in ("wrap", "previous", "desktop"):
                self.assertIn(key, popover.item_buttons)

    def _canvas(self, own="own-mac"):
        canvas = diagram.AtlasCanvas.alloc().init().setup()
        canvas.setFrame_(((0, 0), (720, 260)))
        canvas.set_easy_mode(True)
        tiles = {own: {"x": 0, "y": 0, "w": 160, "h": 90, "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}}}
        canvas.locked_at = lambda machine, display: False
        canvas.show_layout(tiles, {own: {"state": "this", "linked": True}}, {own: "This Mac"}, own, own)
        canvas.set_desk_zones(saved_zone_document(own))
        canvas._draw(False)
        return canvas

    def test_an_edge_saved_as_an_action_is_drawn_blocked_on_the_map(self):
        canvas = self._canvas()
        blocked = theme.cg("ink_3")
        expected = {("zone", "saved-" + job["kind"]) for _side, job, _span in SAVED_JOBS}
        self.assertEqual(set(canvas.desk_zone_layers), expected)
        for key, layer in canvas.desk_zone_layers.items():
            with self.subTest(zone=key):
                self.assertTrue(Quartz.CGColorEqualToColor(layer.strokeColor(), blocked))
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            canvas._draw(False)
            for key, layer in canvas.desk_zone_layers.items():
                with self.subTest(zone=key, flag="on"):
                    self.assertFalse(Quartz.CGColorEqualToColor(layer.strokeColor(), blocked))
        # A crossing zone keeps its colour.
        canvas.set_desk_zones(desk_zones.paint(desk_zones.empty(), "own-mac", "0",
            [{"side": "bottom", "span": [0.25, 0.75]}], {"kind": "cross", "target": SEA}, zone_id="crossing"))
        canvas._draw(False)
        self.assertTrue(Quartz.CGColorEqualToColor(
            canvas.desk_zone_layers[("zone", "crossing")].strokeColor(), theme.cg("signal")))

    def test_a_saved_action_edge_opens_the_popover_on_the_blocked_row(self):
        own = self.store.current()["machine_id"]
        document = saved_zone_document(own)
        for side, job in (("bottom", {"kind": "next"}),):
            document = desk_zones.paint(document, own, "0", [{"side": side, "span": [0, 1]}], job, zone_id="whole-edge")
        window = self._window(document)
        anchor = AppKit.NSMakeRect(196, 116, 8, 8)
        window._open_easy_edge_popover("0", "edge", "bottom", "whole", anchor)
        popover = window._easy_edge_popover
        self.assertEqual(popover.current_for_scope("whole")["job"], {"kind": "next"})
        self.assertNotIn("next", popover.item_buttons)
        self.assertTrue(popover.item_buttons["hold"].view.isAccessibilitySelected())
        popover.close()
        # The saved zone itself is still the action.
        saved = {zone["id"]: zone["job"] for zone in profiles.effective_zone_document(window.settings_store.current())["zones"]}
        self.assertEqual(saved["whole-edge"], {"kind": "next"})

    def test_selecting_a_saved_action_zone_in_the_advanced_editor_does_not_rewrite_it(self):
        own = self.store.current()["machine_id"]
        window = self._window(saved_zone_document(own))
        before = copy.deepcopy(profiles.effective_zone_document(self.store.current()))
        canvas = window.edge_canvas
        for ident in ("saved-wrap", "saved-next", "saved-desktop", "saved-shell"):
            zone = next(zone for zone in before["zones"] if zone["id"] == ident)
            canvas.selected_zone = ident
            self.assertIn(ident, [item["id"] for item in canvas.document["zones"]])
            window._edge_part_selected(zone, zone["path"][0]["side"], 0.5)
            window._refresh_edge_selection(self.store.current())
            self.assertEqual(window.zone_job_choice.value, "hold", ident)
            if hasattr(window.crossing_page, "zone_action_row"):
                self.assertEqual(window.crossing_page.zone_action_row.title.text, "Action for selected zone")
            window.refresh()
            self.assertEqual(profiles.effective_zone_document(self.store.current()), before, ident)
        self.assertEqual([key for key, _label in window.zone_job_choice.choices if not key.startswith("cross:")],
                         ["hold"])
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            canvas.selected_zone = "saved-wrap"
            window._refresh_edge_selection(self.store.current())
            self.assertEqual(window.zone_job_choice.value, "wrap")

    def test_saved_actions_and_beam_settings_load_and_survive_a_save(self):
        own = self.store.current()["machine_id"]
        library = Path(self.directory.name) / "beam-library.json"
        library.write_text(json.dumps({"saved": ["gesture"]}))
        settings = copy.deepcopy(self.store.current())
        settings["virtual_desktops"] = vd.normalise({
            "actions": [dict(id="z", display="A", shape="edge", edge="left", action="wrap", enabled=True)],
            "accept_remote": True, "excluded_apps": ["Example"],
            "numbered_shortcuts": {"2": "ctrl+2"}})
        source = dict(beam_source.DEFAULTS, enabled=True)
        settings["beam_source"] = beam_source.preferences(source)
        self.store.save_settings(settings)
        window = self._window(saved_zone_document(own))
        before = copy.deepcopy(self.store.current())
        self.assertEqual(before["virtual_desktops"]["actions"][0]["action"], "wrap")
        self.assertTrue(before["virtual_desktops"]["accept_remote"])
        self.assertEqual(before["beam_source"], settings["beam_source"])
        # Walk the pages and save without changing anything.
        for page in ("features", "crossing", "overview"):
            window._select_page(page)
        window.refresh()
        self.store.save_settings(copy.deepcopy(self.store.current()))
        after = self.store.current()
        for key in ("virtual_desktops", "beam_source"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(profiles.effective_zone_document(after), profiles.effective_zone_document(before))
        kinds = sorted(zone["job"]["kind"] for zone in profiles.effective_zone_document(after)["zones"])
        self.assertEqual(kinds, sorted(job["kind"] for _side, job, _span in SAVED_JOBS))
        reread = json.loads(self.store.path.read_text())
        self.assertEqual(reread["virtual_desktops"], before["virtual_desktops"])
        self.assertEqual(json.loads(library.read_text()), {"saved": ["gesture"]})
        # The engine ignores the saved actions, so nothing Beam or desktop related is running.
        self.assertFalse(self.controller.local_actions.enabled)
        self.assertFalse(self.controller.beam_capture.enabled)
        self.controller.configure_beam_capture("button", 4, enabled=True)
        self.assertFalse(self.controller.beam_capture.enabled)

    def test_visible_job_only_hides_action_jobs(self):
        self.assertIsNone(pages.visible_job({"kind": "next"}))
        self.assertIsNone(pages.visible_job({"kind": "shell", "shell": {}}))
        self.assertEqual(pages.visible_job({"kind": "cross", "target": SEA}), {"kind": "cross", "target": SEA})
        self.assertEqual(pages.visible_job({"kind": "blocked"}), {"kind": "blocked"})
        self.assertIsNone(pages.visible_job(None))
        with mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True):
            self.assertEqual(pages.visible_job({"kind": "next"}), {"kind": "next"})


if __name__ == "__main__":
    unittest.main()
