"""Exercise native feedback routing without importing or registering an AppKit application."""

import unittest
from types import SimpleNamespace as NS
from unittest import mock

from core.tests.app_methods import load_methods


class BeamFeatureFeedbackTests(unittest.TestCase):
    def editor(self, key, opened, page="features", visible=True):
        editor_type = load_methods("mac_app/beam_ui.py", "Editor", ("capture_feedback",),
                                   {"tr": lambda text: text,
                                    "beam_source": NS(feedback=lambda result: "Synthetic feedback"),
                                    "AppKit": mock.Mock()})
        editor = editor_type()
        editor.window = NS(page=page, feature_ledger=NS(selected=key, drawer_open=opened),
                           window=NS(isVisible=lambda: visible))
        editor.store = None
        editor.sound = NS(value=False)
        editor.message = mock.Mock()
        editor.on_feedback = mock.Mock()
        return editor

    def result(self):
        return NS(event=NS(value="cancelled"), shape=None, context=None)

    def test_each_open_beam_panel_uses_its_visible_feedback(self):
        for key in ("beam", "beam-library", "beam-draft"):
            with self.subTest(key=key):
                editor = self.editor(key, True)
                editor.capture_feedback(self.result())
                editor.message.assert_called_once()
                editor.on_feedback.assert_not_called()

    def test_closed_panels_other_pages_and_hidden_windows_keep_notifications(self):
        for key, opened, page, visible in (
            ("beam", False, "features", True),
            ("beam-library", False, "features", True),
            ("beam-draft", False, "features", True),
            ("beam-draft", True, "app", True),
            ("beam", True, "features", False),
            ("input-mode", True, "features", True),
        ):
            with self.subTest(key=key, opened=opened, page=page, visible=visible):
                editor = self.editor(key, opened, page, visible)
                editor.capture_feedback(self.result())
                editor.on_feedback.assert_called_once_with("On this computer: Synthetic feedback")
