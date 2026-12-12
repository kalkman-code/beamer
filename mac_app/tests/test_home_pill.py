"""The optional Home control. The panel is built but never ordered onto the real screen."""

import unittest
from types import SimpleNamespace
from unittest import mock

import AppKit

import home_pill
import settings_store  # noqa: F401
import config


class HomePillTests(unittest.TestCase):
    def setUp(self):
        AppKit.NSApplication.sharedApplication()
        self.sent = []
        self.controller = SimpleNamespace(cfg=SimpleNamespace(home_pill=True), driver_label="PC",
                                          send_peer_home=lambda: self.sent.append(True))
        self.pill = home_pill.HomePill(self.controller)

    def test_it_is_off_by_default(self):
        self.assertFalse(config.Config.__dataclass_fields__["home_pill"].default)

    def test_only_shown_when_on_and_driven(self):
        self.assertIsNone(home_pill.label(False, "PC"))
        self.assertIsNone(home_pill.label(True, None))
        self.assertEqual(home_pill.label(True, "PC"), "Home — PC")

    def test_click_sends_the_driver_home_and_never_takes_the_keyboard(self):
        with mock.patch.object(home_pill.HomePill, "_present") as front:
            self.pill.sync()
        front.assert_called_once_with()
        self.assertEqual(str(self.pill.button.title()), "Home — PC")
        self.assertFalse(self.pill.panel.canBecomeKeyWindow())
        self.assertFalse(self.pill.panel.canBecomeMainWindow())
        self.pill.button.performClick_(None)
        self.assertEqual(self.sent, [True])

    def test_nothing_is_built_while_off(self):
        self.controller.cfg.home_pill = False
        self.pill.sync()
        self.assertIsNone(self.pill.panel)


if __name__ == "__main__":
    unittest.main()
