"""The Mac app stays available to other computers by holding an activity while it runs.

App Nap can delay pings and acknowledgements by seconds. In a 23-minute period of napping,
42 links dropped because the peer gave them up after two seconds without a reply."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import AppKit

import kvm_bridge_app


class FakeProcessInfo:
    def __init__(self):
        self.begun = []

    def beginActivityWithOptions_reason_(self, options, reason):
        self.begun.append((options, reason))
        return "token"


class AppNapTests(unittest.TestCase):
    def test_beamer_holds_an_activity_that_is_neither_napped_nor_coalesced(self):
        info = FakeProcessInfo()
        token = kvm_bridge_app.stay_awake(info)
        self.assertEqual(token, "token")
        (options, reason), = info.begun
        self.assertEqual(options & AppKit.NSActivityUserInitiatedAllowingIdleSystemSleep,
                         AppKit.NSActivityUserInitiatedAllowingIdleSystemSleep)
        self.assertEqual(options & AppKit.NSActivityLatencyCritical, AppKit.NSActivityLatencyCritical)
        self.assertTrue(reason)

    def test_it_lets_the_machine_sleep_when_idle(self):
        info = FakeProcessInfo()
        kvm_bridge_app.stay_awake(info)
        options = info.begun[0][0]
        self.assertFalse(options & AppKit.NSActivityIdleSystemSleepDisabled)

    def test_the_real_activity_is_taken(self):
        self.assertIsNotNone(kvm_bridge_app.stay_awake())


if __name__ == "__main__":
    unittest.main()
