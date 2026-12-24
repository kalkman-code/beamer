"""This PC's input going to its peers (WIRE.md sections 3 to 5): the zones, the owner's decisions
carried out, the key names, the clipboard and the way home, against links that only record."""

import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import links_rig
from links_rig import B, C, CAPS, HERE, Rig, edge_zone, make_config

import capture_win
import sender
from core import owner as owner_module
from core import protocol
from core.return_edge import Rect
from core.tests import made_up_time, pngs, waiting
from core.tests import responder_harness as harness

made_up_time.also.update({sender, links_rig})


def target_of(message):
    return protocol.read_id(message["data"]["target"])


@made_up_time.each_test
class DeadKeyRoutingTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.sender = self.rig.sender

    def test_composed_character_respects_the_receivers_text_capability(self):
        for caps in (CAPS, CAPS | {"text"}):
            rig = Rig()
            rig.links.caps_of[B] = caps
            rig.sender.set_redirecting(True)
            self.assertTrue(rig.sender.on_text("é", 0x45))
            events = [m for m in rig.sent(B) if m["type"] in protocol.INPUT_TYPES]
            if "text" in caps:
                self.assertEqual(events, [protocol.text_msg("é")])
            else:
                self.assertEqual(events, [{"type": kind, "data": {"key": "é"}}
                                          for kind in ("keydown", "keyup")])

    def test_a_dead_key_is_swallowed_only_while_its_peer_is_live(self):
        self.sender.set_redirecting(True)
        sent = list(self.rig.sent(B))
        self.assertTrue(self.sender.on_dead_key())
        self.assertEqual(self.rig.sent(B), sent)

        self.rig.links.up_set.discard(B)
        self.assertFalse(self.sender.on_dead_key())
        self.assertFalse(self.sender.redirecting)


@made_up_time.each_test
class EdgeTests(unittest.TestCase):
    """The outward crossing: the zone's model, the gate and the pin, which is everything the hook
    thread does per mouse move."""

    def setUp(self):
        self.rig = Rig()
        self.sender = self.rig.sender

    def test_a_push_against_the_edge_takes_the_peer_with_the_edge_and_offset(self):
        self.rig.push(4)
        self.assertTrue(self.sender.redirecting)
        focus = self.rig.sent(B, "focus")[0]["data"]
        self.assertEqual(target_of(focus and {"data": focus}), B)
        self.assertEqual(focus["edge"], "right")
        self.assertAlmostEqual(focus["offset"], 500 / 1080, places=3)
        self.assertEqual(focus["resistance_px"], 40)
        self.assertEqual(focus["reach"], [])

    def test_a_failed_cursor_read_skips_that_event_without_disabling_crossing(self):
        rig = Rig()
        reads = iter([PermissionError("access denied"), PermissionError("access denied")] + [(0, 500)] * 4)

        def cursor_position():
            result = next(reads)
            if isinstance(result, Exception):
                raise result
            return result

        rig.desktop.cursor_position = cursor_position
        with self.assertLogs("sender", level="WARNING") as logs:
            rig.push(1)
            rig.push(1)
            self.assertTrue(rig.sender.zone_models())
            rig.push(4)

        self.assertEqual(len(logs.records), 1)
        self.assertTrue(rig.sender.redirecting)

    def test_the_push_lights_the_edge_it_is_pressing(self):
        self.rig.push(4)
        self.assertTrue(self.rig.pressure)
        self.assertTrue(all(edge == "left" for edge, _p, _c, _part in self.rig.pressure))
        self.assertTrue(self.rig.pressure[-1][2])

    def test_part_of_the_edge_lights_only_the_third_it_is_pushing(self):
        rig = Rig(cursor=(0, 900), zones=[edge_zone(B, kind="part", parts=["middle", "end"])])
        rig.push(4)
        self.assertEqual({(edge, part) for edge, _p, _c, part in rig.pressure}, {("left", "end")})

    def test_the_third_is_measured_on_the_pointers_own_display(self):
        # The left display runs 200 to 1280 of a 1440-tall desktop: 1000 is its end third, though
        # on the desktop as a whole it would be the middle one.
        rig = Rig(cursor=(0, 1000), monitors=[Rect(0, 200, 1920, 1080), Rect(1920, 0, 2560, 1440)],
                  zones=[edge_zone(B, kind="part", parts=["end"])])
        rig.push(4)
        self.assertEqual({part for _e, _p, _c, part in rig.pressure}, {"end"})

    def test_the_whole_edge_names_no_third(self):
        self.rig.push(4)
        self.assertEqual({part for _e, _p, _c, part in self.rig.pressure}, {None})

    def test_a_push_away_from_the_edge_never_crosses(self):
        self.rig.push(10, dx=20)
        self.assertFalse(self.sender.redirecting)

    def test_a_pointer_off_the_edge_never_crosses(self):
        self.rig.desktop.cursor = (900, 500)
        self.rig.push(10)
        self.assertFalse(self.sender.redirecting)

    def test_a_zone_that_is_off_never_crosses(self):
        rig = Rig(zones=[edge_zone(B, off=True)])
        rig.push(10)
        self.assertFalse(rig.sender.redirecting)

    def test_a_peer_that_does_not_accept_input_is_not_a_zone_to_cross_into(self):
        rig = Rig(up=())
        rig.bring_up(B, accepts=False)
        rig.push(10)
        self.assertFalse(rig.sender.redirecting)

    def test_a_zone_leads_to_its_own_peer(self):
        rig = Rig(
            entries=[harness.entry(B, "Mac", side="left"), harness.entry(C, "Other", side="top")],
            zones=[edge_zone(B), edge_zone(C)], up=(B, C), cursor=(900, 0),
        )
        rig.push(4, dx=0, dy=-20)
        self.assertEqual(rig.sender.owner, C)
        self.assertEqual(rig.sent(B, "focus"), [])

    def test_the_shortcut_can_be_turned_off_on_its_own(self):
        self.sender.update_config(make_config(crossing_methods=["edge"]))
        self.assertFalse(self.sender.shortcut_armed)
        self.sender.update_config(make_config(crossing_methods=["edge", "shortcut"]))
        self.assertTrue(self.sender.shortcut_armed)

    def test_a_held_edge_does_not_cross(self):
        self.sender.crossing_paused = True
        self.rig.push(10)
        self.assertFalse(self.sender.redirecting)

    def test_a_drag_to_the_edge_is_not_a_crossing(self):
        self.sender.on_button("left", True)
        self.rig.push(10)
        self.assertFalse(self.sender.redirecting)


@made_up_time.each_test
class CornerTests(unittest.TestCase):
    """The corner is for a machine whose whole edge is busy: it wants a diagonal push in an
    8-pixel box, and nothing else."""

    def setUp(self):
        zone = {"peer": harness.protocol.id_text(B), "kind": "corner", "corner": "top_left", "edge": "left"}
        self.rig = Rig(cursor=(0, 0), zones=[zone])

    def test_a_diagonal_push_in_the_corner_crosses_at_the_end_nearest_it(self):
        self.rig.push(4, -20, -20)
        self.assertTrue(self.rig.sender.redirecting)
        focus = self.rig.sent(B, "focus")[0]["data"]
        self.assertEqual((focus["edge"], focus["offset"]), ("right", 0.0))

    def test_the_push_names_its_corner_for_the_effects(self):
        self.rig.push(4, -20, -20)
        self.assertEqual({part for _e, _p, _c, part in self.rig.pressure}, {"top_left"})

    def test_a_straight_push_along_the_edge_does_not(self):
        self.rig.push(10, -20, 0)
        self.assertFalse(self.rig.sender.redirecting)

    def test_the_same_diagonal_away_from_the_corner_does_not(self):
        self.rig.desktop.cursor = (900, 500)
        self.rig.push(10, -20, -20)
        self.assertFalse(self.rig.sender.redirecting)


@made_up_time.each_test
class TakingTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.sender = self.rig.sender

    def test_the_shortcut_takes_the_first_peer_without_a_position(self):
        self.assertTrue(self.sender.set_redirecting(True))
        focus = self.rig.sent(B, "focus")[0]["data"]
        self.assertNotIn("edge", focus)
        self.assertEqual(focus["route"], 1)
        self.assertEqual(self.rig.redirects, [True])

    def test_a_link_ending_after_an_ack_stall_returns_pc_input_home(self):
        self.assertTrue(self.sender.set_redirecting(True))
        self.rig.drop(B)
        self.assertFalse(self.sender.redirecting)
        self.assertEqual(self.rig.redirects[-1], False)

    def test_the_clipboard_follows_the_take_and_goes_before_any_input(self):
        self.sender.set_redirecting(True)
        self.sender.on_key("a", True, 0x41, "a")
        kinds = [message["type"] for message in self.rig.sent(B)]
        self.assertEqual(kinds, ["focus", "clipboard", "keydown"])
        self.assertEqual(self.rig.sent(B, "clipboard")[0]["data"]["text"], "here")

    def test_input_method_keys_send_one_tap_and_never_enter_held_key_state(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.rig.flush()
        self.rig.links.sent.clear()
        self.assertTrue(self.sender.on_key("hangul", True, 0x15))
        self.assertTrue(self.sender.on_key("hangul", False, 0x15))
        messages = self.rig.sent(B)
        self.assertEqual([(item["type"], item["data"]["key"]) for item in messages],
                         [(protocol.MSG_KEYDOWN, "hangul"), (protocol.MSG_KEYUP, "hangul")])
        self.assertNotIn(0x15, self.sender._keys_down)
        self.assertNotIn((B, "hangul"), self.sender._sent_names)
        self.assertNotIn(0x15, self.sender._input_method_tap_releases)

    def test_input_method_key_pressed_at_home_is_released_at_home(self):
        self.assertFalse(self.sender.on_key("hanja", True, 0x19))
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.rig.flush()
        self.rig.links.sent.clear()
        self.assertFalse(self.sender.on_key("hanja", False, 0x19))
        self.assertEqual(self.rig.sent(B), [])

    def test_noncomposable_dead_key_sequence_is_sent_as_text(self):
        self.sender.set_redirecting(True)
        self.assertTrue(self.sender.on_text("§a", 0x41))
        self.assertEqual(self.rig.sent(B, protocol.MSG_TEXT)[0]["data"]["text"], "§a")

    def test_noncomposable_dead_key_text_releases_and_restores_remote_modifiers(self):
        self.sender.set_redirecting(True)
        self.rig.flush()
        self.rig.links.sent.clear()
        self.assertTrue(self.sender.on_key("shift", True, 0x10))

        self.assertTrue(self.sender.on_text("§A", 0x41))

        self.assertEqual(
            [message["type"] for message in self.rig.sent(B)],
            [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP, protocol.MSG_TEXT, protocol.MSG_KEYDOWN],
        )

    def test_temporary_text_release_keeps_the_held_modifier_wire_name_if_style_changes(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.sender.on_key("cmd", True, 0xA2)
        self.rig.flush()
        original = self.rig.sent(B, protocol.MSG_KEYDOWN)[0]["data"]["key"]
        physical = self.sender._keys_down[0xA2]

        released = self.sender._key_message(B, {"type": protocol.MSG_KEYUP, "data": dict(physical)}, preserve=True)
        self.sender.update_config(make_config(modifier_style="positional"))
        restored = self.sender._key_message(B, {"type": protocol.MSG_KEYDOWN, "data": dict(physical)})

        self.assertEqual((released["data"]["key"], restored["data"]["key"]), (original, original))

    def test_a_dropped_peer_forgets_held_key_names_before_reconnect(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.sender.on_key("ctrl", True, 0xA2)
        self.rig.flush()
        physical = self.sender._keys_down[0xA2]
        self.sender._forget_held(B)
        self.sender.update_config(make_config(modifier_style="positional"))
        pressed_again = self.sender._key_message(B, {"type": protocol.MSG_KEYDOWN, "data": dict(physical)})
        self.assertEqual(pressed_again["data"]["key"], "cmd")

    def test_an_image_too_large_to_decode_is_not_sent_but_the_text_is(self):
        for image, sent in ((pngs.png(), True), (pngs.png(16384, 16384), False)):
            with self.subTest(sent=sent):
                rig = Rig()
                rig.clipboard.image = image
                rig.sender.set_redirecting(True)
                data = rig.sent(B, "clipboard")[0]["data"]
                self.assertEqual(data["text"], "here")
                self.assertEqual("image" in data, sent)

    def test_a_peer_without_the_clipboard_capability_is_sent_none(self):
        self.rig.links.caps_of[B] = frozenset()
        self.sender.set_redirecting(True)
        self.assertEqual(self.rig.sent(B, "clipboard"), [])

    def test_the_clipboard_is_not_sent_again_when_nothing_changed_here(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.sender.set_redirecting(False)
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.assertEqual(len(self.rig.sent(B, "clipboard")), 1)
        self.rig.clipboard.text = "copied"
        self.rig.clipboard.stamp += 1
        self.sender.set_redirecting(False)
        self.sender.set_redirecting(True)
        self.assertEqual([m["data"]["text"] for m in self.rig.sent(B, "clipboard")], ["here", "copied"])

    def test_the_shortcut_with_no_link_up_says_so_and_stays(self):
        rig = Rig(up=())
        self.assertFalse(rig.sender.set_redirecting(True))
        self.assertFalse(rig.sender.redirecting)
        self.assertTrue(rig.alerts[-1].startswith("Cannot switch"))

    def test_a_refusal_brings_input_home_and_says_who_refused(self):
        self.sender.set_redirecting(True)
        self.rig.inbound(B, protocol.refuse_msg(1, "busy"))
        self.assertFalse(self.sender.redirecting)
        self.assertEqual(self.rig.alerts, ["Can't cross to Mac: it is driving another computer."])
        self.assertEqual(self.rig.redirects, [True, False])
        self.assertEqual(self.rig.arrivals, [])

    def test_a_refusal_names_the_machine_this_pcs_input_is_on(self):
        rig = Rig(entries=[harness.entry(B, "Mac", side="left"), harness.entry(C, "Desk", side="top")])
        rig.sender.set_redirecting(True)
        rig.inbound(B, protocol.refuse_msg(1, "busy", other=C))
        self.assertEqual(rig.alerts, ["Can't cross to Mac: it is driving Desk."])

    def test_the_shortcut_home_reports_where_the_pointer_is_and_lets_go(self):
        self.sender.set_redirecting(True)
        self.sender.set_redirecting(False)
        self.assertEqual(self.rig.arrivals, [(None, 0, 500)])
        targets = [target_of(m) for m in self.rig.sent(B, "focus")]
        self.assertEqual(targets, [B, HERE])
        self.assertEqual(self.rig.alerts, [])

    def test_no_answer_within_a_second_brings_input_home(self):
        clock = [1000.0]
        rig = Rig()
        rig.sender._clock = rig.sender._owner._clock = lambda: clock[0]
        rig.sender.set_redirecting(True)
        clock[0] += 1.1
        rig.sender.tick()
        self.assertFalse(rig.sender.redirecting)
        self.assertEqual(rig.alerts, ["Mac did not answer. Check that Beamer is open there and try again."])

    def test_the_link_dropping_brings_input_home(self):
        self.sender.set_redirecting(True)
        self.rig.drop(B)
        self.assertFalse(self.sender.redirecting)
        self.assertEqual(self.rig.alerts, ["Lost the link to Mac. Check that Beamer is open there. It will reconnect automatically."])

    def test_a_link_gone_quiet_is_noticed_by_the_next_keystroke(self):
        self.sender.set_redirecting(True)
        self.rig.links.up_set.discard(B)
        self.assertFalse(self.sender.on_key("a", True, 0x41, "a"))
        self.assertFalse(self.sender.redirecting)
        self.assertIn(B, self.rig.links.closed)

    def test_key_pressed_as_dead_link_drops_is_released_locally_after_reconnect(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.rig.links.up_set.discard(B)

        self.assertFalse(self.sender.on_key("alt", True, 0xA4))
        self.assertFalse(self.sender.redirecting)
        self.assertIn(("key", "alt"), self.sender._owner._here)

        self.rig.bring_up(B)
        self.assertTrue(self.sender.set_redirecting(True))
        self.rig.links.sent.clear()

        self.assertFalse(self.sender.on_key("alt", False, 0xA4))
        self.assertNotIn(("key", "alt"), self.sender._owner._here)
        self.assertEqual(self.rig.sent(B, protocol.MSG_KEYUP), [])

    def test_key_held_on_peer_when_link_goes_quiet_still_swallows_release(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.assertTrue(self.sender.on_key("a", True, 0x41, "a"))
        self.rig.links.up_set.discard(B)

        self.assertTrue(self.sender.on_key("a", False, 0x41, "a"))
        self.assertFalse(self.sender.redirecting)
        self.assertIn(B, self.rig.links.closed)

    def test_a_send_that_fails_brings_input_home(self):
        self.sender.set_redirecting(True)
        self.rig.links.fail_input = True
        self.sender.on_key("a", True, 0x41, "a")
        self.rig.flush()
        self.assertFalse(self.sender.redirecting)

    def test_a_driven_machine_sends_its_driver_home_before_it_drives(self):
        self.rig.driven = True
        self.assertTrue(self.sender.set_redirecting(True))
        self.assertEqual(self.rig.sent_home, [True])
        self.assertFalse(self.sender.redirecting)
        self.rig.driven = False
        self.sender._stop_event.wait(0.3)
        self.assertTrue(self.sender.redirecting)

    def test_a_push_while_driven_sends_the_driver_home_and_then_crosses(self):
        self.rig.driven = True
        self.rig.push(4)
        self.assertEqual(self.rig.sent_home, [True])
        self.rig.driven = False
        self.sender._stop_event.wait(0.3)
        self.assertTrue(self.sender.redirecting)
        self.assertEqual(self.rig.sent(B, "focus")[0]["data"]["edge"], "right")

    def test_a_take_that_lost_the_race_to_a_peers_take_stays_home(self):
        # Away is set before `driven` is read: when the peer's take was decided in between, both
        # machines go home.
        self.sender.driven = lambda: self.sender.redirecting
        self.assertFalse(self.sender._go(B))
        self.assertFalse(self.sender.redirecting)

    def test_a_peer_taking_this_pc_while_input_is_away_brings_it_home(self):
        self.sender.set_redirecting(True)
        self.sender.set_receiving(True)
        self.assertFalse(self.sender.redirecting)


@made_up_time.each_test
class NamingTests(unittest.TestCase):
    def test_duplicate_names_remain_names_without_exposing_peer_identity(self):
        rig = Rig(entries=[harness.entry(B, "Studio", side="left"), harness.entry(C, "Studio")], zones=[edge_zone(B)], up=())
        first, second = rig.sender._name(B), rig.sender._name(C)
        self.assertEqual((first, second), ("Studio", "Studio"))
        for peer, label in ((B, first), (C, second)):
            self.assertNotIn(protocol.id_text(peer), label)

    def test_a_machine_nobody_knows_is_the_other_machine(self):
        rig = Rig(up=())
        self.assertEqual(rig.sender._name(C), 'The other computer')


@made_up_time.each_test
class OnwardTests(unittest.TestCase):
    """A hand-over from the machine this PC's input is on (section 5)."""

    def setUp(self):
        self.rig = Rig(
            entries=[harness.entry(B, "Mac", side="left"), harness.entry(C, "Other", side="top")],
            zones=[edge_zone(B), edge_zone(C)], up=(B, C),
        )
        self.sender = self.rig.sender
        self.sender.set_redirecting(True)
        self.rig.accept_take(B)

    def switch(self, to, route=None, **where):
        route = self.sender._owner.route if route is None else route
        self.rig.inbound(B, protocol.switch_v6(route, to, **where))

    def test_the_reach_names_the_peers_this_pc_can_follow_to(self):
        focus = self.rig.sent(B, "focus")[0]["data"]
        self.assertEqual(focus["reach"], [protocol.id_text(C)])

    def test_a_switch_to_another_peer_takes_it_then_lets_the_first_go(self):
        self.switch(C, edge="right", offset=0.25)
        takes = self.rig.sent(C, "focus")
        self.assertEqual((takes[0]["data"]["edge"], takes[0]["data"]["offset"]), ("right", 0.25))
        self.assertEqual(self.sender.owner, B)
        self.rig.inbound(C, protocol.accept_msg(self.sender._owner.route))
        self.assertEqual(self.sender.owner, C)
        lets_go = [target_of(m) for m in self.rig.sent(B, "focus")]
        self.assertEqual(lets_go[-1], C)

    def test_input_typed_while_a_peer_is_asked_waits_and_goes_to_the_new_machine(self):
        self.switch(C)
        self.sender.on_key("a", True, 0x41, "a")
        self.assertEqual([m["type"] for m in self.rig.sent(C) if m["type"] != "focus"], [])
        self.rig.inbound(C, protocol.accept_msg(self.sender._owner.route))
        self.assertEqual([m["data"]["key"] for m in self.rig.sent(C, "keydown")], ["a"])

    def test_text_during_chained_handover_brackets_a_modifier_waiting_to_be_replayed(self):
        self.rig.links.caps_of[C] = CAPS | {"text"}
        self.switch(C)
        self.assertTrue(self.sender.on_key("shift", True, 0x10))
        self.assertTrue(self.sender.on_text("A", 0x41))

        self.rig.inbound(C, protocol.accept_msg(self.sender._owner.route))

        self.assertEqual(
            [message["type"] for message in self.rig.sent(C) if message["type"] in protocol.INPUT_TYPES],
            [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP, protocol.MSG_TEXT, protocol.MSG_KEYDOWN],
        )

    def test_text_replayed_after_a_refused_handover_brackets_the_current_machines_modifier(self):
        self.sender.on_key("shift", True, 0x10)
        self.rig.flush()
        self.switch(C)
        self.assertTrue(self.sender.on_text("^x", 0x58))

        self.rig.inbound(C, protocol.refuse_msg(self.sender._owner.route, "owned"))

        self.assertEqual(
            [message["type"] for message in self.rig.sent(B) if message["type"] in protocol.INPUT_TYPES],
            [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP, protocol.MSG_TEXT, protocol.MSG_KEYDOWN],
        )

    def test_text_replay_keeps_a_modifier_bracket_when_the_key_repeats_during_handover(self):
        self.sender.on_key("shift", True, 0x10)
        self.rig.flush()
        self.switch(C)
        self.assertTrue(self.sender.on_text("^x", 0x58))
        self.sender.on_key("shift", True, 0x10)

        self.rig.inbound(C, protocol.refuse_msg(self.sender._owner.route, "owned"))

        self.assertEqual(
            [message["type"] for message in self.rig.sent(B) if message["type"] in protocol.INPUT_TYPES],
            [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP, protocol.MSG_TEXT, protocol.MSG_KEYDOWN, protocol.MSG_KEYDOWN],
        )

    def test_a_switch_home_lands_the_pointer_and_reports_the_arrival(self):
        self.switch(HERE, edge="left", offset=0.5)
        self.assertFalse(self.sender.redirecting)
        self.assertEqual(self.rig.desktop.placed, [(0, 540)])
        self.assertEqual(self.rig.arrivals, [("left", 0, 540)])

    def test_a_takeover_comes_home_and_names_the_new_driver(self):
        message = protocol.switch_v6(self.sender._owner.route, HERE)
        message["data"]["taken_over_by"] = protocol.id_text(C)
        old_models = [model for _, model in self.sender._models]
        for model in old_models:
            model.armed = False
        self.rig.inbound(B, message)
        self.assertFalse(self.sender.redirecting)
        self.assertIsNone(self.sender._pin_point)
        self.assertEqual(self.rig.alerts, ["Other took over Mac"])
        self.assertEqual(self.rig.redirects[-1], False)
        self.assertTrue(self.sender._models)
        self.assertTrue(all(model.armed and model not in old_models for _, model in self.sender._models))

    def test_a_takeover_by_an_unknown_machine_uses_the_fallback_name(self):
        message = protocol.switch_v6(self.sender._owner.route, HERE)
        message["data"]["taken_over_by"] = protocol.id_text(bytes([99]) * 16)
        self.rig.inbound(B, message)
        self.assertEqual(self.rig.alerts, ["Another computer took over Mac"])

    def test_the_log_names_the_edge_input_lands_at_both_ways(self):
        with self.assertLogs(sender.LOGGER, "INFO") as said:
            self.switch(C, edge="right", offset=0.25)
            self.rig.inbound(C, protocol.accept_msg(self.sender._owner.route))
            self.rig.inbound(C, protocol.switch_v6(self.sender._owner.route, HERE, edge="left", offset=0.5))
        self.assertTrue(any("input is on Other, at its right edge" in line for line in said.output), said.output)
        self.assertTrue(any("input returned to this PC (switch), at its left edge" in line for line in said.output), said.output)

    def test_a_switch_home_with_no_position_reports_where_the_pointer_is(self):
        self.switch(HERE)
        self.assertEqual(self.rig.arrivals, [(None, 0, 500)])

    def test_the_peer_sending_the_input_back_by_its_edge_is_not_an_alert(self):
        self.switch(HERE, edge="left", offset=0.5)
        self.assertEqual(self.rig.alerts, [])

    def test_a_raising_arrival_callback_only_logs(self):
        def boom(edge, x, y):
            raise RuntimeError("effect fell over")

        self.sender._arrival_callback = boom
        with self.assertLogs(sender.LOGGER, "ERROR"):
            self.switch(HERE, edge="left", offset=0.5)
        self.assertTrue(self.rig.desktop.placed)

    def test_a_hand_over_given_up_before_its_answer_closes_that_peers_link(self):
        # Its accept may still be on the way: the close is what ends that ownership (WIRE.md
        # section 5). Abandoned by the shortcut home here; the owner's tests cover every way.
        self.switch(C)
        self.assertEqual(self.rig.links.closed, [])
        self.sender.set_redirecting(False)
        self.rig.flush()
        self.assertEqual(self.rig.links.closed, [C])
        self.assertFalse(self.sender.redirecting)

    def test_a_hand_over_given_up_when_the_outbound_queue_is_full_still_closes_that_peers_link(self):
        # The close cannot wait in a queue that has no room: C would stay owned by nobody driving.
        self.switch(C)
        self.sender._outbound = queue.Queue(maxsize=1)
        self.sender._outbound.put_nowait(owner_module.Send(B, protocol.ping_msg()))
        self.sender.set_redirecting(False)
        self.assertIn(C, self.rig.links.closed)

    def test_a_peer_that_cannot_be_reached_leaves_the_input_where_it_is(self):
        self.switch(C)
        self.rig.inbound(C, protocol.refuse_msg(self.sender._owner.route, "owned"))
        self.assertEqual(self.sender.owner, B)
        self.assertEqual(self.rig.alerts[-1], "Can't cross to Other: another computer is driving it.")
        # And the machine in the way, named when the refusal says which one.
        self.sender._owner._left_out.clear()
        self.rig.drop(C)
        self.rig.bring_up(C)
        self.switch(C)
        self.rig.inbound(C, protocol.refuse_msg(self.sender._owner.route, "owned", other=B))
        self.assertEqual(self.rig.alerts[-1], "Can't cross to Other: it is being driven from Mac.")


@made_up_time.each_test
class KeyTests(unittest.TestCase):
    """Keys leave as the key table names them for the peer's platform (WIRE.md section 7)."""

    def setUp(self):
        # These are Windows virtual keys, and the Windows key's shortcuts are this PC's own: the
        # sender as Windows runs it, whichever machine runs the suite.
        for name, value in (("sys", SimpleNamespace(platform="win32")), ("OWN_PLATFORM", "windows")):
            patcher = mock.patch.object(sender, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.rig = Rig()
        self.sender = self.rig.sender
        self.sender.set_redirecting(True)
        self.rig.accept_take()

    def keys(self):
        return [(m["type"], m["data"]["key"]) for m in self.rig.sent(B) if m["type"] in ("keydown", "keyup")]

    def test_ctrl_goes_to_a_mac_as_cmd_in_the_semantic_style(self):
        # The capture calls the physical Ctrl "cmd".
        self.sender.on_key("cmd", True, 0xA2)
        self.sender.on_key("c", True, 0x43, "c")
        self.sender.on_key("c", False, 0x43, "c")
        self.sender.on_key("cmd", False, 0xA2)
        self.assertEqual(self.keys(), [("keydown", "cmd"), ("keydown", "c"), ("keyup", "c"), ("keyup", "cmd")])

    def test_the_windows_key_goes_to_a_mac_as_ctrl_in_the_semantic_style(self):
        self.sender.on_key("ctrl", True, 0x5B)
        self.assertEqual(self.keys(), [])
        self.sender.on_key("ctrl", False, 0x5B)
        self.assertEqual(self.keys(), [("keydown", "ctrl"), ("keyup", "ctrl")])

    def test_a_click_or_scroll_with_the_windows_key_down_carries_it_as_the_mac_modifier(self):
        def sent():
            return [m["type"] for m in self.rig.sent(B)
                    if m["type"] in ("keydown", "keyup", "mousedown", "mouseup", "scroll")]

        self.sender.on_key("ctrl", True, 0x5B)
        self.sender.on_button("left", True)
        self.assertEqual(sent(), ["keydown", "mousedown"])
        self.sender.on_button("left", False)
        self.sender.on_key("ctrl", False, 0x5B)
        self.assertEqual(sent()[2:], ["mouseup", "keyup"])
        self.sender.on_key("ctrl", True, 0x5B)
        self.sender.on_wheel(1, 0)
        self.assertEqual(sent()[4:], ["keydown", "scroll"])

    def test_windows_key_after_click_can_be_used_for_a_shortcut_without_sticking(self):
        self.sender.on_key("ctrl", True, 0x5B)
        self.sender.on_button("left", True)
        self.sender.on_button("left", False)
        self.sender.on_key("s", True, 0x53, "s")
        self.sender.on_key("s", False, 0x53, "s")
        self.sender.on_key("ctrl", False, 0x5B)
        self.assertEqual(self.keys(), [
            ("keydown", "ctrl"), ("keyup", "ctrl"),
            ("keydown", "spotlight"), ("keyup", "spotlight"),
        ])

    def test_windows_search_and_dictation_shortcuts_become_mac_intents(self):
        for vk, key in ((0x53, "s"), (0x48, "h")):
            self.sender.on_key("ctrl", True, 0x5B)
            self.sender.on_key(key, True, vk, key)
            self.sender.on_key(key, False, vk, key)
            self.sender.on_key("ctrl", False, 0x5B)
        self.assertEqual(self.keys(), [
            ("keydown", "spotlight"), ("keyup", "spotlight"),
            ("keydown", "dictation"), ("keyup", "dictation"),
        ])

    def test_right_windows_key_shortcuts_become_mac_intents(self):
        self.sender.on_key("ctrl_r", True, 0x5C)
        self.sender.on_key("s", True, 0x53, "s")
        self.sender.on_key("s", False, 0x53, "s")
        self.sender.on_key("ctrl_r", False, 0x5C)
        self.assertEqual(self.keys(), [("keydown", "spotlight"), ("keyup", "spotlight")])

    def test_windows_shortcuts_map_safely_to_linux_or_are_dropped(self):
        self.rig = Rig(entries=[harness.entry(B, "Linux", platform="linux", side="left")])
        self.sender = self.rig.sender
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        for key, vk in (("s", 0x53), ("h", 0x48), ("n", 0x4E)):
            self.sender.on_key("ctrl", True, 0x5B)
            self.sender.on_key(key, True, vk, key)
            self.sender.on_key(key, False, vk, key)
            self.sender.on_key("ctrl", False, 0x5B)
        self.assertEqual(self.keys(), [("keydown", "spotlight"), ("keyup", "spotlight")])

    def test_windows_notifications_shortcut_is_dropped_instead_of_becoming_control_n(self):
        self.sender.on_key("ctrl", True, 0x5B)
        self.sender.on_key("n", True, 0x4E, "n")
        self.sender.on_key("n", False, 0x4E, "n")
        self.sender.on_key("ctrl", False, 0x5B)
        self.assertEqual(self.keys(), [])

    def test_windows_shift_search_remains_a_physical_shortcut(self):
        self.sender.on_key("ctrl", True, 0x5B)
        self.sender.on_key("shift", True, 0xA0)
        self.sender.on_key("S", True, 0x53, "s")
        self.sender.on_key("S", False, 0x53, "s")
        self.sender.on_key("shift", False, 0xA0)
        self.sender.on_key("ctrl", False, 0x5B)
        self.assertNotIn(("keydown", "spotlight"), self.keys())

    def test_positional_keeps_each_key_in_its_place(self):
        self.sender.update_config(make_config(modifier_style="positional"))
        self.sender.on_key("cmd", True, 0xA2)
        self.sender.on_key("ctrl", True, 0x5B)
        self.sender.on_key("ctrl", False, 0x5B)
        self.assertEqual(self.keys(), [("keydown", "ctrl"), ("keydown", "cmd"), ("keyup", "cmd")])

    def test_mac_layout_sends_both_sides_of_each_modifier_to_the_mac_key(self):
        self.sender.update_config(make_config(modifier_style="mac_layout"))
        for name, vk in (("cmd", 0xA2), ("cmd_r", 0xA3), ("ctrl", 0x5B), ("ctrl_r", 0x5C),
                         ("alt", 0xA4), ("alt_r", 0xA5)):
            self.sender.on_key(name, True, vk)
            self.sender.on_key(name, False, vk)
        self.assertEqual(
            self.keys(),
            [(kind, key) for key in ("ctrl", "ctrl_r", "alt", "alt_r", "cmd", "cmd_r")
             for kind in ("keydown", "keyup")],
        )

    def test_to_another_pc_every_key_goes_as_itself(self):
        rig = Rig(entries=[harness.entry(B, "Other PC", platform="windows", side="left")])
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.sender.on_key("cmd", True, 0xA2)
        rig.sender.on_key("ctrl", True, 0x5B)
        self.assertEqual([m["data"]["key"] for m in rig.sent(B, "keydown")], ["ctrl", "cmd"])

    def test_a_peer_of_no_known_platform_is_a_pc_and_gets_every_key_as_itself(self):
        # WIRE.md section 7: the PC family is Windows, Linux, Android and any unknown platform.
        unknown = harness.entry(B, "Something", side="left")
        del unknown["platform"]
        rig = Rig(entries=[unknown])
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.sender.on_key("cmd", True, 0xA2)
        rig.sender.on_key("ctrl", True, 0x5B)
        self.assertEqual([m["data"]["key"] for m in rig.sent(B, "keydown")], ["ctrl", "cmd"])

    def test_a_release_repeats_the_name_its_press_went_under(self):
        self.sender.on_key("A", True, 0x41, "a")
        self.sender.on_key("a", False, 0x41, "a")
        self.assertEqual(self.keys(), [("keydown", "A"), ("keyup", "A")])

    def test_us_travels_with_a_character(self):
        self.sender.on_key("с", True, 0x43, "c")
        self.assertEqual(self.rig.sent(B, "keydown")[0]["data"], {"key": "с", "us": "c"})

    def test_a_media_key_is_not_sent_to_a_peer_that_does_not_take_them(self):
        self.assertFalse(self.sender.on_key("volume_up", True, 0xAF))
        self.assertFalse(self.sender.on_key("volume_up", False, 0xAF))
        self.assertEqual(self.keys(), [])
        self.sender.update_config(make_config(media_policy="send"))
        self.rig.links.caps_of[B] = CAPS - {"media_keys"}
        self.sender.on_key("volume_up", True, 0xAF)
        self.sender.on_key("volume_up", False, 0xAF)
        self.assertEqual(self.keys(), [])
        self.rig.links.caps_of[B] = CAPS
        self.sender.on_key("volume_up", True, 0xAF)
        self.sender.on_key("volume_up", False, 0xAF)
        self.assertEqual(self.keys(), [("keydown", "volume_up"), ("keyup", "volume_up")])

    def test_a_key_pressed_at_home_is_released_at_home(self):
        rig = Rig()
        self.assertFalse(rig.sender.on_key("a", True, 0x41, "a"))
        rig.sender.set_redirecting(True)
        self.assertFalse(rig.sender.on_key("a", False, 0x41, "a"))
        self.assertEqual(rig.sent(B, "keyup"), [])

    def test_a_key_held_on_the_peer_is_released_there_and_its_physical_release_swallowed(self):
        self.sender.on_key("a", True, 0x41, "a")
        self.sender.set_redirecting(False)
        self.assertEqual(self.keys(), [("keydown", "a"), ("keyup", "a")])
        self.assertTrue(self.sender.on_key("a", False, 0x41, "a"))

    def test_a_key_on_the_ignored_list_stays_on_this_pc(self):
        self.sender.update_config(make_config(ignored_inputs=["key:65"]))
        self.assertFalse(self.sender.on_key("a", True, 0x41, "a"))
        self.assertEqual(self.keys(), [])


@made_up_time.each_test
class ReviewTests(unittest.TestCase):
    """What the cold reviews of step 5b found."""

    def two(self, **config):
        return Rig(
            entries=[harness.entry(B, "Mac", side="left"), harness.entry(C, "Other", side="top")],
            zones=[edge_zone(B), edge_zone(C)], up=(B, C), **config,
        )

    def start_worker(self, rig):
        rig.sender._stop_event.clear()
        thread = threading.Thread(target=rig.sender._outbound_worker, daemon=True)
        thread.start()
        self.addCleanup(rig.sender._stop_event.set)

    def wait(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    def test_a_slow_clipboard_read_does_not_hold_up_the_take_of_another_peer(self):
        rig = self.two()
        rig.clipboard.slow_get = 1.0
        self.start_worker(rig)
        rig.sender.set_redirecting(True)
        rig.sender.on_message(B, protocol.accept_msg(rig.sender._owner.route))
        rig.sender.on_message(B, protocol.switch_v6(rig.sender._owner.route, C))
        self.assertTrue(self.wait(lambda: [m for t, m in rig.links.sent if t == C and m["type"] == "focus"], 0.4),
                        "the take of the next peer waited for the clipboard read")

    def test_a_read_asked_for_again_waits_its_turn_behind_a_write_decided_before_it(self):
        rig = self.two()
        rig.sender._note_clipboard()
        rig.sender._owner.go(B)
        rig.sender._owner.accept(B, {"route": rig.sender._owner.route})
        rig.clipboard.block_get = True
        rig.clipboard.block_set = True
        rig.sender._deliver(owner_module.SendClipboard(B))
        self.assertTrue(waiting.happened(rig.clipboard.get_started), "the first clipboard read never started")

        write = threading.Thread(
            target=rig.sender._deliver,
            args=(owner_module.SetClipboard(protocol.clipboard_msg("from there")),),
            daemon=True,
        )
        write.start()
        time.sleep(0.1)

        key = {"type": protocol.MSG_KEYDOWN, "data": {"key": "v"}}
        rig.sender._deliver(owner_module.SendClipboard(B))
        rig.sender._deliver(owner_module.Send(B, key))
        rig.clipboard.release_get.set()
        self.assertTrue(waiting.happened(rig.clipboard.set_started), "the clipboard write never started")
        rig.clipboard.release_set.set()
        waiting.ended(write)
        self.assertFalse(write.is_alive(), "the clipboard write did not finish")
        self.assertTrue(self.wait(lambda: not rig.sender._clip_wait), "the peer's queued messages did not finish")

        sent = [m for peer, m in rig.links.sent if peer == B]
        clipboards = [m["data"]["text"] for m in sent if m["type"] == protocol.MSG_CLIPBOARD]
        self.assertEqual(clipboards, ["here", "from there"])
        self.assertEqual([m["type"] for m in sent[-3:]], [protocol.MSG_CLIPBOARD, protocol.MSG_CLIPBOARD, protocol.MSG_KEYDOWN])

    def test_what_follows_a_clipboard_read_for_that_peer_still_goes_after_it(self):
        rig = self.two()
        rig.clipboard.slow_get = 0.2
        self.start_worker(rig)
        rig.sender.set_redirecting(True)
        rig.sender.on_key("a", True, 0x41, "a")
        self.assertTrue(self.wait(lambda: [m for t, m in rig.links.sent if t == B and m["type"] == "keydown"]))
        self.assertEqual([m["type"] for t, m in rig.links.sent if t == B], ["focus", "clipboard", "keydown"])

    def test_pointer_moves_during_a_clipboard_read_keep_their_relative_travel(self):
        rig = self.two()
        rig.clipboard.slow_get = 0.3
        self.start_worker(rig)
        rig.sender.set_redirecting(True)
        for dx, dy in ((3, 1), (4, -2), (5, 0)):
            rig.sender.on_motion(dx, dy)
        self.assertTrue(self.wait(lambda: [m for t, m in rig.links.sent if t == B and m["type"] == "mousemove"]))
        self.assertTrue(self.wait(lambda: not rig.sender._clip_wait))
        moves = [m["data"] for t, m in rig.links.sent if t == B and m["type"] == "mousemove"]
        self.assertEqual((sum(m["dx"] for m in moves), sum(m["dy"] for m in moves)), (12, -1))

    def test_a_link_lost_during_a_clipboard_read_drops_what_waited_and_a_retake_sends_the_clipboard_after_its_focus(self):
        rig = self.two()
        rig.clipboard.slow_get = 0.4
        self.start_worker(rig)
        rig.sender.set_redirecting(True)
        self.assertTrue(self.wait(lambda: rig.sender._clip_wait))
        rig.sender.on_key("a", True, 0x41, "a")
        self.assertTrue(self.wait(lambda: rig.sender._clip_wait.get(B)))
        rig.sender.on_link(B, False)
        rig.sender.on_link(B, True, accepts=True)
        mark = len(rig.links.sent)
        rig.sender.set_redirecting(True)
        self.assertTrue(self.wait(lambda: [m for t, m in rig.links.sent[mark:] if t == B and m["type"] == "clipboard"], 2.0))
        self.assertTrue(self.wait(lambda: not rig.sender._clip_wait))
        time.sleep(0.5)
        after = [m["type"] for t, m in rig.links.sent[mark:] if t == B]
        self.assertEqual(after, ["focus", "clipboard"])

    def test_a_peer_that_starts_accepting_input_arms_its_zone_at_once(self):
        rig = Rig(up=())
        rig.bring_up(B, accepts=False)
        rig.push(10)
        self.assertFalse(rig.sender.redirecting)
        rig.inbound(B, protocol.accepts_msg(True))
        rig.sender.tick()
        rig.push(4)
        self.assertTrue(rig.sender.redirecting)

    def test_every_auto_repeat_of_a_key_keeps_the_name_its_press_went_under(self):
        rig = Rig(modifier_style="positional")
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.sender.on_key("cmd", True, 0xA2)
        rig.flush()
        rig.sender.update_config(make_config(modifier_style="semantic"))
        rig.sender.on_key("cmd", True, 0xA2)
        rig.sender.on_key("cmd", False, 0xA2)
        self.assertEqual([m["data"]["key"] for m in rig.sent(B) if m["type"] in ("keydown", "keyup")], ["ctrl"] * 3)

    def test_settings_from_a_peer_that_does_not_list_the_capability_are_ignored(self):
        rig = Rig()
        seen = []
        rig.sender.settings_callback = lambda peer, data: seen.append(data)
        rig.links.caps_of[B] = frozenset({"clipboard"})
        rig.inbound(B, protocol.settings_msg({"on": False, "set_at": 5, "by": ""}))
        self.assertEqual(seen, [])
        rig.links.caps_of[B] = CAPS
        rig.inbound(B, protocol.settings_msg({"on": False, "set_at": 5, "by": ""}))
        self.assertEqual(len(seen), 1)

    def test_a_peer_that_is_down_is_named_with_its_own_status_not_the_first_peers(self):
        rig = Rig(
            entries=[harness.entry(B, "Mac", side="left"), harness.entry(C, "Other", side="top")],
            zones=[edge_zone(B), edge_zone(C)], up=(B,),
        )
        rig.sender.on_status(rig.links.key_of(rig.settings.data["peers"][0]), True, "Connected to Mac")
        rig.sender.on_status(rig.links.key_of(rig.settings.data["peers"][1]), False, "Other is unreachable")
        rig.sender.go(C)
        self.assertEqual(rig.alerts, ["Cannot switch — Other is unreachable"])

    def test_stopping_sends_the_let_go_and_the_releases_first(self):
        rig = Rig()
        rig.sender._threads = []
        rig.sender.start(make_config(crossing_resistance_px=40))
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.sender.on_key("a", True, 0x41, "a")
        rig.sender.stop()
        kinds = [m["type"] for _peer, m in rig.links.sent if m["type"] in ("keyup", "focus")]
        self.assertEqual(kinds[-2:], ["keyup", "focus"])

    def test_a_driver_that_cannot_be_sent_home_is_said_so_and_the_move_is_not_made(self):
        rig = Rig()
        rig.driven = True
        rig.sender.send_peer_home = lambda: False
        rig.sender.set_redirecting(True)
        rig.sender._stop_event.wait(0.3)
        self.assertFalse(rig.sender.redirecting)
        self.assertTrue(self.wait(lambda: rig.alerts))
        self.assertTrue(rig.alerts[0].startswith("Cannot switch"))


@made_up_time.each_test
class MouseTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.sender = self.rig.sender

    def test_nothing_is_swallowed_or_sent_while_input_is_this_pcs(self):
        self.assertFalse(self.sender.on_button("left", True))
        self.assertFalse(self.sender.on_wheel(1.0, 0.0))
        self.assertFalse(self.sender.on_pointer_move())
        self.sender.on_motion(5, 5)
        self.assertEqual(self.rig.sent(B), [])

    def test_everything_goes_to_the_peer_and_off_this_pc_while_it_has_input(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.rig.desktop.cursor = (0, 500)
        self.rig.desktop.cursor = (40, 60)
        self.assertTrue(self.sender.on_pointer_move())
        self.assertEqual(self.rig.desktop.placed[-1], (0, 500))
        self.sender.on_motion(3, -2)
        self.assertTrue(self.sender.on_button("left", True))
        self.assertTrue(self.sender.on_wheel(-1.0, 0.0))
        kinds = [m["type"] for m in self.rig.sent(B) if m["type"] not in ("focus", "clipboard")]
        self.assertEqual(kinds, ["mousemove", "mousedown", "scroll"])
        self.assertEqual(self.rig.sent(B, "mousemove")[0]["data"], {"dx": 3, "dy": -2})

    def test_a_button_pressed_here_is_released_here_after_input_left(self):
        self.assertFalse(self.sender.on_button("left", True))
        self.sender.set_redirecting(True)
        self.assertFalse(self.sender.on_button("left", False))

    def test_a_button_held_on_the_peer_is_released_there(self):
        self.sender.set_redirecting(True)
        self.sender.on_button("right", True)
        self.sender.set_redirecting(False)
        self.assertEqual([m["data"]["button"] for m in self.rig.sent(B, "mouseup")], ["right"])
        self.assertTrue(self.sender.on_button("right", False))

    def test_the_round_trip_is_the_links_while_input_is_there_and_none_at_home(self):
        self.rig.links.trip = 7
        self.assertIsNone(self.sender.round_trip_ms)
        self.sender.set_redirecting(True)
        self.assertEqual(self.sender.round_trip_ms, 7)


@made_up_time.each_test
class ClipboardReliabilityTests(unittest.TestCase):
    def test_unsendable_clipboards_are_read_once_until_the_next_local_copy(self):
        for text, image, caps in ((None, None, CAPS), ("", None, CAPS),
                                  ("x" * (protocol.CLIPBOARD_MAX_BYTES + 1), None, CAPS),
                                  (None, b"not a PNG", CAPS), ("unsupported", None, ())):
            with self.subTest(text_length=len(text or ""), image=image, caps=caps):
                rig = Rig()
                rig.links.caps_of[B] = frozenset(caps)
                rig.clipboard.copy(text)
                rig.clipboard.image = image
                with mock.patch.object(rig.clipboard, "get_contents", wraps=rig.clipboard.get_contents) as read:
                    rig.sender.set_redirecting(True)
                    rig.accept_take()
                    rig.sender.set_redirecting(False)
                    rig.flush()
                    rig.sender.set_redirecting(True)
                    rig.flush()
                    rig.accept_take()
                    self.assertEqual(read.call_count, 1)
                    self.assertEqual(rig.sent(B, "clipboard"), [])
                    rig.clipboard.copy("new copy")
                    rig.sender.tick()
                    rig.flush()
                    self.assertEqual(read.call_count, 2)
                if "clipboard" in caps:
                    self.assertEqual(rig.sent(B, "clipboard"), [protocol.clipboard_msg("new copy")])

    def test_a_read_finishing_after_home_never_posts_private_local_text(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.links.sent.clear()
        rig.clipboard.copy("before home")
        def copied_after_home():
            rig.sender.set_redirecting(False)
            rig.clipboard.copy("private local text")
            return rig.clipboard.text, None
        with mock.patch.object(rig.clipboard, "get_contents", side_effect=copied_after_home) as read:
            rig.sender.tick()
            rig.flush()
        self.assertEqual(read.call_count, 1)
        self.assertEqual(rig.sent(B, "clipboard"), [])

    def test_a_source_retry_stops_after_home_even_if_the_stamp_is_unchanged(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.links.sent.clear()
        rig.clipboard.copy("before home")
        stamp = rig.clipboard.stamp
        def unavailable_after_home():
            rig.sender.set_redirecting(False)
            return None, None
        with mock.patch.object(rig.clipboard, "get_contents", side_effect=unavailable_after_home) as read:
            rig.sender.tick()
            rig.flush()
        self.assertEqual(read.call_count, 1)
        self.assertEqual(rig.clipboard.stamp, stamp)
        self.assertEqual(rig.sent(B, "clipboard"), [])

    def test_copies_while_hidden_reach_the_active_peer(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        for text in ("first", "日本語 — café 𝄞", "large " * 20000):
            rig.clipboard.copy(text)
            rig.sender.tick()
            self.assertEqual(rig.sent(B, "clipboard")[-1], protocol.clipboard_msg(text))

    def test_a_transient_read_or_post_failure_recovers_without_another_crossing(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        for failure in ("read_exception", "post", "post_exception"):
            with self.subTest(failure=failure):
                text = "new local copy: " + failure
                rig.clipboard.copy(text)
                read, post = rig.clipboard.get_contents, rig.links.post
                calls = []
                error = OSError("clipboard temporarily busy")
                def attempt(*args):
                    calls.append(True)
                    if len(calls) == 1:
                        if failure.endswith("exception"):
                            raise error
                        return False
                    return read() if failure.startswith("read") else post(*args)
                target, name = (rig.clipboard, "get_contents") if failure.startswith("read") else (rig.links, "post")
                capture = (self.assertLogs(sender.LOGGER, level="ERROR") if failure == "read_exception"
                           else self.assertNoLogs(sender.LOGGER, level="ERROR"))
                with capture as logged, mock.patch.object(target, name, side_effect=attempt):
                    rig.sender.tick()
                    rig.flush()
                if failure == "read_exception":
                    self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                                     [("sender", "ERROR", "Failed to read the local clipboard for %s", ("Mac",), OSError, error)])
                self.assertEqual(len(calls), 2)
                self.assertEqual(rig.sent(B, "clipboard")[-1], protocol.clipboard_msg(text))

    def test_a_persistent_source_read_failure_is_bounded_and_releases_input(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.clipboard.copy("temporarily unreadable")
        error = OSError("clipboard busy")
        with self.assertLogs(sender.LOGGER, level="ERROR") as logged, \
                mock.patch.object(rig.clipboard, "get_contents", side_effect=error) as read:
            rig.sender.tick()
            rig.sender.on_key("a", True, 0x41, "a")
            rig.flush()
        self.assertEqual(read.call_count, 3)
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("sender", "ERROR", "Failed to read the local clipboard for %s", ("Mac",), OSError, error)] * read.call_count)
        self.assertEqual(rig.sent(B)[-1]["type"], protocol.MSG_KEYDOWN)

    def test_a_source_retry_never_reads_a_newer_copy_for_the_old_attempt(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.clipboard.copy("first generation")
        def changed_while_busy():
            rig.clipboard.copy("new generation")
            return None, None
        with mock.patch.object(rig.clipboard, "get_contents", side_effect=changed_while_busy) as read:
            rig.sender.tick()
            rig.flush()
        self.assertEqual(read.call_count, 1)
        rig.sender.tick()
        self.assertEqual(rig.sent(B, "clipboard")[-1], protocol.clipboard_msg("new generation"))

    def test_an_inbound_write_exception_is_retried(self):
        rig = Rig()
        write = rig.clipboard.set_contents
        calls = []
        def temporarily_busy(text, image):
            calls.append(text)
            if len(calls) == 1:
                raise OSError("clipboard temporarily busy")
            return write(text, image)
        with mock.patch.object(rig.clipboard, "set_contents", side_effect=temporarily_busy):
            rig.sender._set_clipboard(protocol.clipboard_msg("remote copy"))
        self.assertEqual(calls, ["remote copy", "remote copy"])
        self.assertEqual(rig.clipboard.text, "remote copy")

    def test_a_copy_completed_before_accept_is_forwarded_on_accept(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.flush()
        rig.clipboard.copy("copy completed after the crossing")
        rig.accept_take()
        self.assertEqual(rig.sent(B, "clipboard")[-1], protocol.clipboard_msg(rig.clipboard.text))

    def test_failed_reads_and_posts_are_tried_again_on_the_next_crossing(self):
        for failure in ("read", "post"):
            with self.subTest(failure=failure):
                rig = Rig()
                read, post = rig.clipboard.get_contents, rig.links.post
                error = OSError("clipboard busy")
                if failure == "read":
                    failed_read = mock.Mock(side_effect=error)
                    rig.clipboard.get_contents = failed_read
                else:
                    rig.links.post = lambda peer, message: False if message["type"] == protocol.MSG_CLIPBOARD else post(peer, message)
                capture = (self.assertLogs(sender.LOGGER, level="ERROR") if failure == "read"
                           else self.assertNoLogs(sender.LOGGER, level="ERROR"))
                with capture as logged:
                    rig.sender.set_redirecting(True)
                    rig.accept_take()
                    rig.sender.set_redirecting(False)
                    rig.flush()
                if failure == "read":
                    self.assertGreater(failed_read.call_count, 0)
                    self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                                     [("sender", "ERROR", "Failed to read the local clipboard for %s", ("Mac",), OSError, error)] * failed_read.call_count)
                rig.clipboard.get_contents, rig.links.post = read, post
                rig.links.sent.clear()
                rig.sender.set_redirecting(True)
                self.assertEqual(rig.sent(B, "clipboard"), [protocol.clipboard_msg("here")])

    def test_failed_inbound_writes_do_not_swallow_a_local_copy(self):
        rig = Rig()
        rig.sender._note_clipboard()
        before = rig.sender._clipboard_stamp
        rig.clipboard.copy("local copy")
        rig.clipboard.set_contents = lambda text, image: False
        rig.sender._set_clipboard(protocol.clipboard_msg("remote copy"))
        self.assertEqual(rig.sender._clipboard_stamp, before)

    def test_an_inbound_write_retry_keeps_a_newer_local_copy(self):
        rig = Rig()
        calls = []
        def copied_while_busy(text, image):
            calls.append(text)
            rig.clipboard.copy("newer local copy")
            return False
        rig.clipboard.set_contents = copied_while_busy
        rig.sender._set_clipboard(protocol.clipboard_msg("remote copy"))
        self.assertEqual(calls, ["remote copy"])
        self.assertEqual(rig.clipboard.text, "newer local copy")

    def test_a_copy_during_a_peer_write_is_not_mistaken_for_the_peer_write(self):
        rig = Rig()
        rig.sender._note_clipboard()
        write_stamp = rig.clipboard.stamp + 1
        rig.clipboard.write_stamp = lambda: write_stamp
        write = rig.clipboard.set_contents
        def copied_after_write(text, image):
            result = write(text, image)
            rig.clipboard.copy("new local copy")
            return result
        rig.clipboard.set_contents = copied_after_write
        rig.sender._set_clipboard(protocol.clipboard_msg("remote copy"))
        self.assertEqual(rig.sender._clipboard_stamp, write_stamp)
        self.assertTrue(rig.sender._note_clipboard())

    def test_source_polling_does_not_run_when_the_source_is_being_driven(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.links.sent.clear()
        rig.driven = True
        rig.clipboard.copy("belongs to the machine driving this one")
        rig.sender.tick()
        self.assertEqual(rig.sent(B, "clipboard"), [])


@made_up_time.each_test
class SettingsTests(unittest.TestCase):
    def test_a_machine_without_an_id_drives_nothing(self):
        rig = Rig(up=(), machine_id="")
        self.assertFalse(rig.sender.on_key("a", True, 0x41, "a"))
        self.assertFalse(rig.sender.set_redirecting(True))

    def test_the_links_are_told_the_peers_whenever_they_are_read(self):
        rig = Rig()
        rig.sender.refresh()
        self.assertEqual(len(rig.links.synced[-1]), 1)

    def test_a_peer_that_learns_its_id_gives_the_zones_a_target(self):
        migrated = harness.entry("", "Mac", side="left", from_1_4=True, linked=False)
        rig = Rig(entries=[migrated], zones=[edge_zone(B)], up=())
        rig.settings.data["zones"] = [{"peer": "", "kind": "edge"}]
        rig.settings.data["peers"][0]["id"] = protocol.id_text(B)
        rig.settings.data["zones"][0]["peer"] = protocol.id_text(B)
        rig.bring_up(B)
        rig.push(4)
        self.assertTrue(rig.sender.redirecting)

    def test_a_clipboard_set_by_a_peer_reaches_the_clipboard_only_from_a_machine_just_let_go(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.sender.set_redirecting(False)
        rig.inbound(B, protocol.clipboard_msg("from the mac"))
        self.assertEqual(rig.clipboard.set_calls, [("from the mac", None)])
        rig.inbound(B, protocol.clipboard_msg("again"))
        self.assertEqual(len(rig.clipboard.set_calls), 1)

    def let_go_of_b(self):
        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.sender.set_redirecting(False)
        return rig

    def test_a_clipboard_with_a_text_that_is_not_a_string_costs_nothing(self):
        rig = self.let_go_of_b()
        rig.bring_up(C)
        rig.sender._owner.on = C
        rig.inbound(B, {"type": protocol.MSG_CLIPBOARD, "data": {"text": 5}})
        self.assertEqual(rig.clipboard.set_calls, [])
        self.assertEqual(rig.sent(C, "clipboard"), [])
        self.assertEqual(rig.links.closed, [])
        self.assertTrue(rig.links.up(C))

    def test_a_clipboard_is_handed_to_the_owner_as_rebuilt_from_what_was_read(self):
        rig = self.let_go_of_b()
        taken = []
        rig.sender._owner.clipboard_arrived = lambda peer, began, message: taken.append(message) or []
        rig.inbound(B, {"type": protocol.MSG_CLIPBOARD, "data": {"text": "hi", "z": [{}, {}]}, "extra": 1})
        self.assertEqual(taken, [protocol.clipboard_msg("hi", None)])
        rig.inbound(B, {"type": protocol.MSG_CLIPBOARD, "data": {"text": 5}})
        self.assertEqual(len(taken), 1)


@made_up_time.each_test
class ArrangementTests(unittest.TestCase):
    def test_this_pcs_edge_and_stamp_travel_to_a_peer_with_this_pc_as_the_author(self):
        rig = Rig()
        self.assertTrue(rig.sender.send_arrangement(B, "left", 1790000001))
        message = rig.sent(B, "arrangement")[0]
        # way_back too, as every arrangement carries it (WIRE.md section 8).
        self.assertEqual({key: message["data"][key] for key in ("edge", "set_at", "by")},
                         {"edge": "left", "set_at": 1790000001, "by": protocol.id_text(HERE)})
        self.assertIsInstance(message["data"]["way_back"], bool)

    def test_no_link_up_means_the_app_must_use_the_peers_own(self):
        rig = Rig(up=())
        self.assertFalse(rig.sender.send_arrangement(B, "left", 1790000001))

    def test_a_peers_arrangement_reaches_the_app(self):
        rig = Rig()
        seen = []
        rig.sender.arrangement_callback = lambda peer, read: seen.append((peer, read["edge"]))
        rig.inbound(B, protocol.arrangement_v6("right", 5, B))
        self.assertEqual(seen, [(B, "right")])

    def test_a_malformed_arrangement_is_ignored(self):
        rig = Rig()
        seen = []
        rig.sender.arrangement_callback = lambda peer, read: seen.append(read)
        rig.inbound(B, {"type": "arrangement", "data": {"edge": "up", "set_at": "x"}})
        self.assertEqual(seen, [])


@made_up_time.each_test
class WakeTests(unittest.TestCase):
    def setUp(self):
        self.woken = []
        self.rig = Rig(entries=[harness.entry(B, "Mac", side="left", hw="00:00:5e:00:53:01")], up=())
        self.sender = self.rig.sender
        self.sender._wake_sender = lambda address, host=None: self.woken.append((address, host))

    def test_switching_with_the_peer_asleep_wakes_it(self):
        self.sender.set_redirecting(True)
        self.sender._stop_event.wait(0.2)
        self.assertEqual(self.woken, [("00:00:5e:00:53:01", "192.0.2.9")])
        self.sender._stop_event.set()

    def test_a_peer_that_answered_and_refused_is_not_woken(self):
        self.rig.links.refusing.add(B)
        self.assertFalse(self.sender.wake(B))

    def test_a_peer_without_a_hardware_address_is_not_woken(self):
        self.rig.settings.data["peers"][0]["hw"] = ""
        self.sender.refresh()
        self.assertFalse(self.sender.wake(B))


@made_up_time.each_test
class SelfConnectionTests(unittest.TestCase):
    """The one way this PC could take its own daily link down: learning its own address as a peer's."""

    def test_loopback_and_this_pcs_own_addresses_are_refused(self):
        local = ["192.0.2.3"]
        for host in ("127.0.0.1", "", "0.0.0.0", "192.0.2.3"):
            self.assertTrue(sender.is_this_machine(host, local_addresses=local, address_towards=lambda h: "192.0.2.3"), host)

    def test_a_peers_address_is_not(self):
        self.assertFalse(sender.is_this_machine("192.0.2.5", local_addresses=["192.0.2.3"], address_towards=lambda h: "192.0.2.3"))

    def test_this_pcs_own_real_address_is_not_missed_when_enumeration_fails(self):
        self.assertTrue(sender.is_this_machine("192.0.2.3", local_addresses=[], address_towards=lambda h: h))

    def test_a_route_probe_that_fails_does_not_stop_the_link(self):
        def fail(host):
            raise OSError("no route")

        self.assertFalse(sender.is_this_machine("192.0.2.5", local_addresses=[], address_towards=fail))


@made_up_time.each_test
class CaptureTests(unittest.TestCase):
    def test_the_hook_translates_a_windows_message_into_the_neutral_calls(self):
        self.assertEqual(capture_win.mouse_event(capture_win.WM_LBUTTONDOWN, 0), ("button", "left", True))
        self.assertEqual(capture_win.mouse_event(capture_win.WM_MOUSEMOVE, 0), ("move",))
        self.assertEqual(capture_win.mouse_event(capture_win.WM_MOUSEWHEEL, 120 << 16), ("wheel", 1.0, 0.0))
        self.assertEqual(capture_win.mouse_event(capture_win.WM_MOUSEHWHEEL, 120 << 16), ("wheel", 0.0, 1.0))
        self.assertIsNone(capture_win.mouse_event(0x9999, 0))


@made_up_time.each_test
class KeyboardSyncSenderTests(unittest.TestCase):
    class FakeLanguageBackend:
        def __init__(self, lang="en"):
            self.lang = lang
            self.selected = []

        def current_language(self):
            return self.lang

        def select_language(self, lang):
            self.lang = lang
            self.selected.append(lang)
            return True

    def _rig(self, enabled=True, cap=True, lang="ru"):
        rig = Rig()
        backend = self.FakeLanguageBackend(lang)
        rig.sender._keyboard_sync = sender.keyboard_sync.Outbound(backend)
        if cap:
            rig.links.caps_of[B] = rig.links.caps(B) | {protocol.INPUT_LANGUAGE_CAPABILITY}
        cfg = make_config()
        cfg.sync_keyboard_layout = enabled
        rig.sender.update_config(cfg)
        return rig, backend

    def test_focus_and_keys_carry_input_language_only_when_enabled_and_negotiated(self):
        rig, _backend = self._rig(enabled=True, cap=True, lang="ru")
        rig.sender.set_redirecting(True)
        rig.accept_take()
        focuses = rig.sent(B, protocol.MSG_FOCUS)
        self.assertEqual(focuses[-1]["data"].get("input_language"), "ru")
        rig.sender.on_key("a", True, 0x41, "a")
        rig.sender.on_key("a", False, 0x41, "a")
        keys = [m for m in rig.sent(B) if m["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]
        self.assertEqual([m["data"].get("input_language") for m in keys], ["ru", "ru"])

        # Disabled setting sends no input_language even when peer supports it.
        rig_off, _ = self._rig(enabled=False, cap=True, lang="ru")
        rig_off.sender.set_redirecting(True)
        rig_off.accept_take()
        self.assertNotIn("input_language", rig_off.sent(B, protocol.MSG_FOCUS)[-1]["data"])

        # Peer without capability receives no input_language even when enabled.
        rig_legacy, _ = self._rig(enabled=True, cap=False, lang="ru")
        rig_legacy.sender.set_redirecting(True)
        rig_legacy.accept_take()
        self.assertNotIn("input_language", rig_legacy.sent(B, protocol.MSG_FOCUS)[-1]["data"])

    def test_bare_alt_shift_toggles_layout_and_sends_input_language_message(self):
        rig, backend = self._rig(enabled=True, cap=True, lang="en")
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.flush()
        rig.links.sent.clear()

        rig.sender.on_key("alt", True, 0xA4)
        rig.sender.on_key("shift", True, 0xA0)
        rig.sender.on_key("shift", False, 0xA0)
        rig.sender.on_key("alt", False, 0xA4)
        sent = rig.sent(B)

        self.assertEqual(backend.selected, ["ru"])
        self.assertEqual(sent, [{"type": protocol.MSG_INPUT_LANGUAGE, "data": {"language": "ru"}}])

    def test_alt_shift_chord_with_letter_flushes_modifiers_normally(self):
        rig, backend = self._rig(enabled=True, cap=True, lang="en")
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.flush()
        rig.links.sent.clear()

        rig.sender.on_key("alt", True, 0xA4)
        rig.sender.on_key("shift", True, 0xA0)
        rig.sender.on_key("a", True, 0x41, "a")
        rig.sender.on_key("a", False, 0x41, "a")
        rig.sender.on_key("shift", False, 0xA0)
        rig.sender.on_key("alt", False, 0xA4)
        sent = rig.sent(B)

        self.assertEqual(backend.selected, [])
        self.assertEqual([m["type"] for m in sent], [
            protocol.MSG_KEYDOWN, protocol.MSG_KEYDOWN, protocol.MSG_KEYDOWN,
            protocol.MSG_KEYUP, protocol.MSG_KEYUP, protocol.MSG_KEYUP,
        ])
        self.assertTrue(all(m["data"].get("input_language") == "en" for m in sent))

    def test_input_injector_exposes_keyboard_language_hooks(self):
        import input_injector
        import keyboard_language

        self.assertIs(input_injector.sync_keyboard_language, keyboard_language.select_language)
        self.assertIs(input_injector.current_keyboard_language, keyboard_language.current_language)


@made_up_time.each_test
class EscapeHomeSenderTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.rig = Rig()
        self.rig.sender._clock = lambda: self.now
        self.rig.sender._owner.clock = lambda: self.now
        self.rig.sender.set_redirecting(True)
        self.rig.accept_take()
        self.rig.flush()
        self.rig.links.sent.clear()

    def _tap(self, name, vk, at):
        self.now = at
        down = self.rig.sender.on_key(name, True, vk)
        up = self.rig.sender.on_key(name, False, vk)
        return down, up

    def test_off_by_default_forwards_three_rapid_escapes(self):
        for step in range(3):
            self._tap("esc", 0x1B, 100.0 + step * 0.1)
        self.assertTrue(self.rig.sender.redirecting)
        keys = [m for m in self.rig.sent(B) if m["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]
        self.assertEqual(len(keys), 6)

    def test_third_quick_escape_comes_home_notifies_and_is_not_sent(self):
        escaped = []
        self.rig.sender.set_escape_home(True, on_escape=escaped.append)
        self._tap("esc", 0x1B, 100.0)
        self._tap("esc", 0x1B, 100.2)
        self.now = 100.4
        self.assertTrue(self.rig.sender.on_key("esc", True, 0x1B))
        self.assertFalse(self.rig.sender.redirecting)
        self.assertEqual(escaped, [B])
        self.assertNotIn(0x1B, self.rig.sender._keys_down)
        keys = [m for m in self.rig.sent(B) if m["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]
        self.assertEqual(len(keys), 4)

    def test_auto_repeat_and_intervening_key_and_slow_gap_do_not_trigger(self):
        self.rig.sender.set_escape_home(True)
        # Auto-repeat: held Esc repeats do not count as taps.
        for step in range(6):
            self.now = 100.0 + step * 0.03
            self.rig.sender.on_key("esc", True, 0x1B)
        self.rig.sender.on_key("esc", False, 0x1B)
        self.assertTrue(self.rig.sender.redirecting)

        # Intervening key resets the run.
        self._tap("esc", 0x1B, 101.0)
        self._tap("esc", 0x1B, 101.1)
        self._tap("a", 0x41, 101.2)
        self._tap("esc", 0x1B, 101.3)
        self.assertTrue(self.rig.sender.redirecting)

        # Slow taps beyond the gap window do not trigger.
        self._tap("esc", 0x1B, 103.0)
        self._tap("esc", 0x1B, 104.0)
        self._tap("esc", 0x1B, 105.0)
        self.assertTrue(self.rig.sender.redirecting)

    def test_works_with_linux_evdev_code_and_config_opt_in_but_ignores_mouse_only(self):
        cfg = make_config()
        cfg.escape_home = True
        self.rig.sender.update_config(cfg)
        self.rig.sender.set_redirecting(True)
        self.rig.accept_take()
        self._tap("esc", 1, 110.0)
        self._tap("esc", 1, 110.1)
        self.now = 110.2
        self.assertTrue(self.rig.sender.on_key("esc", True, 1))
        self.assertFalse(self.rig.sender.redirecting)

        # Mouse-only mode keeps keyboard local, so local triple-Esc does not pull mouse home.
        cfg_mouse = make_config(input_mode="mouse")
        cfg_mouse.escape_home = True
        self.rig.sender.update_config(cfg_mouse)
        self.rig.sender.set_redirecting(True)
        self.rig.inbound(B, {"type": protocol.MSG_ACCEPT, "data": {"route": self.rig.sender._owner.route, "inputs": "mouse"}})
        for step in range(3):
            self._tap("esc", 0x1B, 120.0 + step * 0.1)
        self.assertTrue(self.rig.sender.redirecting)


@made_up_time.each_test
class Wave12SenderWiringTests(unittest.TestCase):
    def test_audio_focus_hook_tracks_remote_and_local_focus(self):
        from core.audio_product import AudioProduct

        seen = []
        product = AudioProduct()
        product.configure({"follow_input": True}, [])

        class FakeAudioService:
            def on_focus_changed(self, peer_id):
                seen.append(peer_id)
                return product.set_focused_peer(peer_id)

        rig = Rig()
        rig.sender.audio_service = FakeAudioService()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        self.assertEqual(seen[-1], protocol.id_text(B))
        self.assertEqual(product.focused_peer, protocol.id_text(B))

        rig.sender.set_redirecting(False)
        self.assertIsNone(seen[-1])
        self.assertIsNone(product.focused_peer)

    def test_clipboard_flush_epoch_purges_queued_sends_and_calls_discard_clipboard(self):
        rig = Rig()
        discarded = []
        rig.links.discard_clipboard = lambda peer=None: discarded.append(peer)
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.flush()
        rig.links.sent.clear()

        # Queue a clipboard read under the current epoch, then toggle send_enabled off before delivery.
        rig.clipboard.text = "secret-copy"
        rig.clipboard.stamp = 99
        rig.sender._note_clipboard()
        actions = rig.sender._owner.clipboard_pending()
        self.assertTrue(any(isinstance(a, sender.owner_module.SendClipboard) for a in actions))
        rig.sender._queue(actions)

        old_epoch = rig.sender._owner.clipboard_epoch
        new_epoch = rig.sender.clipboard_settings_changed(send_enabled=False)
        self.assertGreater(new_epoch, old_epoch)
        self.assertEqual(discarded, [None])

        rig.flush()
        self.assertEqual(rig.sent(B, protocol.MSG_CLIPBOARD), [])
        self.assertEqual(rig.sent(B, sender.clipboard_module.MESSAGE), [])

        # LinkSet.discard_clipboard dispatches to underlying links cleanly.
        from types import SimpleNamespace
        dropped_links = []
        fake_link = SimpleNamespace(discard_clipboard=lambda: dropped_links.append(True))
        link_set = sender.LinkSet(rig.sender, is_local=lambda _h: False)
        link_set._links["tok"] = fake_link
        link_set._by_peer[B] = fake_link
        link_set.discard_clipboard(B)
        link_set.discard_clipboard()
        self.assertEqual(len(dropped_links), 2)

    def test_network_resume_holds_transient_drop_and_redials_fast(self):
        from types import SimpleNamespace

        rig = Rig()
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.flush()
        rig.links.sent.clear()

        redials = []

        class FakeNetLink:
            def __init__(self, token, book, identity, **callbacks):
                self.token = token
                self.peer_id = protocol.id_text(B)
                self.peer_platform = "macos"
                self.kind = "connected"
                self._secure_endpoint = False
                self._live = True

            def start(self):
                pass

            def stop(self, wait=True):
                pass

            def live(self):
                return self._live

            def entry(self):
                return {"platform": "macos"}

            def redial_now(self, *, duration=0.0, interval=0.25):
                redials.append((duration, interval))

            def refresh(self):
                redials.append(("refresh",))

        token = protocol.id_text(bytes(range(101, 133)))
        link_set = sender.LinkSet(rig.sender, is_local=lambda _h: False, link_class=FakeNetLink)
        link_set.sync([{"token": token, "host": "192.0.2.10"}])
        link = link_set._links[token]
        link_set._by_peer[B] = link

        # Transient Wi-Fi dropout holds ownership and triggers fast redial.
        link._live = False
        link.kind = "stalled"
        self.assertTrue(link_set.ending(B))
        link_set._state(link, False, "Mac: stalled")
        self.assertEqual(rig.sender.owner, B)
        self.assertEqual(rig.sender.resume_mode(), "network")
        self.assertEqual(redials, [(sender.owner_module.NETWORK_RESUME_WAIT, sender.owner_module.NETWORK_RESUME_REDIAL)])

        # Transient redial failure keeps holding; reconnect resumes with resume=True.
        link.kind = "timeout"
        link_set._state(link, False, "Mac: timeout")
        self.assertEqual(rig.sender.owner, B)
        self.assertTrue(rig.sender.resuming(B))

        rig.bring_up(B)
        focuses = rig.sent(B, protocol.MSG_FOCUS)
        self.assertTrue(any(m["data"].get("resume") is True for m in focuses))
        self.assertFalse(rig.sender.resuming(B))

        # Early local escape during a network resume hold brings input home immediately.
        rig.sender.on_link(B, False, resume="network")
        self.assertTrue(rig.sender.resuming(B))
        self.assertTrue(rig.sender.cancel_resume())
        self.assertFalse(rig.sender.redirecting)

    def test_shared_pointer_broadcasts_joins_and_retains_wayland_barriers(self):
        import capture_portal
        import json

        rig = Rig(
            entries=[harness.entry(B, "Mac", side="left"), harness.entry(C, "Linux", side="right")],
            zones=[edge_zone(B), edge_zone(C)],
            up=(B, C),
        )
        for peer in (B, C):
            rig.links.caps_of[peer] = rig.links.caps(peer) | {protocol.SHARED_POINTER_CAPABILITY}
        cfg = make_config()
        cfg.shared_pointer_mode = True
        rig.sender.update_config(cfg)
        rig.bring_up(B)
        rig.bring_up(C)
        rig.links.sent.clear()

        # Driving B sends shared_pointer focus + origin, broadcasts shared_focus to C, and stamps origin on input.
        rig.sender.set_redirecting(True, peer=B)
        rig.accept_take(B)
        rig.sender.on_key("a", True, 0x41, "a")
        rig.flush()
        focus_b = rig.sent(B, protocol.MSG_FOCUS)[-1]
        self.assertTrue(focus_b["data"].get("shared_pointer"))
        self.assertEqual(focus_b["data"].get("origin"), protocol.id_text(HERE))
        sf_c = rig.sent(C, protocol.MSG_SHARED_FOCUS)
        self.assertEqual(len(sf_c), 1)
        self.assertEqual(sf_c[0]["data"]["target"], protocol.id_text(B))
        key_b = rig.sent(B, protocol.MSG_KEYDOWN)[-1]
        self.assertEqual(key_b["data"].get("origin"), protocol.id_text(HERE))
        json.dumps(key_b)  # must be JSON-serializable (hex string origin, not raw bytes)

        # Collaborative receiving while shared_pointer_mode is on does not force home and keeps Wayland barriers.
        rig.driven = True
        rig.sender.exclusive_driven = lambda: False
        rig.sender.push_out = lambda *args, **kwargs: True
        rig.sender.set_receiving(True)
        self.assertTrue(rig.sender.redirecting)
        self.assertTrue(rig.sender.zone_models())

        # Wayland capture_portal does not yank shared focus home when remote shared_focus activates away state.
        homes = []
        portal_hooks = capture_portal.Hooks(
            rig.sender.on_key, lambda *a: False, rig.sender.on_motion,
        )
        portal_hooks.grab_while(lambda: True)
        portal_hooks.on_home = lambda: homes.append(True)
        portal_hooks._session = capture_portal.SimpleNamespace(enabled=True, enable=lambda: None, set_barriers=lambda _p: []) if hasattr(capture_portal, "SimpleNamespace") else type("S", (), {"enabled": True, "enable": lambda self: None, "set_barriers": lambda self, p: []})()
        portal_hooks._tick()
        self.assertEqual(homes, [])

        # Incoming shared_focus targeting HERE brings input home without a refusal alert.
        rig.alerts.clear()
        rig.inbound(B, protocol.shared_focus_msg(HERE, B, 99))
        self.assertFalse(rig.sender.redirecting)
        self.assertEqual(rig.alerts, [])

    def test_local_screens_drag_bypass_and_exact_seam_position(self):
        from core.return_edge import Rect

        monitors = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080)]
        events = []
        rig = Rig(monitors=monitors, cursor=(1915, 320))
        rig.sender._own_screens_pressure_callback = lambda edge, pressure, crossed, display, pos: events.append(
            (edge, pressure, crossed, display, pos)
        )
        cfg = make_config(own_screens_resistance=True, own_screens_resistance_px=100)
        cfg.own_screens_drag_bypass = True
        rig.sender.update_config(cfg)

        # Dragging with left button held bypasses resistance when own_screens_drag_bypass is True.
        rig.desktop.button_down = lambda name: name == "left"
        rig.sender.on_button("left", True)
        self.assertFalse(rig.sender.on_own_screen_motion(20, 0, (1915, 320)))

        # With own_screens_drag_bypass False, resistance holds the pointer at the seam.
        cfg.own_screens_drag_bypass = False
        rig.sender.update_config(cfg)
        self.assertTrue(rig.sender.on_own_screen_motion(20, 0, (1915, 320)))

        # Releasing the button and crossing reports exact seam coordinate (1919, 320) rather than landing.
        rig.sender.on_button("left", False)
        events.clear()
        self.assertTrue(rig.sender.on_own_screen_motion(120, 0, (1915, 320)))
        self.assertTrue(events[-1][2])  # crossed=True
        self.assertEqual(events[-1][4], (1919, 320))

    def test_own_screens_switch_reaches_the_running_sender(self):
        from core import crossing_resistance
        from core.return_edge import Rect

        monitors = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080)]
        seam = crossing_resistance.pair("0", "", "1")
        for name, overrides in (("same on", {"same": True, "distances": {}}),
                                ("same off", {"same": False, "distances": {seam: 60}})):
            with self.subTest(map=name):
                rig = Rig(monitors=monitors, cursor=(1915, 320))
                sender = rig.sender
                moved = []
                rig.desktop.set_cursor_position = lambda x, y: moved.append((x, y))

                def push():
                    sender.reset_local_screens()
                    return sender.on_own_screen_motion(20, 0, (1915, 320))

                cfg = make_config(crossing_resistance_px=120, crossing_resistance=overrides)
                self.assertFalse(cfg.own_screens_resistance)
                sender.update_config(cfg)
                self.assertFalse(push())
                self.assertEqual(moved, [])

                cfg.own_screens_resistance = True
                sender.update_config(cfg)
                self.assertTrue(push())
                self.assertEqual(moved, [(1919, 320)])

                moved.clear()
                cfg.own_screens_resistance = False
                sender.update_config(cfg)
                self.assertFalse(push())
                self.assertEqual(moved, [])

    def test_crossing_excluded_apps_holds_edges_and_samples_desktop(self):
        import desktop_portal

        self.assertIsNone(desktop_portal.foreground_app())
        self.assertEqual(desktop_portal.foreground_app_ids(), ())

        rig = Rig()
        rig.desktop.foreground_app_ids = lambda: ("steam", "steam.exe")
        cfg = make_config()
        cfg.crossing_excluded_apps = ["steam*"]
        rig.sender.update_config(cfg)
        rig.sender.refresh_foreground_app()

        self.assertEqual(rig.sender.excluded_crossing_app, "steam")
        self.assertTrue(rig.sender.edges_held)
        # Edge push is blocked while shortcut switching still works.
        rig.push()
        self.assertFalse(rig.sender.redirecting)
        self.assertTrue(rig.sender.set_redirecting(True))

    def test_cursor_centering_modes_on_edge_and_shortcut_return(self):
        rig = Rig(cursor=(100, 100))

        # Mode "shortcut": edge return lands at edge; shortcut return centres on monitor.
        cfg = make_config()
        cfg.cursor_centering = "shortcut"
        rig.sender.update_config(cfg)
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.sender.set_redirecting(False)
        self.assertEqual(rig.desktop.cursor, (960, 540))

        rig.desktop.cursor = (100, 100)
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.inbound(B, protocol.switch_v6(rig.sender._owner.route, HERE, "left", 0.25))
        self.assertEqual(rig.desktop.cursor[0], 0)
        self.assertNotEqual(rig.desktop.cursor, (960, 540))

        # Mode "always": edge return also centres on the monitor.
        cfg.cursor_centering = "always"
        rig.sender.update_config(cfg)
        rig.sender.set_redirecting(True)
        rig.accept_take()
        rig.inbound(B, protocol.switch_v6(rig.sender._owner.route, HERE, "left", 0.25))
        self.assertEqual(rig.desktop.cursor, (960, 540))

    def test_centre_pointer_on_leave_windows_sender_and_arrival_interaction(self):
        from core import return_edge
        left = return_edge.Rect(0, 0, 1920, 1080)
        right = return_edge.Rect(1920, 0, 2560, 1440)
        rig = Rig(monitors=[left, right], cursor=(4479, 300))

        # Default off: leaving leaves the pointer pinned where it left.
        cfg = make_config()
        self.assertFalse(cfg.centre_pointer_on_leave)
        rig.sender.update_config(cfg)
        rig.sender.set_redirecting(True)
        self.assertEqual(rig.sender._pin_point, (4479, 300))
        self.assertEqual(rig.desktop.cursor, (4479, 300))
        rig.sender.set_redirecting(False)

        # Enabled: does not move pointer while this PC still has control (unreachable peer).
        cfg.centre_pointer_on_leave = True
        rig.sender.update_config(cfg)
        rig.desktop.cursor = (4479, 300)
        self.assertFalse(rig.sender.set_redirecting(True, peer=C))
        self.assertEqual(rig.desktop.cursor, (4479, 300))

        # Windows desktop callback path: leaving from screen 2 parks at screen 2's centre (3200, 720).
        cb_moves = []

        def place_cb(x, y, on_placed=None, *, place_if_current=None):
            def do():
                rig.desktop.set_cursor_position(x, y)
                cb_moves.append((x, y))
                if on_placed is not None:
                    on_placed()
                return True
            if place_if_current is not None:
                place_if_current(do)
            else:
                do()

        rig.desktop.set_cursor_position_with_callback = place_cb
        self.assertTrue(rig.sender.set_redirecting(True))
        self.assertEqual(rig.sender._pin_point, (3200, 720))
        self.assertEqual(rig.desktop.cursor, (3200, 720))
        self.assertEqual(cb_moves, [(3200, 720)])

        # Returning by shortcut with Pointer landing off keeps the cursor at the parked centre.
        rig.accept_take()
        rig.sender.set_redirecting(False)
        self.assertEqual(rig.desktop.cursor, (3200, 720))

        # Returning by edge with Pointer landing off lands on the arrival edge (does not fight Pointer landing).
        rig.desktop.cursor = (0, 200)
        self.assertTrue(rig.sender.set_redirecting(True))
        self.assertEqual(rig.desktop.cursor, (960, 540))
        rig.accept_take()
        rig.inbound(B, protocol.switch_v6(rig.sender._owner.route, HERE, "left", 0.25))
        self.assertEqual(rig.desktop.cursor[0], 0)
        self.assertNotEqual(rig.desktop.cursor, (960, 540))

        # Keyboard-only mode never moves the local pointer when leaving.
        cfg.input_mode = "keyboard"
        rig.sender.update_config(cfg)
        rig.desktop.cursor = (15, 25)
        self.assertTrue(rig.sender.set_redirecting(True))
        self.assertIsNone(rig.sender._pin_point)
        self.assertEqual(rig.desktop.cursor, (15, 25))

    def test_centre_pointer_on_leave_linux_x11_backend_warps_to_screen_centre(self):
        from contextlib import contextmanager
        from core import return_edge
        import desktop_x11

        warped = []
        flushed = []
        fake_conn = type("Conn", (), {
            "root": type("Root", (), {
                "warp_pointer": lambda self, x, y: warped.append((x, y)),
            })(),
            "display": type("Disp", (), {
                "flush": lambda self: flushed.append(True),
            })(),
        })()

        @contextmanager
        def fake_session():
            yield fake_conn

        class X11DesktopProxy:
            def monitors(self):
                return [return_edge.Rect(0, 0, 1920, 1080), return_edge.Rect(1920, 0, 1280, 1024)]

            def cursor_position(self):
                return (3199, 400)

            def set_cursor_position(self, x, y):
                desktop_x11.set_cursor_position(x, y)

        rig = Rig()
        rig.sender._desktop = X11DesktopProxy()
        rig.sender._monitors = None
        cfg = make_config()
        cfg.centre_pointer_on_leave = True
        rig.sender.update_config(cfg)
        with mock.patch.object(desktop_x11, "_session", fake_session):
            self.assertTrue(rig.sender.set_redirecting(True))
        self.assertEqual(warped, [(2560, 512)])
        self.assertEqual(flushed, [True])

    def test_centre_pointer_on_leave_linux_wayland_portal_backend(self):
        from core import return_edge
        import capture_portal
        import desktop_portal

        moved = []
        zones = [return_edge.Rect(0, 0, 1920, 1080), return_edge.Rect(1920, 0, 2560, 1440)]
        desktop_portal.set_zones(zones)
        desktop_portal.set_mover(lambda x, y: moved.append((x, y)))
        self.addCleanup(desktop_portal.set_mover, None)
        self.addCleanup(desktop_portal.set_captured, False)
        self.addCleanup(desktop_portal.set_zones, [])

        # While captured (Wayland sender leaving across barrier), parking updates desktop_portal's
        # release position without calling _mover, and shake-release preserves the centred point.
        desktop_portal.set_captured(True)
        desktop_portal.note_position(0, 500)
        rig = Rig()
        rig.sender._desktop = desktop_portal
        rig.sender._monitors = None
        cfg = make_config()
        cfg.centre_pointer_on_leave = True
        rig.sender.update_config(cfg)
        self.assertTrue(rig.sender.set_redirecting(True))
        self.assertEqual(desktop_portal.position(), (960, 540))
        self.assertEqual(moved, [])

        hooks = capture_portal.Hooks(lambda *_: False, lambda *_: False, lambda *_: None)
        hooks._last_wall = "left"
        hooks._placed = [("left", (0, 0, 0, 1080))]
        self.assertEqual(hooks._shake_release_point(desktop_portal.cursor_position()), (960, 540))

        # Returning by edge with Pointer landing off overwrites the release position (no fight).
        rig.accept_take()
        rig.inbound(B, protocol.switch_v6(rig.sender._owner.route, HERE, "left", 0.25))
        self.assertEqual(desktop_portal.position()[0], 0)

        # When not captured (Wayland receiver leaving), set_cursor_position invokes _mover.
        desktop_portal.set_captured(False)
        desktop_portal.set_cursor_position(3200, 720)
        self.assertEqual(moved, [(3200, 720)])

    def test_linux_file_drag_edge_handoff_release_and_carries_home(self):
        import threading
        import capture_portal

        rig = Rig()
        handed = []
        released = threading.Event()
        drag_state = type("Drag", (), {
            "handing_off": False,
            "released": released,
            "service": type("Svc", (), {
                "capable": lambda self, peer: peer == B,
                "source_input": lambda self, msg: None,
                "source_home": lambda self: None,
            })(),
            "capture": lambda self: True,
            "cross": lambda self, peer, edge, offset, display, side: (
                setattr(self, "handing_off", True) or handed.append((peer, edge)) or True
            ),
        })()
        rig.sender.file_drag = drag_state
        rig.sender.on_button("left", True)
        self.assertTrue(rig.sender._owner.carries_home(B))
        self.assertFalse(rig.sender._owner.carries_home(C))

        # Pushing across edge hands off to file_drag.cross without direct _go.
        rig.push()
        self.assertEqual(handed, [(B, "right")])
        self.assertFalse(rig.sender.redirecting)
        self.assertTrue(drag_state.handing_off)

        # Releasing left button during handoff sets file_drag.released.
        rig.sender.on_button("left", False)
        self.assertTrue(released.is_set())

        # On Wayland capture_portal, synthetic Esc during handing_off does not cancel the barrier press.
        released.clear()
        let_goes = []
        portal_hooks = capture_portal.Hooks(
            rig.sender.on_key, lambda msg, x, y, data: rig.sender.on_button("left", False) if msg == capture_win.WM_LBUTTONUP else False,
            rig.sender.on_motion,
        )
        monitors = [sender.return_edge.Rect(0, 0, 1920, 1080)]
        portal_hooks._zones = list(monitors)
        portal_hooks._press = capture_portal.Press("left", (0, 500), monitors)
        portal_hooks._let_go = lambda pt: let_goes.append(pt)
        portal_hooks._pressing(("key", object(), 1, True))  # synthetic Esc during handoff
        self.assertEqual(let_goes, [])
        portal_hooks._pressing(("button", object(), 0x110, False))  # user released left button
        self.assertTrue(released.is_set())
        self.assertEqual(len(let_goes), 1)

    def test_lost_file_capture_cannot_cross_as_an_ordinary_protected_drag(self):
        rig = Rig()
        rig.sender.on_button("left", True)
        rig.sender.file_drag = SimpleNamespace(capture=lambda: True, cross=lambda *_: False)
        rig.push()
        self.assertFalse(rig.sender.redirecting)


if __name__ == "__main__":
    unittest.main()
