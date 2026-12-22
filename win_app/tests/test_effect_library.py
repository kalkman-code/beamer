"""The effect catalogue auditions independently of its saved choice."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from effect_library import EffectLibrary
import highlight_style


def _wait_until(condition, timeout_ms=2000):
    # The hover timer is 100 ms; a fixed wait just past it raced under suite load.
    waited = 0
    while not condition() and waited < timeout_ms:
        QTest.qWait(10)
        waited += 10


class EffectLibraryTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.saved, self.auditions = [], []
        self.choice = EffectLibrary(
            [("Family", [(str(i), f"Effect {i}", f"Description {i}") for i in range(23)]),
             ("Second family", [(str(i), f"Effect {i}", f"Description {i}") for i in range(23, 45)])],
            "0", on_change=lambda: self.saved.append(self.choice.value),
            on_audition=self.auditions.append)
        self.initial_expansions = [group.isExpanded() for group in self.choice._groups]
        for group in self.choice._groups:
            group.setExpanded(True)
        self.choice.view.resize(150, 350)
        self.choice.view.show()
        self.app.processEvents()

    def tearDown(self):
        self.choice.view.close()
        self.choice.view.deleteLater()
        self.app.processEvents()

    def test_family_state_fill_uses_the_shared_inner_padding(self):
        self.assertEqual(highlight_style.content_rect(QRectF(0, 0, 80, 30)), QRectF(8, 3, 64, 24))

    def test_category_buttons_show_the_ampersand_instead_of_taking_it_as_a_mnemonic(self):
        import re
        for width, label in ((150, "Light"), (1440, "Light && Optics")):
            with self.subTest(width=width):
                self.choice.category_bar.resize(width, self.choice.category_bar.height())
                self.choice._layout_category_buttons()
                for category, button in self.choice.category_buttons.items():
                    self.assertIsNone(re.search(r"(?<!&)&(?!&)", button.text()), category)
                button = self.choice.category_buttons["Light & Optics"]
                self.assertEqual(button.text(), label)
                self.assertEqual(button.accessibleName(), "Light & Optics")

    def test_search_filters_without_saving_or_losing_selection(self):
        self.choice.search.setText("Effect 44")
        # The catalogue shows whole family cards, so a match keeps its family.
        self.assertEqual(self.choice.visible_values(), [str(value) for value in range(23, 45)])
        self.assertEqual(self.choice.value, "0")
        self.assertEqual(self.saved, [])
        self.choice.search.clear()
        self.assertEqual(len(self.choice.visible_values()), 45)
        self.assertEqual(self.choice.value, "0")

    def test_keyboard_auditions_then_enter_commits_and_escape_restores(self):
        self.assertIs(self.choice.list.currentItem(), self.choice._items["0"])
        self.choice.list.setFocus()
        QTest.keyClick(self.choice.list, Qt.Key.Key_Down)
        self.assertEqual(self.auditions[-1], "1")
        self.assertEqual(self.choice.value, "0")
        QTest.keyClick(self.choice.list, Qt.Key.Key_Return)
        self.assertEqual(self.saved, ["1"])
        QTest.keyClick(self.choice.list, Qt.Key.Key_Down)
        QTest.keyClick(self.choice.list, Qt.Key.Key_Escape)
        self.assertIsNone(self.auditions[-1])
        self.assertEqual(self.choice.value, "1")

    def test_no_results_and_follow_lock_keep_browse_separate_from_saved_value(self):
        self.choice.search.setText("missing effect")
        self.assertEqual(self.choice.visible_values(), [])
        self.assertTrue(self.choice.empty.isVisible())
        self.choice.search.clear()
        self.choice.set_enabled(False)
        self.choice.list.setCurrentItem(self.choice._items["2"])
        QTest.keyClick(self.choice.list, Qt.Key.Key_Return)
        self.assertEqual(self.saved, [])
        self.assertEqual(self.choice.value, "0")
        self.assertTrue(self.choice.search.isEnabled())

    def test_catalogue_fits_complete_rows_without_an_inner_scrollbar(self):
        tree = self.choice.list
        self.assertEqual(tree.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assertEqual(tree.verticalScrollBar().maximum(), 0)
        last = tree.visualItemRect(self.choice._items["44"])
        self.assertLessEqual(last.bottom(), tree.viewport().rect().bottom())
        self.assertGreater(last.height(), 0)
        self.assertTrue(self.choice.search.accessibleName())
        self.assertTrue(self.choice.list.accessibleName())
        self.assertEqual(sum(self.choice.list.topLevelItem(index).childCount()
                             for index in range(self.choice.list.topLevelItemCount())), 45)

    def test_catalogue_wheel_always_passes_to_the_page(self):
        tree = self.choice.list
        bar = tree.verticalScrollBar()
        for value, delta in ((bar.minimum(), 120), (bar.maximum(), -120)):
            event = Mock()
            event.pixelDelta.return_value = QPoint()
            event.angleDelta.return_value = QPoint(0, delta)
            bar.setValue(value)
            tree.wheelEvent(event)
            event.ignore.assert_called_once()

    def test_only_the_saved_row_has_a_check_indicator(self):
        self.choice.set_value("3")
        self.assertEqual(self.choice._items["3"].checkState(0), Qt.CheckState.Checked)
        for key, item in self.choice._items.items():
            if key != "3":
                self.assertIsNone(item.data(0, Qt.ItemDataRole.CheckStateRole))

    def test_mouse_hover_restores_saved_preview_without_committing(self):
        self.auditions.clear()
        self.choice.list.itemEntered.emit(self.choice._items["4"], 0)
        _wait_until(lambda: bool(self.auditions))
        self.assertEqual(self.auditions[-1], "4")
        from PySide6.QtCore import QEvent
        self.app.sendEvent(self.choice.list.viewport(), QEvent(QEvent.Type.Leave))
        self.assertIsNone(self.auditions[-1])
        self.assertEqual(self.choice.value, "0")
        self.assertEqual(self.saved, [])

    def test_only_the_saved_family_starts_expanded(self):
        self.assertEqual(self.initial_expansions, [True, False])

    def test_collapsing_results_reclaims_catalogue_height(self):
        expanded_height = self.choice.list.height()
        for group in self.choice._groups:
            group.setExpanded(False)
        self.assertLess(self.choice.list.height(), expanded_height)

    def test_hover_is_coalesced_and_scrolling_cancels_the_pending_preview(self):
        self.auditions.clear()
        self.choice.list.itemEntered.emit(self.choice._items["4"], 0)
        self.choice.list.itemEntered.emit(self.choice._items["5"], 0)
        self.assertEqual(self.auditions, [])
        _wait_until(lambda: bool(self.auditions))
        self.assertEqual(self.auditions, ["5"])
        self.choice.list.itemEntered.emit(self.choice._items["6"], 0)
        self.choice.eventFilter(self.choice.list.viewport(), QEvent(QEvent.Type.Wheel))
        QTest.qWait(120)
        self.assertIsNone(self.auditions[-1])
        self.assertNotIn("6", self.auditions)
        self.assertEqual(self.saved, [])

    def test_unfocused_trackpad_wheel_belongs_to_the_page(self):
        from unittest import mock
        tree = self.choice.list
        event = Mock()
        event.pixelDelta.return_value = QPoint(0, -12)
        event.angleDelta.return_value = QPoint()
        with mock.patch.object(tree, "hasFocus", return_value=False):
            tree.wheelEvent(event)
        event.ignore.assert_called_once()

    def test_escape_and_reflection_cancel_pending_hover(self):
        for restore in (lambda: QTest.keyClick(self.choice.list, Qt.Key.Key_Escape),
                        lambda: self.choice.set_value("0")):
            self.auditions.clear()
            self.choice.list.itemEntered.emit(self.choice._items["4"], 0)
            restore()
            QTest.qWait(120)
            self.assertFalse(any(value is not None for value in self.auditions))
            self.assertEqual(self.choice.value, "0")

    def test_native_headers_and_children_keep_the_catalogue_order(self):
        tree = self.choice.list
        self.assertTrue(tree.isHeaderHidden())
        self.assertEqual(tree.topLevelItemCount(), 2)
        self.assertEqual([tree.topLevelItem(index).text(0) for index in range(2)],
                         ["Family", "Second family"])
        for index, expected in ((0, range(23)), (1, range(23, 45))):
            group = tree.topLevelItem(index)
            self.assertEqual([group.child(child).data(0, Qt.ItemDataRole.UserRole)
                              for child in range(group.childCount())], [str(value) for value in expected])

    def test_search_expands_matching_groups_and_restores_collapsed_state(self):
        first, second = (self.choice.list.topLevelItem(index) for index in range(2))
        first.setExpanded(False)
        second.setExpanded(True)
        self.choice.search.setText("Effect 4")
        self.assertTrue(first.isExpanded())
        self.assertTrue(second.isExpanded())
        self.assertEqual(self.choice.visible_values(), [str(value) for value in range(45)])
        self.choice.search.setText("Second family")
        self.assertTrue(first.isHidden())
        self.assertFalse(second.isHidden())
        self.assertEqual(self.choice.visible_values(), [str(value) for value in range(23, 45)])
        self.choice.search.setText("Description 17")
        self.assertFalse(first.isHidden())
        self.assertTrue(second.isHidden())
        self.assertEqual(self.choice.visible_values(), [str(value) for value in range(23)])
        self.choice.search.clear()
        self.assertFalse(first.isExpanded())
        self.assertTrue(second.isExpanded())
        self.assertFalse(first.isHidden())
        self.assertFalse(second.isHidden())
        self.assertEqual(self.saved, [])

    def test_group_keyboard_toggle_and_native_left_right_never_save_or_audition(self):
        tree = self.choice.list
        group = tree.topLevelItem(1)
        tree.setFocus()
        tree.setCurrentItem(group)
        self.auditions.clear()
        QTest.keyClick(tree, Qt.Key.Key_Return)
        self.assertFalse(group.isExpanded())
        QTest.keyClick(tree, Qt.Key.Key_Space)
        self.assertTrue(group.isExpanded())
        QTest.keyClick(tree, Qt.Key.Key_Left)
        self.assertFalse(group.isExpanded())
        QTest.keyClick(tree, Qt.Key.Key_Right)
        self.assertTrue(group.isExpanded())
        tree.itemEntered.emit(group, 0)
        self.assertIsNone(group.data(0, Qt.ItemDataRole.CheckStateRole))
        self.assertFalse(any(value is not None for value in self.auditions))
        self.assertEqual(self.saved, [])
        self.assertEqual(self.choice.value, "0")

    def test_keyboard_crosses_family_header_before_auditioning_and_selecting_child(self):
        tree = self.choice.list
        tree.setFocus()
        tree.setCurrentItem(self.choice._items["22"])
        QTest.keyClick(tree, Qt.Key.Key_Down)
        self.assertIs(tree.currentItem(), tree.topLevelItem(1))
        self.assertIsNone(self.auditions[-1])
        QTest.keyClick(tree, Qt.Key.Key_Down)
        self.assertEqual(self.auditions[-1], "23")
        self.assertEqual(self.saved, [])
        QTest.keyClick(tree, Qt.Key.Key_Return)
        self.assertEqual(self.saved, ["23"])
        QTest.keyClick(tree, Qt.Key.Key_Up)
        self.assertIs(tree.currentItem(), tree.topLevelItem(1))
        QTest.keyClick(tree, Qt.Key.Key_Up)
        self.assertIs(tree.currentItem(), self.choice._items["22"])

    def test_reflecting_a_saved_child_preserves_collapsed_parents(self):
        group = self.choice.list.topLevelItem(1)
        group.setExpanded(False)
        self.choice.set_value("44")
        self.app.processEvents()
        self.assertFalse(group.isExpanded())
        self.assertEqual(self.choice.value, "44")
        self.assertEqual(self.saved, [])

    def test_collapsed_current_child_cannot_audition_on_focus(self):
        from PySide6.QtCore import QEvent
        tree = self.choice.list
        group = tree.topLevelItem(1)
        group.setExpanded(False)
        self.choice.set_value("44")
        self.auditions.clear()
        self.app.sendEvent(tree, QEvent(QEvent.Type.FocusIn))
        self.assertFalse(any(value is not None for value in self.auditions))

    def test_collapsed_current_child_cannot_commit_with_enter_or_space(self):
        tree = self.choice.list
        tree.topLevelItem(1).setExpanded(False)
        self.choice.set_value("44")
        QTest.keyClick(tree, Qt.Key.Key_Return)
        QTest.keyClick(tree, Qt.Key.Key_Space)
        self.assertEqual(self.saved, [])
        self.assertEqual(self.choice.value, "44")

    def test_collapsing_an_auditioned_childs_group_restores_saved_preview(self):
        tree = self.choice.list
        tree.setCurrentItem(self.choice._items["23"])
        self.assertEqual(self.auditions[-1], "23")
        tree.topLevelItem(1).setExpanded(False)
        self.assertIsNone(self.auditions[-1])
        self.assertEqual(self.choice.value, "0")
        self.assertEqual(self.saved, [])

    def test_search_down_keeps_a_collapsed_family_closed_and_focuses_its_header(self):
        tree = self.choice.list
        group = tree.topLevelItem(0)
        group.setExpanded(False)
        self.choice.search.setFocus()
        self.auditions.clear()
        QTest.keyClick(self.choice.search, Qt.Key.Key_Down)
        self.assertIs(tree.currentItem(), group)
        self.assertFalse(group.isExpanded())
        self.assertFalse(any(value is not None for value in self.auditions))
        self.assertEqual(self.saved, [])

    def test_escape_in_embedded_gallery_restores_without_closing_settings_window(self):
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        class _DummyPreview(QWidget):
            def __init__(self, key):
                super().__init__()
                self.effect_id = key
                self.crossing_style = key
                self.switching = False
                self.playing_since = None
                self._image = None

            def set_effect(self, key, crossing_style, switching):
                self.effect_id, self.crossing_style, self.switching = key, crossing_style, switching

        host = QWidget()
        layout = QVBoxLayout(host)
        auditions = []
        gallery = EffectLibrary(
            [("Glow", [("glow", "Glow", "Soft edge")]), ("Beam", [("beam", "Beam", "Edge line")])],
            "glow",
            on_change=lambda: None,
            on_audition=auditions.append,
            preview_factory=_DummyPreview,
        )
        layout.addWidget(gallery.view)
        self.addCleanup(host.close)
        self.addCleanup(host.deleteLater)
        host.show()
        self.app.processEvents()
        button = gallery._family_buttons["Beam"]
        button.setFocus()
        self.app.processEvents()
        QTest.keyClick(button, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertTrue(host.isVisible())
        self.assertEqual(gallery.value, "glow")
        self.assertIsNone(auditions[-1])


if __name__ == "__main__":
    unittest.main()
