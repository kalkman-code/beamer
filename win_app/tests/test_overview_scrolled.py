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
from core.overview import section_columns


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
            'audio-warning': (self.page.groups['audio'], self.page.reasons['audio']),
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
            self.assertFalse(page.controls['audio'].isChecked())
            self.assertTrue(page.controls['audio'].isEnabled())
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
                    switch = page.controls['audio']
                    self.assertTrue(switch.isChecked())
                    self.assertTrue(switch.isEnabled())
                    self.assertEqual(page.captions['audio'].text(), 'Hear the computer you control')
                    self.assertEqual(audio_product.normalise(window._window_settings().get('audio_follow')), saved)

                with self.subTest(surface='groups'):
                    if size[0] == 640:
                        seams = [pair.second.mapTo(page.quick, QPoint()).x()
                                 for pair in page.pairs.values() if pair.beside()]
                        self.assertTrue(seams)
                        self.assertLessEqual(max(seams) - min(seams), 1, seams)
                    else:
                        groups = [page.groups[key] for key in page._section_keys[1]]
                        self.assertEqual(page._section_keys[0], 2)
                        for left, right in zip(groups[::2], groups[1::2]):
                            self.assertEqual(left.y(), right.y())
                            self.assertAlmostEqual(left.width(), right.width(), delta=1)
                            self.assertEqual(right.x() + right.width(), page.quick.width())
                        self.assert_in_view_at_rest(driver, page.controls['appearance'])

                if size == (640, 728):
                    with self.subTest(surface='overview-transfers'):
                        heading = page.headings['transfers']
                        self.assertTrue(heading.visibleRegion().contains(heading.rect()))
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

    def test_keyboard_focus_survives_overview_column_changes(self):
        window = self.window
        driver = OverviewCaptureDriver(window)
        window.resize(1004, 728)
        driver.select_sidebar_page('overview')
        page = driver.page
        card = page.groups['features']
        link = page.links['input']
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
        last_link = page.links['shuffle']
        self.scroll_to_control(last_link)
        last_link.setFocus(Qt.FocusReason.TabFocusReason)
        self.assertIs(self.app.focusWidget(), last_link)
        QTest.keyClick(window.windowHandle(), Qt.Key.Key_Tab)
        self.assertIs(self.app.focusWidget(), page.links['phones'])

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

    def test_input_caption_chevron_and_control_share_one_line(self):
        for appearance, size, warning in product(('light', 'dark'), SETTINGS_SIZES, ('', AUDIO_CODEC_WARNING)):
            with self.subTest(appearance=appearance, size=size, audio_warning=bool(warning)):
                page = self.overview_at(size, appearance, warning)
                row = page.rows['input']
                link = page.links['input']
                caption = page.captions['input']
                words, chevron = link.findChildren(type(caption))
                control = page.controls['input']
                self.window.stack.currentWidget().ensureWidgetVisible(row, 0, 0)
                fixture.settle(self.app)
                self.assertTrue(row.visibleRegion().contains(row.rect()))
                caption_box, words_box, chevron_box, control_box, link_box = (
                    QRect(widget.mapTo(row, QPoint()), widget.size())
                    for widget in (caption, words, chevron, control, link))
                metrics = caption.fontMetrics()
                self.assertGreaterEqual(caption.contentsRect().width(), metrics.horizontalAdvance(caption.text()))
                self.assertLess(caption.height(), 2 * metrics.lineSpacing())
                # The setting keeps its caption; its link sits beside it, or under it in a narrow card.
                self.assertEqual(chevron_box.left() - words_box.right() - 1, link.content.spacing())
                self.assertAlmostEqual(words_box.center().y(), chevron_box.center().y(), delta=1)
                beside = abs(caption_box.center().y() - chevron_box.center().y()) <= 1
                if beside:
                    self.assertLess(caption_box.right(), words_box.left())
                else:
                    self.assertGreater(link_box.top(), caption_box.center().y())
                reason = page.reasons['input']
                if platform_parts.WAYLAND:
                    self.assertIn('Wayland', control.toolTip())
                if platform_parts.WAYLAND and reason.isVisibleTo(row):
                    # Wayland fixes the input mode, so outside the compact layout the row carries its note
                    # under the caption and the menu centres on the row, as beside every two-line caption.
                    self.assertGreaterEqual(reason.mapTo(row, QPoint()).y(), caption_box.bottom())
                    self.assertAlmostEqual(control_box.center().y(), row.rect().center().y(), delta=1)
                elif beside:
                    self.assertAlmostEqual(caption_box.center().y(), control_box.center().y(), delta=1)
                else:
                    self.assertAlmostEqual(control_box.center().y(), row.rect().center().y(), delta=1)
                self.assertLess(caption_box.right(), control_box.left())
                self.assertLess(chevron_box.right(), control_box.left())
                for bounds in (caption_box, chevron_box, control_box):
                    self.assertTrue(row.rect().contains(bounds), bounds)
                if size[0] == 640 and not page.reasons['input'].isVisibleTo(row):
                    self.assertAlmostEqual(row.height(), page.rows['crossing'].height(), delta=1)
                    self.assertAlmostEqual(page.groups['features'].height(), page.groups['crossing'].height(), delta=1)

    def test_every_overview_card_can_scroll_into_view(self):
        keys = ('profile', 'computers', 'crossing', 'features', 'design', 'mobile', 'transfers', 'audio', 'app')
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
                    self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
                    self.assertGreater(scroll.verticalScrollBar().value(), 0)
                reason = page.reasons['audio']
                if warning:
                    self.assertTrue(reason.isVisibleTo(self.window))
                    self.assertEqual(reason.accessibleName(), warning)
                else:
                    self.assertNotIn('codec is missing', reason.accessibleName())
                    self.assertTrue(page.controls['audio'].isEnabled())

    def test_settings_cards_share_grid_bands_at_wide_widths(self):
        for appearance in ('light', 'dark'):
            for size in (*SETTINGS_SIZES, (1440, 728)):
                with self.subTest(appearance=appearance, size=size):
                    page = self.overview_at(size, appearance, AUDIO_CODEC_WARNING)
                    columns = 1 if size[0] == 640 else section_columns(page.quick.width(), compact=True)
                    bands = {}
                    for key, card in page.groups.items():
                        if key in ('profile', 'computers') or not card.isVisibleTo(self.window):
                            continue
                        rect = QRect(card.mapTo(page.quick, QPoint()), card.size())
                        bands.setdefault(rect.top(), []).append(rect)
                    self.assertEqual(len(bands[0]), columns)
                    previous_bottom = None
                    for top, band in sorted(bands.items()):
                        if previous_bottom is not None:
                            self.assertEqual(top - previous_bottom, page.quick_grid.verticalSpacing())
                        self.assertEqual(min(rect.left() for rect in band), 0)
                        self.assertEqual(max(rect.right() for rect in band) + 1, page.quick.width())
                        previous_bottom = max(rect.bottom() for rect in band) + 1

    def test_app_card_fills_the_last_band_when_it_has_no_partner(self):
        for appearance in ('light', 'dark'):
            for size in SETTINGS_SIZES:
                with self.subTest(appearance=appearance, size=size):
                    page = self.overview_at(size, appearance, AUDIO_CODEC_WARNING)
                    card = page.groups['app']
                    self.assertTrue(card.isVisibleTo(self.window))
                    self.assertEqual(card.mapTo(page.quick, QPoint()).x(), 0)
                    self.assertEqual(card.width(), page.quick.width())
                    self.assertEqual(card.mapTo(page.quick, QPoint()).y() + card.height(), page.quick.height())

    def test_codec_warning_keeps_its_last_phrase_together(self):
        for appearance in ('light', 'dark'):
            for size in SETTINGS_SIZES:
                with self.subTest(appearance=appearance, size=size):
                    page = self.overview_at(size, appearance, AUDIO_CODEC_WARNING)
                    reason = page.reasons['audio']
                    self.assertTrue(reason.isVisibleTo(self.window))
                    status = AUDIO_CODEC_WARNING
                    self.assertEqual(' '.join(reason.text().split()), status)
                    self.assertEqual(page.controls['audio'].accessibleDescription(), status)
                    self.assertTrue(page.groups['audio'].rect().contains(
                        QRect(reason.mapTo(page.groups['audio'], QPoint()), reason.size())))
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
                        self.assertEqual(driver.page.reasons['audio'].accessibleName(),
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
