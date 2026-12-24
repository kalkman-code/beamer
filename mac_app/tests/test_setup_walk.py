import itertools
from unittest import mock

from mac_app.tests.design_offscreen import settle
from mac_app.tests.test_setup_card import SetupCardTests as CardCase
from mac_app.tests.test_window_geometry import kvm_bridge_app

import readiness_page
import setup_card

GRANT = {"accessibility": "access", "post_event": "post_event", "input_monitoring": "listening",
         "screen_recording": "screen"}
URLS = setup_card.PERMISSION_URLS


class SetupWalkTests(CardCase):
    def setUp(self):
        super().setUp()
        self.system = {key: False for key in GRANT}
        self.window._permission_probe_fn = lambda key: self.system.get(key, False)
        self.relaunches = []
        self.enterContext(mock.patch.object(type(self.window), "relaunch_",
                                            lambda _window, _sender: self.relaunches.append(True)))
        self.enterContext(mock.patch.object(kvm_bridge_app.ApplicationServices, "AXIsProcessTrustedWithOptions",
                                            return_value=False))
        self.enterContext(mock.patch.object(kvm_bridge_app.macos_compat, "post_event", return_value=False))
        self.enterContext(mock.patch.object(kvm_bridge_app.macos_compat, "input_monitoring", return_value=False))
        self.enterContext(mock.patch.object(setup_card.Quartz, "CGRequestScreenCaptureAccess", return_value=False))
        self.restart()

    def restart(self, keep_record=False):
        record = self.window.setup_flow.record
        if not keep_record:
            for key in self.system:
                self.system[key] = False
            record.asked = record.granted = record.stale_claimed = frozenset()
            record.save((), False)
        for key, grant in GRANT.items():
            self.grants[grant] = self.system[key]
        self.window.setup_flow._session = []
        self.come_back()

    def come_back(self):
        self.window._refresh_key = None
        self.window.refresh()

    def press_primary(self):
        button = self.card.grant
        self.assertTrue(self.visible(button))
        self.click(button)

    def answer(self, key, choice):
        self.press_primary()
        if choice == "allow":
            self.system[key] = True
            self.grants[GRANT[key]] = True
        elif choice == "later":
            self.system[key] = True
        elif choice == "skip":
            self.click(self.card.skip if self.visible(self.card.skip) else self.card.skip_all)
        self.come_back()

    def row_steps(self, key):
        row, button, _status = self.window.readiness_permission_rows[key]
        return self.visible(button), row

    def assert_way_forward(self, key, choice):
        if choice == "allow":
            self.assertNotEqual(getattr(self.card.current, "key", None), key)
        elif choice == "later":
            self.assertEqual(self.card.current.key, key)
            self.assertEqual(self.card.grant.title, "Relaunch")
            self.assertEqual(self.card.text.text, readiness_page.PERMISSION_RELAUNCH_NOTE)
            before = len(self.relaunches)
            opened = len(self.opened)
            self.press_primary()
            self.assertEqual((len(self.relaunches), len(self.opened)), (before + 1, opened))
        elif choice == "refuse":
            self.assertEqual(self.card.current.key, key)
            opened = len(self.opened)
            self.press_primary()
            self.assertEqual(self.opened[opened:], [URLS[key]])
        else:
            self.assertNotEqual(getattr(self.card.current, "key", None), key)

    def test_every_order_of_answers_leaves_a_working_next_step(self):
        self.show()
        steps = ("accessibility", "post_event", "input_monitoring")
        for choices in itertools.product(("allow", "refuse", "later", "skip"), repeat=3):
            with self.subTest(choices=choices):
                self.restart()
                for key, choice in zip(steps, choices):
                    self.assertEqual(self.card.current.key, key)
                    self.answer(key, choice)
                    self.assert_way_forward(key, choice)
                    if choice == "later":
                        self.restart(keep_record=True)
                    elif choice == "refuse":
                        self.system[key] = True
                        self.grants[GRANT[key]] = True
                        self.come_back()
                self.assertIsNone(self.card.current)
                merged = kvm_bridge_app.macos_compat.post_event_shares_accessibility_pane()
                for key in {"accessibility" if merged and key == "post_event" else key
                            for key, choice in zip(steps, choices) if choice == "skip"}:
                    self.assertTrue(self.row_steps(key)[0], key)
                self.assertEqual(self.visible(self.window.setup_again_button), True)

    def test_a_permission_allowed_out_of_turn_still_asks_for_the_relaunch(self):
        self.show()
        self.system["input_monitoring"] = True
        self.come_back()
        self.assertEqual(self.card.current.key, "accessibility")
        self.assertEqual(self.window.input_button.title, "Relaunch")
        self.assertTrue(self.visible(self.window.input_button))
        for key in ("accessibility", "post_event"):
            self.answer(key, "allow")
        self.assertEqual(self.card.current.key, "input_monitoring")
        self.assertEqual(self.card.grant.title, "Relaunch")

    def test_setup_stopped_and_run_again_after_later_still_offers_the_relaunch(self):
        self.show()
        for key in ("accessibility", "post_event"):
            self.answer(key, "allow")
        self.answer("input_monitoring", "later")
        self.click(self.card.skip if self.visible(self.card.skip) else self.card.skip_all)
        self.come_back()
        self.assertEqual(self.window.input_button.title, "Relaunch")
        self.assertTrue(self.visible(self.window.input_button))
        self.click(self.window.setup_again_button)
        self.assertEqual(self.card.grant.title, "Relaunch")

    def test_screen_recording_left_for_later_offers_the_relaunch(self):
        self.show()
        for key in ("accessibility", "post_event", "input_monitoring"):
            self.answer(key, "allow")
        self.click(self.window.setup_again_button)
        self.assertEqual(self.card.current.key, "screen_recording")
        self.answer("screen_recording", "later")
        self.assert_way_forward("screen_recording", "later")

    def test_an_old_entry_that_no_longer_counts_can_be_reset_after_skipping_the_step(self):
        self.show()
        self.window.setup_flow.record.granted = frozenset({"input_monitoring"})
        for key in ("accessibility", "post_event"):
            self.answer(key, "allow")
        self.answer("input_monitoring", "skip")
        shown, row = self.row_steps("input_monitoring")
        self.assertTrue(shown)
        self.click(self.window.input_button)
        self.assertTrue(self.visible(row.confirm_reset_button))


for name in [name for name in dir(CardCase) if name.startswith("test_")]:
    setattr(SetupWalkTests, name, None)
del CardCase
