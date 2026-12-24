"""The selected leader's settings reach the reciprocal receiver over encrypted loopback."""

import unittest
from unittest import mock

from core import crossing_follow, protocol, return_edge, settings_sync
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, Initiator, Machine, entry, wait_for


@made_up_time.each_test
class CrossingFollowTransportTests(unittest.TestCase):
    def test_synced_rig_left_edge_returns_after_notch_and_normal_entry(self):
        leader, follower = protocol.id_text(B), protocol.id_text(HERE)
        source = {"machine_id": leader, "peers": [entry(HERE, "Desk", side="right", ways={
            "edge": True, "thirds": ["middle"], "edges": [], "corners": [], "notch": True})]}
        advertised = settings_sync.message_data(False, 1, design_state={
            "set_at": 10, "by": leader, "path": [leader],
            "values": {"glow_style": "beam"}, "crossing": crossing_follow.snapshot(source)})
        for notch in (False, True):
            with self.subTest(notch=notch):
                machine = Machine([entry(B, "Mac", side="top", ways={"edge": False}, notch_return=False)])
                machine.settings.data.update(layout={
                    follower: dict(x=0, y=0, w=160, h=100),
                    leader: dict(x=0, y=-100, w=160, h=100)}, layout_set_at=500, layout_by=follower)
                machine.start()
                self.addCleanup(machine.stop)
                link = Initiator(machine, B)
                self.addCleanup(link.close)
                link.handshake()
                link.send(protocol.settings_msg(advertised))
                self.assertTrue(wait_for(lambda: bool(machine.settings_seen)))
                peer, data = machine.settings_seen[-1]
                self.assertEqual(peer, B)
                state = settings_sync.read_design_state(data, {"alt_r"})
                out = crossing_follow.follow(machine.settings.load(), leader, state["crossing"],
                                             platform="pc", capable=(leader, follower), now=600)
                machine.settings.save(out["settings"])
                machine.responder.rearm()
                self.assertEqual(machine.settings.data["peers"][0]["side"], "left")
                self.assertFalse(machine.settings.data["peers"][0]["notch_return"])
                fields = dict(edge="bottom" if notch else "left", offset=0.5)
                if notch:
                    fields["notch_return"] = [0.45, 0.55]
                with mock.patch.object(return_edge, "ARRIVAL_GRACE_SECONDS", 0):
                    route = link.take(**fields)
                    self.assertEqual(link.answer(route), (protocol.MSG_ACCEPT,
                                                          {"route": route, "crossing_local_held": False}))
                    self.assertTrue(wait_for(lambda: bool(machine.arrivals)))
                    machine.desktop.cursor = (0, 540)
                    self.assertIsNotNone(link.acked(link.move(-200, 0)))
                    returned = link.expect(protocol.MSG_SWITCH)
                self.assertEqual(returned["next"], leader)
                self.assertNotIn("notch_return", returned)
                link.close()
                machine.stop()


if __name__ == "__main__":
    unittest.main()
