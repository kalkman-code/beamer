"""Exercise Qt integration decisions without importing an app or GUI toolkit."""

import json
import threading
import unittest
from enum import Enum
from types import SimpleNamespace

from core.diagnostics import DiagnosticBuffer
from core.tests.app_methods import load_methods


class State(Enum):
    STOPPED = 0
    WAITING = 1
    CONNECTED = 2
    ERROR = 3


class QtDiagnosticTests(unittest.TestCase):
    def app(self, platform="win32", release="10.0.26100", build=None):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                           ["_diagnostic_export", "_record_diagnostic_connection", "_set_status", "_on_sending",
                            "_refresh_redirect_controls"], dict(
                               ServerState=State, VERSION="1.5.0-rc.1",
                               packaged_build=lambda: build,
                               sys=SimpleNamespace(platform=platform),
                               platform=SimpleNamespace(release=lambda: release, win32_ver=lambda: ("11", release, "", "")),
                               protocol=SimpleNamespace(LINK_VERSION=6)))
        app = cls()
        app._diagnostics = DiagnosticBuffer()
        app._diagnostic_outcome = "never_attempted"
        app._diagnostic_sending = None
        app._diagnostic_connection = "disconnected"
        app._status_lock = threading.RLock()
        app._status = State.STOPPED
        app.bridge = SimpleNamespace(changed=SimpleNamespace(emit=lambda *args: None))
        return app

    def test_metadata_is_from_local_sources_on_both_platforms(self):
        for host, release, expected, version in (("win32", "10.0.26100", "windows", "10.0.26100"),
                                                  ("linux", "6.17.2-private-host", "linux", "6.17.2")):
            with self.subTest(host=host):
                payload = self.app(host, release)._diagnostic_export()
                self.assertNotIn("diagnostics", payload)
                self.assertEqual(payload["producer"]["platform"], expected)
                self.assertEqual(payload["producer"]["os_version"], version)
                self.assertEqual(payload["producer"]["app_version"], "1.5.0-rc.1")
                self.assertEqual(payload["producer"]["wire_version"], 6)
                self.assertIsNone(payload["producer"]["app_build"])
                self.assertEqual(payload["desktops"], [])

    def test_real_hooks_exclude_details_and_deduplicate(self):
        app = self.app()
        private = "SECRET peer 192.0.2.9 /home/test clipboard 123456"
        app._set_status(State.WAITING, private)
        app._set_status(State.CONNECTED, private)
        app._set_status(State.CONNECTED, private)
        app._on_sending(True, private)
        app._on_sending(True, private)
        app._on_sending(False, private)
        self.assertEqual(app._diagnostic_export()["producer"]["last_connection_outcome"], "connected")
        app._set_status(State.WAITING, private)
        payload = app._diagnostic_export(True)
        events = payload["diagnostics"]["events"]
        self.assertEqual(len(events), 2)
        self.assertTrue(all(event["code"] == "connection_transition" for event in events))
        self.assertNotIn("SECRET", json.dumps(payload))
        self.assertNotIn("123456", json.dumps(payload))
        self.assertEqual(payload["producer"]["last_connection_outcome"], "disconnected")

    def test_outgoing_link_survives_incoming_error_and_idle_is_not_an_attempt(self):
        app = self.app()
        app._on_sending(False, "idle")
        app._set_status(State.WAITING, "listening")
        self.assertEqual(app._diagnostic_export()["producer"]["last_connection_outcome"], "never_attempted")
        self.assertEqual(app._diagnostic_export(True)["diagnostics"]["events"], [])
        app._on_sending(True, "private peer")
        app._set_status(State.ERROR, "private error")
        self.assertEqual(app._diagnostic_export()["producer"]["last_connection_outcome"], "connected")
        app._on_sending(False, "private peer")
        self.assertEqual(app._diagnostic_export()["producer"]["last_connection_outcome"], "failed")

    def test_unknown_error_never_uses_exception_text(self):
        app = self.app()
        token = "SyntheticPairingSecret_0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        settings = {"peers": [{"token": token, "name": "Office PC"}]}
        app._set_status(State.ERROR, settings["peers"][0]["token"])
        payload = app._diagnostic_export(True)
        self.assertEqual(payload["producer"]["last_connection_outcome"], "failed")
        self.assertEqual(payload["diagnostics"]["events"][0]["error"], "unknown")
        exported = json.dumps(payload)
        for start in range(len(token) - 5):
            self.assertNotIn(token[start:start + 6], exported)


if __name__ == "__main__":
    unittest.main()
