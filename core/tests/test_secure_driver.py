import copy
import unittest
from unittest import mock

from core import feature_flags, protocol, secure_approval as approval, secure_driver as driver
from core.secure_grants import Grant, Pair
from core.tests.responder_harness import wait_for
from core.tests.test_link import Side
from core.tests.test_secure_enrolment import MemoryStore


class DriverScreenTests(unittest.TestCase):
    def setUp(self):
        self.side = Side(platform="windows")
        self.entry = copy.deepcopy(self.side.peer())
        self.identity = self.side.identity()
        self.pair = Pair.at_driver(self.identity, self.entry)
        self.store = MemoryStore()
        self.made = []

        def make(pair, host, store):
            side = mock.Mock()
            side.view.return_value = approval.View(approval.WAITING)
            self.made.append((side, pair, host, store))
            return side

        self.make = make

    def open(self):
        screen = driver.DriverApprovalScreen(self.identity, self.entry, "Office PC", store=self.store, side=self.make)
        screen._worker.join(5)
        return screen

    def titles(self, screen):
        return [action for action, _title in screen.screen().actions]

    def test_offered_only_for_a_windows_pc_this_computer_may_control(self):
        self.assertTrue(driver.offered(self.entry))
        for change in ({"platform": "macos"}, {"send": False}, {"in_use": False}, {"host": ""}, {"token": "typed"}):
            self.assertFalse(driver.offered({**self.entry, **change}), change)
        with mock.patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False):
            self.assertFalse(driver.offered(self.entry))

    def test_from_approval_to_match_uses_only_what_is_shown(self):
        screen = self.open()
        self.assertEqual(self.titles(screen), [driver.APPROVE, driver.LEAVE])
        screen.act(driver.APPROVE, screen.screen())
        side, pair, host, store = self.made[0]
        self.assertEqual((pair, host, store), (self.pair, self.entry["host"], self.store))
        self.assertIn("Office PC", screen.screen().text)
        before = screen.screen()
        side.view.return_value = approval.View(approval.COMPARE, "4031782", "synthetic")
        screen.act(driver.MATCH, before)
        side.approve.assert_not_called()
        shown = screen.screen()
        self.assertEqual((shown.digits, self.titles(screen)), ("403 1782", [driver.MATCH, driver.LEAVE]))
        screen.act(driver.MATCH, shown)
        side.approve.assert_called_once_with(side.view.return_value)
        side.view.return_value = approval.View(approval.DONE)
        self.assertEqual(self.titles(screen), [driver.LEAVE])

    def test_different_digits_or_closing_cancels(self):
        screen = self.open()
        screen.act(driver.APPROVE, screen.screen())
        self.made[0][0].view.return_value = approval.View(approval.COMPARE, "4031782", "synthetic")
        screen.act(driver.LEAVE, screen.screen())
        self.made[0][0].cancel.assert_called_once()
        self.assertTrue(screen.closed)

    def test_an_approved_pc_can_be_renewed_or_removed_here(self):
        self.store.save(Grant.issue(self.pair))
        screen = self.open()
        self.assertEqual(self.titles(screen), [driver.APPROVE, driver.REMOVE, driver.LEAVE])
        screen.act(driver.REMOVE, screen.screen())
        self.assertTrue(wait_for(lambda: self.titles(screen) == [driver.APPROVE, driver.LEAVE]))
        self.assertEqual(self.store.saved, {})
        self.assertIn("Remove it in Readiness on Office PC", screen.screen().text)

    def test_a_locked_key_store_offers_nothing(self):
        with mock.patch.object(self.store, "load", side_effect=OSError("locked")):
            screen = self.open()
        self.assertEqual(self.titles(screen), [driver.LEAVE])
        self.assertIn("key store", screen.screen().text)

    def test_every_ending_says_what_to_do(self):
        screen = self.open()
        screen.act(driver.APPROVE, screen.screen())
        side = self.made[0][0]
        expected = {approval.UNAVAILABLE: "Update Beamer on both computers", approval.STORE: "Unlock it",
                    approval.EXPIRED: "Start again", approval.REFUSED: "Start again", approval.CANCELLED: "Start again"}
        for reason, words in expected.items():
            side.view.return_value = approval.View(approval.FAILED, reason=reason)
            self.assertIn(words, screen.screen().text)
            self.assertEqual(self.titles(screen), [driver.LEAVE])

    def test_forgetting_a_computer_erases_its_key_whatever_its_settings(self):
        for change in ({}, {"send": False}, {"in_use": False}):
            self.store.save(Grant.issue(self.pair))
            driver.forget_later(self.identity, {**self.entry, **change}, self.store).join(5)
            self.assertEqual(self.store.saved, {})
        self.assertIsNone(driver.forget_later(self.identity, {**self.entry, "platform": "macos"}, self.store))
        with mock.patch.object(self.store, "forget", side_effect=OSError("locked")):
            self.assertFalse(driver.forget(self.identity, self.entry, self.store))
        self.assertFalse(driver.forget(None, self.entry, self.store))


if __name__ == "__main__":
    unittest.main()
