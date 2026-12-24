"""Desktop control of an Android phone over a live encrypted link, with a fake phone peer.

The phone offers (reverse_ready), the desktop user accepts, the pointer crosses, input is acked,
and the session ends by stop, by the owner coming home, or by link loss. Old peers and iOS never
become targets.
"""

import unittest
from unittest.mock import patch

from core import peerlist, protocol, reverse_desktop
from core import feature_flags
from core.reverse_input import CAPABILITY
from core.tests import made_up_time
from core.tests.responder_harness import Machine, Initiator, B, entry, wait_for

GEOMETRY = dict(revision=1, display=0, width=1080, height=2400, rotation=0, insets=[10, 80, 20, 100])
EPOCH = "a" * 32


def ready(epoch=EPOCH, permissions=("pointer",)):
    return dict(type="reverse_ready", data=dict(epoch=epoch, permissions=list(permissions), geometry=GEOMETRY))


@made_up_time.each_test
class ReverseDesktopTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(feature_flags, "PHONE_FEATURES", True))

    def connect(self, platform="android", caps=(CAPABILITY,), enabled=True, paired_platform=None):
        self.changes, self.messages = [], []
        self.pc = Machine([entry(B, "Phone", platform=paired_platform or platform, port=0, send=False)])
        self.pc.responder._reverse_enabled = enabled
        self.pc.responder._reverse_changed = lambda link, ready: self.changes.append((link, ready))
        self.pc.responder._reverse_message = lambda link, message: self.messages.append(message)
        self.pc.start()
        self.addCleanup(self.pc.stop)
        self.phone = Initiator(self.pc)
        self.addCleanup(self.phone.close)
        welcome = self.phone.handshake(self.phone.hello(platform=platform, port=0, caps=list(caps)))
        self.assertTrue(wait_for(lambda: (B, True) in self.pc.links))
        return welcome

    def offered(self, epoch=EPOCH):
        self.phone.send(ready(epoch))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()
                                 and self.pc.responder.reverse_offers()[0]["state"] == "offered"))
        return self.pc.responder.reverse_link(B)

    def accepted(self, epoch=EPOCH):
        link = self.offered(epoch)
        self.assertTrue(self.pc.responder.accept_reverse(B))
        return link

    def focus(self, link, route=1, epoch=EPOCH):
        self.assertTrue(link.post(protocol.focus_v6(route, B)))
        data = self.phone.expect("reverse_focus")
        self.assertEqual(data, dict(epoch=epoch, route=route, geometry=1))
        self.phone.send(dict(type="reverse_accept", data=data))
        self.assertTrue(wait_for(lambda: any(m["type"] == "accept" for m in self.messages)))
        return data

    def ack(self, seq, route=1):
        self.phone.send(dict(type="reverse_ack", data=dict(epoch=EPOCH, route=route, seq=seq, status="completed")))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_link(B).pending() == 0))

    def test_negotiation_excludes_old_phone_ios_and_disabled(self):
        for platform, caps, enabled in (("ios", [CAPABILITY], True),
                ("android", [], True), ("android", [CAPABILITY], False)):
            with self.subTest(platform=platform, caps=caps, enabled=enabled):
                welcome = self.connect(platform, caps, enabled)
                self.assertNotIn(CAPABILITY, welcome["caps"])
                self.assertFalse(self.pc.responder.accept_reverse(B))
                self.assertEqual(self.pc.responder.reverse_targets(), {})
                self.assertEqual(self.pc.responder.reverse_offers(), [])
        # A paired iOS identity that says "android" in a later hello stays iOS and gains nothing.
        self.assertNotIn(CAPABILITY, self.connect("android", paired_platform="ios")["caps"])
        self.assertEqual(self.pc.settings.data["peers"][0]["platform"], "ios")
        offered = reverse_desktop.capability_offer([str(n) for n in range(16)], [CAPABILITY], "android", 0, True)
        self.assertEqual(len(offered), 16)
        self.assertNotIn(CAPABILITY, offered)

    def test_offer_alone_grants_nothing_until_accept(self):
        self.assertIn(CAPABILITY, self.connect()["caps"])
        self.assertEqual(self.pc.responder.reverse_offers(), [])
        link = self.offered()
        self.assertEqual(self.pc.responder.reverse_targets(), {})
        self.assertFalse(link.post(protocol.focus_v6(1, B)))
        self.assertFalse(link.send_input(protocol.mousemove_msg(5, 5)))
        offers = self.pc.responder.reverse_offers()
        self.assertEqual((offers[0]["name"], offers[0]["state"]), ("Peer", "offered"))
        view = reverse_desktop.row_view(offers[0])
        self.assertEqual(view["action"], "accept")

    def test_offer_accept_focus_input_ack_and_stop_over_encrypted_tcp(self):
        self.connect()
        link = self.accepted()
        self.assertEqual(self.pc.responder.reverse_targets(), {protocol.id_text(B): GEOMETRY})
        self.assertEqual(self.pc.responder.reverse_offers()[0]["state"], "accepted")
        self.assertTrue(wait_for(lambda: self.changes and self.changes[-1] == (link, True)))
        self.focus(link)
        self.assertEqual(self.messages[-1], dict(type="accept", data=dict(route=1, inputs="mouse")))
        self.assertEqual(self.pc.responder.reverse_offers()[0]["state"], "active")
        # Move: pixel deltas map through the content area (1050 x 2220 px), from the centre.
        self.assertTrue(link.send_input(protocol.mousemove_msg(105, 222)))
        point = self.phone.expect("reverse_input")
        self.assertEqual((point["seq"], point["kind"], point["geometry"]), (1, "point", 1))
        self.assertAlmostEqual(point["payload"]["x"], 0.5 + 105 / 1049)
        self.assertAlmostEqual(point["payload"]["y"], 0.5 + 222 / 2219)
        self.ack(1)
        # Click, then scroll.
        self.assertTrue(link.send_input(dict(type="mousedown", data=dict(button="left"))))
        self.assertTrue(link.send_input(dict(type="mouseup", data=dict(button="left"))))
        tap = self.phone.expect("reverse_input")
        self.assertEqual((tap["seq"], tap["kind"]), (2, "tap"))
        self.ack(2)
        self.assertTrue(link.send_input(protocol.scroll_msg(-100, dx=100)))
        scroll = self.phone.expect("reverse_input")
        self.assertEqual(scroll["kind"], "scroll")
        self.assertEqual(scroll["payload"]["dx"], 1)
        self.assertEqual(scroll["payload"]["dy"], -1)
        self.ack(3)
        # The owner coming home ends the session; the phone is told why.
        self.assertTrue(link.post(protocol.focus_v6(2, self.pc.own)))
        self.assertEqual(self.phone.expect("reverse_stop"), dict(epoch=EPOCH, route=1, reason="user"))
        self.assertTrue(wait_for(lambda: self.changes[-1] == (link, False)))
        self.assertEqual(self.pc.responder.reverse_targets(), {})

    def test_acceptance_survives_a_session_and_a_new_offer_is_a_target_again(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        self.assertTrue(link.post(protocol.focus_v6(2, self.pc.own)))
        self.phone.expect("reverse_stop")
        self.assertEqual(self.pc.responder.reverse_targets(), {})
        self.phone.send(ready("b" * 32))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_targets() != {}))
        # An old epoch cannot be replayed into a second offer.
        self.pc.responder.stop_reverse(B)
        self.phone.send(ready("b" * 32))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()[0]["state"] == "stopped"))

    def test_stop_button_withdraws_target_and_requires_a_new_accept(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        self.assertTrue(self.pc.responder.stop_reverse(B))
        self.assertEqual(self.phone.expect("reverse_stop")["reason"], "user")
        self.assertEqual(self.pc.responder.reverse_targets(), {})
        self.assertTrue(wait_for(lambda: self.changes[-1] == (link, False)))
        self.phone.send(ready("c" * 32))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()[0]["state"] == "offered"))
        self.assertEqual(self.pc.responder.reverse_targets(), {})

    def test_link_loss_ends_target_and_session(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        self.phone.sock.shutdown(2)
        self.phone.close()
        self.assertTrue(wait_for(lambda: not link.live()))
        self.assertTrue(wait_for(lambda: self.changes[-1] == (link, False)))
        self.assertEqual(self.pc.responder.reverse_targets(), {})
        self.assertEqual(self.pc.responder.reverse_offers(), [])

    def test_refusal_and_stop_from_the_phone_end_the_session(self):
        for ending in ("refuse", "stop"):
            with self.subTest(ending=ending):
                self.connect()
                link = self.accepted()
                self.assertTrue(link.post(protocol.focus_v6(1, B)))
                focus = self.phone.expect("reverse_focus")
                if ending == "refuse":
                    self.phone.send(dict(type="reverse_refuse", data=dict(epoch=EPOCH, route=1, why="busy")))
                    self.assertTrue(wait_for(lambda: any(m["type"] == "refuse" for m in self.messages)))
                else:
                    self.phone.send(dict(type="reverse_accept", data=focus))
                    self.assertTrue(wait_for(lambda: any(m["type"] == "accept" for m in self.messages)))
                    self.phone.send(dict(type="reverse_stop", data=dict(epoch=EPOCH, route=1, reason="locked")))
                self.assertTrue(wait_for(lambda: self.pc.responder.reverse_targets() == {}))
                self.assertTrue(wait_for(lambda: self.changes[-1] == (link, False)))

    def test_malformed_frames_do_not_start_anything(self):
        self.connect()
        self.phone.send(dict(type="reverse_ready", data=dict(epoch="short", permissions=["pointer"], geometry=GEOMETRY)))
        self.phone.send(dict(type="reverse_ready", data=dict(epoch=EPOCH, permissions=["pointer"], geometry=GEOMETRY, extra=1)))
        self.phone.send(dict(type="reverse_ready", data=dict(epoch=EPOCH, permissions=["root"], geometry=GEOMETRY)))
        self.assertIsNotNone(self.phone.expect("ack"))
        self.assertEqual(self.pc.responder.reverse_offers(), [])
        self.assertEqual(self.pc.responder.reverse_targets(), {})

    def test_forward_driving_by_the_same_phone_excludes_reverse(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        self.phone.take()
        self.assertEqual(self.phone.expect("refuse")["why"], "busy")

    def test_input_ack_timeout_releases_the_owner(self):
        from core.owner import Owner, Send
        self.connect()
        link = self.accepted()
        now = [10.0]
        link._clock = lambda: now[0]
        link.adapter.clock = lambda: now[0]
        owner = Owner(protocol.id_text(self.pc.own), lambda: now[0])
        link._changed = lambda adapter, is_ready: (owner.link_up(adapter.peer_id, True) if is_ready
                                                   else owner.link_down(adapter.peer_id))
        link._message = lambda adapter, message: owner.accept(adapter.peer_id, message["data"])
        owner.link_up(link.peer_id, True)
        owner.set_input_mode("mouse")
        for action in owner.go(link.peer_id):
            if isinstance(action, Send):
                self.assertTrue(link.post(action.message))
        self.phone.send(dict(type="reverse_accept", data=self.phone.expect("reverse_focus")))
        self.assertTrue(wait_for(lambda: link.adapter.active))
        self.assertTrue(owner.away)
        for action in owner.input(protocol.mousemove_msg(10, 20)):
            if isinstance(action, Send):
                self.assertTrue(link.send_input(action.message))
        self.phone.expect("reverse_input")
        now[0] += 2.01
        link.tick()
        self.assertFalse(owner.away)
        self.assertEqual(self.phone.expect("reverse_stop")["reason"], "timeout")

    def test_drag_is_cancelled_without_a_tap(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        self.assertTrue(link.send_input(dict(type="mousedown", data=dict(button="left"))))
        link.send_input(protocol.mousemove_msg(1, 0))
        self.assertEqual(self.phone.expect("reverse_stop")["reason"], "interrupted")

    def test_runtime_projection_does_not_change_saved_phone_roles(self):
        android = entry(B, "Phone", platform="android", port=0, send=False)
        ios = dict(android, platform="ios")
        self.assertEqual(peerlist.crossing_peers([android], {}), [])
        self.assertEqual(peerlist.crossing_peers([ios], {android["id"]: GEOMETRY}), [])
        projected = peerlist.crossing_peers([android], {android["id"]: GEOMETRY})
        self.assertTrue(projected[0]["send"])
        self.assertEqual(projected[0]["port"], -1)
        self.assertEqual(projected[0]["displays"]["0"], dict(x=0, y=0, w=1050, h=2220))
        self.assertEqual((android["port"], android["send"]), (0, False))

    def test_row_view_covers_every_state(self):
        for state, action in (("offered", "accept"), ("accepted", "stop"), ("active", "stop"), ("stopped", None)):
            view = reverse_desktop.row_view(dict(id="x", name="Pixel", state=state, reason=""))
            self.assertEqual(view["action"], action)
            self.assertIn("Pixel", view["title"])


if __name__ == "__main__":
    unittest.main()
