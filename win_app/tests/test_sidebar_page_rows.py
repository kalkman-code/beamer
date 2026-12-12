"""Exercise page captions in the settings window with its real scroll area and style."""

import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionButton
from caption_pixels import painted_caption_bounds

from core import alpha, i18n
import motion
import pages_win
import theme
import widgets


LOCALES = tuple(i18n.LANGUAGES)
SIZES = ((680, 540), (700, 540), (799, 540), (800, 540), (900, 540),
         (1100, 900), (1440, 900), (1840, 2000), (1920, 1080), (680, 900), (680, 540))


class SidebarPageRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.enterContext(patch.object(theme, "watch_system"))
        self.enterContext(patch.object(motion, "reduced", return_value=True))

    def settle(self):
        for _ in range(5):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def window(self, folder):
        window = SyntheticWindow(write_synthetic_settings(folder), input_controller_available=False)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.show()
        window.sidebar.set_link("signal", i18n.tr("Connected"),
                                "Synthetic workstation with a long name for the connected display and input computer",
                                response_time_ms=24, connected=True)
        self.settle()
        return window

    def dispose(self, window):
        window.server.stop()
        if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
            window.beam_endpoint.runtime.close()
        window._closing = True
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_every_sidebar_row_distinguishes_hover_press_and_selection(self):
        flags = QStyle.StateFlag
        with tempfile.TemporaryDirectory() as folder:
            window = self.window(Path(folder))
            try:
                for size in ((680, 540), (1840, 2000)):
                    window.resize(*size)
                    self.settle()
                    for key, row in window.sidebar._buttons.items():
                        with self.subTest(size=size, page=key):
                            def fill(state):
                                option = QStyleOptionButton()
                                row.initStyleOption(option)
                                option.state = flags.State_Enabled | state
                                option.text = ""
                                image = QImage(row.size(), QImage.Format.Format_ARGB32)
                                image.fill(QColor(theme.colour("ground")))
                                painter = QPainter(image)
                                try:
                                    row.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, row)
                                finally:
                                    painter.end()
                                return image.pixelColor(row.width() // 2, 4).name()

                            self.assertEqual(len({
                                fill(flags.State_Raised),
                                fill(flags.State_Raised | flags.State_MouseOver),
                                fill(flags.State_Sunken | flags.State_MouseOver),
                                fill(flags.State_Raised | flags.State_On),
                            }), 4)
            finally:
                self.dispose(window)

    def test_full_window_captions_fit_through_width_and_scrollbar_transitions(self):
        counts = Counter()
        examples = []
        peer = ("Synthetic workstation for the connected display and input computer with a long name "
                "for the shared desktop in the upstairs office and remote presentation room")
        for locale in LOCALES:
            with tempfile.TemporaryDirectory() as folder, \
                    patch.object(i18n, "_translations", i18n.load(locale)), \
                    patch.object(i18n, "_language", locale), patch.object(alpha, "ACTIVE", True):
                window = self.window(Path(folder))
                try:
                    with patch.object(window, "_header_response_time", return_value=(peer, 24, True)):
                        window._refresh_response_time()
                        self.check_captions(window, locale, counts, examples)
                finally:
                    self.dispose(window)

        expected = len(LOCALES) * len(SIZES) * len(pages_win.PAGES) * 3 * 3 * 2
        self.assertEqual(counts["checked"], expected)
        print(f"Sidebar captions: {counts['checked']} cases, {counts['wrapped']} wraps, "
              f"{counts['failed']} failures")
        self.assertEqual(counts["failed"], 0, "\n" + "\n".join(examples))

    def check_captions(self, window, locale, counts, examples):
        sidebar = window.sidebar
        scroll = sidebar.navigation_scroll
        names = {key: i18n.tr(name) for key, name, _purpose in pages_win.PAGES}
        badges = (None, "page-app", "page-audio")
        dots = (None, "amber", "fault")
        self.assertEqual(set(sidebar._buttons), set(names))
        for width, height in SIZES:
            if width == 680:
                window.resize(640, height)
                self.settle()
                self.assertEqual(scroll.viewport().width(), 56)
                self.assertFalse(scroll.verticalScrollBar().isVisible())
                for key, button in sidebar._buttons.items():
                    self.assertTrue(button._rail)
                    self.assertEqual(button.accessibleName(), names[key])
                    self.assertEqual(button.toolTip(), names[key])
            window.resize(width, height)
            self.settle()
            self.assertEqual(window.size().toTuple(), (width, height))
            viewport_width = 144 if width < 800 else 176
            self.assertEqual(scroll.viewport().width(), viewport_width)
            chrome = scroll.contentsRect().width() - scroll.viewport().width()
            if width == 680:
                self.assertEqual(chrome > 0, height == 540, (locale, width, height, chrome))
                self.assertEqual(scroll.verticalScrollBar().isVisible(), height == 540)
            for key, button in sidebar._buttons.items():
                original_badge = button.alpha
                other = "crossing" if key == "overview" else "overview"
                for active_page in (other, key):
                    sidebar._buttons[active_page].click()
                    self.assertEqual(window._page, active_page)
                    selected = key == active_page
                    self.assertEqual(button.isChecked(), selected)
                    for badge in badges:
                        button.set_alpha(badge)
                        for dot in dots:
                            button.set_dot(dot)
                            self.settle()
                            chrome = scroll.contentsRect().width() - scroll.viewport().width()
                            rect = button._text_rect()
                            layout = button._caption_layout(rect.width())
                            lines = layout.lineCount()
                            text_width = layout.lineAt(0).naturalTextWidth()
                            painted_caption_bounds(button)
                            mark = button.alpha_rect()
                            counts["checked"] += 1
                            counts["wrapped"] += lines != 1
                            caption = names[key]
                            if (lines == 1 and text_width <= rect.width()
                                    and layout.text() == button.accessibleName() == button.toolTip() == caption
                                    and scroll.viewport().width() == viewport_width
                                    and button.heightForWidth(button.width()) == button.minimumHeight()
                                    == button.height() == 32
                                    and (mark is None or rect.x() + text_width + 6 <= mark.x())):
                                continue
                            counts["failed"] += 1
                            if len(examples) < 24:
                                examples.append(f"{locale} {width}x{height} scrollbar={chrome}, {key}, "
                                                f"badge={badge}, dot={dot}, selected={selected}: "
                                                f"{lines} lines, {text_width:.1f}/{rect.width()} DIP, "
                                                f"height {button.height()} DIP, {layout.text()!r}")
                button.set_alpha(original_badge)
                button.set_dot(None)

    def test_compact_highlights_clear_the_keyboard_icon_and_status_dot(self):
        with tempfile.TemporaryDirectory() as folder:
            window = self.window(Path(folder))
            try:
                window.resize(680, 540)
                sidebar = window.sidebar
                sidebar.set_dots(pages_win.dots(False, None, dormant=True))
                button = sidebar._buttons["features"]
                button.click()
                self.settle()
                self.assertEqual(window._page, "features")
                self.assertTrue(button.isChecked())
                icon = QImage(button.size(), QImage.Format.Format_ARGB32)
                icon.fill(Qt.GlobalColor.transparent)
                painter = QPainter(icon)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                button._icon(painter)
                painter.end()
                painted = button.grab().toImage().scaled(button.size())
                signal = QColor(theme.colour("signal"))
                stripe = [(x, y) for x in range(5) for y in range(7, button.height() - 7)
                          if painted.pixelColor(x, y) == signal]
                self.assertTrue(stripe)
                self.assertTrue(any(icon.pixelColor(x, y).alpha()
                                    for x in range(icon.width()) for y in range(icon.height())))
                self.assertFalse(any(icon.pixelColor(x, y).alpha() for x, y in stripe),
                                 "The selection stripe intersects the keyboard icon")

                QApplication.setActiveWindow(window)
                sidebar.navigate("features", 0)
                self.settle()
                self.assertTrue(button.hasFocus())
                focused = button.grab().toImage().scaled(button.size())
                amber = QColor(theme.colour("amber"))
                y = button.height() // 2
                trailing = range(button.width() - 12, button.width())
                dot_pixels = [x for x in trailing if focused.pixelColor(x, y) == amber]
                ring_pixels = [x for x in trailing if focused.pixelColor(x, y) == signal]
                self.assertTrue(dot_pixels)
                self.assertTrue(ring_pixels)
                self.assertGreater(min(ring_pixels) - max(dot_pixels), 1,
                                   "The focus outline touches the status dot")
            finally:
                self.dispose(window)
