"""Native Settings ledger acceptance. The lead runs this module on an isolated snapshot."""

import copy
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
import pages
import settings_ledger
import settings_store
import tokens
import widgets
from grouped_settings import DisclosureRow
from bridge_fakes import PAIRED_TOKEN
from test_click_focus import key as key_event
from core import phone_layout
from core import feature_flags
from core.tests.phone_features import phone_features
from core.row_descriptions import SETTINGS_ROW_HEIGHT


PHONE = "AQEBAQEBAQEBAQEBAQEBAQ"


class SettingsLedgerAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.enterContext(phone_features())
        self.window = offscreen_control_window(cleanup=self.addCleanup)

    def tearDown(self):
        self.window.window.close()

    @staticmethod
    def _rows(root):
        owner = getattr(root, "list_row_owner", None)
        if owner is not None:
            yield owner
        for child in root.subviews():
            yield from SettingsLedgerAcceptanceTests._rows(child)

    def _assert_mounted(self, view, page):
        self.assertTrue(view.isDescendantOf_(self.window.page_bodies[page]))
        self.assertIs(view.window(), self.window.window)
        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertGreater(view.bounds().size.width, 8)
        self.assertGreater(view.bounds().size.height, 8)

    def _assert_choice(self, choice, value, label):
        self.assertEqual(choice.value, value)
        self._assert_mounted(choice.view, "features")
        if choice is self.window.route_media_target:
            self.assertEqual(choice.popup.accessibilityValue(), label)
            self.assertFalse(choice.popup.isHiddenOrHasHiddenAncestor())
            return
        cell = next(cell for key, cell, _words in choice.cells if key == value)
        self.assertEqual(cell.accessibilityLabel(), label)
        self.assertEqual(cell.accessibilityValue(), 1)
        self.assertFalse(cell.isHiddenOrHasHiddenAncestor())

    def _run_loop(self, seconds):
        # settle() lays out without running the run loop, so deferred work needs it run here.
        from Foundation import NSDate, NSRunLoop
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))
        settle(self.window.window)

    def _wait_out_save_pause(self):
        # A change is written once its control has been still for 0.3 s (_changed). Deferred work
        # left by earlier windows can hold the run loop, so wait for the write, up to 5 s.
        import time
        self._run_loop(0.4)
        deadline = time.monotonic() + 5
        while self.window._save_pending and time.monotonic() < deadline:
            self._run_loop(0.05)

    def _reload(self):
        self.window._load(settings_store.config_to_raw(
            self.window.settings_store._config(self.window.settings_store.current())))
        settle(self.window.window)

    def test_beta_marks_only_mobile_and_unfinished_portals(self):
        from core import alpha

        if not alpha.BETA_ACTIVE:
            self.skipTest("Beta build only")

        def marked_views(view):
            identifier = view.accessibilityIdentifier()
            if identifier and str(identifier).startswith("alpha:"):
                yield str(identifier).split(":", 1)[1]
                self.assertEqual(view.accessibilityLabel(), "Beta")
            for child in view.subviews():
                yield from marked_views(child)

        found = set()
        for page in self.window.pages:
            self.window._select_page(page)
            found.update(marked_views(self.window.window.contentView()))
        for page, ledger in self.window.capability_ledgers.items():
            self.window._select_page(page)
            for key, *_ in ledger.capabilities:
                ledger.select(key)
                found.update(marked_views(self.window.window.contentView()))
        self.assertEqual(found, alpha.BETA_SURFACES)
        self.assertEqual(self.window.window.title(), "Beamer")

    def test_capability_pages_keep_their_authored_controls_and_inspection_does_not_write(self):
        control = self.window
        self.assertEqual(tuple(page[0] for page in pages.PAGES),
                         ("overview", "crossing", "features", "design", "mobile", "transfers", "audio", "computers", "readiness", "app"))
        self.assertEqual(tuple(control.capability_ledgers), ("features",))
        beam_rows = [item for item in control.feature_ledger.capabilities if item[0] == "beam"]
        if feature_flags.BEAM_ENABLED:
            self.assertEqual(beam_rows[0][:3], ("beam", settings_ledger.N_("Beam activation"), settings_ledger.N_("Extras")))
            self.assertIs(control.feature_ledger.module_views["beam"], control.feature_modules["beam"])
        else:
            self.assertFalse(beam_rows)
            self.assertNotIn("beam", control.feature_ledger.module_views)
            self.assertFalse(hasattr(control, "beam_workbench"))
        before = copy.deepcopy(control.settings_store.current())
        for page, ledger in control.capability_ledgers.items():
            with self.subTest(page=page):
                type(control)._select_page(control, page)
                self.assertEqual(ledger.selected, ledger.capabilities[0][0])
                for key, *_ in ledger.capabilities:
                    ledger.select(key)
                    settle(control.window)
                    self._assert_mounted(ledger.module_views[key], page)
        control._select_page("transfers")
        self.assertEqual(tuple(section.key for section in control.page_sections["transfers"]),
                         tuple(item[0] for item in settings_ledger.CAPABILITIES["transfers"]))
        for section in control.page_sections["transfers"]:
            self._assert_mounted(section.view, "transfers")
        self.assertEqual(control.settings_store.current(), before)

    def test_every_row_keeps_its_controls_in_or_directly_beneath_its_title_card(self):
        control = self.window
        for width in (520, 640, 900, 1728):
            control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            for page in ("features", "design", "transfers", "app", "computers"):
                control._select_page(page)
                for disclosure in control.grouped_disclosures.get(page, ()):
                    disclosure.set_open(True)
                settle(control.window)
                # Paired-computer cards carry a bare view-only owner: they are not option rows.
                rows = [row for row in self._rows(control.page_bodies[page]) if hasattr(row, "title")]
                self.assertTrue(rows, page)
                for index, row in enumerate(rows):
                    if row.view.isHiddenOrHasHiddenAncestor():
                        continue
                    with self.subTest(width=width, page=page, row=index, title=row.title.text):
                        self._assert_mounted(row.view, page)
                        # Titles keep one line unless the row opts in to wrapping; either way the
                        # whole title shows, never truncated.
                        title_view = row.title.view
                        if row.title.text and not title_view.cell().wraps():
                            self.assertGreaterEqual(title_view.frame().size.width + 1,
                                                    title_view.attributedStringValue().size().width)
                        self.assertTrue(row.description.wrap)
                        for label in (row.title, row.description):
                            if label.text:
                                self.assertEqual(str(label.view.accessibilityValue()), label.text)
                        if isinstance(row, DisclosureRow):
                            button = row.button.view
                            header = row.header
                            label = str(header.accessibilityLabel())
                            self.assertTrue(label == row.button.title or label.startswith(row.button.title + " "),
                                            (label, row.button.title))
                            self.assertIsInstance(button, AppKit.NSButton)
                            self.assertTrue(header.acceptsFirstResponder())
                            self.assertEqual(button.accessibilityValue(), str(int(row.is_open)))
                        if isinstance(row.control, widgets.Pressable):
                            self.assertTrue(row.control.accessibilityLabel())
                            self.assertTrue(row.control.isAccessibilityElement())
                            self.assertEqual(row.control.acceptsFirstResponder(),
                                             row.control.isAccessibilityEnabled())
                        for child in (row.control, row.content_only):
                            if child is None or child.isHiddenOrHasHiddenAncestor():
                                continue
                            rect = child.superview().convertRect_toView_(
                                child.alignmentRectForFrame_(child.frame()), row.view)
                            self.assertTrue(AppKit.NSContainsRect(
                                AppKit.NSInsetRect(row.view.bounds(), -1, -1), rect),
                                f"control={rect}, row={row.view.bounds()}")
                            self.assertGreater(rect.size.width, 8)
                            self.assertGreater(rect.size.height, 8)
                        if row.control is not None and row.title.text:
                            title = row.title.view.superview().convertRect_toView_(
                                row.title.view.alignmentRectForFrame_(row.title.view.frame()), row.view)
                            field = row.control.convertRect_toView_(row.control.bounds(), row.view)
                            self.assertFalse(AppKit.NSIntersectsRect(title, field))
                            # Inline switches already sit inside the padded preview card.
                            editor = control.grouped_design_preview
                            if row in (editor.shuffle_row, editor.activation_row, editor.landing_row):
                                self.assertAlmostEqual(title.origin.x, 0, delta=1)
                                in_card = row.view.convertRect_toView_(title, editor.panel)
                                self.assertGreaterEqual(in_card.origin.x, 12)
                            else:
                                self.assertGreaterEqual(title.origin.x, 12)

    def test_a_row_never_opens_beside_the_list_and_none_opens_empty(self):
        control = self.window
        for width in (520, 900, 1728):
            control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            for page, ledger in control.capability_ledgers.items():
                control._select_page(page)
                settle(control.window)
                for key, section in ledger.sections.items():
                    self.assertIsNotNone(section.content, key)
                    self.assertIs(ledger.module_views[ledger.capabilities[
                        [item[0] for item in ledger.capabilities].index(key)][-1]], section.content)

    def test_always_open_rows_do_not_offer_expand_actions_when_pressed(self):
        control = self.window
        before = copy.deepcopy(control.settings_store.current())
        control._select_page("features")
        row = control.feature_modules["pointer-feel"]
        owner = control.pointer_ruler.view.superview()
        for _ in range(200):
            self.assertFalse(row.accessibilityPerformPress())
        settle(control.window)
        self._assert_mounted(control.pointer_ruler.view, "features")
        self.assertIs(control.pointer_ruler.view.superview(), owner)
        disclosure = control.input_disclosures["local-keys"]
        self.assertFalse(disclosure.is_open)
        for _ in range(200):
            disclosure.button.view.performClick_(None)
            self.assertTrue(disclosure.is_open)
            self.assertFalse(control.ignored_recorder.view.isHiddenOrHasHiddenAncestor())
            disclosure.button.view.performClick_(None)
            self.assertFalse(disclosure.is_open)
            self.assertTrue(control.ignored_recorder.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(control.settings_store.current(), before)

    def test_a_switch_on_a_title_card_changes_the_setting_without_opening_the_row(self):
        control = self.window
        directory = self.enterContext(tempfile.TemporaryDirectory())
        store = settings_store.SettingsStore(Path(directory) / "settings.json")
        control.settings_store = store
        control.controller.cfg = store.load()
        control._load(settings_store.config_to_raw(control.controller.cfg))
        control._apply_settings = type(control)._apply_settings.__get__(control, type(control))
        control._select_page("features")
        for key, owner in (("idle-pointer", control.pointer_box), ("input-sources", control.independent_sources_switch)):
            with self.subTest(key=key):
                disclosure = control.input_disclosures.get(key)
                if disclosure is not None:
                    self.assertFalse(disclosure.is_open)
                    self.assertTrue(owner.view.isHiddenOrHasHiddenAncestor())
                    control.feature_ledger.select(key)
                switch = owner.view
                self.assertFalse(switch.isHiddenOrHasHiddenAncestor())
                self.assertTrue(switch.accessibilityLabel())
                self.assertEqual(switch.accessibilityRole(), AppKit.NSAccessibilityCheckBoxRole)
                self.assertTrue(switch.acceptsFirstResponder())
                before = owner.value
                self.assertEqual(switch.accessibilityValue(), int(before))
                self.assertTrue(switch.accessibilityPerformPress())
                self.assertNotEqual(owner.value, before)
                self.assertEqual(switch.accessibilityValue(), int(owner.value))
                setting = "hide_idle_pointer" if key == "idle-pointer" else "independent_sources"
                self._wait_out_save_pause()
                self.assertEqual(getattr(settings_store.SettingsStore(store.path).load(), setting), owner.value)
                if disclosure is not None:
                    self.assertTrue(disclosure.is_open)
                self.assertFalse(switch.isHiddenOrHasHiddenAncestor())
                self.assertTrue(control.window.makeFirstResponder_(switch))
                switch.keyDown_(key_event(control.window, " ", 49))
                self.assertEqual(owner.value, before)
                self.assertEqual(switch.accessibilityValue(), int(before))
                self._wait_out_save_pause()
                self.assertEqual(getattr(settings_store.SettingsStore(store.path).load(), setting), before)

    def test_media_and_modifier_states_refresh_in_the_open_inspector(self):
        control = self.window
        control._select_page("features")
        raw = control.settings_store.current()
        ledger = control.feature_ledger
        for key, owner, setting, choices in (
            ("media-keys", raw["crossing"], "media_policy", (("local", "This computer"), ("send", "Follow the pointer"))),
            ("modifiers", raw, "key_map", (("semantic", "Same shortcuts"), ("positional", "Same positions"))),
        ):
            ledger.select(key)
            for value, expected in choices:
                owner[setting] = value
                control.refresh()
                settle(control.window)
                self.assertEqual(ledger.selected, key)
                self._reload()
                choice = control.route_media_target if key == "media-keys" else control.modifier_select
                self._assert_choice(choice, "follow" if value == "send" else value, expected)

    def test_fresh_feature_summaries_match_the_effective_controls_without_saving(self):
        control = self.window
        before = copy.deepcopy(control.settings_store.current())
        for page, key, expected in (("features", "modifiers", "Same shortcuts"),
                                    ("features", "idle-pointer", "On")):
            with self.subTest(key=key):
                control._select_page(page)
                ledger = control.capability_ledgers[page]
                ledger.select(key)
                settle(control.window)
                if key == "modifiers":
                    self._assert_choice(control.modifier_select, "semantic", expected)
                else:
                    self._assert_mounted(control.pointer_box.view, page)
                    self.assertEqual(control.pointer_box.view.accessibilityValue(), 1)
        self.assertEqual(control.key_recorder.value, "alt_r")
        self.assertEqual(control.modifier_select.value, "semantic")
        self.assertTrue(control.pointer_box.value)
        self.assertEqual(control.settings_store.current(), before)
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()

    def test_enum_summaries_reuse_every_existing_control_label(self):
        control = self.window
        raw = control.settings_store.current()
        before = copy.deepcopy(raw)
        for page, key, owner, setting, choice in (
            ("features", "input-mode", raw, "input_mode", control.input_mode_select),
            ("features", "media-keys", raw["crossing"], "media_policy", control.route_media_target),
        ):
            control._select_page(page)
            ledger = control.capability_ledgers[page]
            for value, label in choice.choices:
                with self.subTest(page=page, setting=setting, value=value):
                    if key == "media-keys" and value not in ("local", "follow"):
                        from core import key_routes
                        raw["key_routes"] = {name: value for name in key_routes.MEDIA_KEYS}
                        owner[setting] = "send"
                        self._reload()
                        ledger.select(key)
                        self._assert_choice(choice, value, label)
                        continue
                    owner[setting] = value
                    self._reload()
                    ledger.select(key)
                    self._assert_choice(choice, value, label)
        raw.clear()
        raw.update(before)
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()

    def test_readiness_is_flat_and_inspection_does_not_write(self):
        control = self.window
        before = copy.deepcopy(control.settings_store.current())
        control._select_page("readiness")
        self.assertNotIn("readiness", control.capability_ledgers)
        self.assertEqual(tuple(control.readiness_modules), ("access", "link"))
        for view in control.readiness_modules.values():
            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(control.settings_store.current(), before)

    def test_app_sections_stay_open_and_keep_their_separate_controls(self):
        control = self.window
        before = copy.deepcopy(control.settings_store.current())
        control._select_page("app")
        self.assertNotIn("app", control.capability_ledgers)
        self.assertEqual(tuple(control.app_modules),
                         ("appearance", "language", "login", "dock", "updates", "support"))
        self.assertEqual(tuple(section.key for section in control.page_sections["app"]),
                         ("appearance", "keyboard-shortcuts", "login", "updates", "support"))
        owners = (control.appearance_select.view, control.language_select.view,
                  control.login_switch.view, control.dock_switch.view,
                  control.updates_switch.view, control.support_button.view,
                  next(iter(control.app_shortcut_customiser.rows.values()))["view"])
        for section in control.page_sections["app"]:
            with self.subTest(section=section.key):
                controls = [view for view in owners if view.isDescendantOf_(section.view)]
                self.assertTrue(controls)
                for view in controls:
                    self._assert_mounted(view, "app")
                section.collapse()
                for view in controls:
                    self._assert_mounted(view, "app")
        self.assertEqual([sum(view.isDescendantOf_(section.view)
                              for section in control.page_sections["app"]) for view in owners], [1] * len(owners))
        for value, label in control.appearance_select.choices:
            control.appearance_select.value = value
            cell = next(cell for key, cell, _words in control.appearance_select.cells if key == value)
            self.assertEqual(cell.accessibilityLabel(), label)
            self.assertEqual(cell.accessibilityValue(), 1)
        self.assertEqual(control.settings_store.current(), before)
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()

    def test_ledger_uses_the_same_chord_and_language_names_as_its_controls(self):
        control = self.window
        raw = control.settings_store.current()
        before = copy.deepcopy(raw)
        for value in ("ctrl+alt+shift+h", "cmd+shift+k"):
            with self.subTest(chord=value):
                raw["crossing"]["home_chord"] = value
                control.home_chord.set_value(value)
                self.assertNotIn("+", control.home_chord.key.text)
        control._select_page("app")
        for code, label in control.language_select.choices:
            with self.subTest(language=code):
                control.language_select.value = code
                self.assertEqual(control.language_select.value, code)
                self.assertEqual(control.language_select.popup.titleOfSelectedItem(), label)
                self.assertFalse(control.language_select.view.isHiddenOrHasHiddenAncestor())
        raw.clear()
        raw.update(before)
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()

    def test_app_controls_reload_saved_appearance_and_language_without_writing(self):
        from settings_store import config_to_raw

        control = self.window
        raw = control.settings_store.current()
        before = copy.deepcopy(raw)
        control._select_page("app")
        try:
            for setting, choice in (("appearance", control.appearance_select),
                                    ("language", control.language_select)):
                for value, label in choice.choices:
                    with self.subTest(setting=setting, value=value):
                        raw[setting] = value
                        # TrayApp reloads the validated flat config, not the nested settings document.
                        control._load(config_to_raw(control.settings_store._config(raw)))
                        settle(control.window)
                        self.assertEqual(choice.value, value)
                        self.assertFalse(choice.view.isHiddenOrHasHiddenAncestor())
                        if setting == "appearance":
                            cell = next(cell for key, cell, _words in choice.cells if key == value)
                            self.assertEqual(cell.accessibilityLabel(), label)
                            self.assertEqual(cell.accessibilityValue(), 1)
                            self.assertEqual(control.design_appearance_select.value, value)
                        else:
                            self.assertEqual(choice.popup.titleOfSelectedItem(), label)
                        self.assertEqual(raw[setting], value)
        finally:
            raw.clear()
            raw.update(before)
            control._load(config_to_raw(control.settings_store._config(raw)))
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()

    def test_grouped_counts_match_the_rendered_keys_routes_sources_and_transfers(self):
        control = self.window
        raw = control.settings_store.current()
        before = copy.deepcopy(raw)
        from core import protocol, key_routes
        peers = [protocol.id_text(bytes([n]) * 16) for n in (1, 2)]
        for count in (0, 1, 2):
            keys = ("f8", "f9")[:count]
            raw.update(key_routes=dict(zip(keys, peers)),
                       key_route_sources={key: [peer] for key, peer in zip(keys, peers)},
                       ignored_inputs=["button:back", "button:forward"][:count])
            with self.subTest(count=count):
                control._select_page("features")
                self._reload()
                control.input_disclosures["local-keys"].button.view.performClick_(None)
                settle(control.window)
                self.assertEqual(len(control.ignored_list.arrangedSubviews()), count)
                self.assertEqual(control.ignored_empty.view.isHiddenOrHasHiddenAncestor(), count != 0)
                self.assertEqual(len(control.route_source.choices) - 1, count)
                self.assertTrue(control.route_source.view.isHiddenOrHasHiddenAncestor())
                control.feature_ledger.select("key-source")
                settle(control.window)
                self._assert_mounted(control.route_source.view, "features")
                control.feature_ledger.select("key-routes")
                settle(control.window)
                expected = ", ".join(f"{dict(key_routes.KEY_CHOICES)[key]} to Unavailable computer" for key in keys)
                self.assertEqual(control.route_summary.text,
                                 f"Individual keys: {expected}" if count else
                                 "Other keys follow the keyboard unless you choose a destination.")
                self._assert_mounted(control.route_summary.view, "features")
                control._select_page("transfers")
                with mock.patch.object(control.controller.file_transfers, "snapshot", return_value=[
                        {"id": str(i), "direction": "send", "state": "transferring", "name": f"File {i}"}
                        for i in range(count)]):
                    control._refresh_files()
                    settle(control.window)
                    self.assertEqual(len(control._files_row_views), count)
                    self.assertEqual(len(control.files_rows.arrangedSubviews()), count or 1)
                    self._assert_mounted(control.files_rows, "transfers")
                    for i in range(count):
                        title = control._files_row_views[str(i)][0]
                        self.assertEqual(title.text, f"Sending: File {i}")
                        self._assert_mounted(title.view, "transfers")
        raw.clear()
        raw.update(before)
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()

    def test_routed_key_sources_count_distinct_computers_with_actual_setting_shape(self):
        from core import key_routes, protocol

        self.window._select_page("features")
        raw = self.window.settings_store.current()
        before = copy.deepcopy(raw)
        first, second = (protocol.id_text(bytes([n]) * 16) for n in (1, 2))
        self.window.feature_ledger.select("key-source")
        self.window.route_receive_key.value = "f8"
        for value, expected in (({}, set()), ({"f8": []}, set()),
                                ({"f8": [first, second]}, {first, second}),
                                ({"f8": [first], "f9": [first]}, {first})):
            with self.subTest(value=value):
                raw["key_route_sources"] = key_routes.validate_sources(value)
                self.window._refresh_key_routes(raw)
                settle(self.window.window)
                self._assert_mounted(self.window.route_source.view, "features")
                choices = [key for key, _label in self.window.route_source.choices if key]
                self.assertEqual(set(choices), expected)
                self.assertEqual(len(choices), len(expected))
                for source in expected:
                    self.window.route_source.value = source
                    self.window._refresh_key_routes(raw)
                    self.assertEqual(self.window.route_custom_allow.value, source in value.get("f8", ()))
        raw.clear()
        raw.update(before)
        self.window.settings_store.save.assert_not_called()
        self.window.settings_store.save_settings.assert_not_called()

    def test_advanced_sections_hold_the_pinned_portal_and_readiness_details(self):
        transfers = settings_ledger.CAPABILITIES["transfers"]
        self.assertEqual(next(row for row in transfers if row[0] == "pinned-portal")[2], "Advanced")
        self.assertNotIn("readiness", settings_ledger.CAPABILITIES)

    def _frame_rate_row(self):
        row = self.window.frame_rate_row
        caption, menu, _spacer = row.arrangedSubviews()
        self.assertEqual(caption.stringValue(), "Animation frame rate")
        self.assertIs(menu, self.window.frame_rate_select.view)
        return row, caption, menu

    def test_design_playback_has_one_plain_frame_rate_row(self):
        # The Advanced page is gone: the frame rate is one row of Design's Playback and placement.
        self.window.window.setFrame_display_(((100000, 100000), (900, 900)), False)
        self.window._select_page("design")
        settle(self.window.window)
        row, caption, menu = self._frame_rate_row()
        self.assertEqual(self.window.frame_rate_select.value, "display")
        self._assert_mounted(menu, "design")
        for width in (640, 900, 1300, 640):
            with self.subTest(width=width):
                self.window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(self.window.window)
                self.assertLessEqual(row.bounds().size.height, 36)
                self.assertFalse(AppKit.NSIntersectsRect(caption.frame(), menu.frame()))
                self.assertLessEqual(AppKit.NSMaxX(menu.frame()), row.bounds().size.width + 1)

    def test_frame_rate_half_persists_after_reloading_settings(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        store = settings_store.SettingsStore(Path(directory) / "settings.json")
        self.window.controller.cfg = store.load()
        self.window.settings_store = store
        self.assertIs(self.window.settings_store, store)
        self.window._apply_settings = type(self.window)._apply_settings.__get__(
            self.window, type(self.window))

        choice = self.window.frame_rate_select
        choice.value = "half"
        choice.popup.sendAction_to_(choice.popup.action(), choice.popup.target())
        self.assertEqual(self.window.frame_rate_select.value, "half")
        self.assertTrue(self.window._save_pending)
        with mock.patch.object(store, "save", wraps=store.save) as save, \
                mock.patch.object(self.window, "_say", wraps=self.window._say) as say:
            self._wait_out_save_pause()
        self.assertFalse(self.window._save_pending)
        self.assertEqual(save.call_count, 1, f"save calls={save.call_args_list}; status={say.call_args_list}")
        self.assertEqual(save.call_args.args[0]["crossing"]["frame_rate"], "half")
        self.assertEqual(self.window.controller.cfg.crossing["frame_rate"], "half")

        reloaded = settings_store.SettingsStore(store.path).load()
        self.assertEqual(reloaded.crossing["frame_rate"], "half")
        self.window._load(settings_store.config_to_raw(reloaded))
        self.window._select_page("design")
        settle(self.window.window)
        self.assertEqual(self.window.frame_rate_select.value, "half")
        _row, _caption, menu = self._frame_rate_row()
        self._assert_mounted(menu, "design")
        self.assertEqual(choice.popup.titleOfSelectedItem(), "Half rate")
        self.assertEqual(choice.popup.accessibilityValue(), "Half rate")

    def test_each_register_row_mounts_its_existing_native_owner(self):
        def contains(root, target):
            return root == target or any(contains(child, target) for child in root.subviews())

        for page, ledger in self.window.capability_ledgers.items():
            self.window._select_page(page)
            for key, *_rest, module_key in ledger.capabilities:
                with self.subTest(page=page, capability=key):
                    self.assertIn(module_key, ledger.module_views)
                    ledger.select(key)
                    section = ledger.sections[key]
                    self.assertIs(section.content, ledger.module_views[module_key])
                    settle(self.window.window)
                    self._assert_mounted(section.content, page)
        for owner in (self.window.input_mode_select, self.window.route_media_target, self.window.modifier_select,
                      self.window.pointer_box, self.window.ignored_recorder):
            self._assert_mounted(owner.view, "features")
        workbench = self.window.mobile_workbench
        self.assertTrue(contains(workbench.phones_section.view, self.window.panel.phone_list))
        self.assertTrue(contains(workbench.phones_section.view, workbench.pair_button.view))
        self.assertFalse(contains(self.window.panel.machines_module.view, self.window.panel.phone_list))

    def test_leaving_recorder_features_disarms_their_native_monitors(self):
        control = self.window
        ledger = control.feature_ledger
        control._select_page("crossing")
        # Armed, the shortcut recorder holds an application-wide key monitor; leaving Crossing lets it go.
        # (Leaving cancels it from both the page and its Shortcut section, so count the monitor, not calls.)
        control.key_recorder._clicked()
        self.assertIsNotNone(control.key_recorder.monitor)
        control._select_page("features")
        ledger.select("pointer-feel")
        self.assertIsNone(control.key_recorder.monitor)

        control._select_page("features")
        with mock.patch.object(control.ignored_recorder, "cancel") as ignored_cancel:
            ledger.select("local-keys")
            ledger.select("pointer-feel")
            ignored_cancel.assert_called_once_with()

    def test_leaving_preview_features_stops_preview_without_resetting_settings(self):
        control = self.window
        before = copy.deepcopy(control.settings_store.current())
        control._select_page("design")
        with mock.patch.object(control.glow_style_select, "cancel") as cancel_style, \
                mock.patch.object(control.previews, "stop") as stop_preview, \
                mock.patch.object(control.tile_hover, "stop") as stop_hover:
            control._select_page("design")
            control._select_page("features")
            cancel_style.assert_called_once_with()
            stop_preview.assert_called()
            stop_hover.assert_called()
        self.assertEqual(control.settings_store.current(), before)

    def test_every_local_action_recorder_is_cancelled_when_its_detail_closes(self):
        control = self.window
        editor = control.local_actions_editor
        recorders = (editor.hotkey, editor.numbered_recorder, *editor.shortcut_controls.values())
        with ExitStack() as stack:
            cancellations = [stack.enter_context(mock.patch.object(recorder, "cancel"))
                             for recorder in recorders]
            control._select_page("crossing")
            control.crossing_page.show_extras(True)
            control._select_page("features")
        self.assertTrue(all(cancel.call_count == 1 for cancel in cancellations))

    def test_split_panels_mount_their_own_controls_without_changing_saved_values(self):
        control = self.window
        before = copy.deepcopy(control.settings_store.current())
        def contains(root, target):
            return root == target or any(contains(child, target) for child in root.subviews())

        self.assertIn("vm-display", control.crossing_page.sections)
        self.assertTrue(contains(control.crossing_page.sections["vm-display"].view, control.display_peer_editor.host.view))
        self.assertTrue(contains(control.crossing_page.advanced_edges, control.crossing_page.sections["vm-display"].view))
        action_sections = (
            ("desktop-actions", control.local_actions_editor.enabled.view),
            ("desktop-actions", control.local_actions_editor.numbered_recorder.view),
            ("desktop-permissions", control.local_actions_editor.accept_remote.view),
        )
        if not feature_flags.BEAM_ENABLED:
            # Beam and the desktop actions return in 1.6.1; their sections are not on the page.
            self.assertTrue(all(key not in control.crossing_page.sections for key, _target in action_sections))
            action_sections = ()
        for key, target in action_sections + (
            ("shortcut", control.shortcut_customiser.rows["switch"]["view"]),
            ("back", control.home_chord.view),
        ):
            with self.subTest(key=key):
                self.assertTrue(contains(control.crossing_page.sections[key].view, target))
        self.assertTrue(contains(control.crossing_page.sections["guard"].view, control.hold_box.view))
        self.assertFalse(contains(control.input_panels["protection"].view, control.hold_box.view))
        self.assertTrue(contains(control.crossing_page.grouped_vm.well.view, control.display_peer_editor.host.view))
        for key, target in (("media-keys", control.route_media_target.view),
                            ("idle-pointer", control.pointer_box.view)):
            with self.subTest(key=key):
                control.sidebar.rows["features"][1].accessibilityPerformPress()
                self.assertEqual(control.page, "features")
                control.feature_ledger.select(key)
                settle(control.window)
                self.assertTrue(contains(control.feature_ledger.module_views[key], target))
                self._assert_mounted(target, "features")
        self.assertEqual(control.settings_store.current(), before)

    def test_disclosures_open_and_close_without_saving_or_hiding_recorder_capture(self):
        control = self.window
        before = copy.deepcopy(control.settings_store.current())
        control._select_page("crossing")
        control.crossing_page.show_extras(True)
        editor = control.local_actions_editor
        editor.shape.value = "hotkey"
        self.assertTrue(AppKit.NSApp.sendAction_to_from_(
            editor.shape.popup.action(), editor.shape.popup.target(), editor.shape.popup))
        disclosure = next(row for row in self._rows(control.local_actions_editor.module.view)
                          if isinstance(row, DisclosureRow) and editor.hotkey.view.isDescendantOf_(row.well.view))
        button = disclosure.button.view
        self.assertEqual(button.accessibilityValue(), "0")
        button.performClick_(None)
        settle(control.window)
        self.assertEqual(button.accessibilityValue(), "1")
        self.assertFalse(control.local_actions_editor.hotkey.view.isHiddenOrHasHiddenAncestor())
        with mock.patch.object(control.local_actions_editor.hotkey, "cancel") as cancel:
            button.performClick_(None)
        cancel.assert_called_once_with()
        self.assertEqual(button.accessibilityValue(), "0")
        self.assertEqual(control.settings_store.current(), before)

    def test_phone_pairing_affordance_selects_cards_and_keeps_desktop_sheet_separate(self):
        control = self.window
        def contains(root, target):
            return root == target or any(contains(child, target) for child in root.subviews())

        control.mobile_workbench.pairing.open = mock.Mock()
        button = control.panel.phone_button.view
        # callback_target wraps every callback, so the button is driven through its own action.
        self.assertIs(button.target(), control.panel.phone_button.target)
        for _ in range(2):
            self.assertTrue(AppKit.NSApp.sendAction_to_from_(button.action(), button.target(), button))
            self.assertEqual(control.page, "mobile")
            self.assertNotIn("mobile", control.capability_ledgers)
            self.assertTrue(contains(control.mobile_workbench.phones_section.view, control.mobile_workbench.pairing_module.view))
            self.assertFalse(contains(control.mobile_workbench.view, control.panel.sheet.view))
            control._select_page("computers")
            control._mount_pairing_sheet("computers")
            self.assertTrue(contains(control.panel.pairing_host, control.panel.sheet.view))
            control._select_page("mobile")
        self.assertGreaterEqual(control.mobile_workbench.pairing.open.call_count, 2)

    def test_rename_and_menu_pairing_callbacks_select_their_attached_owners(self):
        control = self.window
        peer = "AgICAgICAgICAgICAgICAg"
        control.settings_store.current()["peers"].append(dict(
            id=peer, token="synthetic-peer-token", name="Synthetic computer", platform="windows",
            host="192.0.2.30", port=24820, in_use=True, linked=True, paired_at=1_700_000_000,
        ))
        control._load_ways()
        row = control.crossing_ledger.rows[peer]
        row.begin_rename()
        self.assertEqual(control.page, "crossing")
        ways_body = control.crossing_page.sections["ways"].body
        self.assertTrue(control.crossing_page.other_ways_box.isDescendantOf_(ways_body))
        self.assertTrue(control.crossing_ledger.isDescendantOf_(control.crossing_page.other_ways_box))
        self.assertTrue(control.crossing_ledger.isDescendantOf_(control.crossing_page.grouped_other.well.view))
        self.assertIs(row.name_field.window(), control.window)
        row.finish_rename(False)

        control.panel.open = True
        control._open_pairing()
        self.assertEqual(control.page, "computers")
        self.assertEqual(control.panel.sheet.view.superview(), control.panel.pairing_host)

    def test_mobile_is_one_open_page_and_handles_legacy_messages(self):
        control = self.window
        self.assertNotIn("mobile", control.capability_ledgers)
        self.assertEqual(tuple(item[0] for item in settings_ledger.CAPABILITIES["mobile"]),
                         ("phone-connection", "phone-zone", "desktop-shortcuts"))
        workbench = control.mobile_workbench
        self.assertEqual([panel.title.text for panel in workbench._grouped_panels],
                         ["Phones", "Phone zone", "Desktop shortcuts"])
        self.assertEqual(list(workbench.view.arrangedSubviews()),
                         [panel.view for panel in workbench._grouped_panels])
        card = workbench.download_row.view
        self.assertEqual(card.identifier(), "mobile-download")
        self.assertTrue(card.isDescendantOf_(workbench._grouped_panels[0].view))
        self.assertTrue(workbench.download_view.isDescendantOf_(card))
        control._select_page("mobile")
        settle(control.window)
        self.assertFalse(workbench.mobile_unlocked)
        self._assert_mounted(workbench._grouped_panels[0].view, "mobile")
        self._assert_mounted(card, "mobile")
        search = control.settings_filter
        found = [entry for entry in search.entries()
                 if entry.page == "mobile" and any("Get Beamer Pocket" in text for text in entry.labels)]
        self.assertTrue(found, "search must find the Pocket download card")
        self.assertTrue(any(card.isDescendantOf_(search.targets[(entry.page, entry.key)][0]) for entry in found))
        for panel in workbench._grouped_panels[1:]:
            self.assertTrue(panel.view.isHiddenOrHasHiddenAncestor())
        control.settings_store.current()["peers"].append(dict(
            id=PHONE, token=PAIRED_TOKEN, name="Synthetic phone", platform="ios",
            host="192.0.2.31", port=0, in_use=True, linked=True, paired_at=1_700_000_000))
        workbench.refresh()
        settle(control.window)
        self.assertTrue(workbench.mobile_unlocked)
        for panel in workbench._grouped_panels:
            self._assert_mounted(panel.view, "mobile")
        self.assertTrue(card.isHiddenOrHasHiddenAncestor())
        self.assertFalse(hasattr(workbench, "canvas"))
        request_id = "11111111-2222-4333-8444-555555555555"
        for kind in phone_layout.LEGACY_WIRE_TYPES:
            control.mobile_workbench.handle_legacy_message(PHONE, {"type": kind, "request_id": request_id})

    def test_all_detail_owners_fit_and_last_controls_remain_reachable_at_minimum_and_zoom(self):
        self._assert_detail_owners_fit(self.window.capability_ledgers)

    def _assert_detail_owners_fit(self, ledgers, keys=None):
        control = self.window

        def descendants(view):
            for child in view.subviews():
                yield child
                # A control is measured by its own alignment rect. Its subviews are AppKit's: a
                # wrapping NSButton's private title field sits 4 pt outside the button at every width.
                if not isinstance(child, AppKit.NSControl):
                    yield from descendants(child)

        def describe(view, root):
            chain = []
            current = view
            while current is not None and current != root:
                frame = current.frame()
                chain.append(f"{type(current).__name__[-24:]}@{frame.origin.x:g},{frame.size.width:g}")
                current = current.superview()
            text = view.stringValue() if hasattr(view, "stringValue") else ""
            return f"{text!r} via {' < '.join(chain)}"

        for zoom in (1.0, 1.5, 2.0):
            control.window.contentView().set_zoom(zoom)
            control.window.setFrame_display_(((100000, 100000), (640 * zoom, 540 * zoom)), False)
            for page in (*ledgers, "transfers", "app"):
                control._select_page(page)
                ledger = ledgers.get(page)
                sections = (list(ledger.sections.values()) if ledger is not None
                            else control.page_sections[page])
                host = ledger.detail_host if ledger is not None else control.page_bodies[page]
                for section in sections:
                    key = section.key
                    if keys is not None and key not in keys:
                        continue
                    if ledger is not None:
                        ledger.select(key)
                    settle(control.window)
                    with self.subTest(zoom=zoom, page=page, capability=key):
                        self.assertGreaterEqual(host.bounds().size.width, 240)
                        root = section.row.view if section.inline_control is not None else section.content
                        self.assertGreaterEqual(root.bounds().size.width, 200)
                        self.assertIsNotNone(root.window())
                        actions = []
                        if key == "crossing":
                            table = control.crossing_ledger
                            for row in table.rows.values():
                                cells = [cell for cell in row.cells.values()
                                         if not cell.isHidden() and cell.frame().size.height > 0]
                                for index, cell in enumerate(cells):
                                    for other in cells[index + 1:]:
                                        self.assertFalse(AppKit.NSIntersectsRect(cell.frame(), other.frame()))
                        for view in descendants(root):
                            if view.isHiddenOrHasHiddenAncestor():
                                continue
                            owner = host
                            scroll = view.enclosingScrollView()
                            if scroll is not None and scroll != control.pages[page]:
                                owner = scroll.documentView()
                            rect = view.superview().convertRect_toView_(
                                view.alignmentRectForFrame_(view.frame()), owner)
                            where = describe(view, root)
                            self.assertGreaterEqual(rect.origin.x, -1, where)
                            self.assertLessEqual(rect.origin.x + rect.size.width,
                                                 owner.bounds().size.width + 1, where)
                            if isinstance(view, (AppKit.NSControl, widgets.Pressable, widgets._RulerView)):
                                self.assertGreater(view.bounds().size.width, 8, where)
                                self.assertGreater(view.bounds().size.height, 8, where)
                                actions.append(view)
                        if actions:
                            # A control inside a list that scrolls on its own is reached by that list.
                            outer = [view for view in actions
                                     if view.enclosingScrollView() in (None, control.pages[page])]
                            final = max(outer or actions, key=lambda view: view.convertRect_toView_(
                                view.bounds(), host).origin.y)
                            final.scrollRectToVisible_(final.bounds())
                            settle(control.window)
                            page_clip = control.pages[page].contentView()
                            rect = final.convertRect_toView_(final.bounds(), page_clip)
                            self.assertTrue(AppKit.NSIntersectsRect(rect, page_clip.bounds()))

    def test_all_pages_fill_the_window_and_have_a_bounded_grouped_scroll(self):
        control = self.window
        for width in (900, 1728):
            control.window.setFrame_display_(((100000, 100000), (width, 1084)), False)
            for page in ("features", "design", "transfers", "app", "computers"):
                control._select_page(page)
                settle(control.window)
                scroll = control.pages[page]
                page_clip = scroll.contentView()
                register_scroll = control.page_bodies[page].enclosingScrollView()
                clip = register_scroll.contentView()
                document = register_scroll.documentView()
                with self.subTest(width=width, page=page):
                    body_width = control.page_bodies[page].bounds().size.width
                    available = document.bounds().size.width - 2 * tokens.GROUPED["column_inset"]
                    self.assertAlmostEqual(body_width, min(tokens.PAGE_CONTENT_MAX, available), delta=2)
                    rows = [row for row in self._rows(control.page_bodies[page])
                            if not row.view.isHiddenOrHasHiddenAncestor()]
                    self.assertTrue(rows)
                    for row in rows:
                        self.assertIs(row.view.enclosingScrollView(), register_scroll)
                        self.assertGreater(row.view.bounds().size.width, 240)
                    height = document.frame().size.height
                    maximum = max(0, height - clip.bounds().size.height)
                    for _ in range(3):
                        clip.scrollToPoint_((0, maximum))
                        register_scroll.reflectScrolledClipView_(clip)
                        settle(control.window)
                        self.assertAlmostEqual(document.frame().size.height, height, delta=1)
                    clip.scrollToPoint_((0, 0))
                    register_scroll.reflectScrolledClipView_(clip)
                    settle(control.window)
                    first = rows[0].view
                    self.assertTrue(AppKit.NSIntersectsRect(
                        first.convertRect_toView_(first.bounds(), clip), clip.bounds()))

    def test_receiving_rejects_an_empty_limit_and_reloads_the_stored_limit(self):
        control = self.window
        control._select_page("transfers")
        raw = control.settings_store.current()
        stored_limit = raw["files_max_mib"]
        more = control.grouped_disclosures["transfers"]
        self.assertEqual(len(more), 3)
        self.assertTrue(all(not row.is_open for row in more))
        for row, editor in zip(more, (control.clipboard_exclusions, control.files_limit, control.pinned_portal_settings.peer)):
            self.assertTrue(editor.isHiddenOrHasHiddenAncestor())
            row.button.view.performClick_(None)
            settle(control.window)
            self._assert_mounted(editor, "transfers")
        control.files_limit.setStringValue_("")
        self.assertTrue(AppKit.NSApp.sendAction_to_from_(
            control.files_limit.action(), control.files_limit.target(), control.files_limit))
        # The note's row is shown again on the next run-loop turn (CONTENT_REFRESH_KEY's callAfter).
        self._run_loop(0.05)
        self.assertEqual(raw["files_max_mib"], stored_limit)
        self.assertEqual(control.receive_feedback.text, "Enter a whole number from 1 to 65,536 MB.")
        self._assert_mounted(control.receive_feedback.view, "transfers")
        raw["files_max_mib"] = 2048
        control._refresh_files()
        settle(control.window)
        self.assertEqual(control.files_limit.stringValue(), "2048")
        self._assert_mounted(control.files_limit, "transfers")
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()


if __name__ == "__main__":
    unittest.main()
