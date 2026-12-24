import unittest

from tests import tcc_guard


class Model:
    name = "Office PC"
    closed = False

    def __init__(self, driver):
        self.shown = driver.Screen("First", "", ((driver.APPROVE, "Approve secure input"), (driver.LEAVE, "Close")))
        self.acted = []

    def screen(self):
        return self.shown

    def act(self, action, shown):
        self.acted.append((action, shown))
        self.closed = action == "leave"

    def close(self):
        self.closed = True


class Timer:
    def __init__(self, callback, _seconds):
        self.callback, self.running = callback, False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


class DriverPanelTests(unittest.TestCase):
    def setUp(self):
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup)
        from core import secure_driver
        import secure_driver_panel
        self.driver = secure_driver
        self.model = Model(secure_driver)
        self.closed = []
        self.panel = secure_driver_panel.SecureDriverPanel(self.model, timer=Timer, on_close=lambda: self.closed.append(1))
        self.addCleanup(self.panel.close)

    def press(self, action):
        self.panel.buttons[action].view.performClick_(None)

    def test_shows_the_digits_and_answers_with_the_screen_the_person_saw(self):
        self.assertTrue(self.panel.digits.view.isHidden())
        self.model.shown = self.driver.Screen("Compare", "403 1782", (("match", "Numbers match"), ("leave", "Numbers differ")))
        self.panel.refresh()
        self.assertFalse(self.panel.digits.view.isHidden())
        self.assertEqual(self.panel.digits.text, "403 1782")
        self.assertEqual(self.panel.text.text, "Compare")
        self.assertEqual(str(self.panel.buttons["match"].view.keyEquivalent()), "")
        self.press("match")
        self.assertEqual(self.model.acted, [("match", self.model.shown)])

    def test_leaving_stops_the_timer_and_closes_once(self):
        self.panel.timer.start()
        self.press("leave")
        self.panel.close()
        self.panel.refresh()
        self.assertFalse(self.panel.timer.running)
        self.assertIsNone(self.panel.window)
        self.assertEqual(self.closed, [1])


if __name__ == "__main__":
    unittest.main()
