"""Exercise settings pages before their first native mount."""

from dataclasses import replace
import re
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest import mock
from core import mobile_access, pairing, phone_zone
from core.settings_catalogue import search_settings
from core.tests.phone_features import phone_features
from core.tests import waiting

from Foundation import NSDate, NSRunLoop

from test_window_geometry import kvm_bridge_app, offscreen_control_window


class LazySettingsTests(unittest.TestCase):
    def make_control(self, **fixture):
        control = offscreen_control_window(cleanup=self.addCleanup, preload=False, **fixture)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.window.close)
        return control

    def test_only_opening_page_is_built_before_first_paint(self):
        cases = (
            (False, (False, False), "readiness"),
            (False, (True, True), "computers"),
            (True, (True, True), "overview"),
        )
        for paired, grants, opener in cases:
            with self.subTest(opener=opener):
                control = self.make_control(paired=paired, grants=grants)
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
                self.assertEqual(control.page, opener)
                # Opening Computers also builds Overview to host its shared connection details.
                expected_pages = {"computers", "overview"} if opener == "computers" else {opener}
                self.assertEqual(set(control.pages), expected_pages)
                if opener == "computers":
                    self.assertTrue(control.page_sections["computers"])
                    self.assertEqual(control.host_field.stringValue(), control.controller.cfg.host)
                    self.assertIn("settings-sharing", control.computer_settings_panels)
                    for group in ("crossing", "shortcut", "design"):
                        self.assertTrue(control.same_table_states[group][1].text, group)
                else:
                    self.assertIsNone(control.panel.sheet)
                    self.assertIsNone(control.panel.machines_module)

    def test_sidebar_interrupts_background_build_and_retains_each_page(self):
        control = self.make_control(paired=True)
        control._start_page_warming()
        deadline = monotonic() + waiting.HANG_SECONDS

        def until(condition):
            while not condition() and monotonic() < deadline:
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(.002))
            self.assertTrue(condition())

        until(lambda: "crossing" in control._page_steps)
        control.sidebar.rows["design"][1].accessibilityPerformPress()
        self.assertEqual(control.page, "overview")
        until(lambda: control.page == "design")
        self.assertNotIn("crossing", control.pages)
        design = control.pages["design"]
        until(lambda: set(control.pages) == set(control._page_text))
        self.assertEqual(control.page, "design")
        self.assertIs(control.pages["design"], design)
        self.assertEqual(control._visited_pages, {"overview", "design"})

    def test_disabled_mobile_has_no_search_or_sidebar_entry_and_old_links_open_overview(self):
        control = self.make_control(paired=True)
        self.assertNotIn("mobile", control.sidebar.rows)
        self.assertNotIn("mobile", control._page_text)
        entries = control.settings_filter.entries()
        self.assertNotIn("mobile", {entry.page for entry in entries})
        for query in ("Pocket", "Phone zone", "Open Mobile", "Pair a phone"):
            self.assertFalse(search_settings(entries, query), query)
        control._select_page("transfers")
        control._select_page("mobile")
        self.assertEqual(control.page, "overview")
        self.assertFalse(hasattr(control, "mobile_workbench"))

    def test_disabled_mobile_shows_no_phone_text_with_a_saved_phone_and_zone(self):
        control = self.make_control(paired=True)
        store = control.settings_store
        phone = pairing.peer_entry(bytes([77]) * 16, "Saved phone", "ios", 0, "synthetic-phone", "", 1)
        store._cache["peers"].append(phone)
        store._cache["phone_zone"] = {**phone_zone.normalise(None), "enabled": True}
        self.assertFalse(mobile_access.paired(store.current()))
        tray = SimpleNamespace(settings_store=store, desktop_context=None,
                               controller=SimpleNamespace(phone_zone=None))
        kvm_bridge_app.TrayApp._sync_mobile_services(tray)
        self.assertIsNone(tray.desktop_context)
        self.assertIsNone(tray.controller.phone_zone)
        # The real book, so the saved phone reaches the Computers panel's own filtering.
        control.controller.book = store.book()
        control.panel._rows_key = None
        control.refresh()

        def shown(view):
            if view.isHidden():
                return
            for name in ("stringValue", "title"):
                if view.respondsToSelector_(name):
                    yield str(getattr(view, name)() or "")
            for child in view.subviews():
                yield from shown(child)

        phone_words = re.compile(r"Pocket|\bMobile\b|[Pp]hone zone|[Pp]air (a|another) phone|paired phone|Saved phone")
        for page in (*kvm_bridge_app.pages.KEYS, "parity"):
            with self.subTest(page=page):
                control._select_page(page)
                found = [text for text in shown(control.pages[page]) if phone_words.search(text)]
                self.assertEqual(found, [])

    def test_mobile_refresh_hides_addresses_before_computers_or_pairing_is_built(self):
        self.enterContext(phone_features())
        control = self.make_control(paired=True, configure=lambda cfg: setattr(cfg, "hide_addresses", True))
        control.sidebar.rows["mobile"][1].accessibilityPerformPress()
        self.assertEqual(set(control.pages), {"overview", "mobile"})
        self.assertIsNone(control.panel.sheet)
        self.assertTrue(control.mobile_workbench.view.isDescendantOf_(control.pages["mobile"]))

    def test_re_pair_from_mobile_builds_the_pairing_sheet_first(self):
        self.enterContext(phone_features())
        control = self.make_control(paired=True)
        control.sidebar.rows["mobile"][1].accessibilityPerformPress()
        self.assertIsNone(control.panel.sheet)
        entry = next(item for item in control.controller.book.peers() if item.get("token"))
        control.panel.re_pair(entry["token"])
        self.assertIsNotNone(control.panel.sheet)
        self.assertTrue(control.panel.open)
        self.assertEqual(control.panel.step, "address")
        field = control.panel.find_secret if control.controller.cfg.hide_addresses else control.panel.find_field
        self.assertEqual(field.stringValue(), entry.get("host") or "")

    def test_pairing_sheet_can_retry_after_a_failed_build_step(self):
        panel = self.make_control(paired=True).panel

        def failed_sheet():
            yield
            raise RuntimeError("pairing construction failed")

        with mock.patch.object(panel, "_sheet", failed_sheet):
            steps = panel.build_sheet_steps()
            next(steps)
            with self.assertRaisesRegex(RuntimeError, "pairing construction failed"):
                next(steps)
        self.assertIsNone(panel.sheet)
        self.assertIsNotNone(panel.build_sheet())

    def test_machines_lists_can_finish_through_a_second_page(self):
        panel = self.make_control(paired=True).panel
        warming = panel.build_list_steps()
        next(warming)
        button = panel.phone_button
        self.assertIsNone(panel.machines_module)

        panel.build_lists()

        with self.assertRaises(StopIteration):
            next(warming)
        self.assertIs(panel.phone_button, button)
        self.assertTrue(panel.phone_list.isDescendantOf_(panel.phone_module().view))
        self.assertIsNotNone(panel.machines_module)

    def test_partial_app_page_cannot_override_the_active_appearance_when_saving(self):
        control = self.make_control(paired=True, configure=lambda cfg: setattr(cfg, "appearance", "dark"))
        while not hasattr(control, "appearance_select"):
            self.assertTrue(control._step_page("app"))
        self.assertNotIn("app", control.pages)
        control.appearance_select.value = "system"
        with mock.patch.object(control.controller, "apply_settings"):
            kvm_bridge_app.ControlWindow._apply_settings(control)
        self.assertEqual(control.settings_store.save.call_args.args[0]["appearance"], "dark")

    def test_background_page_load_keeps_an_uncommitted_appearance_change(self):
        control = self.make_control(paired=True, configure=lambda cfg: setattr(cfg, "appearance", "dark"))
        control._ensure_page("app")
        control._appearance_chosen("light")
        control._ensure_page("readiness")
        self.assertEqual(control._appearance_choice, "light")
        self.assertFalse(kvm_bridge_app.theme.is_dark())

    def test_first_visit_loads_latest_saved_values_and_keeps_the_page(self):
        control = self.make_control(paired=True, configure=lambda cfg: setattr(cfg, "pointer_speed", 1.41))
        self.assertNotIn("features", control.pages)
        while not hasattr(control, "crossing_ledger"):
            self.assertTrue(control._step_page("crossing"))
        cfg = control.controller.cfg
        latest = replace(cfg, crossing={**cfg.crossing, "frame_rate": "half", "resistance_px": 67})
        control.controller.apply_settings(latest)
        control._load_shared(kvm_bridge_app.config_to_raw(latest))
        control.refresh()
        self.assertEqual(set(control.pages), {"overview"})
        for page in ("features", "design", "crossing"):
            control.sidebar.rows[page][1].accessibilityPerformPress()
        self.assertEqual(control.pointer_ruler.value, 141)
        self.assertEqual(control.frame_rate_select.value, latest.crossing["frame_rate"])
        self.assertEqual(control.resistance_ruler.value, 67)
        retained = control.pages["features"]
        control.sidebar.rows["features"][1].accessibilityPerformPress()
        self.assertIs(control.pages["features"], retained)

    def test_saving_a_loaded_control_keeps_values_owned_by_unbuilt_pages(self):
        control = self.make_control(paired=True)
        control.sidebar.rows["features"][1].accessibilityPerformPress()
        cfg = control.controller.cfg
        control.pointer_ruler.value = 137
        with mock.patch.object(control.controller, "apply_settings"):
            kvm_bridge_app.ControlWindow._apply_settings(control)
        raw = control.settings_store.save.call_args.args[0]
        self.assertEqual(raw["pointer_speed"], 1.37)
        self.assertEqual(raw["crossing"]["glow_colour"], cfg.crossing["glow_colour"])
        self.assertEqual(raw["crossing"]["resistance_px"], cfg.crossing["resistance_px"])
        self.assertEqual(set(control.pages), {"overview", "features"})

    def test_global_search_reveals_and_focuses_an_unvisited_page(self):
        control = self.make_control(paired=True)
        self.assertNotIn("app", control.pages)
        search = control.settings_filter
        search.set_query("Automatically check for updates")
        index = next(index for index, entry in enumerate(search.matches) if entry.page == "app")
        self.assertNotIn("app", control._visited_pages)
        search.buttons[index].accessibilityPerformPress()
        self.assertEqual(control.page, "app")
        self.assertFalse(control.pages["app"].isHiddenOrHasHiddenAncestor())
        self.assertIsNotNone(search.highlighted)
        self.assertTrue(control.window.firstResponder().isDescendantOf_(control.pages["app"]))
