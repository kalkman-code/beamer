"""The notice a driven Windows PC sends when Windows blocks Beamer's input."""

import unittest

from core import input_blocked, protocol


class InputBlockedMessageTests(unittest.TestCase):
    def test_round_trip_names_the_app_without_its_exe(self):
        read = input_blocked.read(input_blocked.message("system", "NVDisplay.Container.exe"))
        self.assertEqual(read, {"kind": "system", "app": "NVDisplay.Container", "admin_setting": False})

    def test_admin_setting_travels_only_with_an_administrator_window(self):
        self.assertTrue(input_blocked.read(input_blocked.message("admin", "Taskmgr.exe", admin_setting=True))["admin_setting"])
        self.assertFalse(input_blocked.read(input_blocked.message("system", "x", admin_setting=True))["admin_setting"])
        forged = {"type": input_blocked.MESSAGE, "data": {"kind": "system", "app": "x", "admin_setting": True}}
        self.assertFalse(input_blocked.read(forged)["admin_setting"])

    def test_malformed_messages_are_ignored(self):
        for data in (None, [], {}, {"kind": "lock"}, {"kind": "system", "app": 3},
                     {"kind": "system", "app": "x" * 65}, {"kind": "admin", "admin_setting": "yes"}):
            with self.subTest(data=data):
                self.assertIsNone(input_blocked.read({"type": input_blocked.MESSAGE, "data": data}))
        self.assertIsNone(input_blocked.read({"type": "other", "data": {"kind": "system"}}))
        with self.assertRaises(ValueError):
            input_blocked.message("lock")

    def test_clear_is_not_a_notice_and_must_be_exact(self):
        clear = input_blocked.clear_message()
        self.assertTrue(input_blocked.is_clear(clear))
        self.assertIsNone(input_blocked.read(clear))
        for payload in (None, {}, {"type": "other", "data": clear["data"]},
                        {"type": input_blocked.MESSAGE, "data": {"kind": "clear", "app": "x"}},
                        input_blocked.message("system", "x")):
            with self.subTest(payload=payload):
                self.assertFalse(input_blocked.is_clear(payload))

    def test_app_name_is_printable_and_bounded(self):
        message = input_blocked.message("admin", "Bad\x00\x1bname" + "y" * 100)
        self.assertEqual(message["data"]["app"], "Badname" + "y" * 57)

    def test_system_window_text_names_machine_app_and_the_way_out(self):
        text = input_blocked.text(input_blocked.read(input_blocked.message("system", "NVIDIA Container")), "Desk")
        self.assertIn("Your pointer came back from Desk.", text)
        self.assertIn("NVIDIA Container on Desk is a system window", text)
        self.assertIn("own mouse or keyboard", text)
        self.assertIn("Esc closes a menu", text)
        self.assertNotIn("administrator", text)
        self.assertNotIn("UIPI", text)

    def test_administrator_text_offers_the_setting_only_when_it_can_be_turned_on(self):
        offered = input_blocked.text(input_blocked.read(
            input_blocked.message("admin", "Taskmgr.exe", admin_setting=True)), "Desk")
        self.assertEqual(offered, "Your pointer came back from Desk. Windows blocked input to an administrator window. "
                         "On Desk, choose Restart with admin in Readiness.")
        plain = input_blocked.text(input_blocked.read(input_blocked.message("admin", "")), "Desk")
        self.assertIn("A window on Desk runs as administrator", plain)
        self.assertNotIn("Control administrator windows", plain)

    def test_driver_shows_only_the_machine_it_drove_and_at_most_every_ten_seconds(self):
        rig, other = bytes(range(21, 37)), bytes(range(41, 57))
        notices = input_blocked.DriverNotices()
        self.assertFalse(notices.allow(rig, None, 0.0))
        self.assertFalse(notices.allow(rig, protocol.id_text(other), 0.0))
        self.assertTrue(notices.allow(rig, protocol.id_text(rig), 0.0))
        self.assertFalse(notices.allow(protocol.id_text(rig), rig, 9.9))
        self.assertTrue(notices.allow(protocol.id_text(rig), rig, 10.0))

    def test_admin_offer_is_once_per_peer_for_the_controller_session(self):
        rig, other = "Desk", "Other PC"
        notices = input_blocked.DriverNotices()
        self.assertFalse(notices.allow(rig, other, 0, admin_offer=True))
        self.assertTrue(notices.allow(rig, rig, 0, admin_offer=True))
        self.assertFalse(notices.allow(rig, rig, 3600, admin_offer=True))
        self.assertTrue(notices.allow(rig, rig, 3600))
        self.assertTrue(notices.allow(other, other, 3601, admin_offer=True))
        self.assertTrue(input_blocked.DriverNotices().allow(rig, rig, 0, admin_offer=True))

    def test_capability_is_offered_only_on_extended_desktop_handshakes(self):
        caps = ["clipboard", protocol.INPUT_BLOCKED_CAPABILITY]
        self.assertNotIn(protocol.INPUT_BLOCKED_CAPABILITY, protocol.caps_for_peer(caps, "macos"))
        for platform in ("macos", "windows", "linux"):
            self.assertIn(protocol.INPUT_BLOCKED_CAPABILITY, protocol.caps_for_peer(caps, platform, extended=True))
        self.assertNotIn(protocol.INPUT_BLOCKED_CAPABILITY, protocol.caps_for_peer(caps, "ios", extended=True))


if __name__ == "__main__":
    unittest.main()
