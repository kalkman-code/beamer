"""Actual hook dispatch and sender against a synthetic receiver over loopback."""

import ast
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from typing import Optional

from app_config import Config
import capture_win
from links_rig import Rig, make_config
import sender
from core import media_key_policy, protocol, receiver
from core.capture_types import DeadKey, TextInput
from core.tests import responder_harness as h
from core.tests.app_methods import load_methods


Application = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                           ["_configure_trigger", "_on_hook_key", "toggle_pause", "toggle_redirect",
                            "_beam_physical", "_beam_input_fenced"],
                           dict(Config=Config, Optional=Optional, TextInput=TextInput,
                                DeadKey=DeadKey, OWN_PLATFORM="windows",
                                capture_win=capture_win, time=time))


def policy_callbacks(app):
    """Retain the constructor's real policy wiring without constructing a Qt window."""
    tree = ast.parse((Path(__file__).parents[1] / "kvm_bridge_win.py").read_text(encoding="utf-8"))
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name) and node.func.id == "LinkResponder")
    return {item.arg: eval(compile(ast.Expression(item.value), "kvm_bridge_win.py", "eval"),
                           {"self": app, "media_key_policy": media_key_policy})
            for item in call.keywords if item.arg in (
                "media_keys_allowed", "media_keys_send_allowed", "media_keys_follow_pointer",
                "key_route_links", "away")}


class MediaHomeRoutingTests(unittest.TestCase):
    def pair(self, policy, negotiated_hold=False, receiver_policy="follow"):
        caps = [cap for cap in h.CAPS if cap != protocol.CROSSING_HOLD_CAPABILITY]
        if negotiated_hold:
            caps.append(protocol.CROSSING_HOLD_CAPABILITY)
        machine = h.Machine([h.entry(h.B, "Near", platform="windows")], caps=caps).start()
        self.addCleanup(machine.stop)
        machine.responder._media_keys_allowed = lambda: media_key_policy.permits_receive(receiver_policy)
        settings = h.Settings([h.entry(h.HERE, "Far", token=h.TOKENS[h.B],
                                     host="127.0.0.1", port=machine.port, platform="macos")], own=h.B)
        book = receiver.PeerBook(settings.load, settings.save)
        link = sender.LinkSender(book, lambda: {"id": h.B, "name": "Near", "platform": "windows",
            "app": "1.6.0", "caps": caps, "port": 24820},
            desktop=h.FakeDesktop(h.MONITORS, (500, 500)), clipboard=h.FakeClipboard("near"),
            is_local=lambda host: False, arrival_callback=lambda *args: None,
            status_callback=lambda *args: None)
        link.driven = lambda: False
        link.on_alert = lambda *args: None
        link.start(make_config(machine_id=protocol.id_text(h.B), media_policy=policy))
        self.addCleanup(link.stop)
        self.assertTrue(h.wait_for(lambda: link.connected, 5), link.status)
        self.assertTrue(link.set_redirecting(True))
        self.assertTrue(h.wait_for(lambda: machine.responder.owner == h.B
                                  and link._owner._wait is None
                                  and not link._owner.crossing_hold_pending))
        app = Application()
        app.beam_endpoint = None
        app._config = link._config
        app.sender = link
        app.server = h.Machine([]).responder
        callbacks = policy_callbacks(app)
        app.server._away = callbacks["away"]
        app.server._key_route_links = callbacks["key_route_links"]
        app.server._media_keys_send_allowed = callbacks["media_keys_send_allowed"]
        app.server._media_keys_allowed = callbacks["media_keys_allowed"]
        app.server._media_keys_follow_pointer = callbacks["media_keys_follow_pointer"]
        app._beam_capture = None
        app._trigger = capture_win.Trigger()
        app._configure_trigger(app._config)
        app._refresh_tray_state = app._refresh_pause_controls = app._refresh_window = lambda: None
        return app, machine

    def test_media_stays_on_windows_when_the_mac_declines_keyboard_media(self):
        app, machine = self.pair("follow", receiver_policy="local")
        for name, vk in (("volume_up", 0xAF), ("media_play_pause", 0xB3)):
            with self.subTest(key=name):
                consumed = [app._on_hook_key(name, down, vk) for down in (True, False)]
                self.barrier(app)
                self.assertEqual(self.seen(machine), [])
                self.assertEqual(consumed, [False, False])
        machine.responder._media_keys_allowed = lambda: True
        machine.responder.key_routes_changed()
        self.barrier(app)
        for down in (True, False):
            self.assertTrue(app._on_hook_key("volume_up", down, 0xAF))
        self.barrier(app)
        self.assertEqual(self.seen(machine), [("key", "volume_up", True), ("key", "volume_up", False)])

    def test_follow_pointer_ignores_fixed_media_destination_when_pointer_is_home(self):
        app, machine = self.pair("follow")
        peer_id = protocol.id_text(h.HERE)
        app._config.key_routes = {"media_play_pause": peer_id}
        app._config.key_route_sources = {"media_play_pause": [protocol.id_text(h.B)]}
        sent = []
        target = SimpleNamespace(peer_id=peer_id, key_route_ready=lambda name: True, live=lambda: False,
            key_route_send=lambda name, down: sent.append((name, down)) or True)
        app.server._key_routes = lambda: app._config.key_routes
        app.server._key_route_sources = lambda: app._config.key_route_sources
        app.server._key_route_links = lambda: [target]
        for down in (True, False):
            self.assertTrue(app._on_hook_key("media_play_pause", down, 0xB3))
        self.barrier(app)
        self.assertEqual(self.seen(machine), [("key", "media_play_pause", True), ("key", "media_play_pause", False)])
        self.assertEqual(sent, [])
        self.home(app, machine, "control")
        before = self.seen(machine)
        for down in (True, False):
            self.assertFalse(app._on_hook_key("media_play_pause", down, 0xB3))
        self.barrier(app)
        self.assertEqual(self.seen(machine), before)
        self.assertEqual(sent, [])
        app.sender.stop()
        machine.stop()

    def barrier(self, app):
        self.assertTrue(h.wait_for(lambda: app.sender._outbound.unfinished_tasks == 0))
        link = next(iter(app.sender.links.key_route_links()))
        self.assertTrue(link.send_input(protocol.mousemove_msg(0, 0)))
        seq = link.last_sent_seq
        self.assertTrue(h.wait_for(lambda: link._last_ack_seq >= seq))

    @staticmethod
    def seen(machine):
        return [event for event in machine.injected() if event != ("move", 0, 0)]

    def home(self, app, machine, action):
        if action == "control":
            app.toggle_redirect()
        else:
            for key in ("ctrl", "alt", "shift"):
                app._on_hook_key(key, True)
            self.assertTrue(app._on_hook_key("h", True, 0x48))
            self.assertTrue(app._on_hook_key("h", False, 0x48))
            for key in ("ctrl", "alt", "shift"):
                app._on_hook_key(key, False)
        self.assertFalse(app.sender.redirecting)
        self.assertFalse(app.sender.keyboard_redirecting)
        self.assertFalse(app.sender.pointer_redirecting)
        self.assertFalse(app.sender.crossing_paused)
        self.assertIsNone(app.sender.owner)
        self.assertTrue(h.wait_for(lambda: machine.responder.owner is None))

    def test_media_has_one_destination_and_both_return_controls_restore_all_input(self):
        for policy in media_key_policy.POLICIES:
            for action in ("control", "chord"):
                with self.subTest(policy=policy, action=action):
                    app, machine = self.pair(policy)
                    remote = media_key_policy.permits_send(policy)
                    for down in (True, False):
                        self.assertEqual(app._on_hook_key("media_play_pause", down, 0xB3), remote)
                    self.barrier(app)
                    expected = [("key", "media_play_pause", down) for down in (True, False)] if remote else []
                    self.assertEqual(self.seen(machine), expected)
                    self.home(app, machine, action)
                    before = self.seen(machine)
                    for down in (True, False):
                        self.assertFalse(app._on_hook_key("media_play_pause", down, 0xB3))
                        self.assertFalse(app._on_hook_key("a", down, 0x41))
                        self.assertFalse(app.sender.on_button("left", down))
                    self.barrier(app)
                    self.assertEqual(self.seen(machine), before)
                    app.sender.stop()
                    machine.stop()

    def test_return_releases_media_held_on_the_peer(self):
        for action in ("control", "chord"):
            with self.subTest(action=action):
                app, machine = self.pair("follow", negotiated_hold=True)
                self.assertTrue(app._on_hook_key("media_play_pause", True, 0xB3))
                self.assertTrue(h.wait_for(lambda: ("key", "media_play_pause", True) in machine.injected()))
                app.toggle_pause()
                self.assertTrue(h.wait_for(lambda: app.sender.crossing_paused and machine.responder.crossing_held))
                self.home(app, machine, action)
                self.assertTrue(h.wait_for(lambda: ("key", "media_play_pause", False) in machine.injected()))
                app._on_hook_key("media_play_pause", False, 0xB3)
                self.assertFalse(app._on_hook_key("media_play_pause", True, 0xB3))
                self.assertFalse(app._on_hook_key("media_play_pause", False, 0xB3))
                self.barrier(app)
                self.assertEqual(self.seen(machine).count(("key", "media_play_pause", True)), 1)
                self.assertEqual(self.seen(machine).count(("key", "media_play_pause", False)), 1)
                app.sender.stop()
                machine.stop()

    def test_negotiated_hold_preserves_media_policy_ownership_and_held_presses(self):
        for policy in media_key_policy.POLICIES:
            with self.subTest(policy=policy):
                app, machine = self.pair(policy, negotiated_hold=True)
                remote = media_key_policy.permits_send(policy)
                self.assertEqual(app._on_hook_key("media_play_pause", True, 0xB3), remote)
                self.assertTrue(app._on_hook_key("a", True, 0x41))
                self.assertTrue(app.sender.on_button("left", True))
                self.barrier(app)
                before = self.seen(machine)
                expected = [("key", "media_play_pause", True)] if remote else []
                expected += [("key", "a", True), ("button", "left", True)]
                self.assertEqual(before, expected)
                for held in (True, False):
                    app.toggle_pause()
                    self.assertTrue(h.wait_for(lambda: app.sender.crossing_paused == held
                                               and machine.responder.crossing_held == held))
                    self.barrier(app)
                    self.assertTrue(app.sender.redirecting)
                    self.assertTrue(app.sender.keyboard_redirecting)
                    self.assertTrue(app.sender.pointer_redirecting)
                    self.assertEqual(app.sender.owner, h.HERE)
                    self.assertEqual(machine.responder.owner, h.B)
                    self.assertEqual(self.seen(machine), before)
                    for down in (True, False):
                        self.assertTrue(app._on_hook_key("b", down, 0x42))
                    self.barrier(app)
                    before += [("key", "b", True), ("key", "b", False)]
                    self.assertEqual(self.seen(machine), before)
                self.assertEqual(app._on_hook_key("media_play_pause", False, 0xB3), remote)
                self.assertTrue(app._on_hook_key("a", False, 0x41))
                self.assertTrue(app.sender.on_button("left", False))
                self.barrier(app)
                expected = before + ([("key", "media_play_pause", False)] if remote else [])
                expected += [("key", "a", False), ("button", "left", False)]
                self.assertEqual(self.seen(machine), expected)
                app.sender.stop()
                machine.stop()

    def test_receiving_policy_and_return_controls_release_the_driving_peer(self):
        for policy in media_key_policy.POLICIES:
            for action in ("control", "chord"):
                with self.subTest(policy=policy, action=action):
                    rig = Rig(media_policy=policy)
                    self.addCleanup(rig.sender.stop)
                    app = Application()
                    app.beam_endpoint = None
                    app._config, app.sender = rig.sender._config, rig.sender
                    machine = h.Machine([h.entry(h.B, "Source")]).start()
                    self.addCleanup(machine.stop)
                    app.server = machine.responder
                    callbacks = policy_callbacks(app)
                    app.server._media_keys_allowed = callbacks["media_keys_allowed"]
                    app.server._media_keys_send_allowed = callbacks["media_keys_send_allowed"]
                    app.sender.driven = lambda: app.server.driven
                    app.sender.send_peer_home = app.server.send_home
                    app._beam_capture = None
                    app._trigger = capture_win.Trigger()
                    app._configure_trigger(app._config)
                    app._refresh_tray_state = app._refresh_pause_controls = app._refresh_window = lambda: None
                    peer = h.Initiator(machine, h.B)
                    self.addCleanup(peer.close)
                    peer.handshake()
                    route = peer.take()
                    self.assertEqual(peer.answer(route), (protocol.MSG_ACCEPT,
                                     {"route": route, "crossing_local_held": False}))
                    for down in (True, False):
                        seq = peer.key("keydown" if down else "keyup", "media_play_pause")
                        self.assertIsNotNone(peer.acked(seq))
                    expected = [("key", "media_play_pause", down) for down in (True, False)]
                    keys = [event for event in machine.injected() if event[0] == "key"]
                    self.assertEqual(keys, expected if media_key_policy.permits_receive(policy) else [])
                    if action == "control":
                        self.assertTrue(app.server.send_home())
                    else:
                        for key in ("ctrl", "alt", "shift"):
                            app._on_hook_key(key, True)
                        self.assertTrue(app._on_hook_key("h", True, 0x48))
                    switch = peer.expect(protocol.MSG_SWITCH)
                    self.assertIsNotNone(switch)
                    self.assertEqual(switch["next"], protocol.id_text(h.B))
                    peer.let_go()
                    self.assertTrue(h.wait_for(lambda: not app.server.driven))
                    self.assertIsNone(app.server.owner)
                    peer.close()
                    machine.stop()
