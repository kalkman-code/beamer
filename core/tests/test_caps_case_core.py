"""Core protocol caps_extra negotiation and receiver dispatch for caps_case (#64/PR #91),
input_language (#47/PR #53), clipboard_file_paste (#29), shared_pointer_v1 (#37),
cursor_centering (#77), and Wave 2 feature flags (#42, #24, #74)."""

import threading
import unittest

from core import feature_flags, keyboard_sync, protocol, return_edge
from core.tests.responder_harness import B, CAPS, HERE, Initiator, Machine, entry, wait_for
from core.tests.test_link import Side
from core.tests import made_up_time, waiting

EXTENDED_CAPS = (
    protocol.CAPS_CASE_CAPABILITY,
    protocol.INPUT_LANGUAGE_CAPABILITY,
    protocol.CLIPBOARD_FILE_PASTE_CAPABILITY,
    protocol.SHARED_POINTER_CAPABILITY,
)


@made_up_time.each_test
class CapsExtraNegotiationTests(unittest.TestCase):
    def test_new_capabilities_live_only_in_caps_extra_and_are_desktop_only(self):
        offered = (*CAPS, *EXTENDED_CAPS)
        for platform in ("macos", "windows", "linux"):
            with self.subTest(platform=platform):
                legacy = protocol.caps_for_peer(offered, platform, extended=False)
                extended = protocol.caps_for_peer(offered, platform, extended=True)
                for cap in EXTENDED_CAPS:
                    self.assertNotIn(cap, legacy)
                    self.assertIn(cap, extended)

                hello = protocol.hello_v6(HERE, "Desk", platform, "1.6.0", extended, 24820)
                welcome = protocol.welcome_v6(HERE, "Desk", platform, "1.6.0", extended, True)
                for frame, reader in ((hello, protocol.read_hello), (welcome, protocol.read_welcome)):
                    for cap in EXTENDED_CAPS:
                        self.assertNotIn(cap, frame["data"]["caps"])
                        self.assertIn(cap, frame["data"]["caps_extra"])
                    parsed = reader(frame)
                    for cap in EXTENDED_CAPS:
                        self.assertIn(cap, parsed["caps"])
                # Legacy peers without caps_extra never see extension-only capabilities.
                seen_legacy = protocol.caps_seen_by_peer(extended, {})
                for cap in EXTENDED_CAPS:
                    self.assertNotIn(cap, seen_legacy)

        for mobile in ("ios", "android"):
            with self.subTest(platform=mobile):
                extended_mobile = protocol.caps_for_peer(offered, mobile, extended=True)
                for cap in EXTENDED_CAPS:
                    self.assertNotIn(cap, extended_mobile)

    def test_outbound_link_strips_unnegotiated_input_language_and_shared_pointer_fields(self):
        side = Side()
        outbound = side.link()
        outbound._live = True
        outbound.peer_id = protocol.id_text(HERE)
        outbound._caps = frozenset(CAPS)
        outbound._own_caps = frozenset((*CAPS, *EXTENDED_CAPS))
        outbound._stall.set()

        self.assertTrue(outbound.post(protocol.focus_v6(
            1, HERE, shared_pointer=True, origin=B, input_language="ru")))
        self.assertNotIn("shared_pointer", outbound._outbox[-1]["data"])
        self.assertNotIn("origin", outbound._outbox[-1]["data"])
        self.assertNotIn("input_language", outbound._outbox[-1]["data"])

        # MSG_INPUT_LANGUAGE dropped silently without capability.
        before = len(outbound._outbox)
        self.assertTrue(outbound.send_input(protocol.input_language_msg("ru")))
        self.assertEqual(len(outbound._outbox), before)

        # Key message keeps key/us while stripping unnegotiated input_language and origin.
        key_msg = protocol.key_msg("keydown", "a", us="a")
        key_msg["data"]["input_language"] = "ru"
        key_msg["data"]["origin"] = protocol.id_text(B)
        self.assertTrue(outbound.send_input(key_msg))
        queued = outbound._outbox[-1]["data"]
        self.assertEqual(queued["key"], "a")
        self.assertNotIn("input_language", queued)
        self.assertNotIn("origin", queued)

        # MSG_SHARED_FOCUS refused when capability is missing.
        self.assertFalse(outbound.post(protocol.shared_focus_msg(HERE, B, 1)))

    def test_wave2_feature_flags_enabled(self):
        self.assertIs(feature_flags.NATIVE_LINUX_PACKAGES_ENABLED, True)
        self.assertIs(feature_flags.LOCAL_CONTROL_ENABLED, True)
        self.assertIs(feature_flags.MULTI_INTERFACE_FAILOVER_ENABLED, True)


@made_up_time.each_test
class CapsCaseReceiverTests(unittest.TestCase):
    def _run_pair(self, receiver_caps, sender_caps, *, with_cased=True):
        machine = Machine([entry(B, "Peer")], caps=receiver_caps).start()
        self.addCleanup(machine.stop)
        cased = []
        if with_cased:
            machine.injector.inject_cased_key = lambda key, down, us=None: cased.append((key, down, us))
        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake(link.hello(caps=sender_caps))
        route = link.take()
        self.assertEqual(link.answer(route)[0], protocol.MSG_ACCEPT)
        link.input(protocol.key_msg("keydown", "K", us="k"))
        self.assertIsNotNone(link.acked(link.input(protocol.key_msg("keyup", "K", us="k"))))
        return machine, link, cased

    def test_mutual_caps_case_routes_to_inject_cased_key(self):
        both = [*CAPS, protocol.CAPS_CASE_CAPABILITY]
        machine, _link, cased = self._run_pair(both, both)
        self.assertEqual(cased, [("K", True, "k"), ("K", False, "k")])
        self.assertEqual(machine.injected(), [])

    def test_missing_caps_case_on_either_side_uses_legacy_inject_key(self):
        both = [*CAPS, protocol.CAPS_CASE_CAPABILITY]
        for recv_caps, send_caps in ((both, list(CAPS)), (list(CAPS), both)):
            with self.subTest(recv="caps_case" in recv_caps, send="caps_case" in send_caps):
                machine, _link, cased = self._run_pair(recv_caps, send_caps)
                self.assertEqual(cased, [])
                self.assertEqual(machine.injected(), [("key", "K", True), ("key", "K", False)])

    def test_injector_without_inject_cased_key_falls_back_to_inject_key(self):
        both = [*CAPS, protocol.CAPS_CASE_CAPABILITY]
        machine, _link, _cased = self._run_pair(both, both, with_cased=False)
        self.assertEqual(machine.injected(), [("key", "K", True), ("key", "K", False)])

    def test_held_key_release_on_let_go_uses_inject_cased_key(self):
        both = [*CAPS, protocol.CAPS_CASE_CAPABILITY]
        machine = Machine([entry(B, "Peer")], caps=both).start()
        self.addCleanup(machine.stop)
        cased = []
        machine.injector.inject_cased_key = lambda key, down, us=None: cased.append((key, down, us))
        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake(link.hello(caps=both))
        route = link.take()
        self.assertEqual(link.answer(route)[0], protocol.MSG_ACCEPT)
        self.assertIsNotNone(link.acked(link.input(protocol.key_msg("keydown", "A", us="a"))))
        link.let_go()
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))
        self.assertTrue(wait_for(lambda: len(cased) == 2))
        self.assertEqual(cased, [("A", True, "a"), ("A", False, "a")])


@made_up_time.each_test
class InputLanguageReceiverTests(unittest.TestCase):
    def test_input_language_protocol_validation(self):
        msg = protocol.input_language_msg("ru", seq=4)
        self.assertEqual(protocol.read_input(msg),
                         {"type": protocol.MSG_INPUT_LANGUAGE, "seq": 4, "language": "ru", "input_language": "ru"})
        with self.assertRaises(ValueError):
            protocol.input_language_msg("RU")
        with self.assertRaises(ValueError):
            protocol.input_language_msg("english")
        self.assertIsNone(protocol.read_input({"type": protocol.MSG_INPUT_LANGUAGE, "data": {"seq": 1, "language": "123"}}))

        focus = protocol.focus_v6(1, HERE, input_language="en")
        parsed = protocol.read_focus(focus, HERE)
        self.assertFalse(parsed["malformed"])
        self.assertEqual(parsed["input_language"], "en")

        bad_focus = protocol.focus_v6(1, HERE, input_language="INVALID")
        self.assertTrue(protocol.read_focus(bad_focus, HERE)["malformed"])

    def test_receiver_dispatches_layout_sync_asynchronously_without_blocking_input(self):
        lang_caps = [*CAPS, protocol.INPUT_LANGUAGE_CAPABILITY]
        machine = Machine([entry(B, "Peer")], caps=lang_caps).start()
        self.addCleanup(machine.stop)
        machine.responder.keyboard_sync = True

        started = threading.Event()
        release = threading.Event()
        switched = []

        def slow_select(code):
            started.set()
            release.wait(2.0)
            switched.append(code)
            return True

        switcher = keyboard_sync.AsyncLayoutSwitcher(slow_select)
        self.addCleanup(switcher.close)
        machine.responder._layout_switcher = switcher

        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake(link.hello(caps=lang_caps))

        # Focus carries input_language='ru'; slow OS call runs off-thread while key input proceeds!
        link.send(protocol.focus_v6(1, HERE, input_language="ru"))
        self.assertEqual(link.answer(1)[0], protocol.MSG_ACCEPT)
        self.assertTrue(waiting.happened(started))

        # Keypress injects immediately while slow_select is still blocked!
        self.assertIsNotNone(link.acked(link.input(protocol.key_msg("keydown", "a", us="a"))))
        self.assertIn(("key", "a", True), machine.injected())

        # Explicit MSG_INPUT_LANGUAGE coalesces and switches to 'en' once slow_select finishes.
        self.assertIsNotNone(link.acked(link.input(protocol.input_language_msg("en"))))
        release.set()
        self.assertTrue(switcher.flush(2.0))
        self.assertEqual(switched, ["ru", "en"])

    def test_layout_sync_respects_opt_in_toggle_and_capability(self):
        lang_caps = [*CAPS, protocol.INPUT_LANGUAGE_CAPABILITY]
        machine = Machine([entry(B, "Peer")], caps=lang_caps).start()
        self.addCleanup(machine.stop)
        switched = []
        switcher = keyboard_sync.AsyncLayoutSwitcher(lambda code: switched.append(code) or True)
        self.addCleanup(switcher.close)
        machine.responder._layout_switcher = switcher
        # keyboard_sync defaults to False.
        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake(link.hello(caps=lang_caps))
        link.send(protocol.focus_v6(1, HERE, input_language="ru"))
        self.assertEqual(link.answer(1)[0], protocol.MSG_ACCEPT)
        self.assertIsNotNone(link.acked(link.input(protocol.input_language_msg("en"))))
        self.assertTrue(switcher.flush(1.0))
        self.assertEqual(switched, [])


@made_up_time.each_test
class CursorCenteringReceiverTests(unittest.TestCase):
    def test_cursor_centering_modes_across_edge_shortcut_and_resume_arrivals(self):
        machine = Machine([entry(B, "Peer")]).start()
        self.addCleanup(machine.stop)
        # FakeDesktop default monitor is Rect(0, 0, 1920, 1080) -> centre (960, 540).
        centre = return_edge.monitor_centre(machine.desktop.monitors()[0])

        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake()

        # Mode 'off': shortcut leaves pointer at (123, 456); edge lands at edge.
        machine.responder.cursor_centering = "off"
        machine.desktop.cursor = (123, 456)
        link.send(protocol.focus_v6(1, HERE))
        self.assertEqual(link.answer(1)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.responder._arriving_visit is None))
        self.assertEqual(machine.desktop.cursor, (123, 456))
        link.send(protocol.focus_v6(2, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))

        # Mode 'shortcut': shortcut centres cursor, edge arrival stays on edge.
        machine.responder.cursor_centering = "shortcut"
        machine.desktop.cursor = (123, 456)
        link.send(protocol.focus_v6(3, HERE))
        self.assertEqual(link.answer(3)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.desktop.cursor == centre))
        link.send(protocol.focus_v6(4, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))

        link.send(protocol.focus_v6(5, HERE, edge="left", offset=0.25))
        self.assertEqual(link.answer(5)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.desktop.cursor[0] == 0))
        link.send(protocol.focus_v6(6, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))

        # Mode 'always': both edge and shortcut centre cursor, while resume=True keeps pointer untouched!
        machine.responder.cursor_centering = "always"
        machine.desktop.cursor = (200, 200)
        link.send(protocol.focus_v6(7, HERE, edge="left", offset=0.25))
        self.assertEqual(link.answer(7)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.desktop.cursor == centre))
        link.send(protocol.focus_v6(8, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))

        machine.desktop.cursor = (333, 444)
        link.send(protocol.focus_v6(9, HERE, resume=True))
        self.assertEqual(link.answer(9)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.responder._arriving_visit is None))
        self.assertEqual(machine.desktop.cursor, (333, 444))

    def test_centre_pointer_on_leave_parks_on_clean_release_and_respects_guards(self):
        left = return_edge.Rect(0, 0, 1920, 1080)
        right = return_edge.Rect(1920, 0, 2560, 1440)
        machine = Machine([entry(B, "Peer")]).start()
        self.addCleanup(machine.stop)
        machine.desktop._monitors = [left, right]

        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake()

        # Default off: pointer remains at the edge when control returns to the peer.
        self.assertFalse(machine.responder._centre_pointer_on_leave_enabled())
        machine.desktop.cursor = (10, 500)
        link.send(protocol.focus_v6(1, HERE))
        self.assertEqual(link.answer(1)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.responder._arriving_visit is None))
        machine.desktop.cursor = (0, 500)
        link.send(protocol.focus_v6(2, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))
        self.assertEqual(machine.desktop.cursor, (0, 500))

        # Enabled: while this computer is still being controlled, pointer is untouched;
        # when control leaves from monitor 2, pointer parks at monitor 2's centre (3200, 720).
        machine.responder.centre_pointer_on_leave = True
        machine.desktop.cursor = (4479, 400)
        link.send(protocol.focus_v6(3, HERE))
        self.assertEqual(link.answer(3)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.responder._arriving_visit is None))
        self.assertEqual(machine.desktop.cursor, (4479, 400))
        link.send(protocol.focus_v6(4, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None and machine.desktop.cursor == (3200, 720)))

        # Leaving from monitor 1 parks at monitor 1's centre (960, 540), with zones disarmed.
        machine.desktop.cursor = (0, 250)
        link.send(protocol.focus_v6(5, HERE))
        self.assertEqual(link.answer(5)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.responder._arriving_visit is None))
        machine.desktop.cursor = (0, 250)
        link.send(protocol.focus_v6(6, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None and machine.desktop.cursor == (960, 540)))
        self.assertEqual(machine.responder._armed, [])

        # Keyboard-only visit never moves the local pointer when control leaves.
        machine.desktop.cursor = (123, 456)
        kb_focus = protocol.focus_v6(7, HERE)
        kb_focus["data"]["inputs"] = "keyboard"
        link.send(kb_focus)
        self.assertEqual(link.answer(7)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.responder._arriving_visit is None))
        link.send(protocol.focus_v6(8, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))
        self.assertEqual(machine.desktop.cursor, (123, 456))

        # Stale leave callback must never fight a newer arrival's Pointer landing.
        machine.responder.cursor_centering = "off"
        link.send(protocol.focus_v6(9, HERE, edge="left", offset=0.25))
        self.assertEqual(link.answer(9)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.desktop.cursor[0] == 0))
        landed = machine.desktop.cursor
        machine.responder._park_on_leave(machine.responder._visit - 1)
        self.assertEqual(machine.desktop.cursor, landed)

        # Windows desktop callback path (set_cursor_position_with_callback) runs with place_if_current.
        callback_calls = []

        def place_cb(x, y, on_placed=None, *, place_if_current=None):
            def do():
                machine.desktop.set_cursor_position(x, y)
                callback_calls.append((x, y))
                if on_placed is not None:
                    on_placed()
                return True
            if place_if_current is not None:
                place_if_current(do)
            else:
                do()

        machine.desktop.set_cursor_position_with_callback = place_cb
        link.send(protocol.focus_v6(10, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None and (960, 540) in callback_calls))
        self.assertEqual(machine.desktop.cursor, (960, 540))


if __name__ == "__main__":
    unittest.main()
