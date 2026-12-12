"""Pure UA-02/03 checks; never imports AppKit or constructs an application."""

import ast
import math
from pathlib import Path
import unittest
from unittest import mock
from types import SimpleNamespace

from core import effects
import pages
from design_page_model import DESIGN_ROWS, TRIGGERS, design_row_inventory, sheet_geometry, studio_geometry, style_entries

ROOT = Path(__file__).resolve().parents[1]


class StudioGeometryTests(unittest.TestCase):
    def test_fractional_last_column_stays_inside_native_bounds(self):
        for width in (843, 843.5, 851):
            with self.subTest(width=width):
                for x, _y, cell_width, _height in sheet_geometry(width, 12, minimum=132):
                    self.assertLessEqual(x + cell_width, width)

    def test_wide_preview_height_preserves_aspect_and_long_caption_spacing(self):
        width, captions = 399, (72, 30, 80)
        estimate = sheet_geometry(width, len(captions), minimum=132)
        cell_width = max(w for _x, _y, w, _h in estimate)
        preview_height = max(62, math.ceil((cell_width - 8) / 2))
        boxes = sheet_geometry(width, len(captions), captions, minimum=132,
                               preview_height=preview_height)
        self.assertGreater(preview_height, 62)
        self.assertEqual(boxes[0][3], 72 + 12 + preview_height)
        self.assertEqual(boxes[1][3], boxes[0][3])
        self.assertEqual(boxes[2][1], boxes[0][3] + 8)
        self.assertEqual(boxes[2][3], 80 + 12 + preview_height)
        self.assertEqual(sheet_geometry(width, 3, (72, 30, 80), minimum=132),
                         sheet_geometry(width, 3, (72, 30, 80), minimum=132, preview_height=62))

    def test_style_categories_balance_their_last_row(self):
        boxes = sheet_geometry(430, 5, minimum=132, balance_rows=True)
        rows = {}
        for x, y, width, height in boxes:
            rows.setdefault(y, []).append((x, width, height))
        self.assertEqual(sorted(map(len, rows.values())), [2, 3])
        self.assertEqual(len({height for _x, _y, _width, height in boxes}), 1)
        self.assertLessEqual(max(x + width for x, _y, width, _height in boxes), 430)

    def test_style_sections_use_their_full_balanced_column_count(self):
        for width, count, columns, expected in ((760, 4, 4, [4]), (760, 6, 3, [3, 3]),
                                                (390, 5, 3, [3, 2])):
            boxes = sheet_geometry(width, count, minimum=120, balance_rows=True, columns=columns)
            rows = {}
            for x, y, cell_width, _height in boxes:
                rows.setdefault(y, []).append((x, cell_width))
            with self.subTest(width=width, count=count):
                self.assertEqual(sorted(map(len, rows.values())), sorted(expected))
                self.assertAlmostEqual(max(x + cell_width for row in rows.values()
                                           for x, cell_width in row), width)

    def test_partial_style_rows_and_sparse_sections_share_the_full_grid(self):
        full = sheet_geometry(760, 6, columns=4)
        sparse = sheet_geometry(760, 2, columns=4)
        self.assertEqual(full[:2], sparse)
        self.assertEqual([y for _x, y, _w, _h in full], [0, 0, 0, 0, 112, 112])
        self.assertEqual([x for x, _y, _w, _h in full], [0, 192, 384, 576, 0, 192])

    def test_trigger_descriptions_fit_their_minimum_width_cards(self):
        self.assertEqual([description for _key, _title, description, _symbol in TRIGGERS],
                         ["Cross an edge.", "Use a key or menu.", "Shake to return."])

    def test_every_source_style_has_a_unique_named_preview(self):
        entries = style_entries(pages.style_groups())
        expected = {key for key, *_ in pages.TODAY_STYLES} | set(effects.EFFECT_IDS)
        self.assertEqual({key for key, *_ in entries}, expected)
        self.assertEqual(len(entries), len(expected))
        self.assertGreater(len(entries), 5)
        self.assertTrue(all(title and detail for _key, title, detail in entries))

    def test_narrow_and_wide_geometry_has_no_overlap_or_horizontal_overflow(self):
        count = len(style_entries(pages.style_groups()))
        for window in (640, 900, 1440):
            width = window - 208
            left, right = studio_geometry(width)
            self.assertEqual(right[1], 0)
            self.assertGreaterEqual(left[2], 160)
            self.assertGreaterEqual(right[2], 200)
            self.assertEqual(right[0] + right[2], width)
            self.assertEqual(right[0] - left[2], 16)
            boxes = sheet_geometry(left[2], count)
            self.assertEqual(len(boxes), count)
            for index, (x, y, w, h) in enumerate(boxes):
                self.assertGreaterEqual(x, 0)
                self.assertLessEqual(x + w, left[2] + 1e-8)
                self.assertGreaterEqual(h, 100)
                for a, b, c, d in boxes[:index]:
                    self.assertFalse(x < a+c and x+w > a and y < b+d and y+h > b)
        self.assertEqual(studio_geometry(320)[1], (0, 1, 320))
        self.assertEqual(len({x for x, y, _w, _h in sheet_geometry(215, 33) if y == 0}), 2)
        long_names = sheet_geometry(215, 5, [72] * 5)
        self.assertEqual(long_names[0][3], 146)
        self.assertGreater(long_names[2][1], long_names[0][3])

    def test_inventory_includes_hidden_controls_and_both_colour_owners(self):
        self.assertEqual(len(DESIGN_ROWS), len(set(DESIGN_ROWS)))
        inventory = design_row_inventory()
        self.assertEqual(len(inventory), 56)
        self.assertEqual(len(inventory), len(set(inventory)))
        print("Design inventory:", len(inventory), "rows including hidden and saved-library rows;",
              len(style_entries(pages.style_groups())), "Crossing previews;",
              len(style_entries(pages.switch_style_groups())), "Shortcut previews")
        for name in ("Colour stop 8", "Custom design for this crossing", "Shake animation",
                     "Match design with", "Saved designs"):
            self.assertIn(name, DESIGN_ROWS)

    def test_one_two_and_five_computer_target_choices_remain_named(self):
        for count in (1, 2, 5):
            peers = [{"id": "peer-" + str(i), "name": "Long named synthetic computer " + str(i),
                      "token": "synthetic-" + str(i), "port": 24820, "platform": "macos",
                      "side": "right", "ways": {"edge": True, "thirds": [], "edges": [],
                      "corner": False, "corners": [], "notch": False}} for i in range(count - 1)]
            choices, targets = pages.design_target_choices({"peers": peers, "zones": []})
            self.assertEqual(len(choices), count)
            self.assertTrue(all(title for _key, title in choices))
            self.assertEqual(len(targets), count)

    def test_picking_an_already_selected_fixed_style_still_clears_shuffle(self):
        tree = ast.parse((ROOT / "design_studio.py").read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "StyleSheet")
        choose = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "choose")
        namespace = {}
        exec(compile(ast.Module(body=[choose], type_ignores=[]), "StyleSheet.choose", "exec"), namespace)
        owner = SimpleNamespace(enabled=True, value="glow", on_change=mock.Mock())
        namespace["choose"](owner, "glow")
        owner.on_change.assert_called_once_with("glow")
        owner.enabled = False
        namespace["choose"](owner, "beam")
        self.assertEqual(owner.value, "glow")


if __name__ == "__main__":
    unittest.main()
