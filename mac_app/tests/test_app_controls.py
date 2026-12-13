"""Compact App rows and shared native pickers in an unopened synthetic window."""

import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle
from inline_choice import InlineChoice
import tokens
from core.row_descriptions import SETTINGS_ROW_HEIGHT

widgets = kvm_bridge_app.widgets


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


class AppControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)

    def test_app_rows_stay_labelled_and_compact_at_narrow_widths(self):
        control = self.control
        control._select_page("app")
        self.assertEqual(len(control.app_setting_groups), 3)
        for dark in (False, True):
            control._apply_appearance('dark' if dark else 'light')
            for width in (640, 720, 900, 1440):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                edges = []
                for title, owner in control.app_setting_rows.items():
                    with self.subTest(dark=dark, width=width, title=title):
                        view = owner.control
                        row = owner.view
                        self.assertEqual(owner.words.text, title)
                        self.assertFalse(owner.words.view.isHiddenOrHasHiddenAncestor())
                        self.assertEqual(owner.help.view.isHiddenOrHasHiddenAncestor(), not bool(owner.help.text))
                        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
# Grouped rows keep the 120 pt line floor, and
                        # since the grouped App page (9b8133da6) the help sits under that line.
                        # Compact: the line stays at the floor and the row adds only its padding and help.
                        line = owner.line.bounds().size.height
                        self.assertLessEqual(line, SETTINGS_ROW_HEIGHT + 1)
                        extra = 0
                        if not owner.help.view.isHiddenOrHasHiddenAncestor():
                            extra = tokens.GROUPED["description_gap"] + owner.help.view.bounds().size.height
                        self.assertLessEqual(row.bounds().size.height,
                                             line + 2 * tokens.GROUPED["option_padding_mac"] + extra + 1)
                        self.assertLessEqual(view.bounds().size.height, 34)
                        self.assertLessEqual(view.bounds().size.width, 241)
                        words = owner.reading.convertRect_toView_(owner.reading.bounds(), row)
                        rect = view.convertRect_toView_(view.bounds(), row)
                        # The grouped row's own 12 pt gap (8061b798c; OptionRow.arrange budgets 120 + 12); bare since 4cca7969e,
                        # measured from the reading column, which stretches up to the control.
                        self.assertEqual(owner.line.spacing(), 12)
                        self.assertLessEqual(words.origin.x + words.size.width + 12, rect.origin.x + 0.5)
                        self.assertAlmostEqual(AppKit.NSMidY(words), AppKit.NSMidY(rect), delta=1)
                        self.assertLessEqual(AppKit.NSMaxX(rect), row.bounds().size.width + 1)
                        page = control.pages['app'].documentView()
                        edges.append(AppKit.NSMaxX(view.convertRect_toView_(view.bounds(), page)))
                self.assertLessEqual(max(edges) - min(edges), 1)
                self.assertFalse(control.window.isVisible())

    def test_task_switch_preserves_selection_and_restores_feature_order(self):
        from unittest.mock import patch
        from core.settings_catalogue import sidebar_groups
        from settings_store import SettingsStore

        control = offscreen_control_window(cleanup=self.addCleanup)
        control.settings_store = SettingsStore(control.settings_store.path)
        control._select_page("app")
        settle(control.window)
        sidebar = control.sidebar
        switch = control.sidebar_task_switch
        original = list(sidebar.keys)
        self.assertFalse(switch.value)
        self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
        switch._toggle()
        settle(control.window)
        self.assertTrue(SettingsStore(control.settings_store.path).current()["sidebar_by_task"])
        groups = sidebar_groups(original, True)
        order = [key for _, keys in groups for key in keys]
        self.assertEqual(sidebar.keys, order)
        self.assertEqual(len(sidebar._task_headings), len(groups))
        views = list(sidebar._list_stack.arrangedSubviews())
        self.assertEqual(sorted(order, key=lambda key: views.index(sidebar.rows[key][1])), order)
        self.assertEqual([key for key, _ in control.page_choice.choices], order)
        self.assertEqual(control.page_choice.value, "app")
        self.assertEqual(sidebar.selected, "app")
        sidebar.step(-1)
        self.assertEqual(sidebar.selected, "design")
        control._select_page("app")
        with patch.object(control.settings_store, "save_settings", side_effect=OSError):
            switch._toggle()
        self.assertTrue(switch.value)
        self.assertEqual(sidebar.keys, order)
        switch._toggle()
        self.assertEqual(sidebar.keys, original)
        self.assertFalse(sidebar._task_headings)
        self.assertFalse(SettingsStore(control.settings_store.path).current()["sidebar_by_task"])

    def test_window_size_menu_action_changes_and_persists_zoom(self):
        from core import ui_zoom
        from settings_store import SettingsStore

        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.settings_store._test_directory.cleanup)
        store = control.settings_store
        control.settings_store = SettingsStore(store.path)
        control.settings_store.save_settings(store.current())
        index = next(index for index, (value, _title) in enumerate(control.zoom_select.choices) if value == 1.25)
        control.zoom_select.popup.menu().performActionForItemAtIndex_(index)
        self.assertEqual(control._ui_zoom, 1.25)
        self.assertEqual(SettingsStore(store.path).current()[ui_zoom.SETTING], 1.25)
        self.assertFalse(control.window.isVisible())

    def test_empty_update_status_collapses_and_returns_when_populated(self):
        control = self.control
        control._select_page("app")

        def settled(hidden):
            # The status row follows its label one run-loop turn later (widgets.Label._render
            # defers the panel refresh). settle() stopped turning the run loop in 230ba2891, so
            # turn it here, as the app does, for at most a second.
            deadline = AppKit.NSDate.dateWithTimeIntervalSinceNow_(1)
            while True:
                settle(control.window)
                if (control.update_status.view.isHiddenOrHasHiddenAncestor() == hidden
                        or deadline.timeIntervalSinceNow() <= 0):
                    return control.update_status.view.isHiddenOrHasHiddenAncestor()
                AppKit.NSRunLoop.currentRunLoop().runMode_beforeDate_(
                    AppKit.NSDefaultRunLoopMode, AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.01))

        control.update_status.set("")
        self.assertTrue(settled(True))
        control.update_status.set("Synthetic update status")
        self.assertFalse(settled(False))
        self.assertGreater(control.update_status.view.bounds().size.height, 0)
        control.update_status.set("")
        self.assertTrue(settled(True))

    def test_every_shared_picker_uses_one_native_control(self):
        pickers = {view for page in self.control.pages.values() for view in walk(page)
                   if isinstance(view, InlineChoice)}
        # Check known native menus across the live pages without counting
        # pickers from disabled panels or the retired painter.
        for menu in (self.control.zoom_select, self.control.ui_font_select,
                     self.control.cursor_centering_select, self.control.effect_method_select,
                     self.control.frame_rate_select, self.control.follow_select):
            self.assertIn(menu.view, pickers)
            self.assertIs(menu.view.state, menu.popup)
        for view in pickers:
            with self.subTest(label=view.state.accessibilityLabel()):
                self.assertIsInstance(view.state, AppKit.NSPopUpButton)
                self.assertFalse(view.state.isHidden())
                self.assertTrue(view.options.isHidden())
                self.assertFalse(view.retained)
                self.assertTrue(view.state.isBordered())
                self.assertEqual(view.state.focusRingType(), AppKit.NSFocusRingTypeDefault)

    def test_native_menu_action_changes_once_and_survives_choice_refresh(self):
        calls = []
        choice = widgets.MenuChoice([("one", "One"), ("two", "Two")], calls.append, label="Fixture")
        choice.popup.menu().performActionForItemAtIndex_(1)
        self.assertEqual(choice.value, "two")
        self.assertEqual(calls, ["two"])
        self.assertEqual(choice.popup.accessibilityValue(), "Two")
        popup = choice.popup
        choice.set_choices([("two", "Renamed"), ("three", "Three")])
        self.assertIs(choice.popup, popup)
        self.assertEqual(choice.value, "two")
        self.assertEqual(choice.popup.titleOfSelectedItem(), "Renamed")
        self.assertEqual(calls, ["two"])

    def test_local_time_keeps_its_typed_editor(self):
        calls = []
        choice = widgets.MenuChoice([(n, f"{n // 60:02}:{n % 60:02}") for n in range(1440)], calls.append)
        self.assertTrue(choice.popup.isHidden())
        choice.view.time_field.setStringValue_("09:05")
        choice.view.retained[0].view.sendAction_to_(
            choice.view.retained[0].view.action(), choice.view.retained[0].view.target())
        self.assertEqual(choice.value, 545)
        self.assertEqual(calls, [545])

    def test_menu_updates_preserve_explicit_disabled_choices(self):
        calls = []
        choice = widgets.MenuChoice([("one", "One"), ("two", "Unavailable peer")], calls.append)
        item = choice.popup.itemAtIndex_(1)
        item.setEnabled_(False)
        item.setToolTip_("This peer cannot share its design.")
        choice.popup.menu().update()
        self.assertFalse(choice.popup.menu().autoenablesItems())
        self.assertFalse(item.isEnabled())
        self.assertEqual(item.toolTip(), "This peer cannot share its design.")
        choice.view.choose(1)
        self.assertEqual(choice.value, "one")
        self.assertFalse(calls)
        choice.popup.setEnabled_(False)
        choice.view.choose(0)
        self.assertFalse(calls)
