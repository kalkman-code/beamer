"""Long choice labels retain their text without widening a Qt settings row."""
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QVBoxLayout, QWidget

import widgets


class MenuChoiceBoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_selected_and_unselected_window_titles_fit_a_narrow_form(self):
        title = 'Synthetic terminal window ' + 'x' * 512
        choice = QComboBox()
        choice.addItems(['No action', title])
        row = widgets.FormRow(QLabel('Action'), choice)
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(host)
        layout.addWidget(row)
        host.setFixedWidth(360)
        host.show()
        try:
            for index in (0, 1):
                choice.setCurrentIndex(index)
                self.app.processEvents()
                with self.subTest(selected=index):
                    self.assertLessEqual(row.width(), 360)
                    self.assertLessEqual(choice.width(), row.width())
                    self.assertEqual(choice.itemText(1), title)
                    self.assertEqual(choice.currentText(), 'No action' if index == 0 else title)
        finally:
            host.close()
            host.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
