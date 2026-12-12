"""A moved native control must stop sending events to its retired value host."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QTreeWidgetItem, QWidget
from feature_ledger import CapabilityLedgerPage
import widgets


class RetiredValueFilter(unittest.TestCase):
    def test_restored_choice_no_longer_invokes_its_retired_host(self):
        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        layout = QHBoxLayout(parent)
        combo = QComboBox()
        combo.addItems(['First', 'Second'])
        combo.setCurrentIndex(1)
        layout.addWidget(combo)
        events = []

        class ObservedPill(widgets.SettingValuePill):
            retired = False
            def eventFilter(self, watched, event):
                if self.retired:
                    events.append(event.type())
                return super().eventFilter(watched, event)

        header = QWidget(parent)
        header.control = combo
        header.control_well = ObservedPill(combo)
        QHBoxLayout(header).addWidget(header.control_well)
        header.picture = None
        header.switch_text = header.original_segment_cap = None
        header.original_minimum_width = 0
        header.original_maximum_width = 400
        header.original_tooltip = 'Synthetic choice'
        item = QTreeWidgetItem()
        owner = SimpleNamespace(_inline_controls={item: (header, parent, layout, 0, None)},
                                _feature_pictures={}, _detach_header_toggle=Mock(), register=Mock())
        CapabilityLedgerPage._restore_inline(owner, item)
        header.control_well.retired = True
        QCoreApplication.sendEvent(combo, QEvent(QEvent.Type.StyleChange))
        QCoreApplication.sendEvent(header.control_well.details, QEvent(QEvent.Type.LayoutRequest))
        self.assertEqual(events, [])
        self.assertIs(combo.parentWidget(), parent)
        self.assertEqual(combo.currentText(), 'Second')
        self.assertEqual(combo.toolTip(), 'Synthetic choice')
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
