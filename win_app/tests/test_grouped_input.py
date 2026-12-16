"""Real offscreen input events against the retained Grouped input controls."""

import unittest

from core.row_descriptions import SETTINGS_ROW_HEIGHT
from unittest import mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollArea
from core.settings_catalogue import search_settings

import test_qtport_pages as fixture
from actions_on_fixture import actions_on_for
import grouped_settings
import app_config
import tokens


class GroupedInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.QtPortPages.setUpClass.__func__(cls)

    def setUp(self):
        actions_on_for(self, "test_beam_feedback_edit_keeps_original_controls_mounted")
        kvm = fixture.layout_fixture.kvm
        self.pointer_backend = mock.Mock(spec=('cancel', 'driver_left'))
        self.enterContext(mock.patch.object(kvm.WindowsApplication, '_make_idle_pointer',
                                           return_value=self.pointer_backend))
        if kvm.platform_parts.WAYLAND:
            # The X11 build forced below passes an own-motion hook the portal capture part lacks.
            hooks = kvm.capture_win.Hooks
            self.enterContext(mock.patch.object(kvm.capture_win, 'Hooks',
                lambda *args, on_own_motion=None, **kwargs: hooks(*args, **kwargs)))
        self.enterContext(mock.patch.object(kvm.platform_parts, 'WAYLAND', False))
        for name in ('hide_pointer', 'show_pointer', 'restore_pointer'):
            self.enterContext(mock.patch.object(kvm.desktop_win, name, create=True))
        # With WAYLAND forced off the shared fixture patches local_display_map, which the Wayland
        # desktop module does not have: give it one for the fixture to replace.
        if not hasattr(kvm.desktop_win, 'local_display_map'):
            self.enterContext(mock.patch.object(kvm.desktop_win, 'local_display_map', create=True))
        fixture.QtPortPages.setUp(self)
        self.window.resize(900, 860)
        fixture.settle(self.app)
        self.navigate('features')

    def dispose(self):
        fixture.QtPortPages.dispose(self)

    def navigate(self, key):
        button = self.window.sidebar._buttons[key]
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(self.window._page, key)

    def reveal(self, control):
        scroll = self.window.stack.currentWidget()
        fixture.settle(self.app)
        scroll.ensureWidgetVisible(control)
        fixture.settle(self.app)
        self.assertTrue(control.isVisible())
        location = control.mapTo(scroll.viewport(), QPoint(control.width() // 2, control.height() // 2))
        self.assertTrue(scroll.viewport().rect().contains(location), location)

    def test_disclosures_open_close_return_and_do_not_write(self):
        page = self.window.features_page
        self.assertEqual(set(page.sections) - {'extras'}, {'sending', 'media', 'keyboard', 'pointer', 'protection'})
        self.assertFalse(page.findChildren(QScrollArea))
        self.assertEqual([row.title.text() for row in page.disclosures], ['More'] * 3)
        self.assertEqual(len({row.button.accessibleName() for row in page.disclosures}), 3)
        for control in (self.window.independent_sources_switch, self.window.route_source,
                        self.window.route_key, self.window.ignored_recorder):
            self.assertFalse(control.isVisibleTo(page))
        for control in (self.window.input_mode_choice.view, self.window.shared_pointer_switch,
                        self.window.route_media_target, self.window.media_receive,
                        self.window.modifier_choice.view, self.window.keyboard_sync_switch,
                        *self.window.speed_sliders.values(), self.window.reverse_scroll_switch):
            self.assertTrue(control.isVisibleTo(page))
        before = self.window.config_path.read_bytes()
        for disclosure in page.disclosures:
            self.reveal(disclosure.button)
            QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertTrue(disclosure.is_open)
            self.assertTrue(disclosure.well.isVisible())
            QTest.qWait(1000)
            page.refresh_states()
            fixture.settle(self.app)
            self.assertTrue(disclosure.well.isVisible())
            self.reveal(disclosure.button)
            QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertFalse(disclosure.is_open)
            self.assertFalse(disclosure.well.isVisible())
        disclosure = page.local_disclosure
        self.reveal(disclosure.button)
        QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
        self.navigate('app')
        self.navigate('features')
        self.assertFalse(disclosure.is_open)
        self.assertEqual(self.window.config_path.read_bytes(), before)

    def test_shortcut_links_open_the_existing_editors_without_saving(self):
        from PySide6.QtWidgets import QAbstractButton
        before = self.window.config_path.read_bytes()
        for page, section in (('crossing', 'switching'), ('app', 'keyboard-shortcuts')):
            panel = self.window.features_page.sections['protection']
            link = next(button for button in panel.findChildren(QAbstractButton)
                        if button.property('settings_section') == section)
            self.reveal(link)
            QTest.mouseClick(link, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertEqual(self.window._page, page)
            self.assertTrue(self.window.settings_destinations[page, section][0].isVisible())
            self.navigate('features')
        self.assertEqual(self.window.config_path.read_bytes(), before)

    def test_two_hundred_disclosure_events_keep_controls_owned(self):
        page = self.window.features_page
        row = page.local_disclosure
        self.reveal(row.button)
        for _ in range(200):
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertFalse(row.is_open)
        self.assertTrue(row.well.isAncestorOf(self.window.ignored_recorder))
        QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertTrue(self.window.ignored_recorder.isVisible())
        self.assertTrue(self.window.ignored_recorder.isEnabled())

    def test_grouped_disclosure_motion_reverses_and_keeps_switches_independent(self):
        import motion

        row = self.window.features_page.local_disclosure
        self.reveal(row.button)
        with mock.patch.object(motion, "reduced", return_value=False):
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
            self.assertTrue(motion.running(row.well, "shown"))
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
            self.assertFalse(row.is_open)
            self.assertFalse(motion.target_shown(row.well))
            animation = motion._runs(row.well)["shown"]
            animation.setCurrentTime(animation.duration())
            self.assertTrue(row.well.isHidden())
            self.assertFalse(motion.running(row.well, "shown"))

        switch = self.window.independent_sources_switch
        self.assertFalse(switch.isVisible())
        self.window.features_page.select('input-sources')
        self.reveal(switch)
        was_checked = switch.isChecked()
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        self.assertEqual(switch.isChecked(), not was_checked)
        self.assertFalse(row.is_open)

    def test_grouped_disclosure_is_immediate_with_reduced_motion(self):
        import motion

        row = self.window.features_page.local_disclosure
        self.reveal(row.button)
        with mock.patch.object(motion, "reduced", return_value=True):
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
            self.assertTrue(row.is_open)
            self.assertTrue(row.well.isVisible())
            self.assertFalse(motion.running(row.well, "shown"))

    def test_grouped_disclosure_with_no_content_has_no_empty_foldout(self):
        row = grouped_settings.DisclosureRow("Empty details", None)
        row.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        row.show()
        self.addCleanup(row.deleteLater)
        row.set_open(True)
        self.assertFalse(row.is_open)
        self.assertFalse(row.button.isEnabled())
        self.assertTrue(row.well.isHidden())

    def test_real_toggle_and_segment_changes_survive_refresh_and_return(self):
        self.window.resize(640, 728)
        fixture.settle(self.app)
        page = self.window.features_page
        switch = self.window.independent_sources_switch
        self.assertFalse(switch.isVisible())
        self.window.features_page.select('input-sources')
        self.reveal(switch)
        previous = switch.isChecked()
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(switch.isChecked(), not previous)
        self.assertEqual(page.sources_well.isEnabled(), not previous)
        self.assertEqual(app_config.load_settings(self.window.config_path)['independent_sources'], not previous)
        choice = self.window.input_mode_choice._buttons['keyboard']
        self.reveal(choice)
        QTest.mouseClick(choice, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(self.window._config.input_mode, 'keyboard')
        QTest.qWait(1100)
        self.window._refresh_input_sources()
        self.window._refresh_key_routes()
        page.refresh_states()
        self.assertTrue(switch.isVisible())
        self.assertEqual(switch.isChecked(), not previous)
        self.assertEqual(self.window.input_mode_choice.value, 'keyboard')
        self.navigate('app')
        self.navigate('features')
        self.assertEqual(self.window.input_mode_choice.value, 'keyboard')
        self.assertEqual(switch.isChecked(), not previous)
        self.assertTrue(page.isAncestorOf(self.window.input_mode_choice.view))
        self.assertFalse(switch.isVisible())
        page.select('input-sources')
        self.reveal(switch)
        for control in self.window.source_choices.values():
            self.assertTrue(page.sources_well.isAncestorOf(control))
            row = next(row for row in page.sources_well.rows if row.control is control)
            title_y = row.title.mapTo(row, row.title.rect().center()).y()
            control_y = control.mapTo(row, control.rect().center()).y()
            self.assertAlmostEqual(title_y, control_y, delta=1)

    def test_local_list_refresh_uses_mounted_container(self):
        page = self.window.features_page
        self.reveal(page.local_disclosure.button)
        QTest.mouseClick(page.local_disclosure.button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        entries = list(self.window._config.ignored_inputs)
        self.window._show_ignored(entries)
        QTest.qWait(1100)
        fixture.settle(self.app)
        self.assertTrue(self.window.ignored_recorder.isVisible())
        self.assertTrue(page.local_disclosure.well.isAncestorOf(self.window.ignored_note))
        if self.window.ignored_list.count():
            self.assertTrue(page.local_disclosure.well.isAncestorOf(self.window.ignored_list.itemAt(0).widget()))
        for _root, capability in page._records:
            self.assertTrue(page.isAncestorOf(capability.controls))

    def test_component_widths_and_search_point_to_grouped_roots(self):
        page = self.window.features_page
        for width in (640, 900, 1800):
            self.window.resize(width, 860)
            fixture.settle(self.app)
            scroll = self.window.stack.currentWidget()
            self.assertAlmostEqual(page.width(), min(tokens.PAGE_CONTENT_MAX, scroll.viewport().width() - 56), delta=1)
            for section in page.sections.values():
                self.assertEqual(section.title.font().pixelSize(), 15)
                for row in section.rows:
                    if isinstance(row, grouped_settings.OptionRow) and not row.isHidden():
        # Notes and lone controls keep their own height; never crushed below it.
                        self.assertGreaterEqual(row.height(), SETTINGS_ROW_HEIGHT if row.content_only is None else row.minimumSizeHint().height())
                        if row.title.text():
                            self.assertEqual(row.title.mapTo(row, QPoint()).x() - row.contentsRect().left(), 16)
        entries = [entry for entry in self.window.settings_filter.entries() if entry.page == 'features']
        self.assertTrue(entries)
        entry = next(entry for entry in entries if entry.key == 'ignored-inputs')
        self.window.settings_filter.open_result(entry)
        fixture.settle(self.app)
        self.assertTrue(page.local_disclosure.is_open)
        self.assertTrue(self.window.ignored_recorder.isVisible())

    def test_open_components_at_1800_in_both_appearances(self):
        page = self.window.features_page
        self.window.resize(1800, 860)
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for row in page.disclosures:
                if not row.is_open:
                    self.reveal(row.button)
                    QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertLessEqual(page.width(), tokens.PAGE_CONTENT_MAX)
            for well in (page.sources_well, page.route_disclosure.well):
                for row in well.rows:
                    if row.title.text():
                        self.assertAlmostEqual(row.title.mapTo(well, QPoint()).x(), 40, delta=1)
                        self.assertGreater(row.title.width(), 0)
                        self.assertGreater(row.title.height(), 0)

    def test_search_finds_collapsed_help_and_reveals_its_controls(self):
        page = self.window.features_page
        entries = self.window.settings_filter.entries()
        matches = search_settings(entries, 'unselected device stays here')
        entry = next(entry for entry in matches if entry.page == 'features' and entry.key == 'input-mode')
        self.assertFalse(page._targets['input-mode'].is_open)
        self.window.settings_filter.open_result(entry)
        fixture.settle(self.app)
        self.assertTrue(page._targets['input-mode'].is_open)
        body = page._targets['input-mode'].well
        self.assertTrue(body.isVisible())
        self.assertTrue(self.window.input_mode_choice.view.isVisible())
        self.assertEqual(self.window.features_page._active_capability.key, 'input-mode')

    def test_beam_feedback_edit_keeps_original_controls_mounted(self):
        page = self.window.features_page
        beam = self.window.beam_settings_page
        self.reveal(beam.feedback)
        before = beam.feedback.isChecked()
        QTest.mouseClick(beam.feedback, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        QTest.qWait(1100)
        self.assertEqual(beam.feedback.isChecked(), not before)
        self.assertTrue(beam.feedback.isVisible())
        self.assertTrue(page.isAncestorOf(beam.feedback))
        capability = next(capability for _root, capability in page._records if capability.key == 'beam')
        self.assertTrue(capability.controls.isAncestorOf(beam.feedback))

    def test_idle_pointer_availability_follows_retained_backend(self):
        page = self.window.features_page
        with mock.patch.object(self.window, '_idle_pointer', None):
            page.refresh_states()
            fixture.settle(self.app)
            self.assertTrue(page.idle_group.isHidden())
            self.assertFalse(page.idle_group.property('ledger_available'))
            entries = self.window.settings_filter.entries()
            self.assertFalse(any(entry.page == 'features' and entry.key == 'idle-pointer' for entry in entries))


if __name__ == '__main__':
    unittest.main()
