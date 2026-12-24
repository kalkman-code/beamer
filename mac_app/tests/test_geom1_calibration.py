"""Check that calibration only uses mounted capability card headers."""
import os
import unittest
from unittest.mock import patch

from mac_app.tests import design_offscreen as fixture
from tools.onerow_mac_inventory import sections, walk


def expected_text_rect(view):
    return view.alignmentRectForFrame_(view.bounds())


class GeometryFixtureCalibrationTest(unittest.TestCase):
    def test_wide_overview_card_text_keeps_the_rendered_inset(self):
        with patch.dict(os.environ, {"UI_GEOMETRY_PAGES": "[]"}):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control.window.setFrame_display_(((100000, 100000), (1227, 1333)), False)
        control._select_page("overview")
        fixture.settle(control.window)
        widgets = fixture.kvm_bridge_app.widgets

        def descendants(root):
            yield root
            for child in root.subviews():
                yield from descendants(child)

        document = control.pages["overview"].documentView()
        cards = [view for view in descendants(document)
                 if widgets.is_card(view) and not view.isHiddenOrHasHiddenAncestor()]
        failures, measured = [], 0
        for card in cards:
            for view in descendants(card):
                if (not isinstance(view, fixture.AppKit.NSTextField) or view.isEditable()
                        or isinstance(view.superview(), fixture.AppKit.NSButton)
                        or not str(view.stringValue()).strip()
                        or view.isHiddenOrHasHiddenAncestor()):
                    continue
                drawing = view.cell().drawingRectForBounds_(view.bounds())
                rect = view.convertRect_toView_(drawing, card)
                left = float(rect.origin.x)
                right = float(card.bounds().size.width - fixture.AppKit.NSMaxX(rect))
                if min(left, right) < 15.5:
                    failures.append(dict(card=type(card).__name__, text=str(view.stringValue()),
                                         identifier=str(card.identifier() or ""),
                                         label=str(card.accessibilityLabel() or ""),
                                         left=left, right=right))
                measured += 1
        self.assertGreater(measured, 0)
        self.assertEqual(failures, [])

    def test_computer_row_rendered_text_keeps_the_card_inset(self):
        with patch.dict(os.environ, {"UI_GEOMETRY_PAGES": "[]"}):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        control._select_page("computers")
        fixture.settle(control.window)

        def descendants(root):
            yield root
            for child in root.subviews():
                yield from descendants(child)

        document = control.pages["computers"].documentView()
        rows = [view for view in descendants(document)
                if type(view).__name__ == "_MachineRowView"
                and not view.isHiddenOrHasHiddenAncestor()]
        texts, failures = [], []
        for row in rows:
            for view in descendants(row):
                if (not isinstance(view, fixture.AppKit.NSTextField) or view.isEditable()
                        or isinstance(view.superview(), fixture.AppKit.NSButton)
                        or not str(view.stringValue()).strip()
                        or view.isHiddenOrHasHiddenAncestor()):
                    continue
                drawing = view.cell().drawingRectForBounds_(view.bounds())
                rect = view.convertRect_toView_(drawing, row)
                left = float(rect.origin.x)
                right = float(row.bounds().size.width - fixture.AppKit.NSMaxX(rect))
                texts.append(str(view.stringValue()))
                if min(left, right) < 15.5:
                    failures.append(dict(text=str(view.stringValue()), left=left, right=right))
        self.assertTrue(rows)
        self.assertTrue(texts)
        self.assertEqual(failures, [])

    @patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True)
    def test_crossing_action_row_title_keeps_the_card_inset(self):
        with patch.dict(os.environ, {"UI_GEOMETRY_PAGES": "[]"}):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        control._select_page("crossing")
        control.crossing_page.show_advanced_edges(True)
        fixture.settle(control.window)
        widgets = fixture.kvm_bridge_app.widgets
        def descendants(root):
            yield root
            for child in root.subviews():
                yield from descendants(child)
        title = next(view for view in descendants(control.pages["crossing"].documentView())
                     if isinstance(view, fixture.AppKit.NSTextField)
                     and view.stringValue() == "Action for new zones")
        self.assertFalse(title.isHiddenOrHasHiddenAncestor())
        card = title.superview()
        while card is not None and not widgets.is_card(card):
            card = card.superview()
        self.assertIsNotNone(card)
        self.assertIn(id(title), control._geometry_original_alignment_rects)
        local = title.cell().drawingRectForBounds_(title.bounds())
        expected = control._geometry_original_alignment_rects[id(title)]
        measured = title.convertRect_toView_(local, card)
        expected_left = title.convertRect_toView_(fixture.AppKit.NSMakeRect(*expected), card).origin.x
        self.assertAlmostEqual(measured.origin.x, expected_left, delta=0.5)
        self.assertGreaterEqual(measured.origin.x, 15)

    def test_static_text_cell_adapter_preserves_original_horizontal_alignment(self):
        with patch.dict(os.environ, {"UI_GEOMETRY_PAGES": "[]"}):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        widgets = fixture.kvm_bridge_app.widgets
        measured, failures = 0, []
        for view, _cell, _adapter in control._geometry_cell_adapters:
            if view.isHiddenOrHasHiddenAncestor():
                continue
            owner = view.superview()
            while owner is not None and not isinstance(owner, widgets.Pressable):
                owner = owner.superview()
            card = owner.superview() if owner is not None else None
            while card is not None and not widgets.is_card(card):
                card = card.superview()
            if card is not None:
                continue
            expected = control._geometry_original_alignment_rects[id(view)]
            original_bounds = _adapter.geometry_original_bounds
            actual = fixture.rect_list(view.cell().drawingRectForBounds_(view.bounds()))
            expected_insets = (expected[0] - original_bounds[0],
                               original_bounds[0] + original_bounds[2] - expected[0] - expected[2])
            actual_bounds = fixture.rect_list(view.bounds())
            actual_insets = (actual[0] - actual_bounds[0],
                             actual_bounds[0] + actual_bounds[2] - actual[0] - actual[2])
            if actual_insets != expected_insets:
                failures.append(dict(text=str(view.stringValue()), frame=fixture.rect_list(view.frame()),
                                     expected=expected_insets, actual=actual_insets))
            measured += 1
        self.assertGreater(measured, 0)
        self.maxDiff = None
        self.assertEqual(failures, [])

    def test_native_calibration_uses_mounted_card_text(self):
        with patch.dict(os.environ, {"UI_GEOMETRY_PAGES": "[]"}):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.assertTrue(control._geometry_cell_adapters)
        checked_sections = 0
        for view, _cell, adapter in control._geometry_cell_adapters:
            if view.isHiddenOrHasHiddenAncestor():
                continue
            # AppKit's alignment query after replacing the cell uses the replacement's insets.
            original = control._geometry_original_alignment_rects[id(view)]
            current = fixture.rect_list(view.bounds())
            expected = [rect + new - old for rect, new, old in
                        zip(original, current, adapter.geometry_original_bounds)]
            measured = fixture.rect_list(view.cell().drawingRectForBounds_(view.bounds()))
            self.assertEqual(measured, expected, str(view.stringValue()))
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        for page in control.pages:
            control._select_page(page)
            fixture.settle(control.window)
            for section in sections(control, page):
                if section.key != "geometry-calibration":
                    continue
                if section.view.isHiddenOrHasHiddenAncestor():
                    continue
                checked_sections += 1
                self.assertTrue(section.view.isDescendantOf_(control.pages[page].documentView()))
                self.assertTrue(hasattr(section.row.title, "view"))
                label = section.row.title.view
                self.assertTrue(label.isDescendantOf_(section.view))
                drawing = label.convertRect_toView_(
                    label.cell().drawingRectForBounds_(label.bounds()), section.view)
                self.assertGreaterEqual(drawing.origin.x, 15,
                                        f"{page}/{section.row.title.text}: "
                                        f"drawing={fixture.rect_list(drawing)}")
        self.assertEqual(checked_sections, 1)

    def test_native_button_title_keeps_its_mounted_text_geometry(self):
        with patch.dict(os.environ, {"UI_GEOMETRY_PAGES": "[]"}):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        fixture.settle(control.window)

        panel = control.grouped_design_preview.panel
        AppKit = fixture.AppKit
        button = next(view for view in walk(panel)
                      if isinstance(view, AppKit.NSButton) and view.title() == "Replay preview")
        self.assertFalse(button.isHiddenOrHasHiddenAncestor())
        button_views = {id(view) for view in walk(button, include_hidden=True)}
        self.assertTrue(button_views.isdisjoint(control._geometry_original_alignment_rects))
        drawing = button.convertRect_toView_(button.cell().titleRectForBounds_(button.bounds()), panel)
        self.assertGreater(drawing.size.width, 0)
        self.assertGreater(drawing.size.height, 0)
        self.assertTrue(AppKit.NSContainsRect(panel.bounds(), drawing))

    def test_text_inside_a_control_keeps_its_cell_alignment(self):
        with patch.dict(os.environ, {"UI_GEOMETRY_PAGES": "[]"}):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        measured = 0
        for view, _cell, _adapter in control._geometry_cell_adapters:
            owner = view.superview()
            while owner is not None and not isinstance(owner, fixture.kvm_bridge_app.widgets.Pressable):
                owner = owner.superview()
            if owner is None:
                continue
            expected = expected_text_rect(view)
            actual = view.cell().drawingRectForBounds_(view.bounds())
            self.assertEqual(fixture.rect_list(actual), fixture.rect_list(expected),
                             str(view.stringValue()))
            measured += 1
        self.assertGreater(measured, 0)
