"""Queued visibility animations must not apply stale completion callbacks."""

from contextlib import ExitStack
import unittest
from unittest.mock import Mock, patch

import motion


class VisibilityAnimationTests(unittest.TestCase):
    def setUp(self):
        self.view = Mock()
        self.hidden = False
        self.view.isHidden.side_effect = lambda: self.hidden
        self.view.setHidden_.side_effect = lambda value: setattr(self, 'hidden', value)
        self.view.animator.return_value = self.view
        self.view.layer.return_value = None
        self.view.enclosingScrollView.return_value = None
        self.callbacks = []
        self.groups = []
        def group(duration, changes, done=None):
            self.groups.append(duration)
            changes()
            if done is not None:
                self.callbacks.append(done)
        stack = self.enterContext(ExitStack())
        associated = {}
        def set_associated(view, key, value):
            if value is None:
                associated.pop((id(view), key), None)
            else:
                associated[id(view), key] = value
        stack.enter_context(patch.object(motion.objc, 'getAssociatedObject',
                                        side_effect=lambda view, key: associated.get((id(view), key))))
        stack.enter_context(patch.object(motion.objc, 'setAssociatedObject',
                                        side_effect=set_associated))
        stack.enter_context(patch.object(motion, 'live', return_value=True))
        stack.enter_context(patch.object(motion, '_group', side_effect=group))

    def test_reveal_supersedes_a_pending_hide_before_it_can_collapse_the_row(self):
        hidden_done = Mock()
        motion.set_hidden(self.view, True, hidden_done)
        self.assertTrue(motion.heading_hidden(self.view))
        self.assertTrue(motion.moving(self.view))
        motion.set_hidden(self.view, False)
        self.assertFalse(motion.heading_hidden(self.view))
        while self.callbacks:
            self.callbacks.pop(0)()
        self.assertFalse(self.hidden)
        self.assertFalse(motion.heading(self.view))
        self.assertFalse(motion.moving(self.view))
        hidden_done.assert_not_called()
        self.assertEqual(self.groups, [motion.FADE_OUT, motion.DURATION])

    def test_hide_completes_only_after_fade_and_collapse_and_duplicate_refresh_is_inert(self):
        done = Mock()
        motion.set_hidden(self.view, True, done)
        motion.set_hidden(self.view, True)
        self.assertFalse(self.hidden)
        self.assertEqual(len(self.groups), 1)
        done.assert_not_called()
        self.callbacks.pop(0)()
        self.assertTrue(self.hidden)
        self.assertTrue(motion.moving(self.view))
        done.assert_not_called()
        self.callbacks.pop(0)()
        self.assertFalse(motion.moving(self.view))
        done.assert_called_once_with()
        self.view.setAlphaValue_.assert_called_with(1.0)
        already_hidden = Mock()
        motion.set_hidden(self.view, True, already_hidden)
        already_hidden.assert_called_once_with()
        self.assertEqual(self.groups, [motion.FADE_OUT, motion.DURATION])

    def test_offscreen_change_finishes_synchronously_without_leaving_pending_motion(self):
        done = Mock()
        with patch.object(motion, 'live', return_value=False):
            motion.set_hidden(self.view, True, done)
        self.assertTrue(self.hidden)
        self.assertTrue(motion.heading(self.view))
        self.assertFalse(motion.moving(self.view))
        self.assertEqual(self.groups, [])
        self.assertEqual(self.callbacks, [])
        done.assert_called_once_with()
