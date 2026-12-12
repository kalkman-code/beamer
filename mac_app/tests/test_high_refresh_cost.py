import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Quartz
from effects_overlay import replay
from core.tests import high_refresh_cost_probe as probe


class HighRefreshCostTests(unittest.TestCase):
    def test_release_baseline_accepts_faster_samples(self):
        costs = [0.010] * 39 + [0.011]
        result = probe.result_for(costs, 'mac', 'rupture')
        probe.assert_gate(self, result)
        self.assertEqual(result['budget_ms'], 1000 / 240)
        self.assertGreater(result['p95_target_distance_ms'], 0)
        self.assertGreater(result['worst_target_distance_ms'], 0)

    def test_release_baseline_rejects_slower_samples(self):
        costs = [0.012] * 39 + [0.013]
        result = probe.result_for(costs, 'mac', 'rupture')
        with self.assertRaises(AssertionError):
            probe.assert_gate(self, result)

    @unittest.skipUnless(os.environ.get('BEAMER_HIGH_REFRESH_COST') == '1',
                         'Set BEAMER_HIGH_REFRESH_COST=1 for the controlled native render cost gate')
    def test_heaviest_catalogue_style_fits_240_hz(self):
        def render(pen):
            left, top, width, height = probe.viewport(pen)
            ctx = Quartz.CGBitmapContextCreate(None, width*2, height*2, 8, width*8,
                Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB), Quartz.kCGImageAlphaPremultipliedLast)
            Quartz.CGContextScaleCTM(ctx, 2, 2)
            Quartz.CGContextTranslateCTM(ctx, -left, -top)
            replay(Quartz, ctx, [pen])
            Quartz.CGContextFlush(ctx)
        probe.check(self, 'mac', render)
