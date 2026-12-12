"""Synthetic headless-media wire and admission contracts; no native imports."""

import unittest

from core import headless_media as h


MODE = {
    'width': 3840,
    'height': 2160,
    'visible': {'x': 0, 'y': 24, 'width': 3840, 'height': 2136},
    'scale': 2,
    'codec': 'hevc',
    'profile': 'main',
    'level': '5.2',
    'cadence': 60,
    'rate_bps': 60000000,
    'max_access_unit': 4 * 1024 * 1024,
    'colour': 'bt709-sdr420-8',
}


def offer(**changes):
    value = dict(
        type='headless_offer', version=1,
        stream='11' * 16, source='22' * 16, destination='33' * 16,
        grant='44' * 16, epoch=1, visit='55' * 16, output='66' * 16, session='88' * 16,
        mode_generation=1, display='mini-display', config='77' * 16,
        mode=MODE.copy(), port=24830,
    )
    value.update(changes)
    return value


class ContractTests(unittest.TestCase):
    def test_headless_capability_is_explicit_and_separate_from_pip(self):
        for caps in (None, [], ['video-v1'], ['headless_display_v2'], [True]):
            self.assertFalse(h.supported(caps))
        self.assertTrue(h.supported(['headless_display_v1']))

    def test_valid_mode_may_not_be_substituted_during_acceptance(self):
        valid = h.validate(offer())
        self.assertEqual(valid, offer())
        for changed in (
            {'visible': {'x': 0, 'y': 0, 'width': 3840, 'height': 2160}},
            {'scale': 1}, {'cadence': 30},
        ):
            mode = dict(MODE, **changed)
            accepted = dict(valid, type='headless_accept', mode=mode)
            with self.subTest(changed=changed):
                self.assertFalse(h.matches(valid, accepted))

    def test_mode_bounds_reject_unsupported_codec_and_resource_claims(self):
        for changed in ({'codec': 'vp9'}, {'profile': 'high'}, {'level': '4.2'},
                        {'rate_bps': 0}, {'max_access_unit': 4 * 1024 * 1024 + 1}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                h.validate(offer(mode=dict(MODE, **changed)))
        with self.assertRaises(ValueError):
            h.validate(offer(mode=dict(MODE, level=[])))
        with self.assertRaises(ValueError):
            h.validate(offer(source='22' * 16, destination='22' * 16))
        with self.assertRaises(ValueError):
            h.validate(dict(offer(), type=[]))

    def test_visible_framebuffer_extent_must_divide_exactly_by_scale(self):
        odd = dict(MODE, width=3456, height=2172,
                   visible={'x': 0, 'y': 0, 'width': 3455, 'height': 2170})
        with self.assertRaises(ValueError):
            h.validate(offer(mode=odd))
        valid = dict(MODE, width=3456, height=2172,
                     visible={'x': 0, 'y': 0, 'width': 3456, 'height': 2170})
        self.assertEqual(h.validate(offer(mode=valid))['mode']['visible'], valid['visible'])

    def test_codec_level_bounds_cover_pixel_rate_as_well_as_frame_size(self):
        h264 = dict(MODE, width=3840, height=2160,
                    visible={'x': 0, 'y': 0, 'width': 3840, 'height': 2160},
                    codec='h264', profile='high', level='4.2', cadence=30,
                    rate_bps=25000000)
        with self.assertRaises(ValueError):
            h.validate(offer(mode=h264))
        hevc = dict(MODE, level='5.1')
        with self.assertRaises(ValueError):
            h.validate(offer(mode=hevc))
        h264_macroblock_rate = dict(
            MODE, width=3840, height=2180,
            visible={'x': 0, 'y': 0, 'width': 3840, 'height': 2180},
            codec='h264', profile='high', level='5.1', cadence=30, rate_bps=25000000,
        )
        with self.assertRaisesRegex(ValueError, 'macroblock'):
            h.validate(offer(mode=h264_macroblock_rate))

    def test_30_fps_fallback_is_disclosed_and_60_fps_requires_hevc(self):
        fallback = dict(MODE, codec='h264', profile='high', level='5.1', cadence=30,
                        rate_bps=25000000)
        self.assertEqual(h.validate(offer(mode=fallback))['mode']['cadence'], 30)
        with self.assertRaises(ValueError):
            h.validate(offer(mode=dict(fallback, cadence=60)))

    def test_exact_acceptance_and_all_visit_bindings(self):
        sent = h.validate(offer())
        self.assertTrue(h.matches(sent, dict(sent, type='headless_accept')))
        for field, value in (
            ('visit', '88' * 16), ('output', '88' * 16),
            ('mode_generation', 2), ('display', 'other'),
            ('mode', dict(MODE, scale=1)), ('grant', '88' * 16),
            ('session', '99' * 16),
        ):
            changed = dict(sent, type='headless_accept', **{field: value})
            with self.subTest(field=field):
                self.assertFalse(h.matches(sent, changed))

    def test_schema_is_closed_and_rejects_boolean_counters(self):
        for changed in (dict(offer(), extra=1), offer(epoch=True),
                        offer(mode_generation=False), offer(port=True),
                        offer(visit='00' * 16), offer(output='not-an-id')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                h.validate(changed)


if __name__ == '__main__':
    unittest.main()
