"""AppKit Node controls without ordering a window onto the user's desktop."""

import copy
import gc
import unittest
import weakref
from types import SimpleNamespace
from unittest.mock import Mock

import AppKit
import objc

from node_window import NodeWindow, BeamerNodeWindowDelegate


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
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.session = Session()
        self.shell = NodeWindow(self.session)

    def test_hidden_idle_budget_preserves_runtime_and_stops_ui_refresh(self):
        runtime = SimpleNamespace(refresh=Mock(), release=Mock())
        self.session.input_runtime = runtime
        self.session.view = Mock(wraps=self.session.view)
        delegate = BeamerNodeWindowDelegate.alloc().init()
        delegate.shell = self.shell
        for _ in range(480):
            delegate.timer_(None)
        self.assertEqual(480, runtime.refresh.call_count)
        self.session.view.assert_not_called()
        self.shell.window_active = lambda: True
        runtime.refresh.reset_mock()
        for _ in range(480):
            delegate.timer_(None)
        self.assertEqual(480, runtime.refresh.call_count)
        self.assertEqual(480, self.session.view.call_count)

    def test_hidden_runtime_failure_still_releases_input(self):
        runtime = SimpleNamespace(refresh=Mock(side_effect=OSError('Synthetic loss')), release=Mock())
        self.session.input_runtime = runtime
        delegate = BeamerNodeWindowDelegate.alloc().init()
        delegate.shell = self.shell
        delegate.timer_(None)
        runtime.release.assert_called_once()

    def test_open_reconciles_before_ordering_window_front(self):
        delegate = BeamerNodeWindowDelegate.alloc().init()
        events = []
        delegate.shell = SimpleNamespace(refresh=lambda: events.append('refresh'),
            window=SimpleNamespace(makeKeyAndOrderFront_=lambda _: events.append('show')))
        delegate.open_(None)
        self.assertEqual(['refresh', 'show'], events)

    def test_minimised_and_occluded_windows_skip_rendering_and_restore_reconciles(self):
        for minimised, exposed in ((True, True), (False, False)):
            shell = NodeWindow.__new__(NodeWindow)
            shell.window = SimpleNamespace(isVisible=lambda: True, isMiniaturized=lambda: minimised,
                occlusionState=lambda: AppKit.NSWindowOcclusionStateVisible if exposed else 0)
            shell.refresh = Mock()
            shell._refresh_input = Mock()
            shell.refresh_tick()
            shell.refresh.assert_not_called()
            shell._refresh_input.assert_called_once()
        delegate = BeamerNodeWindowDelegate.alloc().init()
        delegate.shell = SimpleNamespace(refresh=Mock())
        delegate.windowDidDeminiaturize_(None)
        delegate.shell.refresh.assert_called_once()

    def tearDown(self):
        self.assertFalse(self.shell.window.isVisible())
        self.shell.window.close()

    def click(self, button):
        button.performClick_(None)

    def test_native_pause_resume_and_emergency_release_work_offline(self):
        self.click(self.shell.pause_button)
        self.assertEqual(["pause"], self.session.calls)
        self.assertIn("Resume", self.shell.pause_button.title())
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
        self.assertIn("membership changed", self.shell.feedback.stringValue())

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
        self.assertIn("could not be saved", self.shell.feedback.stringValue())
        self.assertTrue(self.shell.pause_button.isEnabled())

    def test_all_three_sections_render_local_facts(self):
        self.assertIn("Display 2", self.shell.displays.stringValue())
        self.assertIn("Input allowed locally", self.shell.permissions.stringValue())
        self.assertIn("Revision: 9", self.shell.parent_link.stringValue())
        self.assertEqual(640, self.shell.window.minSize().width)

    def test_discarded_shell_is_collected_after_close(self):
        session = Session()
        with objc.autorelease_pool():
            shell = NodeWindow(session)
            self.click(shell.pause_button)
            self.assertEqual(["pause"], session.calls)
            self.click(shell.leave_button)
            self.assertFalse(shell.confirmation.isHidden())
            pause_action = shell.pause_button.target()
            leave_action = shell.leave_button.target()
            reference = weakref.ref(shell)
            shell.window.close()
            del shell
            gc.collect()
        gc.collect()
        self.assertIsNone(reference(), 'Native action callbacks retain the discarded shell')
        calls_before = len(session.calls)
        pause_action.fire_(None)
        leave_action.fire_(None)
        self.assertEqual(calls_before, len(session.calls))


if __name__ == "__main__":
    unittest.main()
