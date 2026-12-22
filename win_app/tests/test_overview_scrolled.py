"""Drive the Overview review states on an existing Qt window.

For live capture, import after creating the native QApplication. Each driver
call settles the frame in place so the caller can capture it before moving on.
"""
import os
from contextlib import contextmanager
from itertools import product
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QTextLayout, QTextOption
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

import platform_parts
import test_map160
import test_qtport_pages as fixture
from core import audio_product


AUDIO_CODEC_WARNING = 'Audio forwarding is unavailable: the Opus audio codec is missing.'
AUDIO_SAVED_ON = 'The saved setting is on.'
SETTINGS_SIZES = ((640, 540), (640, 728), (1004, 728))


@contextmanager
def automatic_audio_warning(service, message):
    if not message:
        yield
        return
    status = {'role': 'controller', 'rows': {'sound': {
        'state': 'blocked', 'reason': 'output_missing', 'owner': 'local'}}}
    with patch.object(service, 'automatic_status', return_value=status), \
            patch.object(service, 'local_automatic_fix',
                         return_value={'message': message, 'label': 'Try again'}):
        yield


class OverviewCaptureDriver:
    def __init__(self, window):
        self.window = window
        self.page = window.overview_page
        self.app = QApplication.instance()

    def require_page(self, key):
        window = self.window
        current = window.stack.currentWidget()
        expected = window.stack.widget(window._page_indexes[key])
        if (window._page != key or current is not expected or not current.isVisibleTo(window)
                or not window.sidebar._buttons[key].isChecked()):
            raise AssertionError(f'Expected {key} selected in the sidebar and page stack, got {window._page}')
        return current

    def _click(self, button):
        handle = self.window.windowHandle()
        position = handle.mapFromGlobal(button.mapToGlobal(button.rect().center()))
        if not button.isEnabled() or not button.visibleRegion().contains(button.rect().center()):
            raise AssertionError(f'Cannot click {button.accessibleName()} in the review window')
        QTest.mouseClick(handle, Qt.MouseButton.LeftButton, pos=position)
        fixture.settle(self.app)

    def select_sidebar_page(self, key):
        sidebar = self.window.sidebar
        button = sidebar._buttons[key]
        sidebar.navigation_scroll.ensureWidgetVisible(button, 0, 0)
        fixture.settle(self.app)
        self._click(button)
        self.require_page(key)

    def open_readiness(self):
        scroll = self.require_page('overview')
        link = self.page.attention_link
        scroll.ensureWidgetVisible(link, 0, 0)
        fixture.settle(self.app)
        self._click(link)
        self.require_page('readiness')

    def back_from_readiness(self):
        """Return through the recorded Overview link origin in an active test window."""
        self.require_page('readiness')
        if self.app.activeWindow() is not self.window:
            raise AssertionError('Alt+Left requires the active Qt window')
        QTest.keyClick(self.window.windowHandle(), Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        fixture.settle(self.app)
        self.require_page('overview')

    def scroll_to(self, stop):
        """Position the Overview scroller at a named frame and verify its visible subject."""
        fixture.settle(self.app)
        scroll = self.require_page('overview')
        bar = scroll.verticalScrollBar()
        viewport = scroll.viewport()
        last_card = max((card for name, card in self.page.groups.items()
                         if name != 'profile' and card.isVisibleTo(self.window)),
                        key=lambda card: card.mapTo(viewport, card.rect().bottomLeft()).y())
        targets = {
            'audio-warning': (self.page.audio_status,),
            'computers-card': (self.page.connection,),
            'scroll-end': (last_card,),
            'top': (),
        }[stop]
        for target in targets:
            if not scroll.widget().isAncestorOf(target) or not target.isVisibleTo(self.window):
                raise AssertionError(f'{stop} has a hidden or missing Overview target')
        if stop == 'top':
            value = bar.minimum()
        elif stop == 'scroll-end':
            value = bar.maximum()
        else:
            # Leave the previous gap in view as well as the card itself.
            value = targets[0].mapTo(scroll.widget(), QPoint()).y() - 24
        bar.setValue(value)
        fixture.settle(self.app)
        bar._rest()
        fixture.settle(self.app)
        self.require_page('overview')
        if stop == 'top' and bar.value() != bar.minimum():
            raise AssertionError('The Overview did not return to the top')
        if stop == 'scroll-end' and bar.value() != bar.maximum():
            raise AssertionError('The Overview did not reach its last card')
        for target in targets:
            bounds = QRect(target.mapTo(viewport, QPoint()), target.size())
            if not viewport.rect().contains(bounds):
                raise AssertionError(f'{stop} is clipped at scroll position {bar.value()}: {bounds}')


class OverviewScrolled(test_map160.PageMap):
    def test_unavailable_audio_preserves_the_saved_off_state(self):
        window = self.window
        page = self.overview()
        saved = dict(enabled=False, output='saved-headphones')
        settings = dict(window._window_settings(), audio_follow=saved.copy())
        with (
            patch.object(window, '_window_settings', return_value=settings),
            patch.object(window.audio_service, 'snapshot',
                         return_value=dict(available=False, unavailable_reason=AUDIO_CODEC_WARNING)),
        ):
            page.refresh()
            fixture.settle(self.app)
            self.assertNotIn('audio', page.controls)
            self.assertFalse(window._window_settings()['audio_follow']['enabled'])
            self.assertEqual(window._window_settings()['audio_follow'], saved)

    def test_resting_layout_at_review_sizes(self):
        window = self.window
        driver = OverviewCaptureDriver(window)
        page = driver.page
        saved = audio_product.normalise(window._window_settings().get('audio_follow'))
        self.assertTrue(saved['enabled'])
        for appearance, size, warning in product(('light', 'dark'), SETTINGS_SIZES, ('', AUDIO_CODEC_WARNING)):
            with self.subTest(appearance=appearance, size=size, audio_warning=bool(warning)):
                self.overview_at(size, appearance, warning)
                with self.subTest(surface='response'):
                    self.assertTrue(page.history.isHidden(), 'The empty chart must take up no room')
                    self.assertEqual(page.delay.displayed_text(), 'Not measured')
                with self.subTest(surface='audio'):
                    self.assertNotIn('audio', page.controls)
                    if warning:
                        self.assertEqual(page.audio_status.accessibleName(), warning)
                    self.assertEqual(audio_product.normalise(window._window_settings().get('audio_follow')), saved)

                with self.subTest(surface='groups'):
                    self.assertEqual(set(page.groups), {'profile', 'computers', 'quick'})
                    self.assertFalse(page.connection_details.isVisibleTo(window))
                    seams = [page.controls[key].mapTo(page.quick, QPoint()).x()
                             for key in ('crossing', 'send', 'receive')]
                    self.assertLessEqual(max(seams) - min(seams), 1, seams)
                    self.assert_in_view_at_rest(driver, page.headings['quick'])
                    if size[1] >= 728:
                        self.assert_in_view_at_rest(driver, page.controls['receive'])
                self.frame(f'overview-rest-{appearance}-{size[0]}x{size[1]}-{bool(warning)}')
                with self.subTest(surface='transfers'):
                    driver.select_sidebar_page('transfers')
                    scroll = driver.require_page('transfers')
                    heading = next(label for label in scroll.findChildren(QLabel)
                                   if label.text() == 'Transfers' and
                                   label.property('vernier') in ('heading', 'grouped-page-title')
                                   and label.isVisibleTo(scroll))
                    self.assertEqual(scroll.verticalScrollBar().value(), 0)
                    self.assertTrue(heading.visibleRegion().contains(heading.rect()))
                    self.frame(f'transfers-rest-{appearance}-{size[0]}x{size[1]}-{bool(warning)}')

    def test_keyboard_focus_survives_overview_resizes(self):
        window = self.window
        driver = OverviewCaptureDriver(window)
        window.resize(1004, 728)
        driver.select_sidebar_page('overview')
        page = driver.page
        card = page.groups['quick']
        link = page.controls['send']
        self.scroll_to_control(link)
        self.app.setActiveWindow(window)
        link.setFocus(Qt.FocusReason.TabFocusReason)
        self.assertIs(self.app.focusWidget(), link)
        for width in (1440, 1004):
            with self.subTest(width=width):
                parent = card.parentWidget()
                window.resize(width, 728)
                fixture.settle(self.app)
                self.assertIs(card.parentWidget(), parent)
                self.assertIs(self.app.focusWidget(), link)
        last_link = page.controls['receive']
        self.scroll_to_control(last_link)
        last_link.setFocus(Qt.FocusReason.TabFocusReason)
        self.assertIs(self.app.focusWidget(), last_link)
        QTest.keyClick(window.windowHandle(), Qt.Key.Key_Tab)
        focused = self.app.focusWidget()
        self.assertIsNotNone(focused)
        self.assertIsNot(focused, last_link)
        self.assertTrue(focused.isVisibleTo(window))
        self.assertFalse(page.connection_details.isAncestorOf(focused))

    def assert_in_view_at_rest(self, driver, widget):
        if not platform_parts.WAYLAND:
            self.assertTrue(widget.visibleRegion().contains(widget.rect()))
            return
        # On Wayland the input row's fixed-mode note can push this below the fold: it must be
        # one scroll away, and the page goes back to the top for the checks that follow.
        self.window.stack.currentWidget().ensureWidgetVisible(widget, 0, 0)
        fixture.settle(self.app)
        self.assertTrue(widget.visibleRegion().contains(widget.rect()))
        driver.scroll_to('top')

    def overview_at(self, size, appearance, warning):
        window = self.window
        driver = OverviewCaptureDriver(window)
        window._appearance_chosen(appearance)
        window.resize(*size)
        with automatic_audio_warning(window.audio_service, warning):
            driver.select_sidebar_page('overview')
            driver.page.refresh()
            fixture.settle(self.app)
        self.assertEqual(window.size().toTuple(), size)
        driver.scroll_to('top')
        return driver.page

    def test_each_switch_has_a_visible_caption_and_explanation(self):
        for appearance, size in product(('light', 'dark'), SETTINGS_SIZES):
            page = self.overview_at(size, appearance, '')
            for key in ('crossing', 'send', 'receive'):
                with self.subTest(appearance=appearance, size=size, control=key):
                    row = page.rows[key]
                    self.scroll_to_control(row)
                    caption, help_text, switch = page.captions[key], page.reasons[key], page.controls[key]
                    self.assertEqual(switch.accessibleName(), caption.text())
                    self.assertTrue(help_text.text())
                    self.assertEqual(switch.accessibleDescription(), help_text.text())
                    for part in (caption, help_text, switch):
                        self.assertTrue(part.visibleRegion().contains(part.rect()))
                    text = QRect(caption.mapTo(row, QPoint()), caption.size())
                    control = QRect(switch.mapTo(row, QPoint()), switch.size())
                    self.assertLess(text.right(), control.left())
                    self.assertLess(text.bottom(), help_text.mapTo(row, QPoint()).y())

    def test_every_overview_card_can_scroll_into_view(self):
        keys = ('profile', 'computers', 'quick')
        for appearance, size, warning in product(('light', 'dark'), SETTINGS_SIZES, ('', AUDIO_CODEC_WARNING)):
            page = self.overview_at(size, appearance, warning)
            scroll = self.window.stack.currentWidget()
            viewport = scroll.viewport()
            with self.subTest(appearance=appearance, size=size, audio_warning=bool(warning)):
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                for key in keys:
                    with self.subTest(card=key):
                        card = page.groups[key]
                        self.assertTrue(card.isVisibleTo(self.window))
                        self.assertTrue(scroll.widget().isAncestorOf(card))
                        scroll.ensureWidgetVisible(card, 0, 0)
                        fixture.settle(self.app)
                        bounds = QRect(card.mapTo(viewport, QPoint()), card.size())
                        self.assertTrue(viewport.rect().contains(bounds), (bounds, viewport.rect()))
                        self.assertTrue(card.visibleRegion().contains(card.rect()))
                if size == (640, 540):
                    self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
                    with automatic_audio_warning(self.window.audio_service, warning):
                        self.click(page.connection_link)
                        detail_scroll = self.window.stack.currentWidget()
                        self.scroll_to_control(page.node_policy)
                        self.assert_control_in_view(page.node_policy)
                        self.assertGreater(detail_scroll.verticalScrollBar().maximum(), 0)
                        self.back_in_settings()
                reason = page.audio_status
                if warning:
                    self.assertTrue(reason.isVisibleTo(self.window))
                    self.assertEqual(reason.accessibleName(), warning)
                else:
                    self.assertNotIn('codec is missing', reason.accessibleName())
                    self.assertNotIn('audio', page.controls)

    def test_quick_controls_fill_the_last_band_at_all_widths(self):
        for appearance, size in product(('light', 'dark'), SETTINGS_SIZES):
            with self.subTest(appearance=appearance, size=size):
                page = self.overview_at(size, appearance, '')
                card = page.groups['quick']
                self.assertTrue(card.isVisibleTo(self.window))
                self.assertEqual(card.mapTo(page.quick, QPoint()), QPoint())
                self.assertEqual(card.size(), page.quick.size())
                self.assertEqual(card.width(), page.connection.width())

    def test_connection_details_reveals_node_policy_without_moving_daily_switches(self):
        for size in SETTINGS_SIZES:
            with self.subTest(size=size):
                page = self.overview_at(size, 'dark', '')
                self.assertFalse(page.node_policy.isVisibleTo(self.window))
                positions = [row.mapTo(page.quick, QPoint()) for row in page.captions.values()]
                self.click(page.connection_link)
                fixture.settle(self.app)
                self.assertTrue(page.node_policy.isVisibleTo(self.window))
                self.scroll_to_control(page.node_policy)
                self.assert_control_in_view(page.node_policy)
                self.back_in_settings()
                self.assertEqual(positions, [row.mapTo(page.quick, QPoint()) for row in page.captions.values()])

    def test_codec_warning_keeps_its_last_phrase_together(self):
        for appearance in ('light', 'dark'):
            for size in SETTINGS_SIZES:
                with self.subTest(appearance=appearance, size=size):
                    page = self.overview_at(size, appearance, AUDIO_CODEC_WARNING)
                    reason = page.audio_status
                    self.assertTrue(reason.isVisibleTo(self.window))
                    status = AUDIO_CODEC_WARNING
                    self.assertEqual(' '.join(reason.text().split()), status)
                    self.assertEqual(reason.accessibleDescription(), status)
                    self.assertTrue(page.panel.rect().contains(
                        QRect(reason.mapTo(page.panel, QPoint()), reason.size())))
                    wrapped_height = reason.heightForWidth(reason.width())
                    self.assertGreaterEqual(reason.height(), wrapped_height)
                    text = QTextLayout(reason.text(), reason.font())
                    option = QTextOption()
                    option.setWrapMode(QTextOption.WrapMode.WordWrap)
                    text.setTextOption(option)
                    text.beginLayout()
                    lines = []
                    while (line := text.createLine()).isValid():
                        line.setLineWidth(reason.contentsRect().width() - 2 * reason.margin())
                        start = line.textStart()
                        lines.append(reason.text()[start:start + line.textLength()])
                    text.endLayout()
                    self.assertGreater(len(lines[-1].split()), 1, lines)

    def test_audio_warning_and_computers_card_in_view(self):
        window = self.window
        driver = OverviewCaptureDriver(window)
        warning = 'Synthetic audio device unavailable.'
        with automatic_audio_warning(window.audio_service, warning):
            driver.select_sidebar_page('overview')
            for appearance in ('light', 'dark'):
                window._appearance_chosen(appearance)
                for width in (640, 1004):
                    with self.subTest(appearance=appearance, width=width):
                        window.resize(width, 728)
                        driver.page.refresh()
                        fixture.settle(self.app)
                        self.assertEqual(window.size().toTuple(), (width, 728))
                        self.assertEqual(driver.page.audio_status.accessibleName(),
                                         warning)
                        for stop in ('audio-warning', 'computers-card', 'scroll-end', 'top'):
                            driver.scroll_to(stop)
                            self.frame(f'{appearance}-{width}-{stop}')

    def test_readiness_return_keeps_overview_capture_on_its_own_page(self):
        window = self.window
        driver = OverviewCaptureDriver(window)
        with patch.object(window, '_input_controller_blocked', True):
            for height in (540, 728):
                with self.subTest(height=height):
                    window.resize(640, height)
                    driver.select_sidebar_page('overview')
                    driver.scroll_to('top')
                    driver.open_readiness()
                    with self.assertRaisesRegex(AssertionError, 'Expected overview selected'):
                        driver.scroll_to('scroll-end')
                    # Give the offscreen Qt shortcut a window context without desktop input.
                    self.app.setActiveWindow(window)
                    fixture.settle(self.app)
                    driver.back_from_readiness()
                    driver.scroll_to('scroll-end')
                    driver.scroll_to('top')

                    driver.select_sidebar_page('readiness')
                    driver.select_sidebar_page('overview')
                    driver.scroll_to('top')

    def frame(self, name):
        directory = os.environ.get('BEAMER_OVERVIEW_SCROLL_FRAMES')
        if directory:
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            self.assertTrue(self.window.grab().save(str(path / f'{name}.png')), name)


def load_tests(loader, _tests, _pattern):
    return unittest.TestSuite(OverviewScrolled(name) for name in vars(OverviewScrolled) if name.startswith('test_'))
