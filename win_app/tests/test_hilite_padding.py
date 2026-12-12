"""The link-jump highlight has horizontal padding and the heading text stays put (Qt, offscreen)."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton

import test_qtport_pages as fixture


class JumpHighlightPadding(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        self.callback_errors = []
        import sys
        self.enterContext(patch.object(sys, 'excepthook', lambda kind, value, trace: self.callback_errors.append(str(value))))
        self.addCleanup(lambda: self.assertEqual(self.callback_errors, []))
        fixture.QtPortPages.setUp(self)

    def click(self, control):
        fixture.settle(self.app)
        control.ensurePolished()
        QTest.mouseClick(control, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)

    def jump(self, width):
        window = self.window
        window.resize(width, 900)
        fixture.settle(self.app)
        self.click(window.sidebar._buttons['readiness'])
        link = next(button for button in window._page_ledgers['readiness'].findChildren(QAbstractButton)
                    if button.property('settings_page') == 'app' and button.property('settings_section') == 'startup')
        self.click(link)
        self.assertEqual(window._page, 'app')
        return window.settings_filter.highlighted

    def test_band_encloses_the_heading_text_with_inset(self):
        for width in (640, 1100):
            with self.subTest(width=width):
                heading, outline = self.jump(width)
                self.assertEqual(heading.text(), 'Startup and window')
                host = outline.parentWidget()
                text = heading.mapTo(host, QPoint())
                left = text.x() - outline.x()
                right = outline.x() + outline.width() - text.x() - heading.width()
                self.assertGreaterEqual(left, 8)
                self.assertGreaterEqual(right, 8)
                at_rest = heading.mapToGlobal(QPoint())
                window = self.window
                window.settings_filter.page_changed('app')
                fixture.settle(self.app)
                self.assertEqual(heading.mapToGlobal(QPoint()), at_rest)


if __name__ == '__main__':
    unittest.main()
