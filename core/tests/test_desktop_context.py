import copy
import unittest
import json
from pathlib import Path

from core import desktop_context_wire as wire
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, Initiator, Machine, entry, wait_for
from unittest.mock import Mock


SAMPLE = {
    "app": {"id": "com.apple.Keynote", "name": "Keynote", "window_title": "Private deck", "path": "/private"},
    "audio": {"volume": 0.4, "muted": False},
    "media": {"app_id": "com.apple.Music", "title": "Song", "artist": "Artist", "state": "playing"},
    "presentation": {"app_id": "com.apple.Keynote", "slide": 2, "total": 5, "notes": "Private notes"},
}


@made_up_time.each_test
class ContextWireTests(unittest.TestCase):
    def test_shared_phone_vectors(self):
        path = Path(__file__).resolve().parents[2] / "tools" / "desktop_context_vectors.json"
        for case in json.loads(path.read_text(encoding="utf-8"))["vectors"]:
            with self.subTest(case["name"]):
                self.assertEqual(wire.read(case["message"]) is not None, case["valid"])

    def test_default_off_and_strict_booleans(self):
        for raw in (None, [], {}, {"enabled": 1}, {"enabled": "true"}):
            self.assertFalse(wire.permissions(raw)["enabled"])
            result = wire.message(SAMPLE, raw, 1)
            self.assertFalse(result["data"]["enabled"])
            self.assertTrue(all(result["data"][key] is None for key in wire.SECTIONS))

    def test_identity_only_and_volume_are_default_opt_in(self):
        result = wire.message(SAMPLE, {"enabled": True}, 1)["data"]
        self.assertEqual(result["app"], {"id": "com.apple.Keynote", "name": "Keynote"})
        self.assertEqual(result["audio"], SAMPLE["audio"])
        self.assertIsNone(result["media"])
        self.assertIsNone(result["presentation"])

    def test_scopes_and_unavailable_fields(self):
        policy = dict.fromkeys(wire.PERMISSION_KEYS, True)
        result = wire.message(SAMPLE, policy, 2)
        self.assertEqual(result["data"]["presentation"]["notes"], "Private notes")
        self.assertEqual(result["data"]["app"]["window_title"], "Private deck")
        self.assertNotIn("path", result["data"]["app"])
        self.assertEqual(wire.read(result), result)
        self.assertIsNone(wire.message({}, policy, 3)["data"]["app"])

    def test_redaction_at_send_revokes_queued_fields(self):
        result = wire.message(SAMPLE, dict.fromkeys(wire.PERMISSION_KEYS, True), 2)
        limited = wire.redact(result, {"enabled": True})
        self.assertNotIn("window_title", limited["data"]["app"])
        self.assertIsNone(limited["data"]["media"])
        self.assertIsNone(limited["data"]["presentation"])
        revoked = wire.redact(result, {})
        self.assertFalse(revoked["data"]["enabled"])
        self.assertTrue(all(revoked["data"][key] is None for key in wire.SECTIONS))

    def test_invalid_native_values_do_not_escape(self):
        sample = copy.deepcopy(SAMPLE)
        sample["audio"]["volume"] = float("nan")
        sample["presentation"]["slide"] = True
        result = wire.message(sample, dict.fromkeys(wire.PERMISSION_KEYS, True), 1)
        self.assertIsNone(result["data"]["audio"])
        self.assertIsNone(result["data"]["presentation"])
        self.assertIsNotNone(result["data"]["app"])

    def test_malformed_native_media_and_volume_are_unavailable(self):
        sample = copy.deepcopy(SAMPLE)
        sample["media"]["state"] = []
        sample["audio"]["volume"] = 10 ** 400
        result = wire.message(sample, dict.fromkeys(wire.PERMISSION_KEYS, True), 1)
        self.assertIsNone(result["data"]["media"])
        self.assertIsNone(result["data"]["audio"])

    def test_receiver_rejects_privacy_violations_and_bad_types(self):
        valid = wire.message(SAMPLE, {"enabled": True}, 1)
        for key, value in (("version", 2), ("seq", True), ("enabled", 1), ("expires_in_ms", 999999)):
            bad = copy.deepcopy(valid)
            bad["data"][key] = value
            self.assertIsNone(wire.read(bad), key)
        for section in ("media", "presentation"):
            bad = copy.deepcopy(valid)
            bad["data"][section] = SAMPLE[section]
            self.assertIsNone(wire.read(bad), section)
        bad = copy.deepcopy(valid)
        bad["data"]["app"]["window_title"] = "leak"
        self.assertIsNone(wire.read(bad))

    def test_utf8_limits_and_notes_require_presentation(self):
        sample = copy.deepcopy(SAMPLE)
        sample["presentation"]["notes"] = "é" * 9000
        result = wire.message(sample, dict.fromkeys(wire.PERMISSION_KEYS, True), 1)
        self.assertLessEqual(len(result["data"]["presentation"]["notes"].encode()), 8192)
        self.assertIsNotNone(wire.read(result))
        self.assertFalse(wire.permissions({"enabled": True, "notes": True})["notes"])


@made_up_time.each_test
class ContextLinkTests(unittest.TestCase):
    def setUp(self):
        from core import feature_flags
        from unittest import mock
        gate = mock.patch.object(feature_flags, "PHONE_FEATURES", True)
        gate.start()
        self.addCleanup(gate.stop)
        self.machine = Machine([entry(B, "Phone", platform="ios", port=0)], caps=(*CAPS, wire.CAPABILITY)).start()
        self.addCleanup(self.machine.stop)

    def connect(self, **changes):
        self.phone = Initiator(self.machine)
        self.addCleanup(self.phone.close)
        fields = dict(platform="ios", port=0, caps=[*CAPS, wire.CAPABILITY])
        fields.update(changes)
        self.phone.handshake(self.phone.hello(**fields))
        self.assertTrue(wait_for(lambda: (B, True) in self.machine.links))

    def test_capability_and_phone_role_required(self):
        self.connect(caps=CAPS)
        self.assertEqual(self.machine.responder.context_targets(), [])
        self.assertFalse(self.machine.responder.send(B, wire.message(SAMPLE, {"enabled": True}, 1)))

    def test_desktop_cannot_receive_phone_context(self):
        self.machine.settings.data['peers'][0].update(platform='windows', port=24820)
        self.connect(platform="windows", port=24820)
        self.assertEqual(self.machine.responder.context_targets(), [])

    def test_opt_in_send_and_revoke_in_flight_snapshot(self):
        self.connect()
        server = self.machine.responder
        link, generation, policy = server.context_targets()[0]
        self.assertFalse(policy["enabled"])
        self.machine.settings.data["peers"][0]["desktop_context"] = {"enabled": True}
        server.peers_changed()
        link, generation, policy = server.context_targets()[0]
        self.assertTrue(server.send_context(link, generation, SAMPLE, policy))
        received = self.phone.expect(wire.MESSAGE, where=lambda data: data["enabled"])
        self.assertIsNotNone(received)
        self.assertEqual(received["app"], {"id": "com.apple.Keynote", "name": "Keynote"})
        self.machine.settings.data["peers"][0]["desktop_context"] = {}
        server.peers_changed()
        self.assertFalse(server.send_context(link, generation, SAMPLE, policy))
        self.assertFalse(self.phone.expect(wire.MESSAGE)["enabled"])

    def test_removed_peer_and_corrupt_settings_fail_closed(self):
        self.connect()
        server = self.machine.responder
        link, generation, policy = server.context_targets()[0]
        self.machine.settings.data["peers"] = []
        self.assertEqual(server.context_targets(), [])
        self.assertFalse(server.send_context(link, generation, SAMPLE, policy))

    def test_writer_rechecks_consent_even_without_refresh_callback(self):
        from core.receiver import _ContextDelivery
        self.connect()
        server = self.machine.responder
        link, generation, _ = server.context_targets()[0]
        delivery = _ContextDelivery(generation, wire.message(SAMPLE, dict.fromkeys(wire.PERMISSION_KEYS, True), 1))
        self.machine.settings.data["peers"][0]["desktop_context"] = {"enabled": True}
        result = server._context_for_send(link, delivery)
        self.assertNotIn("window_title", result["data"]["app"])
        self.assertIsNone(result["data"]["presentation"])
        self.machine.settings.data["peers"][0]["desktop_context"] = {}
        self.assertFalse(server._context_for_send(link, delivery)["data"]["enabled"])


@made_up_time.each_test
class ContextFeedTests(unittest.TestCase):
    def test_no_native_reads_without_opt_in_and_no_duplicate_updates(self):
        from core.desktop_context import DesktopContextFeed
        adapter = Mock()
        adapter.snapshot.return_value = SAMPLE
        server = Mock()
        server.context_targets.return_value = []
        feed = DesktopContextFeed(server, adapter)
        feed.poll()
        adapter.snapshot.assert_not_called()
        link = object()
        server.context_targets.return_value = [(link, 0, wire.permissions(None))]
        feed.poll()
        adapter.snapshot.assert_not_called()
        server.send_context.assert_called_once()
        policy = wire.permissions({"enabled": True, "media": True})
        server.context_targets.return_value = [(link, 1, policy)]
        feed.poll()
        adapter.snapshot.assert_called_once_with(include_window_title=False, include_media=True,
                                                  include_presentation=False, include_notes=False)
        self.assertEqual(server.send_context.call_count, 2)
        feed.poll()
        self.assertEqual(server.send_context.call_count, 2)

    def test_sampling_failure_clears_previous_snapshot(self):
        from core.desktop_context import DesktopContextFeed
        adapter = Mock()
        adapter.snapshot.side_effect = [SAMPLE, RuntimeError("private error")]
        server = Mock()
        server.context_targets.return_value = [(object(), 0, wire.permissions({"enabled": True}))]
        feed = DesktopContextFeed(server, adapter)
        feed.poll()
        feed.poll()
        self.assertEqual(server.send_context.call_args.args[2], {})


if __name__ == "__main__":
    unittest.main()
