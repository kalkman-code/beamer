"""Selected editor actions must keep actual painted label contrast."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import test_winzone as fixture
from test_winzone import setUpModule  # noqa: F401 - attach the compatibility toolbar


def luminance(colour):
    values = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
              for v in colour.getRgbF()[:3]]
    return sum(value * weight for value, weight in zip(values, (.2126, .7152, .0722)))


class ArrangeToolbarTests(unittest.TestCase):
    setUpClass = fixture.WinzoneTests.__dict__['setUpClass']
    setUp = fixture.WinzoneTests.setUp
    tearDown = fixture.WinzoneTests.tearDown
    settle = fixture.WinzoneTests.settle
    close_window = fixture.WinzoneTests.close_window

    def test_selected_secondary_actions_keep_visible_ink_in_both_appearances(self):
        self.window.resize(900, 1400)
        self.window.crossing_page.show_advanced_edges(True)
        self.settle()
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            self.settle()
            for key in ('clear', 'reset', 'draw'):
                with self.subTest(appearance=appearance, tool=key):
                    button = self.window.crossing_tool_buttons[key]
                    self.assertTrue(button.isVisibleTo(self.window))
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    self.settle()
                    self.assertTrue(button.isChecked())
                    image = button.grab().toImage()
                    scale = image.devicePixelRatio()
                    background = luminance(image.pixelColor(image.width() // 2, round(3 * scale)))
                    visible = 0
                    for x in range(round(12 * scale), image.width() - round(12 * scale)):
                        for y in range(round(6 * scale), image.height() - round(6 * scale)):
                            ink = luminance(image.pixelColor(x, y))
                            visible += (max(background, ink) + .05) / (min(background, ink) + .05) >= 4.5
                    self.assertGreater(visible, 6, 'selected action label has no contrasting painted ink')
