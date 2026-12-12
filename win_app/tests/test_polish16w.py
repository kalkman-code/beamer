"""Design placement retains one labelled owner through zoom and moment changes."""
import unittest

from PySide6.QtWidgets import QLabel

import test_qtport_pages as fixture


class Polish16W(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_placement_label_and_choices_move_together(self):
        self.window._select_page('design')
        ledger = self.window._page_ledgers['design']
        playback = next(cap.controls for _, cap in ledger._records if cap.key == 'effect-pace')
        self.assertTrue(playback.isAncestorOf(self.window.preview_at_row))
        self.assertTrue(self.window.preview_at_row.isAncestorOf(self.window.effect_method_choice.view))
        self.assertFalse(any(label.text() == 'Placement' for label in
                             self.window.design_preview_stage.findChildren(QLabel)))
        for zoom in (1, 1.25, 1.5, 1.75, 2, 1):
            self.window._set_zoom(zoom)
            for width in (640, 1300, 640):
                self.window.resize(width, 900)
                for moment in ('crossing', 'switch', 'shake', 'crossing'):
                    self.window.design_moment_choice._buttons[moment].click()
                    fixture.settle(self.app)
                    with self.subTest(zoom=zoom, width=width, moment=moment):
                        shown = moment == 'crossing'
                        self.assertEqual(self.window.preview_at_row.isVisibleTo(ledger), shown)
                        self.assertEqual(self.window.effect_method_choice.view.isVisibleTo(ledger), shown)


if __name__ == '__main__':
    unittest.main()
