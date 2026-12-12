"""Each sidebar page row keeps its icon and its label vertically centred on each other, with a clear
gap between them. A tester saw "Transfers" sitting above the middle of its folder, and the labels
nearly touching their icons."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QImage, QPainter, QFontMetricsF
from PySide6.QtWidgets import QApplication
from caption_pixels import painted_caption_bounds

from core import i18n
import motion
import theme
import widgets


def icon_ink(button):
    """Bounds (left, top, right, bottom, in px) of the icon's own ink, painted alone."""
    image = QImage(button.size(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    button._icon(painter)
    painter.end()
    xs, ys = [], []
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).alpha() > 60:
                xs.append(x)
                ys.append(y)
    return min(xs), min(ys), max(xs) + 1, max(ys) + 1


def label_centre(button):
    """Vertical centre of the label's capital letters, from the baseline the layout painted on.
    Ink bounds would be dragged down by a descender (the y in "Keys & mouse"), so the cap
    height is used, and the painted ink is checked against the layout first."""
    painted_caption_bounds(button)  # Raises if the ink is not where the layout says it is.
    area = button._text_rect()
    layout = button._caption_layout(area.width())
    line = layout.lineAt(0)
    top = area.y() + (area.height() - layout.boundingRect().height()) / 2 + line.y()
    baseline = top + line.ascent()
    return baseline - QFontMetricsF(button._caption_font()).capHeight() / 2


def measure(window):
    rows = {}
    for key, button in window.sidebar._buttons.items():
        left, top, right, bottom = icon_ink(button)
        ink = painted_caption_bounds(button)
        icon_centre = (top + bottom) / 2
        rows[key] = {
            "icon_centre": icon_centre,
            "label_centre": label_centre(button),
            "ink_centre": ink.center().y(),
            "gap": ink.left() - right,
        }
    return rows


class SidebarIconLabelAlignmentTests(unittest.TestCase):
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

    def test_icon_and_label_share_a_centre_and_keep_a_gap(self):
        with tempfile.TemporaryDirectory() as folder:
            window = SyntheticWindow(write_synthetic_settings(Path(folder)), input_controller_available=False)
            try:
                window.refresh_timer.stop()
                window.full_screen_timer.stop()
                window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                window.resize(1100, 900)
                window.show()
                self.settle()
                for button in window.sidebar._buttons.values():
                    self.assertFalse(button._rail or button._compact)
                rows = measure(window)
                for key, row in rows.items():
                    print(f"{key:10s} icon {row['icon_centre']:.1f} label {row['label_centre']:.1f} "
                          f"(ink {row['ink_centre']:.1f}) gap {row['gap']:.1f}")
                for key, row in rows.items():
                    with self.subTest(page=key):
                        self.assertLessEqual(abs(row["icon_centre"] - row["label_centre"]), 1.0, row)
                        self.assertGreaterEqual(row["gap"], 7, row)
            finally:
                window.server.stop()
                if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
                    window.beam_endpoint.runtime.close()
                window._closing = True
                window.close()
                window.deleteLater()


if __name__ == "__main__":
    unittest.main()
