"""Exercise layout calculations without importing AppKit or starting NSApplication."""

import ast
import math
from pathlib import Path
from types import SimpleNamespace
import unittest


def method(class_name, name, **namespace):
    path = Path(__file__).resolve().parents[1] / "widgets.py"
    tree = ast.parse(path.read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    node = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


class Constraint:
    def __init__(self, value):
        self.value = value

    def constant(self):
        return self.value

    def setConstant_(self, value):
        self.value = value


class LayoutMeasurementsTests(unittest.TestCase):
    def test_segmented_row_fits_available_width_and_restores_its_full_cap(self):
        wrapped = []
        control = SimpleNamespace(cap=264, cap_constraint=Constraint(264), preference=Constraint(264),
                                  grid=SimpleNamespace(setNeedsLayout_=lambda value: None),
                                  width_owner=None, arrange=wrapped.append)
        arrange = method("Segmented", "set_available_width", SEGMENT_MAX=140)
        # A changed cap re-wraps the labels to it (6e301816e: "Match screen" stayed on two lines).
        for width, expected, rewrap in ((200, 200, [198]), (90, 90, [88]), (264, 264, [262]), (400, 264, []),
                                        (200, 200, [198]), (0, 1, [-1]), (400, 264, [262])):
            with self.subTest(width=width):
                wrapped.clear()
                arrange(control, width)
                self.assertEqual(control.cap_constraint.value, expected)
                self.assertEqual(control.preference.value, expected)
                self.assertEqual(wrapped, rewrap)

    def test_segmented_width_follows_only_the_grouped_row_that_owns_it(self):
        row, legacy = object(), object()
        control = SimpleNamespace(cap=264, cap_constraint=Constraint(264), preference=Constraint(264),
                                  grid=SimpleNamespace(setNeedsLayout_=lambda value: None),
                                  width_owner=row, arrange=lambda width: None, available_width=None)
        arrange = method("Segmented", "set_available_width", SEGMENT_MAX=140)
        # The retired legacy row lays out at its collapsed width and must not shrink the control (6e301816e).
        for owner in (legacy, None):
            arrange(control, 28, owner=owner)
            self.assertEqual((control.cap_constraint.value, control.available_width), (264, None))
        arrange(control, 200, owner=row)
        self.assertEqual((control.cap_constraint.value, control.available_width), (200, 200))

    def test_wrapping_height_uses_the_cell_drawing_width_including_after_resize(self):
        size = lambda width, height: SimpleNamespace(width=width, height=height)
        bounds = SimpleNamespace(size=size(116, 24))
        natural = size(116, 24)
        drawing = SimpleNamespace(size=size(112, 24))
        measured_widths = []

        def measure(dimensions, options):
            measured_widths.append(dimensions[0])
            return SimpleNamespace(size=size(dimensions[0], 30 if dimensions[0] == 112 else 15))

        cell_size = size(116, 24)
        cell_bounds = []

        def cell_measure(rect):
            cell_bounds.append(rect)
            return cell_size

        cell = SimpleNamespace(drawingRectForBounds_=lambda rect: drawing, cellSizeForBounds_=cell_measure)
        text = SimpleNamespace(boundingRectWithSize_options_=measure)
        label = SimpleNamespace(bounds=lambda: bounds, cell=lambda: cell, attributedStringValue=lambda: text,
                                _wrap_measurement=None)
        native = SimpleNamespace(intrinsicContentSize=lambda: natural)
        intrinsic = method("_WrappingLabel", "intrinsicContentSize", math=math, _WrappingLabel=object,
            objc=SimpleNamespace(super=lambda cls, owner: native),
            AppKit=SimpleNamespace(NSMakeSize=size, NSStringDrawingUsesLineFragmentOrigin=1))
        self.assertEqual(intrinsic(label).height, 30)
        self.assertEqual(intrinsic(label).height, 30)
        self.assertEqual(measured_widths, [112])
        self.assertEqual(cell_bounds, [((0, 0), (116, 10000))])
        drawing.size.width, cell_size.height, natural.height = 240, 16.2, 40
        self.assertEqual(intrinsic(label).height, 17)
        drawing.size.width, cell_size.height = 112, 24
        self.assertEqual(intrinsic(label).height, 30)
        drawing.size.width = 0
        self.assertIs(intrinsic(label), natural)
