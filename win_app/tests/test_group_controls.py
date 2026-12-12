"""Synthetic group consent controls; one offscreen module, with no build or install."""

import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from group_controls import GroupControls


class Runtime:
    def __init__(self):
        self.calls = []
        self.data = {"enabled": True, "groups": [{"id": "group", "name": "Synthetic group", "members": [
            {"id": "member", "name": "Synthetic member", "platform": "macos"},
            {"id": "target", "name": "Synthetic target", "platform": "windows"}], "pending_removals": 1}],
            "peers": [{"id": "member", "name": "Synthetic member", "available": True}],
            "pending": [{"id": "request-one", "group": "Synthetic group", "kind": "intro", "name": "Synthetic member",
                "detail": "Synthetic member may drive Synthetic target; reverse input is off."}]}

    def view(self):
        return copy.deepcopy(self.data)

    def call(self, method, *args, **kwargs):
        self.calls.append((method, args, kwargs))


class GroupControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.runtime = Runtime()
        self.control = GroupControls(self.runtime)
        self.addCleanup(self.control.deleteLater)
        self.control.group.setCurrentIndex(self.control.group.findData("group"))
        self.control.member.setCurrentIndex(self.control.member.findData("member"))
        self.control.target.setCurrentIndex(self.control.target.findData("target"))

    def test_removal_confirmation_remains_bound_to_named_member(self):
        self.control._remove()
        self.assertEqual([], self.runtime.calls)
        self.control.member.setCurrentIndex(self.control.member.findData("target"))
        self.assertIn("Synthetic member", self.control.confirm.text())
        self.control._confirm_remove()
        self.assertEqual(("remove", ("group", "member"), {}), self.runtime.calls[-1])

    def test_restore_button_sends_one_bound_restore_approval(self):
        QTest.mouseClick(self.control.restore, Qt.MouseButton.LeftButton)
        self.assertEqual([("restore_member", ("group", "member"), {})], self.runtime.calls)

    def test_restore_copy_wraps_without_horizontal_overflow_at_640(self):
        self.control.resize(640, 900)
        self.control.show()
        self.app.processEvents()
        self.assertTrue(self.control.restore_note.text().startswith('Pair again with one trusted computer.'))
        self.assertIn('Missing permission records stay off', self.control.restore_note.text())
        self.assertGreater(self.control.restore_note.height(), 0)
        self.assertLessEqual(self.control.restore_note.geometry().right(), self.control.width())
        self.assertLessEqual(self.control.restore.geometry().right(), self.control.width())
        self.control.hide()

    def test_footer_wraps_whole_actions_and_selectors_share_trailing_edge(self):
        for width in (360, 640, 1300, 640):
            self.control.resize(width, 900)
            self.control.show()
            self.app.processEvents()
            right = [choice.mapTo(self.control, choice.rect().topRight()).x()
                     for choice in (self.control.group, self.control.member, self.control.target)]
            self.assertEqual(len(set(right)), 1)
            for action in self.control.actions:
                self.assertGreaterEqual(action.x(), 0)
                self.assertLessEqual(action.geometry().right(), action.parentWidget().width())
                self.assertGreaterEqual(action.height(), action.heightForWidth(action.width()))
            rectangles = [action.geometry() for action in self.control.actions]
            self.assertFalse(any(left.intersects(right) for index, left in enumerate(rectangles)
                                 for right in rectangles[index + 1:]))
        self.control.name.setText("Synthetic group")
        self.control.create.click()
        self.assertEqual([("create_group", ("Synthetic group",), {})], self.runtime.calls)

    def test_selectors_keep_the_menu_cap_fit_their_placeholder_and_elide_long_names(self):
        # With the control grown to its longest item, a 48-character group name or an
        # unavailable member took the selector to 442-594 px, past the 320 px menu cap.
        import theme
        import widgets
        from core import i18n
        from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox
        self.addCleanup(i18n.install, i18n.SOURCE)
        theme.init_fonts()  # Measure with the faces the app draws in, as it loads them at start.
        self.runtime.data["groups"][0]["name"] = "G" * 48
        self.runtime.data["peers"].append({"id": "far", "name": "Workstation downstairs by the window",
                                           "available": False})
        for language in ("en", "de", "pt_BR"):
            i18n.install(language)
            control = GroupControls(self.runtime)
            self.addCleanup(control.deleteLater)
            control.setStyleSheet(theme.stylesheet())
            for width in (480, 1440):
                control.resize(width, 900)
                control.show()
                self.app.processEvents()
                for choice in (control.group, control.member, control.target):
                    with self.subTest(language=language, width=width, choice=choice.accessibleName()):
                        self.assertLessEqual(choice.width(), widgets.CHOICE_CAP)
                        choice.setCurrentIndex(0)
                        option = QStyleOptionComboBox()
                        choice.initStyleOption(option)
                        field = choice.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                                              QStyle.SubControl.SC_ComboBoxEditField, choice)
                        self.assertLessEqual(choice.fontMetrics().horizontalAdvance(choice.currentText()), field.width() - 2)
            longest = max(range(control.member.count()), key=lambda index: len(control.member.itemText(index)))
            control.member.setCurrentIndex(longest)
            self.app.processEvents()
            # Compare caption painting without accidentally comparing the new hover fill.
            QTest.mouseMove(control.member, QPoint(-20, -20))
            self.app.processEvents()
            painted = control.member.grab().toImage()
            caption = control.member.currentText()
            twin = QComboBox(control)
            twin.setFixedSize(control.member.size())
            option = QStyleOptionComboBox()
            control.member.initStyleOption(option)
            field = control.member.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                                          QStyle.SubControl.SC_ComboBoxEditField, control.member)
            twin.addItem(control.member.fontMetrics().elidedText(caption, Qt.TextElideMode.ElideRight, field.width() - 2))
            twin.show()
            self.app.processEvents()
            with self.subTest(language=language, caption=caption):
                self.assertGreater(control.member.fontMetrics().horizontalAdvance(caption), field.width())
                self.assertEqual(painted, twin.grab().toImage())
                self.assertEqual(control.member.toolTip(), caption)
            control.hide()

    def test_pending_approval_binds_exact_request_and_directions_are_explicit(self):
        button = self.control.pending.itemAt(1).widget()
        self.assertIsInstance(button, QPushButton)
        button.click()
        self.assertEqual(("approve", ("request-one",), {}), self.runtime.calls[-1])
        self.control.forward.setChecked(False)
        self.control.reverse.setChecked(True)
        self.control._introduce()
        self.assertEqual(("introduce", ("group", "member", "target"), {"forward": False, "reverse": True}),
                         self.runtime.calls[-1])

    def test_unavailable_peer_cannot_start_group_setup(self):
        self.runtime.data["peers"][0]["available"] = False
        self.control._offer()
        self.assertEqual([], self.runtime.calls)
        self.assertIn("unavailable", self.control.feedback.text())

    def test_join_action_passes_visible_directions_and_explains_its_scope(self):
        self.control.forward.setChecked(False)
        self.control.reverse.setChecked(True)
        QTest.mouseClick(self.control.actions[0], Qt.MouseButton.LeftButton)
        self.assertEqual([("join_group", ("group", "member"),
                           {"forward": False, "reverse": True})], self.runtime.calls)
        self.assertEqual(self.control.actions[0].text(), "Add member to group")
        self.assertIn("all group computers", self.control.join_note.text())
        self.assertIn("the chosen computer", self.control.join_note.text())

    def test_local_desktop_is_excluded_even_if_discovery_lists_it(self):
        self.runtime.data["self_id"] = "target"
        self.runtime.data["peers"].append(dict(id="target", name="Local desktop", available=True))
        self.control.refresh()
        self.assertEqual(self.control.member.findData("target"), -1)
        self.assertEqual(self.control.target.findData("target"), -1)

    def test_progress_actions_keep_queue_id_and_unavailable_note_recovers(self):
        self.runtime.data["pending"] = [dict(id="queue", kind="progress", detail="Target is offline")]
        self.control.refresh()
        self.control.pending.itemAt(1).widget().click()
        self.assertEqual(("retry", ("queue",), {}), self.runtime.calls[-1])
        self.control.pending.itemAt(2).widget().click()
        self.assertEqual(("reject", ("queue",), {}), self.runtime.calls[-1])
        self.runtime.data["enabled"] = False
        self.runtime.data["reason"] = "Protected storage unavailable"
        self.control.refresh()
        self.runtime.data["enabled"] = True
        self.control.refresh()
        self.assertTrue(self.control.note.text().startswith("Pair once, then join the group."))

    def test_unavailable_key_store_hides_all_grant_controls(self):
        self.runtime.data = {"enabled": False, "reason": "Synthetic protected storage unavailable"}
        self.control.refresh()
        self.assertTrue(self.control.form.isHidden())


if __name__ == "__main__":
    unittest.main()
