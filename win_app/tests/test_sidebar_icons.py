"""Every page in the sidebar draws its own icon. In 1.6.0-beta.1 four of the six pages fell through
to one shared placeholder, so the menu looked as if its icons were missing."""
import os
import sys
import unittest
from contextlib import contextmanager
from unittest import mock

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    from PySide6.QtWidgets import QApplication
except ImportError:  # PySide6 is only in the Windows venv
    QImage = None
    QApplication = None

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core import feature_flags
import pages_win
from phone_features_fixture import phone_features

try:
    import widgets
except ImportError:
    widgets = None


@contextmanager
def sidebar_features(phones, app_beam):
    # Reload again after App Beam is restored, including any aliased page modules.
    with phone_features(phones):
        with mock.patch.object(feature_flags, "APP_BEAM_ENABLED", app_beam), phone_features(phones):
            yield


def rendered(draw):
    image = QImage(18, 18, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor("black"), 1.4))
    draw(painter)
    painter.end()
    return bytes(image.constBits())


@unittest.skipIf(QImage is None or widgets is None, "needs PySide6")
class SidebarIconTests(unittest.TestCase):
    def test_every_page_has_its_own_drawn_icon(self):
        for enabled in (False, True):
            for app_beam in (False, True):
                with self.subTest(phones=enabled, app_beam=app_beam), sidebar_features(enabled, app_beam):
                    self.assertIn("crossing", pages_win.KEYS)
                    self.assertEqual("mobile" in pages_win.KEYS, enabled)
                    self.assertEqual("app-beam" in pages_win.KEYS, app_beam)
                    self.assertIn("app-beam", widgets.PAGE_ICONS)
                    self.assertLessEqual(set(pages_win.KEYS), set(widgets.PAGE_ICONS))
                    hidden = {key for key, shown in (("app-beam", app_beam), ("mobile", enabled)) if not shown}
                    self.assertEqual(set(widgets.PAGE_ICONS) - set(pages_win.KEYS), hidden)

    def test_every_icon_draws_something_and_no_two_pages_share_one(self):
        for enabled in (False, True):
            for app_beam in (False, True):
                with self.subTest(phones=enabled, app_beam=app_beam), sidebar_features(enabled, app_beam):
                    blank = rendered(lambda painter: None)
                    pictures = {key: rendered(draw) for key, draw in widgets.PAGE_ICONS.items()}
                    self.assertLessEqual(set(pages_win.KEYS), set(pictures))
                    for key, picture in pictures.items():
                        with self.subTest(page=key):
                            self.assertNotEqual(picture, blank, f"{key} draws no icon")
                    self.assertEqual(len(set(pictures.values())), len(pictures), "two pages share one icon")

    def test_keys_mouse_sidebar_label_renders_in_caption_tier_and_hides_in_rail(self):
        app = QApplication.instance() or QApplication([])
        widgets.theme.init_fonts()  # Without the bundled fonts the fallback face is wide enough to wrap.
        app.setFont(widgets.theme.font(widgets.theme.TYPE["body"]))
        sidebar = widgets.Sidebar(pages_win.PAGES, lambda _key: None)
        sidebar.setStyleSheet(widgets.theme.stylesheet())
        sidebar.set_window_width(680)
        button = sidebar._buttons["features"]
        self.assertEqual(button.accessibleName(), "Keys & mouse")
        button.set_alpha(None)
        button.resize(138, 48)
        button.ensurePolished()
        app.processEvents()
        self.assertEqual(button._caption_layout(button._text_rect().width()).lineCount(), 1)

        def pixels():
            image = QImage(button.size(), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            button.render(image)
            return image

        def caption_pixels():
            actual = pixels()
            caption = button.text()
            button.setText("")
            empty = pixels()
            button.setText(caption)
            return actual, empty

        actual, empty = caption_pixels()
        caption = button._text_rect()
        ink_rows = []
        for y in range(caption.top(), caption.bottom() + 1):
            if any(actual.pixel(x, y) != empty.pixel(x, y) for x in range(caption.left(), caption.right() + 1)):
                ink_rows.append(y)
        self.assertTrue(ink_rows, "sidebar text did not render")
        self.assertLess(max(ink_rows) - min(ink_rows), 18,
                        f"label wrapped onto a second line: font={button.font().pixelSize()}, "
                        f"text_width={button._text_rect().width()}, text={button.text()!r}, "
                        f"widget={widgets.__file__}, class={type(button).__module__}.{type(button).__name__}, "
                        f"box={button._text_rect().getRect()}")
        sidebar.set_window_width(640)
        self.assertTrue(button._rail)
        self.assertEqual(button.accessibleName(), "Keys & mouse")
        button.resize(44, 32)
        actual, empty = caption_pixels()
        self.assertEqual(actual, empty)


if __name__ == "__main__":
    unittest.main()
