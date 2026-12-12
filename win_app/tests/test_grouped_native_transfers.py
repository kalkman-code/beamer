"""Native layout items must be invalidated before retained widgets change layouts."""
import unittest

from PySide6.QtWidgets import QLayout
import shiboken6
import test_pages_win as fixture
import widgets
from grouped_settings import OptionRow


class NativeStageTransfers(unittest.TestCase):
    def test_grouped_stage_transfers_dispose_each_previous_layout_item(self):
        case = fixture.DesignStickyTests('test_short_design_page_scrolls_the_stage_with_its_controls')
        case.setUp()
        try:
            window = case.window
            window.resize(640, 1400)
            for _ in range(6):
                case.app.processEvents()
            stage = window.design_preview_stage
            page = window.stack.currentWidget()
            design = window._page_ledgers['design']
            self.assertTrue(design.preview.isAncestorOf(stage))

            def assert_mount():
                # 71bbb941c keeps the preview in the scroll document at every height.
                self.assertTrue(design.scroll.widget().isAncestorOf(stage))

            assert_mount()
            for height in (420, 1400):
                with self.subTest(height=height):
                    parent = stage.parentWidget()
                    retained_row = parent.parentWidget()
                    self.assertIsInstance(retained_row, OptionRow)
                    self.assertIs(retained_row.content_only, stage)
                    old_layout = parent.layout()
                    self.assertIsInstance(old_layout, QLayout)
                    index = old_layout.indexOf(stage)
                    self.assertGreaterEqual(index, 0)
                    old_item = old_layout.itemAt(index)
                    transferred = OptionRow(content=stage)
                    transferred.setParent(page)
                    transferred.hide()
                    self.assertEqual(old_layout.indexOf(stage), -1)
                    self.assertFalse(shiboken6.isValid(old_item), 'Transferred stage retained its previous native item')
                    self.assertIsNone(retained_row.content_only)
                    self.assertTrue(shiboken6.isValid(stage))
                    self.assertTrue(transferred.isAncestorOf(stage))
                    temporary_layout = stage.parentWidget().layout()
                    temporary_item = temporary_layout.itemAt(temporary_layout.indexOf(stage))
                    widgets.detach_widget(stage)
                    old_layout.insertWidget(index, stage)
                    stage.show()
                    self.assertEqual(temporary_layout.indexOf(stage), -1)
                    self.assertFalse(shiboken6.isValid(temporary_item), 'Restored stage retained its temporary native item')
                    self.assertIs(stage.parentWidget(), parent)
                    # Moving content retires its old row's observer. Restore that ownership
                    # when this test deliberately puts the same content back into the row.
                    retained_row.content_only = stage
                    stage.installEventFilter(retained_row)
                    retained_row.refresh_visibility()
                    self.assertTrue(retained_row.isVisibleTo(page))
                    transferred.deleteLater()
                    window.resize(640, height)
                    for _ in range(6):
                        case.app.processEvents()
                    self.assertTrue(shiboken6.isValid(stage))
                    self.assertIs(stage.parentWidget(), parent)
                    self.assertTrue(stage.isVisibleTo(page))
                    self.assertTrue(design.preview.isAncestorOf(stage))
                    assert_mount()
        finally:
            case.tearDown()
            case.doCleanups()
