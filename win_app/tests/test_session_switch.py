import unittest
from unittest.mock import Mock, patch

import test_save_failure_shown as fixture


class SessionSwitch(fixture.SaveFailureShown):
    def setUp(self):
        super().setUp()
        self.front, self.now = True, 0.0
        self.window.session_front._probe = lambda: self.front
        self.window.session_front._clock = lambda: self.now
        self.window.session_front._next_check = float("-inf")
        self.calls = Mock()
        for owner, name in ((self.window.server, "session_left"), (self.window.server, "start"),
                            (self.window.sender, "stop"), (self.window.sender, "start"), (self.window.hooks, "start"),
                            (self.window.pairing, "start"), (self.window.pairing, "stop"),
                            (self.window, "_check_firewall")):
            patcher = patch.object(owner, name)
            label = {self.window.server: "server", self.window.sender: "sender", self.window.hooks: "hooks",
                     self.window.pairing: "pairing", self.window: "window"}[owner]
            self.calls.attach_mock(patcher.start(), f"{label}_{name.strip('_')}")
            self.addCleanup(patcher.stop)
        self.window._paired = True
        self.enterContext(patch.object(self.window, "_needs_capture", return_value=True))

    def tick(self, front):
        self.front = front
        self.now += 1
        self.window._check_full_screen()
        self.app.processEvents()
        names = [call[0] for call in self.calls.mock_calls]
        self.calls.reset_mock()
        return names

    def test_a_switched_out_session_stops_and_only_the_return_starts_it(self):
        self.assertEqual(self.tick(True), [])
        self.assertEqual(self.tick(False), ["server_session_left", "sender_stop", "pairing_stop"])
        self.assertEqual(self.tick(False), [])
        self.window._listen()
        self.window._start_receiver(self.window._config)
        self.window._start_sending(self.window._config)
        self.assertEqual(self.tick(False), [])
        back = self.tick(True)
        for name in ("pairing_start", "server_start", "sender_start"):
            self.assertEqual(back.count(name), 1, name)
        self.assertEqual(self.tick(True), [])


for name in [name for name in dir(fixture.SaveFailureShown) if name.startswith("test_")]:
    setattr(SessionSwitch, name, None)

if __name__ == "__main__":
    unittest.main()
