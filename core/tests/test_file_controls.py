"""Pure action decisions extracted from source without importing desktop frameworks."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core import phone_zone, protocol

from core.tests.app_methods import load_methods


class FileControlDecisionsTests(unittest.TestCase):
    def test_mac_accept_only_after_manifest_is_ready(self):
        window = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow", ["_file_actions"], {})()
        incoming = {"direction": "receive", "state": "awaiting_accept"}
        self.assertEqual((("Decline", "cancel"),), window._file_actions(incoming))
        self.assertEqual((("Accept", "accept"), ("Decline", "decline")),
                         window._file_actions({**incoming, "state": "offered"}))
        self.assertEqual((), window._file_actions({**incoming, "state": "offered", "consent_required": True}))
        self.assertEqual((("Resume", "resume"), ("Cancel", "cancel")),
                         window._file_actions({**incoming, "state": "paused"}))


class DesktopFileRouteTests(unittest.TestCase):
    """Exercise actual app policy methods without importing either desktop framework."""

    def app(self, platform, outbound_caps=(), inbound_caps=("files_v1", "files_v2")):
        peer = b"p" * 16
        self.peer = peer
        self.entries = [{"id": protocol.id_text(peer), "name": "Pocket", "platform": "ios", "port": 0,
                         "allow_drive": False, "in_use": True}]
        self.outbound_frames, self.inbound_frames = [], []
        self.queue_accepts = True
        outbound = SimpleNamespace(caps=frozenset(outbound_caps), live=lambda: True,
                                   post=lambda frame: self.outbound_frames.append(frame) or self.queue_accepts)
        server = SimpleNamespace(caps_of=lambda ident: frozenset(inbound_caps), links=lambda: {peer},
                                 send=lambda ident, frame: self.inbound_frames.append(frame) or True)
        if platform == "mac":
            app = load_methods("mac_app/bridge.py", "KVMController",
                               ["_file_route", "file_channel_caps", "_send_file"], {"protocol": protocol})()
            app._peers_up = {protocol.id_text(peer): outbound} if outbound_caps else {}
            app.responder = server
        else:
            app = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                               ["_file_peer_caps", "_send_file_to"], {"protocol": protocol})()
            app.sender = SimpleNamespace(
                links=SimpleNamespace(caps=lambda ident: frozenset(outbound_caps)),
                peers_up=lambda: {peer} if outbound_caps else set(),
                send_to=lambda ident, frame: outbound.post(frame))
            app.server = server
        app.book = SimpleNamespace(peers=lambda: self.entries)
        return app

    def send(self, app, platform):
        frame = {"type": "file", "data": {"kind": "cancel", "id": "a" * 32}}
        return app._send_file(self.peer, frame) if platform == "mac" else app._send_file_to(self.peer, frame)

    def test_phone_inbound_file_route_ignores_input_permission(self):
        for platform in ("mac", "qt"):
            with self.subTest(platform=platform):
                app = self.app(platform)
                self.assertTrue(self.send(app, platform))
                self.assertEqual(1, len(self.inbound_frames))
                self.assertEqual([], self.outbound_frames)

    def test_caps_come_from_one_channel_and_queue_refusal_does_not_reroute(self):
        for platform in ("mac", "qt"):
            with self.subTest(platform=platform):
                app = self.app(platform, outbound_caps=("files_v1",))
                caps = app.file_channel_caps(self.peer) if platform == "mac" else app._file_peer_caps()[self.peer]
                self.assertEqual(frozenset(("files_v1",)), caps)
                self.queue_accepts = False
                self.assertFalse(self.send(app, platform))
                self.assertEqual([], self.inbound_frames)

    def test_disabled_zone_discards_an_open_chooser_before_any_timer_expiry(self):
        cls = load_methods("win_app/phone_zone_qt.py", "PhoneZoneQt", ["tick"], {})
        adapter = cls()
        adapter.app = SimpleNamespace(phone_zone_config=lambda: {"enabled": False})
        adapter.controller = Mock()
        adapter.controller.tick.return_value = {"state": "choose", "peers": []}
        adapter.chooser = Mock()
        adapter.chooser.isVisible.return_value = True
        chooser = adapter.chooser
        adapter.allowed = lambda: False
        adapter.disarm = Mock()
        adapter.paths = ["source"]
        adapter.tick(False, None)
        adapter.controller.cancel_candidate.assert_called_once()
        chooser.close.assert_called_once()
        self.assertIsNone(adapter.chooser)
        self.assertEqual([], adapter.paths)

    def test_odd_work_area_uses_integer_qt_geometry(self):
        rows = [{"id": "primary", "primary": True, "rect": (0, 0, 1601, 901)}]
        cls = load_methods("win_app/phone_zone_qt.py", "PhoneZoneQt", ["tick", "_inside"],
                           {"phone_zone": phone_zone, "displays": lambda *_: rows})
        adapter = cls()
        adapter.app = SimpleNamespace(phone_zone_config=lambda: {"enabled": True})
        adapter.controller = Mock()
        adapter.controller.tick.return_value = {"state": "idle"}
        adapter.chooser, adapter._session_ids, adapter._session_refs = None, {}, {}
        adapter.allowed = lambda: True
        adapter.target = Mock()
        adapter.feedback = False
        adapter.tick(True, SimpleNamespace(x=lambda: 1450, y=lambda: 450))
        rectangle = adapter.target.setGeometry.call_args.args
        self.assertTrue(all(type(value) is int for value in rectangle), rectangle)
        self.assertEqual((1385, 414, 192, 72), rectangle)

    def test_unused_and_unpaired_phone_cannot_send_on_still_live_channel(self):
        for platform in ("mac", "qt"):
            with self.subTest(platform=platform):
                app = self.app(platform, outbound_caps=("files_v1", "files_v2"))
                self.entries[0]["in_use"] = False
                self.assertFalse(self.send(app, platform))
                self.entries.clear()
                self.assertFalse(self.send(app, platform))
                self.assertEqual([], self.outbound_frames)
                self.assertEqual([], self.inbound_frames)


if __name__ == "__main__":
    unittest.main()
