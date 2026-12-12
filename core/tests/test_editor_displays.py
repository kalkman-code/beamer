"""Reported pixels must survive presentation without changing aspect or hit geometry."""

import unittest
import copy
import math

from core.editor_displays import layout


class EditorDisplays(unittest.TestCase):
    def test_missing_metadata_does_not_shrink_accepted_legacy_displays(self):
        tiles = {'own': {'displays': {
            '0': {'x': 0, 'y': 0, 'w': 160, 'h': 100},
            '1': {'x': 160, 'y': 0, 'w': 160, 'h': 100}}}}
        tiles.update({str(index): {} for index in range(4)})
        before = copy.deepcopy(tiles)
        for width in (320, 380, 635, 640, 900, 1300):
            with self.subTest(width=width):
                frames = layout(tiles, 'own', width)
                for index, (*_, (x, y, w, h)) in enumerate(frames):
                    self.assertGreater(w, 120)
                    self.assertGreater(h * .4, 4)  # Native paint's unchanged movement gate.
                    self.assertGreater(h / 2, 12)  # Centre clear of edge/corner/notch targets.
                    self.assertGreater(w / 2, 12)
                    self.assertGreaterEqual(x, 0)
                    self.assertLessEqual(x + w, width)
                    for *_, (ox, oy, ow, oh) in frames[index + 1:]:
                        self.assertTrue(x + w + 20 <= ox or ox + ow + 20 <= x
                                        or y + h + 20 <= oy or oy + oh + 20 <= y)
        self.assertEqual(tiles, before)

    def test_unknown_peers_follow_reported_units_without_rescaling_known_displays(self):
        for unit in (1, 12):
            tiles = {'own': {'displays': {'0': {'w': 160 * unit, 'h': 100 * unit},
                                         '1': {'w': 320 * unit, 'h': 200 * unit}}},
                     'peer': {}}
            frames = layout(tiles, 'own', 640)
            small, large, unknown = [rect for *_, rect in frames]
            self.assertAlmostEqual(large[2] / small[2], 2)
            self.assertAlmostEqual(large[3] / small[3], 2)
            self.assertAlmostEqual(unknown[2], small[2])
            self.assertAlmostEqual(unknown[3], small[3])

    def test_pixel_metadata_is_a_pair_and_invalid_pixels_use_legacy_geometry(self):
        frames = layout({'own': {'displays': {'0': {
            'width_px': 1080, 'height_px': None, 'w': 160, 'h': 100}}}, 'peer': {}}, 'own', 640)
        for *_, rect in frames:
            self.assertAlmostEqual(rect[2] / rect[3], 160 / 100)

    def test_one_to_five_computers_keep_known_unequal_sizes_and_identify_order(self):
        for count in range(1, 6):
            tiles = {'own': {'display_numbers': {'right': 1, 'left': 2}, 'displays': {
                'left': {'x': 0, 'y': 0, 'width_px': 1920, 'height_px': 1080},
                'right': {'x': 1920, 'y': 0, 'width_px': 2560, 'height_px': 1440}}}}
            tiles.update({str(index): {} for index in range(count - 1)})
            for width in (380, 640, 1300):
                frames = layout(tiles, 'own', width)
                self.assertEqual([(computer, display) for computer, display, _ in frames[:2]],
                                 [('own', 'right'), ('own', 'left')])
                first, second = [rect for *_, rect in frames[:2]]
                self.assertAlmostEqual(first[2] / second[2], 2560 / 1920)
                self.assertAlmostEqual(first[3] / second[3], 1440 / 1080)
                for *_, (x, y, w, h) in frames:
                    self.assertGreater(w, 0)
                    self.assertGreater(h, 0)
                    self.assertGreaterEqual(x, 0)
                    self.assertLessEqual(x + w, width)

    def test_four_displays_keep_room_for_tools_in_a_narrow_editor(self):
        frames = layout({str(i): {} for i in range(4)}, '0', 380)
        self.assertEqual(len({rect[1] for *_, rect in frames}), 2)
        self.assertLessEqual(max(rect[1] + rect[3] + 56 for *_, rect in frames), 360)

    def test_compact_packing_leaves_space_for_mixed_display_captions(self):
        tiles = {'own': {'displays': {'wide': {'w': 3840, 'h': 1080},
                                     'portrait': {'w': 1080, 'h': 1920}}},
                 'peer': {'displays': {'screen': {'w': 1920, 'h': 1080}}}}
        frames = layout(tiles, 'own', 480, compact=True, minimum_caption_width=72)
        self.assertEqual(len({round(y + h / 2, 4) for *_, (_, y, _, h) in frames}), 1)
        ordinary = layout({str(i): {} for i in range(3)}, '0', 480,
                          compact=True, minimum_caption_width=72)
        self.assertEqual(len({rect[1] for *_, rect in ordinary}), 1)

    def test_compact_cells_reserve_caption_width_independently_of_display_aspect(self):
        for count in (1, 2, 5, 12):
            tiles = {f'{i:02d}': {'displays': {'0': {'w': w, 'h': h}}}
                     for i, (w, h) in enumerate(((100, 10000), (10000, 100)) * count)}
            frames = layout(tiles, '00', 640, compact=True, minimum_caption_width=180)
            for index, (_, _, (x, y, w, h)) in enumerate(frames):
                self.assertAlmostEqual(w / h, .01 if index % 2 == 0 else 100)
                self.assertGreaterEqual(x, 0)
                self.assertLessEqual(x + w, 640)
                self.assertLessEqual(h, 176)
                for *_, (ox, oy, ow, oh) in frames[index + 1:]:
                    if math.isclose(y + h / 2, oy + oh / 2):
                        self.assertGreaterEqual(abs(x + w / 2 - ox - ow / 2), 180 + 24)

    def test_native_qt_dimensions_win_over_stale_layout_dimensions(self):
        frames = layout({'own': {'displays': {'0': {
            'width_px': 1080, 'height_px': 1920, 'w': 1920, 'h': 1080}}},
            'peer': {'displays': {'0': {'w': 3840, 'h': 2160}}}}, 'own', 640)
        portrait, landscape = [rect for *_, rect in frames]
        self.assertAlmostEqual(portrait[2] / portrait[3], 1080 / 1920)
        self.assertAlmostEqual(landscape[2] / landscape[3], 3840 / 2160)
        self.assertAlmostEqual(landscape[2] / portrait[2], 3840 / 1080)

    def test_identify_order_and_local_first_survive_equal_computer_names(self):
        tile = {'displays': {'left': {'w': 1920, 'h': 1080}, 'right': {'w': 1920, 'h': 1080}},
                'display_numbers': {'right': 1, 'left': 2}}
        frames = layout({'a-peer': tile, 'z-own': tile}, 'z-own', 900)
        self.assertEqual([(computer, display) for computer, display, _ in frames],
                         [('z-own', 'right'), ('z-own', 'left'), ('a-peer', 'right'), ('a-peer', 'left')])

    def test_one_and_five_computers_have_separate_clickable_rectangles_at_all_widths(self):
        for count in (1, 5):
            for width in (320, 640, 900, 1280):
                frames = layout({str(i): {} for i in range(count)}, '0', width)
                for index, (*_, (x, y, w, h)) in enumerate(frames):
                    self.assertGreater(w, 0)
                    self.assertGreater(h, 0)
                    self.assertGreaterEqual(x, 0)
                    self.assertLessEqual(x + w, width)
                    for *_, (ox, oy, ow, oh) in frames[index + 1:]:
                        self.assertTrue(x + w <= ox or ox + ow <= x or y + h <= oy or oy + oh <= y)

    def test_invalid_reported_dimensions_fall_back_without_nonfinite_rectangles(self):
        for bad in (0, -1, None, 'unknown', float('nan'), float('inf')):
            frames = layout({'own': {'displays': {'0': {'w': bad, 'h': bad}}}}, 'own', 640)
            self.assertAlmostEqual(frames[0][2][2] / frames[0][2][3], 1920 / 1080)
