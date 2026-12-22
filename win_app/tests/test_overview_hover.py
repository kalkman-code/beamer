"""Overview hover must reach the live widgets and paint inside their padded boxes."""

import os
from pathlib import Path
import unittest

from PySide6.QtWidgets import QStyle, QStyleOptionButton

from qt_pointer import move_pointer
import test_map160
import test_qtport_pages as fixture
import tokens


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(OverviewHover(name) for name in loader.getTestCaseNames(OverviewHover)
                              if name in vars(OverviewHover))


class OverviewHover(test_map160.PageMap):
    def test_hover_over_link_words_paints_a_padded_fill(self):
        page = self.show_overview((640, 728), 'light')
        link = page.connection_link
        words = page.connection_words
        point = words.mapTo(link, words.rect().center())
        self.check_hover(link, point, 'light-640-link')
        horizontal, vertical = (10, 5)
        self.assertEqual(tokens.LINK_PADDING, (horizontal, vertical))
        self.assertGreaterEqual(words.x(), horizontal)
        self.assertGreaterEqual(words.y(), vertical)
        self.assertGreaterEqual(link.height() - words.geometry().bottom() - 1, vertical)
        right = max(child.geometry().right() for child in link.findChildren(type(words)) if child.isVisibleTo(link))
        self.assertGreaterEqual(link.width() - right - 1, horizontal)

    def test_hover_over_pair_button_changes_the_padded_fill(self):
        page = self.show_overview((1004, 728), 'dark')
        button = page.pair
        self.check_hover(button, button.rect().center(), 'dark-1004-button')
        option = QStyleOptionButton()
        button.initStyleOption(option)
        content = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
        horizontal, vertical = tokens.STATE_PADDING
        self.assertGreaterEqual(content.left(), horizontal)
        self.assertGreaterEqual(content.top(), vertical)
        self.assertGreaterEqual(button.rect().right() - content.right(), horizontal)
        self.assertGreaterEqual(button.rect().bottom() - content.bottom(), vertical)

    def show_overview(self, size, appearance):
        page = self.overview()
        self.window._apply_appearance(appearance)
        self.window.resize(*size)
        fixture.settle(self.app)
        return page

    def check_hover(self, control, point, name):
        self.scroll_to_control(control)
        self.assertTrue(control.isEnabled(), name)
        self.assertEqual(self.window.childAt(control.mapTo(self.window, point)), control, name)
        neutral = self.window.sidebar._buttons['overview']
        resting = self.frame(neutral, control, neutral.rect().center(), f'{name}-rest')
        hovered = self.frame(control, control, point, f'{name}-hover')
        left = self.frame(neutral, control, neutral.rect().center(), f'{name}-leave')
        self.assertFalse(resting[0], resting)
        self.assertTrue(hovered[0], (name, resting, hovered))
        self.assertNotEqual(hovered[2], resting[2], (name, resting, hovered))
        self.assertEqual(left, resting, name)
        if control.property('state_fill'):
            self.assertFalse(resting[1], resting)
            self.assertTrue(hovered[1], hovered)

    def frame(self, target, control, point, name):
        move_pointer(target, point)
        fixture.settle(self.app)
        pixmap = control.grab()
        scale = pixmap.devicePixelRatio()
        pixel = pixmap.toImage().pixelColor(round(4 * scale), round(control.height() * scale / 2))
        if evidence := os.environ.get('BEAMER_OVERVIEW_HOVER_EVIDENCE'):
            folder = Path(evidence)
            folder.mkdir(parents=True, exist_ok=True)
            self.assertTrue(self.window.grab().save(str(folder / f'{name}.png')), name)
            self.assertTrue(pixmap.save(str(folder / f'{name}-control.png')), name)
            print(name, control.underMouse(), control.property('hovered'), pixel.name())
        return control.underMouse(), control.property('hovered'), pixel.name()
