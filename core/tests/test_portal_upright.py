"""The screen image stays upright while the aperture turns towards the boundary."""
import unittest
from types import SimpleNamespace

from core import effects, fx_two_portals
from core.portal_peek import Frame


class UprightPortalTests(unittest.TestCase):
    def state(self, edge, corner=False, frame=True):
        positions = {
            'top': (500, 0), 'right': (999, 300),
            'bottom': (500, 599), 'left': (0, 300),
            'top_left': (0, 0), 'top_right': (999, 0),
            'bottom_left': (0, 599), 'bottom_right': (999, 599),
        }
        x, y = positions[edge]
        side = edge.split('_')[-1] if corner else edge
        return effects.state(1000, 600, 'windows', 'edge', [fx_two_portals.BLUE],
            point=effects.point(x, y), edge=side,
            region=SimpleNamespace(kind='corner' if corner else 'edge', edge=side),
            since=.15, pressure=.65,
            portal_frame=Frame(b'synthetic', 160, 96, 'jpeg') if frame else None)

    def test_both_portals_keep_positive_screen_axes_at_every_edge_and_corner(self):
        for departing in (True, False):
            for position in ('top', 'right', 'bottom', 'left',
                             'top_left', 'top_right', 'bottom_left', 'bottom_right'):
                for scale in (1, 1.5):
                    with self.subTest(departing=departing, position=position, scale=scale):
                        pen = effects.Pen()
                        pen.translate(-1200, 80)
                        pen.scale(scale, scale)
                        fx_two_portals._portal(pen, self.state(position, '_' in position), departing)
                        images = [op for op in pen.ops if op[0] == 'image']
                        self.assertEqual(len(images), 1)
                        x, y, rx, ry, bx, by = images[0][5]
                        self.assertGreater(rx, x)
                        self.assertGreater(by, y)
                        self.assertAlmostEqual(ry, y)
                        self.assertAlmostEqual(bx, x)
                        self.assertAlmostEqual((rx-x) / (by-y), 160/96)

    def test_missing_frame_keeps_each_portal_cavity_and_rim(self):
        for departing in (True, False):
            for position in ('top', 'right', 'bottom', 'left',
                             'top_left', 'top_right', 'bottom_left', 'bottom_right'):
                with self.subTest(departing=departing, position=position):
                    pen = effects.Pen()
                    fx_two_portals._portal(pen, self.state(position, '_' in position, False), departing)
                    kinds = [op[0] for op in pen.ops]
                    self.assertNotIn('image', kinds)
                    self.assertIn('fill', kinds)
                    self.assertIn('stroke', kinds)


if __name__ == '__main__':
    unittest.main()
