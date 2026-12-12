"""Frozen synthetic video negotiation; never imports native apps."""

import json
from pathlib import Path
import unittest

from core import video_contract as v


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.vectors = json.loads((Path(__file__).parents[2] / 'docs/pipj2/vectors.json').read_text())

    def test_fixed_vectors(self):
        for message in self.vectors:
            self.assertEqual(v.validate(message), message)

    def test_capability_requires_explicit_both_sided_opt_in(self):
        for caps in (None, [], ['audio-v1'], [True], ['video-v2']):
            self.assertFalse(v.supported(caps))
        self.assertTrue(v.supported(['video-v1']))

    def test_strict_version_schema_and_numeric_types(self):
        for message in self.vectors:
            for changed in (dict(message, version=2), dict(message, version=True),
                            dict(message, extra=0), dict(message, source='invalid')):
                with self.assertRaises(ValueError):
                    v.validate(changed)
        offer = self.vectors[0]
        for field, value in [('epoch', True), ('port', 0), ('profile', 'hevc'),
                             ('display', 'x' * 129), ('epoch', 0), ('grant', '00' * 16)]:
            with self.assertRaises(ValueError):
                v.validate(dict(offer, **{field: value}))

    def test_profile_envelopes_are_fixed_and_sdr_h264_only(self):
        self.assertEqual(v.PROFILES['small'], (640, 360, 10, 1200000))
        self.assertEqual(v.PROFILES['expanded'], (1280, 720, 30, 4000000))
        self.assertEqual(v.PROFILES['maximised'], (1920, 1080, 30, 8000000))
        self.assertEqual(v.PROFILES['low'], (640, 360, 5, 600000))
        self.assertEqual(v.CODEC, 'h264-constrained-baseline-l4-sdr420-8-nob')

    def test_acceptance_cannot_widen_offer(self):
        offer, accepted = self.vectors[:2]
        self.assertTrue(v.matches(offer, accepted))
        for field, value in [('epoch', 2), ('display', 'other'), ('profile', 'maximised'),
                             ('config', '66' * 16), ('destination', '77' * 16)]:
            self.assertFalse(v.matches(offer, dict(accepted, **{field: value})))

    def test_unsafe_state_cannot_claim_safe(self):
        state = self.vectors[2]
        for changed in (dict(state, state='paused'), dict(state, safe=1),
                        dict(state, serial=0), dict(state, reason='x' * 65)):
            with self.assertRaises(ValueError):
                v.validate(changed)
        self.assertEqual(v.validate(dict(state, state='stopped', safe=False))['state'], 'stopped')

    def test_feedback_bounds(self):
        feedback = self.vectors[3]
        for field, value in [('lost', 1001), ('received', True), ('delay_ms', 1001),
                             ('keyframe', 1), ('serial', 0)]:
            with self.assertRaises(ValueError):
                v.validate(dict(feedback, **{field: value}))


if __name__ == '__main__':
    unittest.main()
