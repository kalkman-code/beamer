import unittest

from PySide6.QtWidgets import QApplication

from design_scope import TargetChoice
import widgets


class DesignScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_wrapping_scopes_keep_the_selection_and_full_captions(self):
        view = TargetChoice()
        self.addCleanup(view.deleteLater)
        target = ('synthetic-computer', 'edge:right')
        choices = [('default', 'All crossings without a custom design'),
                   (target, 'Right edge to a computer with a long name')]
        view.set_choices(choices)
        self.assertEqual(view.minimumSizeHint().height(), widgets.MIN_TARGET)
        calls = []
        view.changed.connect(calls.append)
        view._buttons[target].click()
        view.set_choices(choices)
        self.assertEqual(view.value, target)
        for width in (160, 360, 900, 160):
            view.resize(width, view.heightForWidth(width))
            view.show()
            self.app.processEvents()
            for button in view.buttons:
                self.assertTrue(button.isVisibleTo(view))
                self.assertTrue(view.rect().contains(button.geometry()))
                self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))
            self.assertTrue(view._buttons[target].isChecked())
        view.set_choices([choices[0]])
        self.assertEqual(view.value, 'default')
        self.assertEqual(calls, [target])
