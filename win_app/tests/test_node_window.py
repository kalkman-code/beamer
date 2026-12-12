"""Local Node actions through native controls, without showing a window."""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QWindowStateChangeEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import platform_parts
from node_window import NodeWindow


class Session:
    def __init__(self):
        self.data = dict(role="node", parent_id="Synthetic parent", generation=3,
                         revision=9, paused=False, status="Parent offline", permissions=("Input allowed locally",),
                         displays=("Display 1", "Display 2"), restore_available=True)
        self.calls = []
        self.fail = False

    def view(self):
        return copy.deepcopy(self.data)

    def pause(self):
        if self.fail:
            raise OSError("Synthetic write failure")
        self.calls.append("pause")
        self.data["paused"] = True

    def resume(self):
        self.calls.append("resume")
        self.data["paused"] = False

    def emergency_release(self):
        self.calls.append("emergency_release")
        self.data["paused"] = True

    def leave(self, choice="keep"):
        self.calls.append(("leave", choice))
        self.data["role"] = "full"


class NodeWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.session = Session()
        self.shell = NodeWindow(self.session)

    def test_hidden_idle_budget_preserves_runtime_and_stops_ui_refresh(self):
        runtime = SimpleNamespace(refresh=Mock(), release=Mock())
        self.session.input_runtime = runtime
        self.session.view = Mock(wraps=self.session.view)
        tick = getattr(self.shell, 'refresh_tick', self.shell.refresh)
        for _ in range(480):
            tick()
        self.assertEqual(480, runtime.refresh.call_count)
        self.session.view.assert_not_called()
        self.session.data['paused'] = True
        self.shell.show()
        self.app.processEvents()
        # Wayland, and Windows' WM_PAINT, expose a new window after the event pass that shows it.
        if not QTest.qWaitForWindowExposed(self.shell):
            self.shell.hide()
            self.skipTest('no desktop exposes windows here (Windows session 0 over SSH)')
        self.assertIn('Resume', self.shell.pause_button.text())
        self.session.view.reset_mock()
        runtime.refresh.reset_mock()
        for _ in range(480):
            tick()
        self.assertEqual(480, self.session.view.call_count)
        self.assertEqual(480, runtime.refresh.call_count)
        self.shell.hide()

    def test_hidden_runtime_failure_still_releases_input(self):
        runtime = SimpleNamespace(refresh=Mock(side_effect=OSError('Synthetic loss')), release=Mock())
        self.session.input_runtime = runtime
        tick = getattr(self.shell, 'refresh_tick', self.shell.refresh)
        tick()
        runtime.release.assert_called_once()

    def test_minimised_idle_budget_and_restore_reconcile_local_status(self):
        self.shell.show()
        self.app.processEvents()
        if platform_parts.WAYLAND:
            # Wayland never reports minimised state to the client, so drive the state change the
            # window reacts to when a desktop that does report it minimises and restores Beamer.
            QTest.qWaitForWindowExposed(self.shell)
            with patch.object(self.shell, 'isMinimized', return_value=True):
                QApplication.sendEvent(self.shell, QWindowStateChangeEvent(Qt.WindowState.WindowNoState))
                self.session.view = Mock(wraps=self.session.view)
                self.session.data['paused'] = True
                self.shell.refresh_tick()
                self.session.view.assert_not_called()
            QApplication.sendEvent(self.shell, QWindowStateChangeEvent(Qt.WindowState.WindowMinimized))
        else:
            self.shell.showMinimized()
            self.app.processEvents()
            self.session.view = Mock(wraps=self.session.view)
            self.session.data['paused'] = True
            self.shell.refresh_tick()
            self.session.view.assert_not_called()
            self.shell.showNormal()
        self.app.processEvents()
        self.assertIn('Resume', self.shell.pause_button.text())
        self.shell.hide()

    def tearDown(self):
        self.assertFalse(self.shell.isVisible())
        self.shell.close()
        self.shell.deleteLater()
        self.app.processEvents()

    def click(self, button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()

    def test_native_pause_resume_and_emergency_release_work_offline(self):
        self.click(self.shell.pause_button)
        self.assertEqual(["pause"], self.session.calls)
        self.assertIn("Resume", self.shell.pause_button.text())
        self.click(self.shell.pause_button)
        self.click(self.shell.release_button)
        self.assertEqual(["pause", "resume", "emergency_release"], self.session.calls)

    def test_leave_requires_local_confirmation_and_cancel_changes_nothing(self):
        self.click(self.shell.leave_button)
        self.assertEqual([], self.session.calls)
        self.click(self.shell.cancel_button)
        self.click(self.shell.keep_button)
        self.assertEqual([], self.session.calls)
        self.click(self.shell.leave_button)
        self.click(self.shell.keep_button)
        self.assertEqual([("leave", "keep")], self.session.calls)
        self.assertFalse(self.shell.leave_button.isEnabled())

    def test_confirmation_cannot_act_on_replacement_membership(self):
        self.click(self.shell.leave_button)
        self.session.data["generation"] += 1
        self.click(self.shell.restore_button)
        self.assertEqual([], self.session.calls)
        self.assertIn("membership changed", self.shell.feedback.text())

    def test_restore_unavailable_and_recovery_defaults_are_explicit(self):
        self.session.data.update(role="recovery", restore_available=False)
        self.shell.refresh()
        self.assertFalse(self.shell.pause_button.isEnabled())
        self.assertFalse(self.shell.restore_button.isEnabled())
        self.click(self.shell.defaults_button)
        self.assertEqual([], self.session.calls)
        self.click(self.shell.leave_button)
        self.click(self.shell.defaults_button)
        self.assertEqual([("leave", "defaults")], self.session.calls)

    def test_failure_keeps_window_and_retry_controls(self):
        self.session.fail = True
        self.click(self.shell.pause_button)
        self.assertIn("could not be saved", self.shell.feedback.text())
        self.assertTrue(self.shell.pause_button.isEnabled())
        self.assertFalse(self.shell.isVisible())

    def test_all_three_sections_render_local_facts_and_plain_text(self):
        self.assertIn("Display 2", self.shell.displays.text())
        self.assertIn("Input allowed locally", self.shell.permissions.text())
        self.assertIn("Revision: 9", self.shell.parent_link.text())
        self.assertEqual(Qt.TextFormat.PlainText, self.shell.parent_link.textFormat())
        self.assertEqual(640, self.shell.minimumWidth())

    def test_rapid_local_pause_changes_do_not_resume_after_release(self):
        for _ in range(100):
            self.click(self.shell.pause_button)
            self.click(self.shell.pause_button)
        self.click(self.shell.release_button)
        self.assertTrue(self.session.data["paused"])
        self.assertEqual("emergency_release", self.session.calls[-1])
        self.assertEqual(201, len(self.session.calls))

    def test_parent_text_cannot_create_active_html(self):
        self.session.data["parent_id"] = "<a href='file:///synthetic'>A very long synthetic parent</a>" * 5
        self.shell.refresh()
        self.assertEqual(Qt.TextFormat.PlainText, self.shell.parent_link.textFormat())
        self.assertIn("<a href", self.shell.parent_link.text())
        self.assertFalse(self.shell.parent_link.openExternalLinks())


if __name__ == "__main__":
    unittest.main()
