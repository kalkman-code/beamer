"""Shortcut cues follow their pointer, including stale route edges at display corners."""

import unittest

from core import effects


class ShortcutEffectGeometryTests(unittest.TestCase):
    def test_new_arrivals_remain_visible_at_every_display_corner(self):
        for effect_id in ('whoosh', 'slingshot'):
            for width, height in ((1728, 1117), (1080, 1920), (3440, 1440)):
                for origin in ((0, 0), (1728, 300)):
                    for x, y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
                        for edge in ('left', 'right', 'top', 'bottom'):
                            for reduced in (False, True):
                                with self.subTest(effect=effect_id, size=(width, height), corner=(x, y),
                                                  origin=origin, edge=edge, reduced=reduced):
                                    player = effects.Player()
                                    ox, oy = origin
                                    player.switched(0, (ox + x, oy + y), edge,
                                                    display=(ox, oy, width, height))
                                    crossing, _colour, switch = effects.offered(effect_id, 'colourful', effect_id)
                                    pens = player.frames(effects.SWITCH_SETTLE_S + 14 / 60,
                                                         effects.switch_effect(switch, crossing),
                                                         (ox + width, oy + height, 'mac'),
                                                         ['#ff7828', '#ff3264', '#ffb43c'], reduced, True)
                                    self.assertTrue(pens)
                                    for pen in pens:
                                        left, top, right, bottom = pen.bounds
                                        self.assertGreater(right - left, 0)
                                        self.assertGreater(bottom - top, 0)
                                        self.assertGreaterEqual(left, ox)
                                        self.assertGreaterEqual(top, oy)
                                        self.assertLessEqual(right, ox + width)
                                        self.assertLessEqual(bottom, oy + height)


if __name__ == '__main__':
    unittest.main()
