"""Readiness jump and keyboard focus geometry in the actual Settings viewport."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from test_overview_scrolled import (AUDIO_CODEC_WARNING, AUDIO_SAVED_ON, SETTINGS_SIZES,
                                    OverviewCaptureDriver, automatic_audio_warning)
import test_qtport_pages as fixture
import admin_mode
import widgets


class ReadinessFocusGeometry(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    @unittest.skipUnless(sys.platform == 'win32', 'Windows task start')
    def test_saved_admin_choice_does_not_hide_a_limited_process(self):
        import kvm_bridge_win as kvm
        window = self.window
        OverviewCaptureDriver(window).select_sidebar_page('readiness')
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(admin_mode, 'enabled', return_value=True), \
                patch.object(admin_mode, 'unavailable_reason', return_value=''), \
                patch.object(admin_mode, 'session_only', return_value=False), \
                patch.object(kvm.platform_parts.firewall, 'is_elevated', return_value=False) as elevated, \
                patch.object(window, '_on_alert') as alert, patch.object(window, 'quit') as quit, \
                patch.object(admin_mode, 'relaunch_if_required', return_value=False) as restart, \
                patch.object(kvm.threading, 'Thread') as worker:
            window._refresh_admin_mode()
            window._offer_admin_on_launch('test')
            self.assertEqual(window._notice_page, 'readiness')
            alert.assert_called_once_with('Beamer', window.admin_note.text())
            self.assertIn('input can stop', window.admin_note.text())
            self.assertTrue(window.admin_restart.isVisibleTo(window))
            self.assertEqual(window.admin_restart.text(), 'Restart with admin')
            window.admin_restart.click()
            self.assertFalse(window.admin_restart.isEnabled())
            worker.call_args.kwargs['target']()
            restart.assert_called_once_with(window.config_path, hidden=False)
            self.assertTrue(window.admin_restart.isEnabled())
            quit.assert_not_called()
            restart.return_value = True
            window.admin_restart.click()
            worker.call_args.kwargs['target']()
            quit.assert_called_once_with()
            elevated.return_value = True
            window._refresh_admin_mode()
            self.assertTrue(window.admin_restart.isHidden())
            self.assertNotIn('input can stop', window.admin_note.text())

    @unittest.skipUnless(sys.platform == 'win32', 'administrator window control is built on Windows only')
    def test_portable_admin_control_reports_effective_state_and_keeps_saved_preference(self):
        driver = OverviewCaptureDriver(self.window)
        driver.select_sidebar_page('readiness')
        reason = 'Install Beamer to control administrator windows. This setting is unavailable in portable mode.'
        with patch.object(admin_mode, 'enabled', return_value=True), \
             patch.object(admin_mode, 'unavailable_reason', return_value=reason), \
             patch.object(admin_mode, 'change') as change:
            self.window._refresh_admin_mode()
            self.assertTrue(self.window._admin_mode_enabled)
            self.assertFalse(self.window.admin_switch.isChecked())
            self.assertFalse(self.window.admin_switch.isEnabled())
            self.assertEqual(self.window.admin_note.text(), f'{AUDIO_SAVED_ON} {reason}')
            QTest.mouseClick(self.window.admin_switch, Qt.MouseButton.LeftButton)
            change.assert_not_called()

    def jump(self, size, appearance, warning, *, keyboard=False, search=False):
        window = self.window
        driver = OverviewCaptureDriver(window)
        window._apply_appearance(appearance)
        window.resize(*size)
        with patch.object(window, '_grants_in', return_value=False), \
             automatic_audio_warning(window.audio_service, warning):
            driver.select_sidebar_page('overview')
            driver.page.refresh()
            fixture.settle(self.app)
            self.assertEqual(window.size().toTuple(), size)
            reason = driver.page.audio_status
            if warning:
                self.assertTrue(reason.isVisibleTo(window))
                self.assertEqual(reason.accessibleName(), warning)
            else:
                self.assertNotIn('codec is missing', reason.accessibleName())
            if search:
                self.app.setActiveWindow(window)
                window.settings_filter.set_query(window.setup_again_button.text())
                result = next(entry for entry in window.settings_filter.matches
                              if entry.page == 'readiness' and entry.key == 'access')
                window.settings_filter.open_result(result)
                fixture.settle(self.app)
            elif keyboard:
                self.app.setActiveWindow(window)
                link = driver.page.attention_link
                link.setFocus(Qt.FocusReason.TabFocusReason)
                widgets.keyboard_navigation().set(True)
                fixture.settle(self.app)
                self.assertTrue(widgets.focus_ring_visible(link))
                if folder := os.environ.get('BEAMER_OVERVIEW_SCROLL_FRAMES'):
                    directory = Path(folder)
                    directory.mkdir(parents=True, exist_ok=True)
                    suffix = f'{appearance}-{size[0]}x{size[1]}-{bool(warning)}'
                    self.assertTrue(window.grab().save(str(directory / f'readiness-link-focus-{suffix}.png')))
                QTest.keyClick(link, Qt.Key.Key_Return)
                fixture.settle(self.app)
            else:
                driver.open_readiness()
            scroll = driver.require_page('readiness')
        reveal, outline = window.settings_filter.highlighted
        self.assertTrue(outline.isVisible())
        viewport = scroll.viewport()
        self.assertTrue(viewport.rect().contains(QRect(outline.mapTo(viewport, QPoint()), outline.size())))
        if keyboard and folder:
            self.assertTrue(window.grab().save(str(directory / f'readiness-landing-focus-{suffix}.png')))
        return reveal, outline

    def assert_setup_outline(self, reveal, outline):
        button = self.window.setup_again_button
        self.assertIs(reveal, button)
        bounds = QRect(button.mapTo(outline.parentWidget(), QPoint()), button.size())
        self.assertEqual(outline.geometry(), bounds)

    def test_readiness_search_outline_clears_after_one_and_a_half_seconds(self):
        _reveal, outline = self.jump((900, 900), 'dark', '')
        self.assertIsNotNone(self.window.settings_filter.highlighted)
        self.assertTrue(outline.isVisible())

        QTest.qWait(1600)

        import shiboken6
        self.assertIsNone(self.window.settings_filter.highlighted)
        self.assertFalse(shiboken6.isValid(outline))

    def test_keyboard_entry_keeps_title_intro_and_permissions_in_view(self):
        window = self.window
        intro = window.page_subtitles['readiness']
        heading = intro.parentWidget()
        permissions = window._page_ledgers['readiness'].sections['access'].title
        self.addCleanup(widgets.keyboard_navigation().set, False)
        for appearance in ('light', 'dark'):
            for size in SETTINGS_SIZES:
                with self.subTest(appearance=appearance, size=size):
                    reveal, outline = self.jump(size, appearance, '', keyboard=True)
                    scroll = window.stack.currentWidget()
                    viewport = scroll.viewport()
                    self.assertEqual(scroll.verticalScrollBar().value(), scroll.verticalScrollBar().minimum())
                    for widget in (heading, intro, permissions, outline):
                        bounds = QRect(widget.mapTo(viewport, QPoint()), widget.size())
                        self.assertTrue(viewport.rect().contains(bounds), (bounds, viewport.rect()))
                    self.assertIs(reveal, permissions)
                    focused = self.app.focusWidget()
                    section = window._page_ledgers['readiness'].sections['access']
                    self.assertIsNotNone(focused)
                    self.assertTrue(section.isAncestorOf(focused))
                    self.assertTrue(focused.visibleRegion().contains(focused.rect()))
                    fixture.settle(self.app)
                    self.assertEqual(scroll.verticalScrollBar().value(), scroll.verticalScrollBar().minimum())
                    self.assertTrue(focused.hasFocus())

    def test_permissions_outline_leaves_space_before_required_badge(self):
        page = self.window._page_ledgers['readiness']
        title = page.sections['access'].title
        badge = page.required_badge
        for appearance in ('light', 'dark'):
            for warning in ('', AUDIO_CODEC_WARNING):
                for size in SETTINGS_SIZES:
                    with self.subTest(size=size, appearance=appearance, audio_warning=bool(warning)):
                        reveal, outline = self.jump(size, appearance, warning)
                        self.assertTrue(badge.isVisible())
                        if size == (640, 540) and reveal is not title:
                            self.assert_setup_outline(reveal, outline)
                            continue
                        self.assertIs(reveal, title)
                        host = outline.parentWidget()
                        heading_left = title.mapTo(host, QPoint()).x()
                        heading_right = heading_left + title.width()
                        badge_left = badge.mapTo(host, QPoint()).x()
                        self.assertGreaterEqual(heading_left - outline.x(), 8)
                        self.assertGreaterEqual(outline.x() + outline.width() - heading_right, 8)
                        self.assertGreaterEqual(badge_left - outline.x() - outline.width(), 4)

    def test_setup_jump_outline_matches_the_button(self):
        window = self.window
        button = window.setup_again_button
        navigation = widgets.keyboard_navigation()
        self.addCleanup(navigation.set, False)
        # Reserve a wrapped firewall status taller than the viewport to exercise the same fallback
        # at every size, independent of font metrics and the actual platform's status message.
        window.firewall_button.setEnabled(False)
        if window.secure_input_settings is not None:
            window.secure_input_settings.setEnabled(False)
        window.firewall_note.setMinimumHeight(max(height for _, height in SETTINGS_SIZES))
        # Set up again is offered only once first-run setup is closed. On Linux the missing grants the jump
        # simulates are a setup step, so skip setup in that same state, as a user would.
        with patch.object(window, '_grants_in', return_value=False):
            window._skip_setup()
            self.assertFalse(window._setup_open())
        for appearance in ('light', 'dark'):
            for warning in ('', AUDIO_CODEC_WARNING):
                for size in SETTINGS_SIZES:
                    with self.subTest(size=size, appearance=appearance, audio_warning=bool(warning)):
                        reveal, outline = self.jump(size, appearance, warning, search=True)
                        self.assertTrue(button.hasFocus())
                        bar = window.stack.currentWidget().verticalScrollBar()
                        self.assertGreater(bar.value(), bar.minimum())
                        self.assert_setup_outline(reveal, outline)
