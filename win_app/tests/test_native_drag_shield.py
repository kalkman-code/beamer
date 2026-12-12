"""Beamer's Qt drop targets never see its own native drag."""

import os
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QObject, QPoint, Qt
from PySide6.QtGui import QDragEnterEvent
from PySide6.QtWidgets import QApplication, QWidget

from tests.native_drag_fixture import drag_module

drag = drag_module()


class Target(QWidget):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.entered = 0

    def dragEnterEvent(self, event):
        self.entered += 1
        event.accept()


class ShieldTests(unittest.TestCase):
    def test_drag_events_are_refused_before_any_handler_only_while_our_drag_runs(self):
        app = QApplication.instance() or QApplication([])
        adapter = drag.NativeFileDrag.__new__(drag.NativeFileDrag)
        QObject.__init__(adapter)
        adapter.native_running, adapter._shielded = threading.Event(), False
        target = Target()

        def enter():
            event = QDragEnterEvent(QPoint(1, 1), Qt.DropAction.CopyAction, QMimeData(),
                                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            event.ignore()
            app.sendEvent(target, event)
            return event.isAccepted()

        adapter.native_running.set()
        adapter._shield(True)
        self.assertFalse(enter())
        self.assertEqual(0, target.entered)
        adapter.native_running.clear()
        self.assertTrue(enter(), "a drag from Explorer still reaches the target")
        self.assertEqual(1, target.entered)
        adapter._shield(False)
        adapter.native_running.set()
        self.assertTrue(enter())
        self.assertEqual(2, target.entered)


if __name__ == "__main__":
    unittest.main()
