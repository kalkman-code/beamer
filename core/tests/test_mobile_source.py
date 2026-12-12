"""Executable D1 port contract; platform adapters own native event identity and capture."""

import unittest

from core.mobile_source import MobileSource, NativeCapture, Transmit


def key(kind="keydown", name="a", us="a"):
    return {"type": kind, "data": {"key": name, **({"us": us} if us is not None else {})}}


MOVE = {"type": "mousemove", "data": {"dx": 3, "dy": -2}}


class MobileSourceTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.source = MobileSource("phone", lambda: self.now)

    def arm(self):
        actions = self.source.arm("mac", "mac-link-1", eligible=True, neutral=True)
        self.assertEqual(actions[0].message, {
            "type": "focus", "data": {"route": 1, "target": "mac", "reach": []}})
        return self.source.visit

    def control(self):
        visit = self.arm()
        self.assertEqual(self.source.accept(visit, 1), [NativeCapture(visit, True)])
        self.assertEqual(self.source.capture(visit, True), [])
        self.assertEqual(self.source.state, "Controlling")
        return visit

    def test_no_arming_on_accessory_or_ineligible_or_non_neutral_host(self):
        self.assertEqual(self.source.state, "Local")
        for eligible, neutral in ((False, True), (True, False)):
            self.assertEqual(self.source.arm("mac", "c", eligible=eligible, neutral=neutral), [])
            self.assertIsNone(self.source.visit)

    def test_ready_drops_input_before_accept_and_before_actual_capture(self):
        visit = self.arm()
        self.assertEqual(self.source.state, "Ready")
        self.assertEqual(self.source.input(visit, key()), [])
        self.source.accept(visit, 1)
        self.assertEqual(self.source.state, "Ready")
        self.assertEqual(self.source.input(visit, MOVE), [])
        self.source.capture(visit, True)
        self.assertEqual(self.source.input(visit, MOVE), [Transmit(visit, MOVE)])

    def test_unsolicited_capture_cannot_establish_authority(self):
        visit = self.arm()
        self.source.capture(visit, True)
        self.assertEqual(self.source.state, "Local")
        self.assertEqual(self.source.input(visit, MOVE), [])

    def test_wrong_accept_and_duplicate_accept_do_not_request_capture(self):
        visit = self.arm()
        self.assertEqual(self.source.accept(visit, 2), [])
        self.source.accept(visit, 1)
        self.assertEqual(self.source.accept(visit, 1), [])

    def test_stop_invalidates_first_and_releases_old_holds_before_let_go(self):
        visit = self.control()
        self.source.input(visit, key(name="ctrl", us=None))
        self.source.input(visit, key())
        self.source.input(visit, {"type": "mousedown", "data": {"button": "right"}})
        actions = self.source.stop("touch_return")
        self.assertEqual(self.source.state, "Local")
        self.assertIsNone(self.source.visit)
        self.assertEqual(actions, [NativeCapture(visit, False),
            Transmit(visit, {"type": "mouseup", "data": {"button": "right"}}),
            Transmit(visit, key("keyup")), Transmit(visit, key("keyup", "ctrl", None)),
            Transmit(visit, {"type": "focus", "data": {"route": 2, "target": "phone"}})])
        self.assertEqual(self.source.stop("again"), [])
        self.assertEqual(self.source.input(visit, key("keyup")), [])

    def test_stale_callbacks_and_reconnect_cannot_rearm_or_send_to_new_link(self):
        old = self.control()
        self.source.input(old, key())
        self.source.stop("link_replaced")
        self.source.arm("mac", "mac-link-2", eligible=True, neutral=True)
        new = self.source.visit
        self.assertNotEqual(old, new)
        self.assertEqual(self.source.accept(old, 1), [])
        self.assertEqual(self.source.capture(old, True), [NativeCapture(old, False)])
        self.assertEqual(self.source.input(old, key()), [])
        self.assertEqual(self.source.state, "Ready")
        self.source.accept(new, 3)
        self.source.capture(new, True)
        self.assertEqual(self.source.input(new, MOVE), [Transmit(new, MOVE)])

    def test_repeat_without_fresh_down_and_orphan_release_are_dropped(self):
        visit = self.control()
        self.assertEqual(self.source.input(visit, key(), repeat=True), [])
        self.assertEqual(self.source.input(visit, key("keyup")), [])
        self.source.input(visit, key())
        self.assertEqual(self.source.input(visit, key(), repeat=True), [Transmit(visit, key())])

    def test_release_uses_original_identity_after_modifier_layout_change(self):
        visit = self.control()
        self.source.input(visit, key(name="A"))
        # Native adapters retain the original wire name for a physical up.
        self.source.input(visit, key(name="A"), repeat=True)
        actions = self.source.stop("focus_lost")
        self.assertEqual(actions[1], Transmit(visit, key("keyup", "A")))
        self.assertEqual(len(actions), 3)

    def test_each_interruption_is_local_and_does_not_resume_on_grant(self):
        for reason in ("escape", "capture_lost", "focus_lost", "background", "editor",
                       "accessory_removed", "sleep", "target_changed", "send_failed"):
            with self.subTest(reason=reason):
                self.source = MobileSource("phone", lambda: self.now)
                visit = self.control()
                self.source.input(visit, key())
                self.source.stop(reason)
                self.source.capture(visit, True)
                self.assertEqual(self.source.state, "Local")
                self.assertEqual(self.source.input(visit, MOVE), [])

    def test_refusal_and_permission_loss_end_matching_visit_only(self):
        visit = self.control()
        self.assertEqual(self.source.refuse(visit, 0), [])
        self.assertTrue(self.source.refuse(visit, 1))
        self.assertEqual(self.source.state, "Local")

    def test_focus_and_capture_waits_are_each_bounded_to_one_second(self):
        visit = self.arm()
        self.now += 0.99
        self.assertEqual(self.source.tick(), [])
        self.source.accept(visit, 1)
        self.now += 0.99
        self.assertEqual(self.source.tick(), [])
        self.now += 0.02
        self.assertTrue(self.source.tick())
        self.assertEqual(self.source.state, "Local")
        self.source.arm("pc", "pc-link", eligible=True, neutral=True)
        self.now += 1.01
        self.assertTrue(self.source.tick())
        self.assertEqual(self.source.state, "Local")

    def test_lost_link_releases_native_capture_without_sending_on_replacement(self):
        visit = self.control()
        self.source.input(visit, key())
        self.assertEqual(self.source.disconnected(visit), [NativeCapture(visit, False)])
        self.assertEqual(self.source.state, "Local")

    def test_capture_loss_stops_and_switch_never_retargets_attached_mode(self):
        visit = self.control()
        self.assertTrue(self.source.capture(visit, False))
        self.assertEqual(self.source.state, "Local")
        self.source.arm("pc", "pc-link", eligible=True, neutral=True)
        visit = self.source.visit
        self.source.accept(visit, 3)
        self.source.capture(visit, True)
        self.assertEqual(self.source.switch(visit, 2, "mac"), [])
        self.assertTrue(self.source.switch(visit, 3, "mac"))
        self.assertEqual(self.source.state, "Local")

    def test_hardware_path_rejects_composition_and_invalid_wire_values(self):
        visit = self.control()
        for message in ({"type": "text", "data": {"text": "composed"}},
                        {"type": "scroll", "data": {"dy": float("nan")}},
                        {"type": "mousemove", "data": {"dx": 65536, "dy": 0}}):
            self.assertEqual(self.source.input(visit, message), [])

    def test_late_accept_or_capture_expires_even_before_timer_callback(self):
        visit = self.arm()
        self.now += 1.0
        self.assertTrue(self.source.accept(visit, 1))
        self.assertEqual(self.source.state, "Local")
        self.source.arm("pc", "pc-link", eligible=True, neutral=True)
        visit = self.source.visit
        self.source.accept(visit, 3)
        self.now += 1.0
        self.assertTrue(self.source.capture(visit, True))
        self.assertEqual(self.source.state, "Local")


if __name__ == "__main__":
    unittest.main()
