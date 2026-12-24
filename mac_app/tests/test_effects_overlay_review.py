import unittest
from unittest import mock

import effects_overlay
from tests import test_effects_overlay as base


class NoDisplaysTest(base.PanelFixture, unittest.TestCase):
    def test_a_frame_while_no_display_is_listed_draws_nothing_and_does_not_fail(self):
        self.overlay.cursor, self.overlay.player = mock.Mock(), mock.Mock(cursor_snapshot=None)
        self.show(600, 0, 900, 120)
        effects_overlay.AppKit.NSScreen.screens = lambda: []
        self.show(600, 0, 900, 120)
        self.assertEqual(self.overlay.panels, {})


if __name__ == "__main__":
    unittest.main()
