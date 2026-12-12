"""Resize-driven reparenting must wait until native layout iteration returns."""
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from kvm_bridge_win import _OnResize


class ResizeLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_stage_keeps_its_layout_owner_until_resize_dispatch_returns(self):
        source, target = QWidget(), QWidget()
        source.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        target.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        source_layout, target_layout = QVBoxLayout(source), QVBoxLayout(target)
        stage, sibling = QWidget(), QLabel('Controls')
        source_layout.addWidget(stage)
        source_layout.addWidget(sibling)
        observer = _OnResize(stage, lambda: target_layout.addWidget(stage))
        try:
            QApplication.sendEvent(stage, QResizeEvent(QSize(600, 220), QSize(400, 220)))
            self.assertIs(stage.parentWidget(), source)
            self.assertEqual(source_layout.count(), 2)
            self.app.processEvents()
            self.assertIs(stage.parentWidget(), target)
            self.assertEqual(source_layout.count(), 1)
            self.assertIs(source_layout.itemAt(0).widget(), sibling)
            self.assertIs(target_layout.itemAt(0).widget(), stage)
        finally:
            source.deleteLater()
            target.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_pending_resize_does_not_call_back_after_its_widget_is_deleted(self):
        widget = QWidget()
        called = []
        observer = _OnResize(widget, lambda: called.append(True))
        QApplication.sendEvent(widget, QResizeEvent(QSize(600, 220), QSize(400, 220)))
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(called, [])
