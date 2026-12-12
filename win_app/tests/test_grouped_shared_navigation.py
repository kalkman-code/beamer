"""Shared home navigation supports a direct page's mounted sharing controls."""
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QVBoxLayout, QWidget
import kvm_bridge_win


class SharedDesignHome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_direct_page_home_reveals_sharing_after_scrolling_to_the_bottom(self):
        host = QWidget()
        self.addCleanup(host.deleteLater)
        layout = QVBoxLayout(host)
        home = QPushButton('Design settings')
        layout.addWidget(home)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        document = QWidget()
        body = QVBoxLayout(document)
        sharing = QPushButton('Share these settings')
        body.addWidget(sharing)
        body.addSpacing(2000)
        scroll.setWidget(document)
        selected = []
        ledger = SimpleNamespace(scroll=scroll, sharing=sharing, _group_roots=[])
        owner = SimpleNamespace(_page_ledgers={'design': ledger}, _select_page=selected.append)
        home.clicked.connect(lambda: kvm_bridge_win.WindowsApplication._open_same_home(owner, 'design'))
        host.resize(480, 400)
        host.show()
        self.app.processEvents()
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        self.app.processEvents()
        self.assertGreater(scroll.verticalScrollBar().value(), 0)
        QTest.mouseClick(home, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(selected, ['design'])
        self.assertEqual(scroll.verticalScrollBar().value(), 0)

    def test_legacy_page_home_still_reveals_its_register_group(self):
        register = mock.Mock()
        group = object()
        ledger = SimpleNamespace(register=register, _group_roots=[(group, [])])
        owner = SimpleNamespace(_page_ledgers={'design': ledger}, _select_page=mock.Mock())
        kvm_bridge_win.WindowsApplication._open_same_home(owner, 'design')
        owner._select_page.assert_called_once_with('design')
        register.scrollToItem.assert_called_once_with(group)
