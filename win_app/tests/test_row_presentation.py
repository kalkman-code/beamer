"""Fast native page presentation checks without services or desktop input."""

import os
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT / "win_app/tests"), str(ROOT)]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QRect, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication, QComboBox, QFrame
from PySide6.QtTest import QTest

from core.row_descriptions import SETTINGS_ROW_HEIGHT, STATE_PILL_SIZE, description_for
import feature_ledger
import theme
import widgets
from phone_features_fixture import phone_features
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


class RowPresentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.checks = ExitStack()
        cls.addClassCleanup(cls.checks.close)
        cls.checks.enter_context(phone_features())
        cls.checks.enter_context(patch.object(theme, "watch_system"))
        if sys.platform == "win32":
            import file_drag_win
            cls.checks.enter_context(patch.object(file_drag_win.NativeFileDrag, "_start_helper", lambda self: None))
            cls.checks.enter_context(patch.object(file_drag_win.NativeFileDrag, "tick", lambda self: None))
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))
        cls.folder = cls.checks.enter_context(tempfile.TemporaryDirectory(prefix="beamer-row-presentation-"))
        cls.window = SyntheticWindow(write_synthetic_settings(Path(cls.folder)))
        cls.window.full_screen_timer.stop()
        cls.window.refresh_timer.stop()
        cls.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        cls.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        cls.window.resize(1100, 900)
        cls.window.show()
        cls.settle()

    @classmethod
    def tearDownClass(cls):
        cls.window.design_picker.hide()
        cls.window.close()
        cls.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        cls.app.processEvents()

    @classmethod
    def settle(cls):
        for _ in range(5):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            cls.app.processEvents()

    def folding_input_sources(self):
        capabilities = []
        toggle = widgets.Switch(self.window.independent_sources_switch.text())
        for key in ("input-mode", "input-sources"):
            source = next(capability for _item, capability in self.window.features_page._records
                          if capability.key == key)
            root = widgets.Module(source.title)
            if key == "input-sources":
                root.body.addWidget(toggle)
            for _ in range(2):
                choice = QComboBox()
                choice.addItems(("Automatic", "This computer"))
                root.body.addWidget(choice)
            capabilities.append(replace(source, controls=root,
                                        toggle=toggle if key == "input-sources" else None))
        ledger = feature_ledger.CapabilityLedgerPage(None, [("Input", capabilities)])
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ledger.resize(1100, 900)
        ledger.show()
        self.addCleanup(ledger.deleteLater)
        self.addCleanup(ledger.close)
        self.settle()
        item, capability = next(record for record in ledger._records if record[1].key == "input-sources")
        return ledger, item, capability, capabilities[0], toggle

    def test_all_authored_page_descriptions_are_short_and_british(self):
        for page, ledger in self.window._page_ledgers.items():
            for item, capability in ledger._records:
                with self.subTest(page=page, key=capability.key):
                    if capability.key == "audio":
                        self.assertEqual(capability.description, capability.outcome)
                        continue
                    self.assertLessEqual(len(capability.description.split()), 6, capability.description)
                    self.assertNotRegex(capability.description.lower(), r"\b(?:color|colors|behavior|recognized|center|organize)\b")
                    # Grouped pages have no register item, so the record root is a
                    # mounted widget and the row shows its own title, not the ledger description.
                    if item is not None and hasattr(ledger, "register"):
                        self.assertIn(capability.description,
                                      item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))
        original = "Retain all of this unknown future setting's instructions."
        self.assertEqual(description_for("unknown-future-setting", original), original)

    def test_state_values_fit_the_canonical_pill_and_share_the_trailing_edge(self):
        texts = ("On", "A value", "A longer selected value")
        metrics = QFontMetrics(theme.font(theme.TYPE["note"], 500))
        capability = next(capability for _item, capability in self.window.features_page._records
                          if capability.toggle is None)
        for width in (480, 800):
            text_height = (QFontMetrics(theme.font(theme.TYPE["body"], 600)).height()
                           + QFontMetrics(theme.font(theme.TYPE["note"], 400)).height()
                           + feature_ledger.NARROW_TEXT_GAP)
            height = max(SETTINGS_ROW_HEIGHT, 16 + text_height + STATE_PILL_SIZE[1] + 16)
            row = QRect(0, 0, width, height)
            chips = [feature_ledger._DisclosureDelegate.chip_rect(row, text) for text in texts]
            self.assertEqual(len({chip.right() for chip in chips}), 1)
            self.assertEqual({chip.width() for chip in chips}, {STATE_PILL_SIZE[0]})
            self.assertEqual({chip.height() for chip in chips}, {STATE_PILL_SIZE[1]})
            reading = feature_ledger._DisclosureDelegate.reading_rect(row, capability)
            for chip, text in zip(chips, texts):
                self.assertGreaterEqual(chip.left(), row.left())
                self.assertGreaterEqual(chip.top(), row.top())
                self.assertLessEqual(chip.right(), row.right())
                self.assertLessEqual(chip.bottom(), row.bottom())
                self.assertLessEqual(metrics.horizontalAdvance(text), chip.width() - 20)
                self.assertLessEqual(metrics.height(), chip.height() - 10)
                self.assertFalse(chip.intersects(reading))
        grouped_values = 0
        for ledger in self.window._capability_ledgers:
            if not hasattr(ledger, "register"):
        # Grouped pages put each value bare in its row's header.
                grouped_values += self.assert_grouped_values_fit_their_pills(ledger)
                continue
            for item, capability in ledger._records:
                inline = ledger._inline_controls.get(item)
                if inline is None:
                    continue
                control = inline[0].control
                if isinstance(control, (QComboBox, widgets._SegmentedView)):
                    with self.subTest(key=capability.key):
                        inline[0].row_height(800)
                        self.assertLessEqual(control.maximumWidth(), 800 - 48)
                        if widgets.balanced_setting_row(inline[0]) and not inline[0].compact_appearance:
                            self.assertIsInstance(inline[0].control_well, widgets.SettingValuePill)
                            self.assertEqual(inline[0].control_well.property("vernier"), "plain")
                            if inline[0].control_well.summary is not None:
                                self.assertEqual(inline[0].control_well.size().toTuple(), STATE_PILL_SIZE)
                                self.assertTrue(inline[0].control_well.details.isAncestorOf(control))
                            else:
                                self.assertTrue(inline[0].control_well.isAncestorOf(control))
                            self.assertTrue(inline[0].isAncestorOf(control))
                        else:
                            self.assertEqual(inline[0].control_well.property("vernier"), "plain")
        if not all(hasattr(ledger, "register") for ledger in self.window._capability_ledgers):
            self.assertTrue(grouped_values)

    def assert_grouped_values_fit_their_pills(self, ledger):
        from grouped_settings import OptionRow
        checked = 0
        for row in ledger.findChildren(OptionRow):
            control = row.control
            if not isinstance(control, (QComboBox, widgets._SegmentedView)):
                continue
            with self.subTest(page=type(ledger).__name__, row=row.title.text()):
                self.assertLessEqual(control.maximumWidth(), 800 - 48)
        # A single control sits bare at its row's
                # edge, not in the 264 x 48 pill; a menu keeps the pill's inner room as its ceiling.
                self.assertIs(control.parentWidget(), row.header)
                if isinstance(control, QComboBox):
                    self.assertLessEqual(control.maximumWidth(), row._control_room)
                checked += 1
        return checked

    def test_flat_rows_keep_their_switches_with_their_retained_controls(self):
        for width in (640, 1300):
            self.window.resize(width, 900)
            self.window._select_page("features")
            ledger = self.window._page_ledgers["features"]
            ledger.collapse_all()
            self.settle()
            self.assertTrue(ledger.always_open)
            if not hasattr(ledger, "register"):
                # The separate source switch lives inside Sharing's More row.
                ledger.select("input-sources")
                self.settle()
                toggles = 0
                for root, capability in ledger._records:
                    if root.isHidden() or capability.toggle is None:
                        continue
                    with self.subTest(width=width, key=capability.key):
                        self.assertTrue(root.isAncestorOf(capability.toggle))
                        self.assertTrue(capability.toggle.isVisibleTo(root))
                        toggles += 1
                self.assertTrue(toggles)
                design = self.window._page_ledgers["design"]
                for section in (design.preview, design.sharing, design.sections["appearance"]):
                    if not section.isHidden():
                        self.assertFalse(section.title.isHidden())
                continue
            self.assertEqual(ledger._header_toggles, {})
            for item, capability in ledger._records:
                if item.isHidden() or capability.toggle is None:
                    continue
                inline = ledger._inline_controls.get(item)
                owner = (inline[0] if inline is not None else
                         ledger.register.itemWidget(item.child(0), 0))
                self.assertTrue(owner.isAncestorOf(capability.toggle))
                self.assertTrue(capability.toggle.isVisibleTo(owner))
            for header, _records in self.window._page_ledgers["design"]._group_roots:
                self.assertFalse(header.isHidden())

    def test_master_switch_stays_aligned_after_a_preceding_animated_fold(self):
        ledger, item, capability, preceding, toggle = self.folding_input_sources()
        ledger.collapse_all()
        self.settle()
        self.assertFalse(ledger.always_open)
        self.assertIs(ledger._header_toggles[item][0], toggle)
        self.assertIs(toggle.parentWidget(), ledger.register.viewport())
        self.assertNotIsInstance(toggle.parentWidget(), QFrame)
        self.assertEqual(toggle.text(), "")
        self.assertLessEqual(toggle.width(), 44)
        self.assertTrue(item.data(0, Qt.ItemDataRole.UserRole + 5))
        self.assertEqual(ledger.register.viewport().findChildren(widgets.Switch), [toggle])
        self.assertNotIn(toggle, capability.controls.findChildren(widgets.Switch))

        def aligned():
            chip = feature_ledger._DisclosureDelegate.chip_rect(ledger.register.visualItemRect(item), "")
            self.assertAlmostEqual(toggle.geometry().top(), round(chip.center().y() - 15), delta=1)

        aligned()
        with patch.object(feature_ledger.motion, "should_animate", return_value=True):
            ledger.select(preceding.key)
            self.settle()
            self.assertTrue(ledger.register.isAnimated())
            QTest.qWait(350)
            self.settle()
            aligned()
            ledger.collapse_all()
            QTest.qWait(350)
            self.settle()
            aligned()
            ledger.select(capability.key)
            QTest.qWait(350)
            self.settle()
            self.assertTrue(item.isExpanded())
            self.assertEqual(len(capability.controls.findChildren(QComboBox)), 2)
            for control in capability.controls.findChildren(QComboBox):
                self.assertTrue(control.isVisibleTo(capability.controls))

    def test_real_input_sources_keeps_its_labelled_switch_and_selectors_in_the_open_body(self):
        self.window._select_page("features")
        ledger = self.window._page_ledgers["features"]
        item, capability = next(record for record in ledger._records if record[1].key == "input-sources")
        toggle = self.window.independent_sources_switch
        self.settle()
        self.assertTrue(ledger.always_open)
        if not hasattr(ledger, "register"):
            self.assert_grouped_input_sources(ledger, item, capability, toggle)
            return
        self.assertNotIn(item, ledger._header_toggles)
        self.assertIsInstance(toggle.parentWidget(), widgets.SettingValuePill)
        self.assertTrue(capability.controls.isAncestorOf(toggle.parentWidget()))
        self.assertEqual(toggle.parentWidget().property("vernier"), "plain")
        self.assertEqual(capability.controls.property("vernier"), "plain")
        header = ledger._flat_headers[item]
        self.assertIs(ledger.register.itemWidget(item, 0), header)
        self.assertEqual(header.findChildren(widgets.Switch), [])
        self.assertFalse(item.data(0, Qt.ItemDataRole.UserRole + 5))
        self.assertEqual(toggle.text(), "")
        self.assertEqual(toggle.property("setting_caption"), "Receive keyboard and mouse from separate computers")
        self.assertEqual(toggle.accessibleName(), "Receive keyboard and mouse from separate computers")
        self.assertEqual(capability.controls.findChildren(widgets.Switch), [toggle])
        self.assertEqual(widgets.Switch.TRACK.width(), 36)
        detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
        owner = ledger.register.itemWidget(detail, 0)
        self.assertEqual(owner.property("vernier"), "plain")
        before = toggle.mapTo(owner, toggle.rect().topLeft())
        for operation in (lambda: ledger.select("input-mode"),
                          lambda: ledger.select(capability.key), ledger.collapse_all):
            operation()
            self.settle()
            self.assertFalse(ledger.register.isAnimated())
            self.assertTrue(item.isExpanded())
            self.assertIs(capability.controls.parentWidget(), owner)
            self.assertTrue(toggle.isVisibleTo(capability.controls))
            self.assertEqual(toggle.mapTo(owner, toggle.rect().topLeft()), before)
            self.assertEqual(len(capability.controls.findChildren(QComboBox)), 2)
            for control in capability.controls.findChildren(QComboBox):
                self.assertTrue(control.isVisibleTo(capability.controls))

    def assert_grouped_input_sources(self, ledger, row, capability, toggle):
        from unittest import mock
        import motion
        from grouped_settings import DisclosureRow, OptionRow
        with mock.patch.object(motion, "reduced", return_value=True):
            ledger.collapse_all()
        self.settle()
        self.assertIsInstance(row, DisclosureRow)
        self.assertIs(capability.controls, row)
        self.assertFalse(toggle.isVisibleTo(ledger))
        with mock.patch.object(motion, "reduced", return_value=True):
            ledger.select(capability.key)
        self.settle()
        self.assertTrue(toggle.isVisibleTo(ledger))
        row = next(child for child in row.well.findChildren(OptionRow) if child.control is toggle)
        self.assertIs(row.control, toggle)
        self.assertIs(toggle.parentWidget(), row.header)
        self.assertTrue(row.header.isAncestorOf(toggle))
        self.assertEqual(row.title.text(), "Receive keyboard and mouse from separate computers")
        self.assertEqual(toggle.text(), "")
        self.assertEqual(toggle.accessibleName(), "Receive keyboard and mouse from separate computers")
        self.assertEqual(row.findChildren(widgets.Switch), [toggle])
        self.assertEqual(widgets.Switch.TRACK.width(), 36)
        before = toggle.mapTo(row, toggle.rect().topLeft())
        for operation in (lambda: ledger.select("input-mode"),
                          lambda: ledger.select(capability.key), ledger.collapse_all):
            operation()
            self.settle()
            self.assertIs(toggle.parentWidget(), row.header)
            self.assertTrue(toggle.isVisibleTo(row))
            self.assertEqual(toggle.mapTo(row, toggle.rect().topLeft()), before)
            selectors = row.findChildren(QComboBox)
            self.assertEqual(len(selectors), 2)
            for control in selectors:
                self.assertFalse(row.header.isAncestorOf(control))
                self.assertTrue(control.isVisibleTo(row))

    def test_folding_input_sources_has_one_plain_header_switch_and_two_body_selectors(self):
        ledger, item, capability, _preceding, toggle = self.folding_input_sources()
        self.assertIs(ledger._header_toggles[item][0], toggle)
        self.assertIs(toggle.parentWidget(), ledger.register.viewport())
        self.assertNotIsInstance(toggle.parentWidget(), QFrame)
        self.assertEqual(toggle.text(), "")
        self.assertLessEqual(toggle.width(), 44)
        self.assertTrue(item.data(0, Qt.ItemDataRole.UserRole + 5))
        ledger.select(capability.key)
        self.settle()
        self.assertTrue(item.isExpanded())
        self.assertEqual(len(capability.controls.findChildren(QComboBox)), 2)
        self.assertNotIn(toggle, capability.controls.findChildren(widgets.Switch))
        for control in capability.controls.findChildren(QComboBox):
            self.assertTrue(control.isVisibleTo(capability.controls))
        output = os.environ.get("ONEROW_PRESENTATION_OUTPUT")
        if output:
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            for width in (640, 1100):
                self.window.resize(width, 900)
                ledger.collapse_all()
                self.settle()
                header = ledger.register.visualItemRect(item)
                ledger.register.grab(header).save(str(output / f"input-sources-{width}-header.png"))
                ledger.select(capability.key)
                self.settle()
                detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
                rect = ledger.register.visualItemRect(item).united(ledger.register.visualItemRect(detail))
                ledger.register.grab(rect).save(str(output / f"input-sources-{width}-controls.png"))


if __name__ == "__main__":
    unittest.main()
