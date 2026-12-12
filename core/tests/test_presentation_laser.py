import unittest

from core.presentation_laser import CAPABILITY, LaserController, parse_event


class PresentationLaserTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.shown = []
        self.hidden = []
        self.pointer = (120, -30)
        self.laser = LaserController(
            show=self.shown.append, hide=lambda: self.hidden.append(True),
            position=lambda: self.pointer, clock=lambda: self.now,
        )
        self.on = {"type": "presentation_laser", "data": {"on": True}}
        self.off = {"type": "presentation_laser", "data": {"on": False}}

    def allow(self, peer="phone"):
        self.laser.configure(peer=peer, allowed=True)

    def test_strict_wire_shape_never_accepts_keyboard_or_pointer_style(self):
        self.assertEqual(CAPABILITY, "presentation_laser_v1")
        self.assertIs(parse_event(self.on), True)
        self.assertIs(parse_event(self.off), False)
        for event in (None, {}, {"type": "keydown", "data": {"key": "l"}},
                      {"type": "pointer_style", "data": {"on": True}},
                      {"type": "presentation_laser", "data": {"on": 1}},
                      {"type": "presentation_laser", "data": {"on": "true"}},
                      {"type": "presentation_laser", "data": {"on": True, "x": 1}},
                      {**self.on, "peer": "phone"}):
            with self.subTest(event=event):
                self.assertIsNone(parse_event(event))

    def test_default_denies_and_only_current_authorised_peer_can_enable(self):
        self.assertFalse(self.laser.handle("phone", self.on))
        self.allow()
        self.assertFalse(self.laser.handle("other", self.on))
        self.assertEqual(self.shown, [])
        self.assertTrue(self.laser.handle("phone", self.on))
        self.assertEqual(self.shown, [self.pointer])
        self.assertTrue(self.laser.active)

    def test_wire_parser_malformed_flag_is_respected(self):
        from core.protocol import parse_message
        duplicate = parse_message(b'{"type":"presentation_laser","data":{"on":false,"on":true}}')
        invalid_constant = parse_message(b'{"type":"presentation_laser","data":{"on":true},"unused":NaN}')
        self.assertIsNone(parse_event(duplicate))
        self.assertIsNone(parse_event(invalid_constant))

    def test_repeated_on_is_idempotent_and_renews_lease(self):
        self.allow()
        self.laser.handle("phone", self.on)
        self.now += 1
        self.laser.handle("phone", self.on)
        self.pointer = (-1500, 200)
        self.now += 1
        self.laser.tick()
        self.assertTrue(self.laser.active)
        self.assertEqual(self.shown[-1], self.pointer)
        self.now += 1
        self.laser.tick()
        self.assertFalse(self.laser.active)
        self.assertTrue(self.hidden)

    def test_same_peer_configuration_does_not_renew_or_reactivate(self):
        self.allow()
        self.laser.handle("phone", self.on)
        self.now += 2
        self.allow()
        self.laser.tick()
        self.assertFalse(self.laser.active)
        self.allow()
        self.assertFalse(self.laser.active)

    def test_consent_loss_peer_switch_and_disconnect_hide_immediately(self):
        for peer, allowed in (("phone", False), ("other", True), (None, False)):
            with self.subTest(peer=peer, allowed=allowed):
                self.allow()
                self.laser.handle("phone", self.on)
                self.laser.configure(peer=peer, allowed=allowed)
                self.assertFalse(self.laser.active)
                self.assertFalse(self.laser.handle("phone", self.on))

    def test_off_and_close_clear_without_moving_or_typing(self):
        self.allow()
        self.laser.handle("phone", self.on)
        self.assertTrue(self.laser.handle("phone", self.off))
        self.assertFalse(self.laser.active)
        self.laser.handle("phone", self.on)
        self.laser.close()
        self.assertFalse(self.laser.active)
        self.assertFalse(self.laser.handle("phone", self.on))

    def test_invalid_message_does_not_extend_lease_or_clear_other_peer(self):
        self.allow()
        self.laser.handle("phone", self.on)
        self.now += 1
        self.assertFalse(self.laser.handle("other", self.off))
        self.assertFalse(self.laser.handle("phone", {"type": "keydown", "data": {"key": "l"}}))
        self.now += 1
        self.laser.tick()
        self.assertFalse(self.laser.active)

    def test_render_or_position_failure_clears_lease(self):
        self.allow()
        self.laser.handle("phone", self.on)
        self.laser.position = lambda: (float("nan"), 0)
        self.laser.tick()
        self.assertFalse(self.laser.active)
        self.laser.position = lambda: (1, 2)
        self.laser.show = lambda _: (_ for _ in ()).throw(RuntimeError("lost display"))
        self.assertFalse(self.laser.handle("phone", self.on))
        self.assertFalse(self.laser.active)


if __name__ == "__main__":
    unittest.main()
