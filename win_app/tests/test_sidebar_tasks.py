"""Live sidebar layout changes in a synthetic offscreen window."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import app_config
import pages_win
import test_idle_refresh as fixture
from core.settings_catalogue import sidebar_groups


class TaskSidebarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.IdleRefreshTest.setUpClass()

    def setUp(self):
        self.fixture = fixture.IdleRefreshTest('test_hidden_window_does_not_poll_or_refresh_widgets')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.window = self.fixture.window
        self.window._select_page("app")
        self.sidebar = self.window.sidebar
        self.switch = self.window.sidebar_task_switch
        self.settle()

    def settle(self):
        for _ in range(4):
            self.fixture.app.processEvents()

    def test_toggle_preserves_page_and_reorders_existing_rows_and_arrows(self):
        sidebar = self.sidebar
        buttons = sidebar._buttons.copy()
        self.assertEqual(tuple(buttons), pages_win.KEYS)
        self.assertTrue(self.switch.isVisible())
        self.assertFalse(self.switch.isChecked())
        QTest.mouseClick(self.switch, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertTrue(app_config.load_settings(self.fixture.path)["sidebar_by_task"])
        groups = sidebar_groups(pages_win.KEYS, True)
        order = tuple(key for _, keys in groups for key in keys)
        self.assertEqual(tuple(sidebar._buttons), order)
        self.assertEqual(buttons, sidebar._buttons)
        self.assertEqual(sorted(order, key=lambda key: buttons[key].y()), list(order))
        self.assertEqual(sidebar._selected, "app")
        choice = self.window.page_choice
        self.assertEqual(choice.currentData(), "app")
        self.assertEqual(tuple(choice.itemData(i) for i in range(choice.count())), order)
        self.assertEqual([h.text() for h in sidebar._task_headings], [title for title, _ in groups])
        wide_heights = []
        for width in (900, 710, 640, 900):
            self.window.resize(width, 550)
            self.settle()
            for heading in sidebar._task_headings:
                self.assertEqual(heading.isVisible(), not sidebar._rail)
                if heading.isVisible():
                    self.assertGreaterEqual(heading.height(), heading.heightForWidth(heading.width()))
            if width == 900:
                wide_heights.append([h.height() for h in sidebar._task_headings])
        self.assertEqual(*wide_heights)
        sidebar.navigate("app", -1)
        self.assertEqual(sidebar._selected, "design")
        self.window._select_page("app")
        QTest.mouseClick(self.switch, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertFalse(app_config.load_settings(self.fixture.path)["sidebar_by_task"])
        self.assertEqual(tuple(sidebar._buttons), pages_win.KEYS)
        self.assertFalse(sidebar._task_headings)
        self.assertEqual(choice.currentData(), "app")

    def test_restore_layout_does_not_write_or_navigate(self):
        from dataclasses import replace
        page = self.window.stack.currentWidget()
        with patch.object(app_config, "set_own") as write:
            self.window._reflect_config(replace(self.window._config, sidebar_by_task=True))
            self.assertTrue(self.switch.isChecked())
            self.assertEqual(self.sidebar.keys[0], "computers")
            self.assertIs(page, self.window.stack.currentWidget())
            write.assert_not_called()

    def test_failed_save_keeps_previous_layout(self):
        with patch.object(app_config, "set_own", side_effect=OSError), self.assertLogs(level="ERROR"):
            self.switch.click()
        self.assertFalse(self.switch.isChecked())
        self.assertEqual(tuple(self.sidebar._buttons), pages_win.KEYS)
        self.assertFalse(self.sidebar.by_task)
