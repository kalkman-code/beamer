import ast
import json
import unittest
from unittest.mock import patch
import uuid
from pathlib import Path

from core import desktop_shortcuts_wire as wire
from core import feature_flags
from core import protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, HERE, Initiator, Machine, entry, wait_for

PEER = protocol.id_text(bytes(range(1, 17)))
CHORD = {"key": "b", "modifiers": ["primary"]}


@made_up_time.each_test
class ShortcutWireTests(unittest.TestCase):
    def test_shared_phone_vectors(self):
        path = Path(__file__).resolve().parents[2] / "tools" / "desktop_shortcuts_vectors.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["symbols"], list(wire.ICONS))
        self.assertEqual(len(data["symbols"]), 16)
        for case in data["vectors"]:
            with self.subTest(case["name"]):
                self.assertEqual(wire.read(case["message"]) is not None, case["valid"])

    def test_message_round_trips(self):
        item = wire.new_shortcut("Build", "terminal", CHORD)
        message = wire.message(PEER, {"revision": 3, "shortcuts": [item]})
        self.assertEqual(message["type"], "desktop_shortcuts_sync")
        self.assertEqual(message["data"]["revision"], 3)
        self.assertEqual(wire.read(json.loads(json.dumps(message))), message)

    def test_save_bumps_revision_only_on_change(self):
        item = wire.new_shortcut("Build", "terminal", CHORD)
        first = wire.saved(None, [item])
        self.assertEqual(first["revision"], 1)
        self.assertEqual(wire.saved(first, [item]), first)
        renamed = dict(item, name="Compile")
        self.assertEqual(wire.saved(first, [renamed])["revision"], 2)
        self.assertEqual(wire.saved(first, [])["revision"], 2)

    def test_editor_validation(self):
        for name in ("", "  ", "x" * 49, "a\nb", 5):
            with self.assertRaises(ValueError, msg=repr(name)):
                wire.new_shortcut(name, "star", CHORD)
        self.assertEqual(wire.new_shortcut(" Pad ", "star", CHORD)["name"], "Pad")
        with self.assertRaises(ValueError):
            wire.new_shortcut("A", "rocket", CHORD)
        for chord in ({"key": "B", "modifiers": []}, {"key": "nope_key", "modifiers": []},
                      {"key": "a", "modifiers": ["meta"]}, {"key": "a"}, "a"):
            with self.assertRaises(ValueError, msg=repr(chord)):
                wire.new_shortcut("A", "star", chord)
        self.assertEqual(wire.new_shortcut("A", "star", {"key": "f5", "modifiers": []})["chord"]["modifiers"], [])
        with self.assertRaises(ValueError):
            wire.saved(None, [wire.new_shortcut(str(n), "star", CHORD) for n in range(33)])

    def test_modifiers_are_ordered_canonically(self):
        chord = wire.new_shortcut("A", "star", {"key": "a", "modifiers": ["shift", "primary"]})["chord"]
        self.assertEqual(chord["modifiers"], ["primary", "shift"])

    def test_settings_repair_drops_bad_and_repeated(self):
        good = wire.new_shortcut("A", "star", CHORD)
        repaired = wire.document({"revision": "x", "shortcuts": [good, good, {"id": "no"}, 7]})
        self.assertEqual(repaired, {"revision": 1, "shortcuts": [good]})
        self.assertEqual(wire.document(None), {"revision": 0, "shortcuts": []})
        many = [wire.new_shortcut(str(n), "star", CHORD) for n in range(40)]
        self.assertEqual(len(wire.document({"revision": 1, "shortcuts": many})["shortcuts"]), 32)

    def test_revision_zero_never_carries_a_list(self):
        item = wire.new_shortcut("A", "star", CHORD)
        raw = {"type": wire.MESSAGE, "data": {"version": 1, "peer_id": PEER, "revision": 0, "shortcuts": [item]}}
        self.assertIsNone(wire.read(raw))

    def test_chord_text(self):
        chord = {"key": "b", "modifiers": ["primary", "shift"]}
        self.assertEqual(wire.chord_text(chord, "macos"), "Cmd+Shift+B")
        self.assertEqual(wire.chord_text(chord), "Ctrl+Shift+B")
        self.assertEqual(wire.chord_text({"key": "page_up", "modifiers": []}), "Page up")
        self.assertEqual(wire.chord_text({"key": "f5", "modifiers": ["cmd"]}), "Win+F5")

    def test_capability_offer_only_to_asking_phones(self):
        base = ["a%d" % n for n in range(15)] + ["profiles"]
        offered = wire.capability_offer(base, [wire.CAPABILITY], "ios")
        self.assertEqual(len(offered), protocol.MAX_CAPS)
        self.assertIn(wire.CAPABILITY, offered)
        self.assertNotIn("profiles", offered)
        self.assertNotIn(wire.CAPABILITY, wire.capability_offer(base, [], "android"))
        self.assertNotIn(wire.CAPABILITY, wire.capability_offer(base, [wire.CAPABILITY], "windows"))
        self.assertEqual(wire.capability_offer(base, [wire.CAPABILITY], "ios", enabled=False), base)
        tight = ["a%d" % n for n in range(16)]
        self.assertEqual(wire.capability_offer(tight, [wire.CAPABILITY], "ios"), tight)

    def test_production_mac_services_leave_room_for_phone_shortcuts(self):
        source = Path(__file__).resolve().parents[2] / 'mac_app' / 'bridge.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == 'CAPABILITIES'
                                  for target in node.targets))
        caps = list(ast.literal_eval(assignment.value)) + [protocol.CROSSING_HOLD_CAPABILITY,
            'group_intro_v1', 'node_mode_v1', 'audio_follow_v1']
        for platform in ('ios', 'android'):
            with self.subTest(platform=platform):
                offered = protocol.caps_for_peer(caps, platform)
                offered = wire.capability_offer(offered, [wire.CAPABILITY], platform)
                self.assertIn(wire.CAPABILITY, offered)
                self.assertNotIn('node_mode_v1', offered)
                self.assertLessEqual(len(offered), protocol.MAX_CAPS)


@made_up_time.each_test
@patch.object(feature_flags, "PHONE_FEATURES", True)
class ShortcutLinkTests(unittest.TestCase):
    ITEM = wire.new_shortcut("Build", "terminal", CHORD)

    def start(self, **fields):
        doc = {"revision": 4, "shortcuts": [self.ITEM]}
        self.doc = doc
        self.machine = Machine([entry(B, "Phone", platform="ios", port=0)], caps=(*CAPS[:15], "profiles", wire.CAPABILITY),
                               shortcuts=lambda: self.doc).start()
        self.addCleanup(self.machine.stop)
        self.phone = Initiator(self.machine)
        self.addCleanup(self.phone.close)
        hello = dict(platform="ios", port=0, caps=[*CAPS[:14], wire.CAPABILITY])
        hello.update(fields)
        self.phone.handshake(self.phone.hello(**hello))
        self.assertTrue(wait_for(lambda: (B, True) in self.machine.links))

    def test_list_arrives_on_connect_and_again_on_change(self):
        self.start()
        first = self.phone.expect(wire.MESSAGE)
        self.assertEqual(wire.read({"type": wire.MESSAGE, "data": first})["data"]["shortcuts"], [self.ITEM])
        self.assertEqual(first["revision"], 4)
        self.assertEqual(first["peer_id"], protocol.id_text(HERE))
        self.doc = {"revision": 5, "shortcuts": []}
        self.machine.responder.send_shortcuts()
        self.assertEqual(self.phone.expect(wire.MESSAGE, where=lambda data: data["revision"] == 5)["shortcuts"], [])

    def test_phone_that_did_not_ask_gets_nothing(self):
        self.start(caps=CAPS[:14])
        self.machine.responder.send_shortcuts()
        self.assertIsNone(self.phone.expect(wire.MESSAGE, timeout=0.5))

    def test_generic_send_cannot_push_the_message(self):
        self.start()
        self.assertFalse(self.machine.responder.send(B, wire.message(protocol.id_text(HERE), self.doc)))


if __name__ == "__main__":
    unittest.main()
