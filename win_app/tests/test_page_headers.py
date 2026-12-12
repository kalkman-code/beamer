"""The shared Windows/Linux headers contain readable static subtitles."""

import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QLabel, QScrollArea
import test_settings_layout_acceptance as acceptance


class PageHeaderTests(unittest.TestCase):
    setUpClass = acceptance.SettingsLayoutAcceptance.__dict__['setUpClass']
    setUp = acceptance.SettingsLayoutAcceptance.setUp
    tearDown = acceptance.SettingsLayoutAcceptance.tearDown
    settle = acceptance.SettingsLayoutAcceptance.settle

    def test_all_subtitles_remain_visible_without_help_actions(self):
        for width in (640, 994):
            self.window.resize(width, 900)
            for key in self.page_keys:
                with self.subTest(width=width, page=key):
                    self.window._select_page(key)
                    self.settle()
                    subtitle = self.window.page_subtitles[key]
                    narrowest = 200
                    if key == 'overview':
                        # The Profile and its scope caption take the generic subtitle's place in the heading row.
                        subtitle = self.window.overview_page.profile_scope
                        narrowest = subtitle.fontMetrics().horizontalAdvance(subtitle.text()) - 1
                    self.assertIsInstance(subtitle, QLabel)
                    if key == 'audio':
                        self.assertEqual(subtitle.text(), '')
                        self.assertFalse(subtitle.isVisibleTo(self.window))
                    else:
                        self.assertTrue(subtitle.text().strip())
                        self.assertTrue(subtitle.isVisibleTo(self.window))
                        self.assertGreater(subtitle.width(), narrowest)
                        self.assertGreater(subtitle.height(), 0)
                    self.assertFalse(subtitle.findChildren(QAbstractButton))
                    actions = [button.text() for button in self.window.stack.currentWidget().findChildren(QAbstractButton)]
                    self.assertNotIn('About this page', actions)
                    self.assertNotIn('Got it', actions)

    def test_every_page_title_keeps_the_card_inset_below_the_viewport_top(self):
        import tokens
        for width, height in ((640, 800), (1280, 800)):
            self.window.resize(width, height)
            for key in self.page_keys:
                with self.subTest(width=width, page=key):
                    self.window._select_page(key)
                    self.settle()
                    page = self.window.stack.currentWidget()
                    titles = [label for label in page.findChildren(QLabel)
                              if label.isVisibleTo(page)
                              and label.property('vernier') in ('heading', 'grouped-page-title')]
                    self.assertTrue(titles)
                    title = min(titles, key=lambda label: label.mapTo(page, QPoint()).y())
                    top = title.mapTo(page, QPoint()).y()
                    if isinstance(page, QScrollArea):
                        top = title.mapTo(page.viewport(), QPoint()).y()
                    self.assertGreaterEqual(top, tokens.CARD_PADDING)

    def test_overview_warning_keeps_its_reason_and_destination_visible(self):
        window = self.window
        overview = window.overview_page
        warning = overview.attention_link
        words = overview.attention_text
        chevron = overview.attention_chevron
        with patch.object(window, '_input_controller_blocked', True):
            for appearance in ('light', 'dark'):
                window._apply_appearance(appearance)
                for size in ((1004, 728), (640, 540), (640, 728)):
                    with self.subTest(appearance=appearance, size=size):
                        window.resize(*size)
                        window._select_page('overview')
                        overview.refresh()
                        self.settle()
                        self.assertEqual(window.size().toTuple(), size)
                        viewport = window.stack.currentWidget().viewport()
                        self.assertTrue(warning.isEnabled())
                        self.assertTrue(warning.isVisibleTo(viewport))
                        self.assertTrue(viewport.rect().contains(QRect(warning.mapTo(viewport, QPoint()), warning.size())))
                        self.assertEqual(words.text(), 'Fix input permissions in Readiness')
                        self.assertTrue(words.isVisibleTo(warning))
                        self.assertTrue(chevron.isVisibleTo(warning))
                        self.assertGreaterEqual(words.height(), words.heightForWidth(words.width()))
                        self.assertTrue(warning.rect().contains(words.geometry()))
                        self.assertTrue(warning.rect().contains(chevron.geometry()))
                        self.assertLess(words.geometry().right(), chevron.geometry().left())

                        with patch.object(window, 'reveal_settings_destination', wraps=window.reveal_settings_destination) as reveal:
                            QTest.mouseClick(warning, Qt.MouseButton.LeftButton)
                            self.settle()
                            self.assertEqual(window._page, 'readiness')
                            reveal.assert_called_once_with('readiness', 'permissions', {})

    def test_focused_readiness_action_survives_header_reflow(self):
        window = self.window
        overview = window.overview_page
        warning = overview.attention_link
        with patch.object(window, '_input_controller_blocked', True):
            window.resize(1004, 728)
            window._select_page('overview')
            overview.controls['profile'].setFixedWidth(160)
            overview.profile_manage.setFixedWidth(220)
            overview.refresh()
            self.settle()
            self.app.setActiveWindow(window)
            warning.setFocus(Qt.FocusReason.TabFocusReason)
            self.assertIs(self.app.focusWidget(), warning)

            for width in (640, 1004):
                with self.subTest(width=width):
                    previous_parent = warning.parentWidget()
                    window.resize(width, 728)
                    self.settle()
                    self.assertIsNot(warning.parentWidget(), previous_parent)
                    self.assertIs(self.app.focusWidget(), warning)
