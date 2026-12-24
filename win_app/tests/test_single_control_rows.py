"""Shared row invariants using real offscreen widgets without desktop input."""

import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

import feature_ledger
import theme
import widgets
from core.tests import waiting


class SingleControlRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def make(self, controls, state=lambda: "Off", toggle=None, always_open=False):
        capability = feature_ledger.Capability("future", "Future setting", controls, state,
                                               "This computer", "Set the future setting.", "app", state, toggle=toggle)
        ledger = feature_ledger.CapabilityLedgerPage(None, [("Future", [capability])],
                                                     always_open=always_open)
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ledger.resize(800, 500)
        ledger.show()
        self.addCleanup(ledger.deleteLater)
        self.settle()
        return ledger, ledger._records[0][0]

    def test_future_single_control_never_opens_and_keeps_its_handler(self):
        control = widgets.Switch("Future setting")
        calls = []
        control.toggled.connect(calls.append)
        ledger, item = self.make(control)
        ledger.select("future")
        ledger._open_item(item, 0)
        self.settle()
        self.assertFalse(item.isExpanded())
        self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
        header = ledger.register.itemWidget(item, 0)
        self.assertTrue(header.isAncestorOf(control))
        self.assertEqual(control.text(), "")
        self.assertEqual(control.accessibleName(), "Future setting")
        control.setChecked(True)
        self.assertEqual(calls, [True])

    def test_one_two_one_controls_reclassifies_without_losing_the_widgets(self):
        for always_open in (False, True):
            with self.subTest(always_open=always_open):
                root = QWidget()
                layout = QVBoxLayout(root)
                first, second = QPushButton("First choice"), QPushButton("Second choice")
                layout.addWidget(first)
                layout.addWidget(second)
                second.hide()
                ledger, item = self.make(root, always_open=always_open)
                self.assertEqual(ledger.row_controls(item), [first])
                self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
                self.assertEqual(ledger._inline_controls[item][3], 0)
                second.show()
                self.settle()
                self.assertCountEqual(ledger.row_controls(item), [first, second])
                self.assertNotIn(item, ledger._inline_controls)
                self.assertIs(layout.itemAt(0).widget(), first,
                              ([(layout.itemAt(i).widget().text()) for i in range(layout.count())],
                               first.parentWidget(), root))
                self.assertIsNotNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
                ledger.select("future")
                self.settle()
                self.assertTrue(item.isExpanded())
                second.hide()
                self.settle()
                self.assertEqual(ledger.row_controls(item), [first])
                self.assertFalse(item.isExpanded())
                self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
                self.assertTrue(ledger.register.itemWidget(item, 0).isAncestorOf(first))

    def test_a_segmented_choice_is_one_control_and_has_no_duplicate_value_pill(self):
        choice = widgets.Choice((("one", "One"), ("two", "Two")), 2, "one")
        ledger, item = self.make(choice.view, lambda: "One")
        self.assertEqual(ledger.row_controls(item), [choice.view])
        self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
        self.assertIsNone(ledger.register.itemWidget(item, 0).value)

    def test_active_transfer_cancel_restores_its_nested_action_slot_when_paused(self):
        from files_view import TransferRow

        class Service:
            def __init__(self):
                self.cancelled = []

            def cancel(self, ident):
                self.cancelled.append(ident)

        service = Service()
        row = TransferRow(service)
        transfer = {'id': 'synthetic-transfer', 'direction': 'send', 'state': 'transferring',
                    'name': 'Synthetic file', 'total': 100, 'done': 25}
        row.refresh(transfer)
        original_index = row.actions.indexOf(row.cancel)
        self.assertEqual(original_index, 1)
        controls = widgets.Module('Transfers')
        controls.body.addWidget(row)
        state = lambda: 'Active'
        capability = feature_ledger.Capability(
            'file-activity', 'Transfer activity', controls, state, 'This computer',
            'Current transfers.', 'transfer', state)
        # Do not create an itemAt wrapper for Cancel before the actual inline transfer.
        ledger = feature_ledger.CapabilityLedgerPage(None, [('Transfers', [capability])])
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(ledger.deleteLater)
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ledger.resize(800, 500)
        ledger.show()
        self.settle()
        item = ledger._records[0][0]
        self.assertEqual(ledger.row_controls(item), [row.cancel])
        slot = ledger._inline_controls[item]
        self.assertIs(slot[1], row)
        self.assertIs(slot[2], row.actions)
        self.assertEqual(slot[3], original_index)

        row.refresh(dict(transfer, state='paused'))
        ledger.refresh_states()
        ledger.select('file-activity')
        self.settle()
        self.assertNotIn(item, ledger._inline_controls)
        self.assertIs(row.cancel.parentWidget(), row)
        self.assertEqual(row.actions.indexOf(row.cancel), original_index)
        for index, button in enumerate((row.accept, row.cancel, row.resume, row.reveal, row.copy)):
            self.assertIs(row.actions.itemAt(index).widget(), button)
        self.assertTrue(row.cancel.isVisibleTo(ledger))
        self.assertTrue(row.resume.isVisibleTo(ledger))
        QTest.mouseClick(row.cancel, Qt.MouseButton.LeftButton)
        self.assertEqual(service.cancelled, ['synthetic-transfer'])

    def test_slider_shows_one_current_value_beside_its_actual_control(self):
        slider = widgets.Ruler("Amount", 100)
        slider.setValue(40)
        ledger, item = self.make(slider, lambda: f"{slider.value()}%")
        header = ledger.register.itemWidget(item, 0)
        self.assertEqual(header.value.text(), "40%")
        slider.setValue(60)
        self.settle()
        self.assertEqual(header.value.text(), "60%")
        self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))

    def test_nested_disclosure_inlines_one_control_then_restores_multiple(self):
        from feature_details import details

        view, body = details("Nested options")
        first, second = QPushButton("One"), QPushButton("Two")
        body.addWidget(first)
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        view.show()
        self.addCleanup(view.deleteLater)
        self.settle()
        self.assertTrue(view.toggle.isHidden())
        self.assertFalse(view.content.isHidden())
        body.addWidget(second)
        self.settle()
        self.assertFalse(view.toggle.isHidden())
        self.assertTrue(view.content.isHidden())
        view.toggle.setChecked(True)
        self.settle()
        self.assertFalse(view.content.isHidden())
        second.hide()
        self.settle()
        self.assertTrue(view.toggle.isHidden())
        self.assertFalse(view.content.isHidden())

    def test_empty_nested_disclosure_stays_closed_and_recovers_when_content_returns(self):
        from feature_details import details

        view, body = details("Optional controls")
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        view.show()
        self.addCleanup(view.deleteLater)
        self.settle()
        self.assertTrue(view.toggle.isHidden())
        self.assertTrue(view.content.isHidden())
        explanation = QLabel("The setting is unavailable on this computer.")
        body.addWidget(explanation)
        self.settle()
        self.assertFalse(view.toggle.isHidden())
        view.toggle.click()
        self.settle()
        self.assertTrue(explanation.isVisibleTo(view))
        explanation.hide()
        self.settle()
        self.assertTrue(view.toggle.isHidden())
        self.assertTrue(view.content.isHidden())
        explanation.show()
        self.settle()
        self.assertFalse(view.toggle.isHidden())
        self.assertTrue(explanation.isVisibleTo(view))

    def test_nested_disclosure_finishes_after_rapid_real_clicks(self):
        from feature_details import details

        view, body = details("Optional controls")
        for title in ("First", "Second"):
            body.addWidget(QPushButton(title))
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        view.show()
        self.addCleanup(view.deleteLater)
        self.settle()
        for _ in range(121):
            QTest.mouseClick(view.toggle, Qt.MouseButton.LeftButton)
            self.app.processEvents()
        self.settle()
        self.assertTrue(view.toggle.isChecked())
        self.assertFalse(view.content.isHidden())
        QTest.mouseClick(view.toggle, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertFalse(view.toggle.isChecked())
        self.assertTrue(view.content.isHidden())

    def test_nested_help_moves_with_its_content_and_zero_control_information_stays_accessible(self):
        from feature_details import details

        view, body = details("Read the explanation")
        body.addWidget(QLabel("The explanation must stay with its button."))
        ledger, item = self.make(view)
        self.assertEqual(ledger.row_controls(item), [view])
        self.assertTrue(ledger.register.itemWidget(item, 0).isAncestorOf(view))
        view.toggle.setChecked(True)
        self.settle()
        self.assertFalse(view.content.isHidden())
        self.assertFalse(item.isExpanded())
        information = QWidget()
        QVBoxLayout(information).addWidget(QLabel("Informational status"))
        other, other_item = self.make(information)
        other.select("future")
        self.settle()
        self.assertTrue(other_item.isExpanded())
        self.assertEqual(other.row_controls(other_item), [])

    def test_closed_help_reclaims_height_with_grouped_disclosure(self):
        from feature_details import details
        import motion
        import time

        root = QWidget()
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(root)
        view, body = details("Read the explanation before changing how this setting works on this computer")
        body.addWidget(widgets.label("A complete explanation that wraps onto several lines. " * 8, "note", wrap=True))
        layout.addWidget(view)
        layout.addStretch(1)
        self.assertIs(view.toggle, view.grouped_row.button)
        self.assertIs(view.grouped_row.well.rows[0].content_only, view.content)

        def settle_disclosure():
            deadline = time.monotonic() + waiting.HANG_SECONDS
            while motion.running(view.grouped_row.well, 'shown') and time.monotonic() < deadline:
                QTest.qWait(1)
            self.assertFalse(motion.running(view.grouped_row.well, 'shown'))
            self.settle()

        # Give the standalone host the same width constraint as a settings column.
        root.setFixedWidth(400)
        root.resize(400, 600)
        root.show()
        self.addCleanup(root.deleteLater)
        # 9fe18cabc wraps the caption only when it cannot fit beside the chevron.
        for width, wraps in ((400, True), (640, False), (400, True)):
            root.setFixedWidth(width)
            view.toggle.setChecked(True)
            self.assertTrue(view.grouped_row.is_open)
            settle_disclosure()
            widgets.fit_height_for_width(root)
            expanded = view.minimumHeight()
            view.toggle.setChecked(False)
            self.assertFalse(view.grouped_row.is_open)
            settle_disclosure()
            self.assertTrue(view.content.isHidden())
            self.assertTrue(view.toggle.isVisibleTo(view))
            title = view.grouped_row.title
            self.assertEqual(title.wordWrap(), wraps, (width, view.width(), title.size(), title.text()))
            self.assertLess(title.geometry().right(), view.toggle.geometry().left())
            if wraps:
                self.assertGreaterEqual(title.height(), title.heightForWidth(title.width()))
            else:
                self.assertGreaterEqual(title.width(), title.fontMetrics().horizontalAdvance(title.text()))
            self.assertFalse(view.grouped_row.well.isVisibleTo(view))
            widgets.fit_height_for_width(root)
            self.settle()
            self.assertLess(view.height(), expanded)
            self.assertEqual(view.minimumHeight(), view.grouped_row.minimumHeight())

    def test_inline_row_preserves_live_explanation_without_repeating_state(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        for text in ("Future setting", "Set the future setting.", "Off"):
            layout.addWidget(QLabel(text))
        note = QLabel("Permission is needed on both computers.")
        layout.addWidget(note)
        layout.addWidget(widgets.label("Old heading", "eyebrow"))
        layout.addWidget(widgets.label("36 pt", "key"))
        layout.addWidget(widgets.Switch("Future setting"))
        ledger, item = self.make(root)
        header = ledger.register.itemWidget(item, 0)
        labels = [label.text() for label in header.findChildren(QLabel)]
        self.assertEqual(labels.count("Future setting"), 1)
        self.assertNotIn("Off", labels)
        self.assertIn(note.text(), labels)
        self.assertNotIn("Old heading", labels)
        self.assertNotIn("36 pt", labels)
        note.setText("The paired computer must enable this too.")
        ledger.refresh_states()
        self.assertIn(note.text(), [label.text() for label in header.findChildren(QLabel)])

    def test_later_added_control_is_watched_when_it_hides_again(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        first = QPushButton("First")
        layout.addWidget(first)
        ledger, item = self.make(root)
        second = QPushButton("Later")
        layout.addWidget(second)
        second.show()
        self.settle()
        self.assertIsNotNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
        second.hide()
        self.settle()
        self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
        self.assertEqual(ledger.row_controls(item), [first])

    def test_hiding_the_inline_control_does_not_resurrect_it(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.addWidget(QLabel("Nothing applies in this state."))
        control = QPushButton("Sometimes available")
        layout.addWidget(control)
        ledger, item = self.make(root)
        control.hide()
        self.settle()
        self.assertTrue(control.isHidden())
        self.assertEqual(ledger.row_controls(item), [])

    def test_original_parent_visibility_still_controls_an_inline_setting(self):
        root, group = QWidget(), QWidget()
        QVBoxLayout(root).addWidget(group)
        layout = QVBoxLayout(group)
        control = QPushButton("Conditional setting")
        layout.addWidget(control)
        ledger, item = self.make(root)
        group.hide()
        self.settle()
        self.assertEqual(ledger.row_controls(item), [])
        self.assertNotIn(item, ledger._inline_controls)
        group.show()
        self.settle()
        self.assertEqual(ledger.row_controls(item), [control])
        self.assertIn(item, ledger._inline_controls)

    def test_direct_inline_control_returns_when_available_again(self):
        control = widgets.Switch("Conditional setting")
        ledger, item = self.make(control)
        feature_ledger.set_available(control, False)
        self.settle()
        self.assertTrue(item.isHidden())
        feature_ledger.set_available(control, True)
        self.settle()
        self.assertFalse(item.isHidden())
        self.assertFalse(control.isHidden())
        self.assertTrue(ledger.register.itemWidget(item, 0).isAncestorOf(control))
        self.assertFalse(item.isExpanded())

    def test_rebuilding_the_original_layout_retires_the_previous_inline_control(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        old = QPushButton("Old setting")
        layout.addWidget(old)
        ledger, item = self.make(root)
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        replacement = QPushButton("Replacement setting")
        layout.addWidget(replacement)
        replacement.show()
        self.settle()
        self.assertEqual(ledger.row_controls(item), [replacement])
        self.assertIs(ledger.register.itemWidget(item, 0).control, replacement)
        self.assertFalse(item.isExpanded())

    def test_inline_slider_keeps_its_adjustment_length_and_shrinks_with_the_row(self):
        slider = widgets.Ruler("Amount", 100)
        ledger, item = self.make(slider)
        header = ledger.register.itemWidget(item, 0)
        self.assertGreaterEqual(slider.width(), 160)
        height = header.row_height(180)
        header.setFixedWidth(180)
        header.resize(180, height)
        header.layout().activate()
        self.assertLessEqual(slider.minimumWidth(), 132)
        self.assertLessEqual(slider.width(), 132)

    def test_synchronous_one_control_swap_mounts_the_visible_replacement(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        first, replacement = QPushButton("First"), QPushButton("Replacement")
        layout.addWidget(first)
        layout.addWidget(replacement)
        replacement.hide()
        ledger, item = self.make(root)
        first.hide()
        replacement.show()
        self.settle()
        header = ledger.register.itemWidget(item, 0)
        self.assertIs(header.control, replacement)
        self.assertTrue(header.isAncestorOf(replacement))
        self.assertTrue(replacement.isVisibleTo(header))
        self.assertTrue(first.isHidden())

    def test_named_action_recovers_its_natural_width_after_narrow_resize(self):
        action = widgets.ElidingActionButton("Send to the other workstation")
        ledger, item = self.make(action)
        header = ledger.register.itemWidget(item, 0)
        natural = action.sizeHint().width()
        for width in (200, 900, 200, 900):
            height = header.row_height(width)
            header.resize(width, height)
            header.layout().activate()
        self.assertEqual(action.sizeHint().width(), natural)
        self.assertEqual(action.width(), natural)
        self.assertFalse(item.isExpanded())

    def test_header_switch_keeps_one_body_control_inline_then_two_expandable(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        toggle = widgets.Switch("Future setting")
        first, second = QPushButton("First control"), QPushButton("Second control")
        for control in (toggle, first, second):
            layout.addWidget(control)
        second.hide()
        ledger, item = self.make(root, toggle=toggle)
        header = ledger.register.itemWidget(item, 0)
        self.assertTrue(header.isAncestorOf(toggle))
        self.assertTrue(header.isAncestorOf(first))
        self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
        calls = []
        toggle.toggled.connect(calls.append)
        toggle.setChecked(True)
        self.assertEqual(calls, [True])
        second.show()
        self.settle()
        self.assertIs(toggle.parentWidget(), ledger.register.viewport())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        import shiboken6
        self.assertTrue(shiboken6.isValid(toggle))
        toggle.setChecked(False)
        self.assertEqual(calls, [True, False])
        ledger.select("future")
        self.settle()
        self.assertTrue(item.isExpanded())
        self.assertTrue(first.isVisibleTo(root))
        self.assertTrue(second.isVisibleTo(root))
        self.assertEqual(toggle.text(), "")
        second.hide()
        self.settle()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertTrue(shiboken6.isValid(toggle))
        toggle.setChecked(True)
        self.assertEqual(calls, [True, False, True])
        self.assertFalse(item.isExpanded())
        self.assertTrue(ledger.register.itemWidget(item, 0).isAncestorOf(toggle))

    def test_filtered_header_switch_does_not_repeat_show_events(self):
        class Counter(QObject):
            shows = 0

            def eventFilter(self, watched, event):
                if event.type() in (QEvent.Type.Show, QEvent.Type.ShowToParent):
                    self.shows += 1
                return False

        root = QWidget()
        layout = QVBoxLayout(root)
        toggle = widgets.Switch("Future setting")
        for control in (toggle, QPushButton("One"), QPushButton("Two")):
            layout.addWidget(control)
        ledger, item = self.make(root, toggle=toggle)
        counter = Counter()
        toggle.installEventFilter(counter)
        ledger.set_visible_keys(set())
        self.settle()
        shows = counter.shows
        self.settle()
        self.assertEqual(counter.shows, shows)
        self.assertTrue(toggle.isHidden())
        ledger.set_visible_keys(None)
        self.settle()
        self.assertFalse(toggle.isHidden())
        self.assertIs(toggle.parentWidget(), ledger.register.viewport())
        self.assertEqual(toggle.text(), "")


if __name__ == "__main__":
    unittest.main()
