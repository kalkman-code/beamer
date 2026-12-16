"""Open-card scope and property-row geometry, using synthetic offscreen settings."""

import unittest
from unittest import mock

import test_qtport_pages as fixture
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel, QSpinBox, QVBoxLayout, QWidget

import widgets
import feature_ledger
import tokens
from core.row_descriptions import STATE_PILL_SIZE


class CardsTests(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        self.enterContext(mock.patch.object(fixture.responder_harness, "free_port", return_value=24820))
        fixture.QtPortPages.setUp(self)

    @staticmethod
    def layout_owning(layout, widget):
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item.widget() is widget:
                return layout
            nested = item.layout() if item.layout() is not None else (
                item.widget().layout() if item.widget() is not None else None)
            if nested is not None:
                found = CardsTests.layout_owning(nested, widget)
                if found is not None:
                    return found
        return None

    def test_all_pages_keep_scope_in_full_width_headers_and_rows_on_one_edge(self):
        scopes, rows = 0, 0
        for dark in (False, True):
            self.window._apply_appearance("dark" if dark else "light")
            for width in (720, 1100):
                self.window.resize(width, 860)
                for page, *_ in fixture.pages_win.PAGES:
                    self.window._select_page(page)
                    if page == "audio":
                        self.window.audio_page.open_more()
                    fixture.settle(self.app)
                    _, document = fixture.page_parts(self.window)
                    visible = [view for view in document.findChildren(QWidget) if view.isVisibleTo(document)]
                    with self.subTest(page=page, width=width, dark=dark):
                        self.assertFalse(any(isinstance(view, (QLabel, QAbstractButton)) and view.text() == "Inspect"
                                             for view in visible))
                        scope = self.window.scope_labels.get(page)
                        self.assertTrue(scope is None or scope not in visible)
                    ledger = self.window._page_ledgers.get(page)
                    if ledger is not None and hasattr(ledger, "register"):
                        self.assertTrue(ledger.always_open)
                        for item, capability in ledger._records:
                            if item.isHidden():
                                continue
                            header = ledger.register.itemWidget(item, 0)
                            if header is None:
                                continue
                            if not capability.controls.property("module_scope"):
                                self.assertTrue(any(badge.isVisibleTo(header)
                                                    for badge in header.findChildren(widgets.Eyebrow)),
                                                (page, capability.key))
                            for badge in header.findChildren(widgets.Eyebrow):
                                if not badge.isVisibleTo(header):
                                    continue
                                with self.subTest(page=page, scope=capability.key, width=width, dark=dark):
                                    title_line = self.layout_owning(header.layout(), badge)
                                    self.assertIsNotNone(title_line)
                                    owner = title_line.parentWidget()
                                    right = badge.mapTo(owner, QPoint()).x() + badge.width()
                                    expected = title_line.geometry().right() + 1 - title_line.contentsMargins().right()
                                    self.assertAlmostEqual(right, expected, delta=1)
                                    self.assertGreaterEqual(badge.mapTo(header, QPoint()).x(), 0)
                                    self.assertLessEqual(badge.mapTo(header, QPoint()).x() + badge.width(), header.width())
                                    scopes += 1
                        for detail in ledger._detail_rows:
                            self.assertFalse(detail.isVisibleTo(document))
                    scopes += self.check_grouped_scopes(visible, page, width, dark)
                    rows += self.check_grouped_rows(visible, page, width, dark)
                    for row in (view for view in visible if isinstance(view, widgets.FormRow)):
                        with self.subTest(page=page, label=row.heading.text(), width=width, dark=dark):
                            self.assertGreaterEqual(row.height(), row.minimumHeight())
                            self.assertGreaterEqual(row.height(), row.layout().minimumSize().height())
                            if widgets.balanced_setting_row(row):
                                self.assertIsInstance(row.holder, widgets.SettingValuePill)
                                self.assertEqual(row.holder.property("vernier"), "plain")
                                if row.holder.summary is not None:
                                    self.assertEqual((row.holder.width(), row.holder.height()), STATE_PILL_SIZE)
                                    self.assertTrue(row.holder.details.isAncestorOf(row.control))
                                else:
                                    self.assertTrue(row.holder.isAncestorOf(row.control))
                                origin = row.holder.mapTo(row, QPoint())
                                anchor = origin.x() + row.holder.width() if row._inline else origin.x()
                                self.assertAlmostEqual(anchor, row.width() if row._inline else 0, delta=1)
                                control = row.control
                                control_origin = control.mapTo(row, QPoint())
                                self.assertGreaterEqual(control_origin.x(), 0)
                                self.assertGreaterEqual(control_origin.y(), 0)
                                self.assertLessEqual(control_origin.x() + control.width(), row.width())
                                self.assertLessEqual(control_origin.y() + control.height(), row.height())
                            else:
                                right = row.control.mapTo(row, QPoint()).x() + row.control.width()
                                self.assertAlmostEqual(right, row.width(), delta=1)
                            rows += 1
        self.assertGreater(scopes, 25)
        self.assertGreater(rows, 40)

    def check_grouped_scopes(self, visible, page, width, dark):
        # Grouped sections (8061b798c) carry the scope in the section heading: a chip on the title
        # line, or, for a sentence, fine print under it (19f280f4c). Either stays inside the section.
        from grouped_settings import SectionPanel
        count = 0
        for panel in (view for view in visible if isinstance(view, SectionPanel)):
            if not panel.scope.text():
                continue
            with self.subTest(page=page, section=panel.title.text(), width=width, dark=dark):
                scope = panel.scope
                self.assertTrue(scope.isVisibleTo(panel))
                left = scope.mapTo(panel, QPoint()).x()
                self.assertGreaterEqual(left, 0)
                self.assertLessEqual(left + scope.width(), panel.width())
                title_top = panel.title.mapTo(panel, QPoint()).y()
                title_bottom = title_top + panel.title.height()
                top = scope.mapTo(panel, QPoint()).y()
                if panel.scope_chip.isAncestorOf(scope):
                    self.assertTrue(panel.scope_chip.isVisibleTo(panel))
                    self.assertLess(top, title_bottom)
                    self.assertGreater(top + scope.height(), title_top)
                    self.assertGreaterEqual(scope.mapTo(panel, QPoint()).x(),
                                            panel.title.mapTo(panel, QPoint()).x() + panel.title.width())
                else:
                    self.assertFalse(panel.scope_chip.isVisibleTo(panel))
                    self.assertGreaterEqual(top, title_bottom)
                self.assertGreaterEqual(scope.height(), scope.heightForWidth(scope.width()))
                count += 1
        return count

    def check_grouped_rows(self, visible, page, width, dark):
        # Grouped values sit at the trailing edge, including the device controls in Audio More.
        from grouped_settings import OptionRow
        count = 0
        for row in (view for view in visible if isinstance(view, OptionRow) and view.control is not None):
            with self.subTest(page=page, label=row.title.text(), width=width, dark=dark):
                control = row.control
                self.assertIs(control.parentWidget(), row.header)
                if isinstance(control, QComboBox):
                    self.assertLessEqual(control.width(), row._control_room)
                right = control.mapTo(row.header, QPoint()).x() + control.width()
                self.assertAlmostEqual(right, row.header.width() - row.line.contentsMargins().right(), delta=1)
                origin = row.control.mapTo(row, QPoint())
                self.assertGreaterEqual(origin.x(), 0)
                self.assertGreaterEqual(origin.y(), 0)
                self.assertLessEqual(origin.x() + row.control.width(), row.width())
                self.assertLessEqual(origin.y() + row.control.height(), row.height())
                self.assertGreaterEqual(row.height(), row.minimumHeight())
                count += 1
        if page == "audio":
            choices = self.window.audio_page._choices.values()
            self.assertTrue(all(choice in visible for choice in choices))
            filled_edges = [choice.mapTo(self.window, QPoint()).x() + choice.width() for choice in choices]
            self.assertEqual(len(filled_edges), 3)
            self.assertLessEqual(max(filled_edges) - min(filled_edges), 1)
        return count


class PropertyRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.QtPortPages.setUpClass()
        cls.app = fixture.QtPortPages.app

    @classmethod
    def tearDownClass(cls):
        fixture.QtPortPages.doClassCleanups()

    def test_open_card_does_not_repeat_header_scope_in_its_body(self):
        module = widgets.Module("This PC")
        module.body.addWidget(widgets.ActionButton("First action"))
        module.body.addWidget(widgets.ActionButton("Second action"))
        capability = feature_ledger.Capability("settings", "Connection", module, lambda: "Ready",
                                               "This PC only.", "Set connection options.", "app", lambda: "")
        ledger = feature_ledger.CapabilityLedgerPage(None, [("Settings", [capability])], always_open=True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ledger.resize(720, 400)
        self.addCleanup(ledger.deleteLater)
        ledger.show()
        fixture.settle(self.app)
        self.assertTrue(module.eyebrow.isHidden())
        self.assertTrue(capability.controls.isVisibleTo(ledger))

    def test_help_stays_with_label_and_control_stays_right_after_reflow(self):
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        host.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        control = QSpinBox()
        control.setRange(0, 100)
        help_text = widgets.label("Sets the receiving limit on this computer.", "note", wrap=True)
        row = widgets.FormRow(widgets.label("Maximum received file size", "key"), control, (help_text,))
        layout.addWidget(row)
        layout.addStretch(1)
        self.addCleanup(host.deleteLater)
        host.show()
        for width in (720, 1100, 240, 720):
            host.resize(width, 300)
            fixture.settle(self.app)
            with self.subTest(width=width):
                self.assertGreaterEqual(row.height(), 44)
                self.assertEqual(help_text.mapTo(row, QPoint()).x(), row.heading.mapTo(row, QPoint()).x())
                self.assertEqual(control.mapTo(row, QPoint()).x() + control.width(), row.width())
                ink_height = row.heading.heightForWidth(row.heading.width())
                self.assertGreaterEqual(row.heading.height(), ink_height)
                raster = row.grab().toImage()
                self.assertEqual(raster.pixelColor(0, raster.height() - 1).name(),
                                 fixture.theme.colour("rule").lower())
        changed = []
        control.valueChanged.connect(changed.append)
        control.stepUp()
        self.assertEqual(changed, [1])


if __name__ == "__main__":
    unittest.main()
