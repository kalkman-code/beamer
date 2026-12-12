"""App code detaches a widget before moving or deleting it, so PySide never keeps a wrapper Qt deleted."""
import unittest

import shiboken6
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

import move_guard
import pages_win
import test_qtport_pages as fixture
import widgets


class DetachWidget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _two_columns(self):
        root = QWidget()
        self.addCleanup(root.deleteLater)
        first, second = QWidget(root), QWidget(root)
        QVBoxLayout(first)
        QVBoxLayout(second)
        moving = QWidget()
        first.layout().addWidget(moving)
        return first, second, moving

    def test_the_guard_sees_an_implicit_move_from_app_code(self):
        _first, second, moving = self._two_columns()
        with move_guard.watching() as moves:
            # Compiled under an app file name, so the guard treats it as app code.
            exec(compile("target.addWidget(widget)", widgets.__file__, "exec"),
                 {"target": second.layout(), "widget": moving})
        self.assertEqual(sum(moves.values()), 1, moves)
        self.assertEqual(second.layout().indexOf(moving), 0)

    def test_detach_drops_the_old_item_wrapper_and_moves_cleanly(self):
        first, second, moving = self._two_columns()
        old_item = first.layout().itemAt(0)
        self.assertTrue(shiboken6.isValid(old_item))
        with move_guard.watching() as moves:
            exec(compile("target.addWidget(detach(widget))", widgets.__file__, "exec"),
                 {"target": second.layout(), "detach": widgets.detach_widget, "widget": moving})
        self.assertEqual(moves, {})
        self.assertFalse(shiboken6.isValid(old_item))
        self.assertEqual(first.layout().count(), 0)
        self.assertEqual(second.layout().indexOf(moving), 0)
        self.assertIs(moving.parentWidget(), second)

    def test_reparent_detaches_only_when_the_parent_changes(self):
        first, second, moving = self._two_columns()
        widgets.reparent(moving, first)
        self.assertEqual(first.layout().indexOf(moving), 0)
        old_item = first.layout().itemAt(0)
        with move_guard.watching() as moves:
            exec(compile("reparent(widget, target)", widgets.__file__, "exec"),
                 {"reparent": widgets.reparent, "widget": moving, "target": second})
        self.assertEqual(moves, {})
        self.assertFalse(shiboken6.isValid(old_item))
        self.assertEqual(first.layout().count(), 0)
        self.assertIs(moving.parentWidget(), second)

    def test_the_guard_sees_a_laid_out_widget_deleted_from_app_code(self):
        first, _second, moving = self._two_columns()
        with move_guard.watching() as moves:
            exec(compile("widget.deleteLater()", widgets.__file__, "exec"), {"widget": moving})
        self.assertEqual(sum(moves.values()), 1, moves)
        self.assertEqual(first.layout().indexOf(moving), 0)

    def test_detach_before_delete_drops_the_old_item_wrapper(self):
        first, _second, moving = self._two_columns()
        old_item = first.layout().itemAt(0)
        with move_guard.watching() as moves:
            exec(compile("detach(widget).deleteLater()", widgets.__file__, "exec"),
                 {"detach": widgets.detach_widget, "widget": moving})
        self.assertEqual(moves, {})
        self.assertFalse(shiboken6.isValid(old_item))
        self.assertEqual(first.layout().count(), 0)

    def test_detach_leaves_a_free_or_unlaid_widget_alone(self):
        free = QWidget()
        self.addCleanup(free.deleteLater)
        self.assertIs(widgets.detach_widget(free), free)
        root = QWidget()
        self.addCleanup(root.deleteLater)
        child = QWidget(root)
        self.assertIs(widgets.detach_widget(child), child)
        self.assertIs(child.parentWidget(), root)


class WindowMoves(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        self.moves = self.enterContext(move_guard.watching())
        fixture.QtPortPages.setUp(self)

    def test_building_and_walking_every_page_moves_no_laid_out_widget_implicitly(self):
        keys = [key for key, _title, _purpose in pages_win.PAGES]
        for zoom in (1, 1.5, 1):
            self.window._set_zoom(zoom)
            for width, height in ((1300, 900), (640, 720)):
                self.window.resize(width, height)
                for key in keys:
                    self.window._select_page(key)
                    fixture.settle(self.app)
        self.maxDiff = None
        self.assertEqual(self.moves, {}, "call widgets.detach_widget before moving or deleting these")


if __name__ == "__main__":
    unittest.main()
