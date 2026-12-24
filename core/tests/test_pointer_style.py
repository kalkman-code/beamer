import json
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    from core import pointer_style
except ImportError:
    pointer_style = None
from core import protocol
from core import feature_flags
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, Initiator, Machine, entry, wait_for


VECTORS_PATH = Path(__file__).resolve().parents[2] / "tools" / "pointer_style_vectors.json"


def _phone_entry(peer_id=B, name="iPhone", platform="ios"):
    return entry(peer_id, name, platform=platform, port=0, host="", send=False, allow_drive=True)


@made_up_time.each_test
@patch.object(feature_flags, "PHONE_FEATURES", True)
class PointerStyleShortcutTests(unittest.TestCase):
    def _connect_phone(self, caps=None, pointer_style_cb=None):
        responder_caps = list(CAPS) + ["pointer_style"] if caps is None else list(caps)
        machine = Machine([_phone_entry()], caps=responder_caps)
        if pointer_style_cb is not None:
            machine.responder._callbacks["pointer_style"] = pointer_style_cb
        machine.start()
        self.addCleanup(machine.stop)
        phone = Initiator(machine, peer=B)
        self.addCleanup(phone.close)
        welcome = phone.handshake(
            phone.hello(
                name="iPhone",
                platform="ios",
                port=0,
                caps=["text", "phone_layout_v1", "phone_layout_macros_v1"],
            )
        )
        route = phone.take()
        self.assertEqual(phone.answer(route), (protocol.MSG_ACCEPT, {"route": route}))
        return machine, phone, welcome

    def test_presenter_laser_shortcut_swallows_l_and_toggles_overlay(self):
        overlays = []
        machine, phone, welcome = self._connect_phone(pointer_style_cb=overlays.append)
        self.assertIn("pointer_style", welcome["caps"])

        seq1 = phone.key(protocol.MSG_KEYDOWN, "l")
        seq2 = phone.key(protocol.MSG_KEYUP, "l")
        self.assertIsNotNone(phone.acked(seq2))

        self.assertEqual(machine.injected(), [])
        self.assertEqual(len(overlays), 1)
        self.assertIsNotNone(overlays[-1])
        self.assertEqual(overlays[-1]["style"], "dot")
        self.assertEqual(overlays[-1]["size"], "medium")
        self.assertEqual(overlays[-1]["colour"], "red")
        self.assertEqual(overlays[-1]["visibility"], "always")
        self.assertTrue(overlays[-1]["visible"])

        seq3 = phone.key(protocol.MSG_KEYDOWN, "l")
        seq4 = phone.key(protocol.MSG_KEYUP, "l")
        self.assertIsNotNone(phone.acked(seq4))

        self.assertEqual(machine.injected(), [])
        self.assertEqual(len(overlays), 2)
        self.assertIsNone(overlays[-1])

    def test_laser_hold_swallows_repeats_even_after_modifier_changes(self):
        overlays = []
        machine, phone, _ = self._connect_phone(pointer_style_cb=overlays.append)
        phone.key(protocol.MSG_KEYDOWN, "l")
        phone.key(protocol.MSG_KEYDOWN, "l")
        phone.key(protocol.MSG_KEYDOWN, "ctrl")
        phone.key(protocol.MSG_KEYDOWN, "l")
        phone.key(protocol.MSG_KEYUP, "l")
        end = phone.key(protocol.MSG_KEYUP, "ctrl")
        self.assertIsNotNone(phone.acked(end))
        self.assertEqual(len(overlays), 1)
        self.assertTrue(overlays[0]["visible"])
        self.assertNotIn(("key", "l", True), machine.injected())
        self.assertNotIn(("key", "l", False), machine.injected())
        self.assertFalse(machine.responder._owner.swallowed_keys)

    def test_presenter_laser_shortcut_promotes_held_pointer_style_to_always(self):
        overlays = []
        machine, phone, _ = self._connect_phone(pointer_style_cb=overlays.append)

        phone.send(
            {
                "type": "pointer_style",
                "data": {
                    "style": "ring",
                    "size": "large",
                    "colour": "amber",
                    "visibility": "held",
                    "fade_seconds": 0.0,
                    "on": False,
                },
            }
        )
        self.assertTrue(wait_for(lambda: len(overlays) == 1))
        self.assertFalse(overlays[-1]["visible"])

        seq1 = phone.key(protocol.MSG_KEYDOWN, "l")
        seq2 = phone.key(protocol.MSG_KEYUP, "l")
        self.assertIsNotNone(phone.acked(seq2))

        self.assertEqual(machine.injected(), [])
        self.assertEqual(overlays[-1]["style"], "ring")
        self.assertEqual(overlays[-1]["size"], "large")
        self.assertEqual(overlays[-1]["colour"], "amber")
        self.assertEqual(overlays[-1]["visibility"], "always")
        self.assertTrue(overlays[-1]["visible"])

    def test_modified_l_and_text_input_are_not_intercepted_as_laser(self):
        overlays = []
        machine, phone, _ = self._connect_phone(pointer_style_cb=overlays.append)

        phone.key(protocol.MSG_KEYDOWN, "cmd")
        phone.key(protocol.MSG_KEYDOWN, "l")
        phone.key(protocol.MSG_KEYUP, "l")
        seq_cmd_up = phone.key(protocol.MSG_KEYUP, "cmd")
        seq_text = phone.input(protocol.text_msg("l"))
        self.assertIsNotNone(phone.acked(seq_text))
        self.assertIsNotNone(phone.acked(seq_cmd_up))

        self.assertEqual(overlays, [])
        self.assertIn(("key", "l", True), machine.injected())
        self.assertIn(("key", "l", False), machine.injected())
        self.assertIn(("text", "l"), machine.injected())

    def test_modified_l_keeps_its_repeat_and_release_after_modifier_is_released(self):
        overlays = []
        machine, phone, _ = self._connect_phone(pointer_style_cb=overlays.append)
        phone.key(protocol.MSG_KEYDOWN, "ctrl")
        phone.key(protocol.MSG_KEYDOWN, "l")
        phone.key(protocol.MSG_KEYUP, "ctrl")
        phone.key(protocol.MSG_KEYDOWN, "l")
        end = phone.key(protocol.MSG_KEYUP, "l")
        self.assertIsNotNone(phone.acked(end))
        self.assertEqual(overlays, [])
        self.assertEqual(machine.injected(), [
            ("key", "ctrl", True), ("key", "l", True), ("key", "ctrl", False),
            ("key", "l", True), ("key", "l", False)])
        self.assertEqual(machine.responder._owner.held, {})

    def test_laser_shortcut_never_types_l_and_reports_reason_when_unavailable(self):
        machine, phone, _ = self._connect_phone(caps=CAPS, pointer_style_cb=None)

        seq1 = phone.key(protocol.MSG_KEYDOWN, "l")
        seq2 = phone.key(protocol.MSG_KEYUP, "l")
        self.assertIsNotNone(phone.acked(seq2))

        self.assertEqual(machine.injected(), [])
        self.assertIsNotNone(pointer_style)
        self.assertTrue(
            any(
                detail == pointer_style.LASER_UNAVAILABLE_STATUS
                for _, detail in machine.statuses
            ),
            f"Expected unavailable status in {machine.statuses!r}",
        )

    def test_laser_shortcut_reports_reason_when_overlay_callback_rejects(self):
        machine, phone, _ = self._connect_phone(pointer_style_cb=lambda _state: False)

        seq1 = phone.key(protocol.MSG_KEYDOWN, "l")
        seq2 = phone.key(protocol.MSG_KEYUP, "l")
        self.assertIsNotNone(phone.acked(seq2))

        self.assertEqual(machine.injected(), [])
        self.assertTrue(
            wait_for(
                lambda: any(
                    detail == pointer_style.LASER_UNAVAILABLE_STATUS
                    for _, detail in machine.statuses
                )
            )
        )


@made_up_time.each_test
class PointerStyleVectorTests(unittest.TestCase):
    def test_shared_vectors(self):
        self.assertIsNotNone(pointer_style)
        vectors = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
        for case in vectors["valid"]:
            with self.subTest(case=case["name"]):
                msg = json.loads(case["raw"])
                parsed = pointer_style.parse_message(msg)
                self.assertEqual(parsed, case["expected"])
                state = pointer_style.PointerStyleState()
                snapshot = state.apply(parsed, now=100.0)
                self.assertIsNotNone(snapshot)
                self.assertEqual(snapshot["visible"], case["visible"])

        for case in vectors["invalid"]:
            with self.subTest(case=case["name"]):
                msg = json.loads(case["raw"])
                self.assertIsNone(pointer_style.parse_message(msg))

    def test_fade_visibility_tracks_active_hold_and_deadline(self):
        self.assertIsNotNone(pointer_style)
        state = pointer_style.PointerStyleState()
        active = state.apply(
            {
                "style": "spotlight",
                "size": "large",
                "colour": "white",
                "visibility": "fade",
                "fade_seconds": 1.5,
                "on": True,
            },
            now=10.0,
        )
        self.assertTrue(active["visible"])
        released = state.apply(
            {
                "style": "spotlight",
                "size": "large",
                "colour": "white",
                "visibility": "fade",
                "fade_seconds": 1.5,
                "on": False,
            },
            now=12.0,
        )
        self.assertTrue(pointer_style.shown(released, now=13.0))
        self.assertFalse(pointer_style.shown(released, now=13.6))


if __name__ == "__main__":
    unittest.main()
