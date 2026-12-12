"""MAX_RESISTANCE_PX went from 1000 to 2000 in 1.6, but a Beamer 1.5.21 peer refuses a focus whose
`resistance_px` is above 1000 as malformed. The owner sends the full value only to a peer that said
WIDE_RESISTANCE_CAPABILITY, and at most 1000 to any other."""

import unittest

from core import owner, protocol
from core.owner import Send


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def resistances(actions, peer):
    return [a.message["data"].get("resistance_px") for a in actions
            if isinstance(a, Send) and a.peer == peer and a.message["type"] == "focus"]


class ResistanceCapTests(unittest.TestCase):
    def setUp(self):
        self.o = owner.Owner("A", Clock(), resistance_px=1800)
        self.o.link_up("OLD", True)
        self.o.link_up("NEW", True, wide_resistance=True)

    def test_the_limits_agree_with_the_wire(self):
        self.assertEqual(owner.LEGACY_MAX_RESISTANCE_PX, protocol.LEGACY_MAX_RESISTANCE_PX)
        self.assertLess(protocol.LEGACY_MAX_RESISTANCE_PX, protocol.MAX_RESISTANCE_PX)
        self.assertIn(protocol.WIDE_RESISTANCE_CAPABILITY, protocol._EXTENSION_ONLY_CAPABILITIES)

    def test_a_peer_without_the_capability_gets_at_most_1000(self):
        self.assertEqual(resistances(self.o.go("OLD"), "OLD"), [protocol.LEGACY_MAX_RESISTANCE_PX])

    def test_a_peer_with_the_capability_gets_the_full_value(self):
        self.assertEqual(resistances(self.o.go("NEW"), "NEW"), [1800])

    def test_a_capped_focus_is_one_a_1_5_21_peer_reads(self):
        sent = [a for a in self.o.go("OLD") if isinstance(a, Send)][0].message["data"]
        self.assertLessEqual(sent["resistance_px"], 1000)  # 1.5.21's MAX_RESISTANCE_PX

    def test_a_stay_is_capped_the_same_way(self):
        self.o.go("OLD")
        self.o.accept("OLD", {"route": self.o.route})
        self.assertEqual(resistances(self.o.link_up("C", True), "OLD"), [protocol.LEGACY_MAX_RESISTANCE_PX])

    def test_a_value_within_the_old_limit_is_sent_unchanged(self):
        small = owner.Owner("A", Clock(), resistance_px=400)
        small.link_up("OLD", True)
        self.assertEqual(resistances(small.go("OLD"), "OLD"), [400])

    def test_a_relink_without_the_capability_caps_again(self):
        self.o.link_up("NEW", True)
        self.assertEqual(resistances(self.o.go("NEW"), "NEW"), [protocol.LEGACY_MAX_RESISTANCE_PX])

    def test_a_phone_still_leaves_resistance_out(self):
        phone = owner.Owner("P", Clock(), resistance_px=None)
        phone.link_up("OLD", True)
        self.assertEqual(resistances(phone.go("OLD"), "OLD"), [None])


if __name__ == "__main__":
    unittest.main()
