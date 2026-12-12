"""Synthetic request vectors; no native app, settings or capture imports."""

import json
from pathlib import Path
import unittest

from core import screen_view_contract as s
from core import screen_ink
from core import video_contract as v


class ScreenViewContractTests(unittest.TestCase):
    def setUp(self):
        self.vectors = json.loads((Path(__file__).parents[2] /
                                  'docs/screen-view/vectors.json').read_text())

    def test_fixed_vectors_and_independent_result(self):
        self.assertEqual({m['type'] for m in self.vectors}, s.TYPES)
        self.assertEqual({m['status'] for m in self.vectors if 'status' in m},
                         {'pending', 'declined', 'unavailable', 'busy', 'stopped'})
        for message in self.vectors:
            actual = s.validate(message)
            self.assertEqual(actual, message)
            self.assertIsNot(actual, message)

    def test_strict_fields_types_and_nonzero_canonical_request(self):
        for message in self.vectors:
            for changed in (dict(message, extra=0), dict(message, version=True),
                            dict(message, version=1.0), dict(message, version=2),
                            dict(message, request='0' * 32), dict(message, request='AA' * 16),
                            dict(message, request=7), dict(message, type=[])):
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    s.validate(changed)
            for field in message:
                changed = message.copy()
                del changed[field]
                with self.assertRaises(ValueError):
                    s.validate(changed)
        for message in (None, [], True, 'screen_view_cancel'):
            with self.assertRaises(ValueError):
                s.validate(message)

    def test_profiles_and_result_codes_are_bounded(self):
        request = self.vectors[0]
        for profile in v.PROFILES:
            self.assertEqual(s.validate(dict(request, profile=profile))['profile'], profile)
        for profile in ([], None, True, 'native', 'Small'):
            with self.assertRaises(ValueError):
                s.validate(dict(request, profile=profile))
        result = self.vectors[1]
        for reason in ('', 'A', 'has space',
                       'unsafe\n', 'é', 'a' * 65, 'safety-1', None, []):
            with self.assertRaises(ValueError):
                s.validate(dict(result, reason=reason))
        for reason in ('busy', 'source-unavailable', 'a' * 64):
            self.assertEqual(s.validate(dict(result, reason=reason))['reason'], reason)
        for status in ('accepted', 'live', None, []):
            with self.assertRaises(ValueError):
                s.validate(dict(result, status=status))

    def test_request_never_supplies_identity_display_or_grant(self):
        for field in ('source', 'destination', 'viewer', 'display', 'grant', 'port'):
            with self.assertRaises(ValueError):
                s.validate(dict(self.vectors[0], **{field: '11' * 16}))

    def test_extension_requires_both_capabilities_on_each_link_end(self):
        full = [v.CAPABILITY, s.CAPABILITY]
        self.assertTrue(s.supported(full))
        self.assertTrue(s.negotiated(full, tuple(full)))
        for caps in (None, [], [s.CAPABILITY], [v.CAPABILITY], s.CAPABILITY, [True]):
            self.assertFalse(s.supported(caps))
            self.assertFalse(s.negotiated(full, caps))
            self.assertFalse(s.negotiated(caps, full))

    def test_existing_video_messages_remain_separate(self):
        vectors = json.loads((Path(__file__).parents[2] / 'docs/pipj2/vectors.json').read_text())
        for message in vectors:
            self.assertEqual(v.validate(message), message)
            with self.assertRaises(ValueError):
                s.validate(message)

    def test_capability_budget_keeps_pair_atomic_and_preserves_input(self):
        from core.protocol import caps_for_peer
        base = ['clipboard', 'files_v1', 'text'] + [f'legacy_{i}' for i in range(12)]
        for platform in ('ios', 'android', 'macos', 'windows'):
            result = caps_for_peer(base + ['video-v1', s.CAPABILITY, screen_ink.CAPABILITY], platform)
            self.assertTrue(set(base).issubset(result))
            self.assertNotIn(s.CAPABILITY, result)
            self.assertNotIn('video-v1', result)
            self.assertNotIn(screen_ink.CAPABILITY, result)
            self.assertNotIn(s.CAPABILITY, caps_for_peer(base + [s.CAPABILITY], platform, extended=True))

    def test_screen_ink_capability_is_phone_only_and_first_out_of_budget(self):
        from core.protocol import MAX_CAPS, caps_for_peer
        enabled = ['video-v1', s.CAPABILITY, screen_ink.CAPABILITY]
        for platform in ('macos', 'windows', 'linux'):
            self.assertNotIn(screen_ink.CAPABILITY, caps_for_peer(enabled, platform, extended=True))
        for platform in ('ios', 'android'):
            self.assertIn(screen_ink.CAPABILITY, caps_for_peer(enabled, platform))
            self.assertNotIn(screen_ink.CAPABILITY, caps_for_peer(['video-v1', screen_ink.CAPABILITY], platform))
            over_budget = [f'legacy_{index}' for index in range(MAX_CAPS - 2)] + enabled
            result = caps_for_peer(over_budget, platform)
            self.assertLessEqual(len(result), MAX_CAPS)
            self.assertNotIn(screen_ink.CAPABILITY, result)
            self.assertIn('video-v1', result)
            self.assertIn(s.CAPABILITY, result)

    def test_screen_ink_phone_envelope_stays_wrapped_after_validation(self):
        message = {"type": screen_ink.MESSAGE, "data": {
            "version": 1, "request": "1" * 32, "width": 10, "height": 10,
            "colour": screen_ink.COLOUR, "line_width": screen_ink.LINE_WIDTH,
            "strokes": [[[1, 2]]],
        }}
        self.assertEqual(s.from_wire(message, wrapped=True), message)
        self.assertEqual(s.from_wire(message), message)


if __name__ == '__main__':
    unittest.main()
