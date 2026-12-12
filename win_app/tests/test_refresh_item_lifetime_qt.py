"""Bounded native-item checks at actual refresh methods; one case per process."""
import json
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QGridLayout, QLabel, QVBoxLayout, QWidget
from shiboken6 import delete, isValid, ownedByPython

import mobile_page
import zone_painter


class RefreshItemLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _check_refresh(self, host, layout, refresh, seam):
        old_widget = QLabel("Synthetic old row", host)
        if isinstance(layout, QGridLayout):
            layout.addWidget(old_widget, 0, 0)
        else:
            layout.addWidget(old_widget)
        old_item = layout.itemAt(0)
        try:
            refresh()
            # A detached item must either be disposed or have a Python owner.
            # Holding its owning wrapper here can legitimately prolong its life.
            result = {"seam": seam, "item_valid_before_deferred": isValid(old_item),
                      "item_owned_by_python": ownedByPython(old_item) if isValid(old_item) else False,
                      "widget_valid_before_deferred": isValid(old_widget)}
        finally:
            # On the unfixed path takeAt returned this still-live native item.
            # Dispose it while the widget is alive; do not leave a leak witness
            # behind or invoke an item method after DeferredDelete.
            if isValid(old_item):
                delete(old_item)
            host.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        result["widget_valid_after_deferred"] = isValid(old_widget)
        print(json.dumps(result), flush=True)
        self.assertTrue(result["widget_valid_before_deferred"])
        self.assertFalse(result["widget_valid_after_deferred"])
        self.assertTrue(not result["item_valid_before_deferred"] or result["item_owned_by_python"],
                        "Refresh detached a live native item with no Python deletion owner")

    def test_mobile_shortcut_refresh_keeps_a_native_item_deletion_owner(self):
        host = QWidget()
        layout = QVBoxLayout(host)
        fixture = SimpleNamespace(
            _shortcut_document=lambda: {"shortcuts": []},
            _has_paired=lambda: True, _update_mobile_shortcuts=lambda _items: None,
            shortcuts_module=QWidget(host), add_shortcut_button=QWidget(host),
            shortcuts_limit=QLabel(host), shortcuts_empty=QLabel(host),
            _shortcuts_snapshot=None, shortcut_rows=layout)
        self._check_refresh(host, layout,
                            lambda: mobile_page.MobilePage._refresh_shortcuts(fixture, force=True),
                            "MobilePage._refresh_shortcuts")

    def test_zone_table_refresh_keeps_a_native_item_deletion_owner(self):
        host = QWidget()
        layout = QGridLayout(host)
        fixture = SimpleNamespace(zone_grid=layout, canvas=SimpleNamespace(runtime_routes=[]),
                                  _labels={}, key=QLabel(host), zone_rows=QWidget(host))
        self._check_refresh(host, layout,
                            lambda: zone_painter.PaintedZoneEditor._refresh_zone_table(fixture, [], []),
                            "PaintedZoneEditor._refresh_zone_table")


if __name__ == "__main__":
    unittest.main()
