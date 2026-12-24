"""Offscreen Crossing geometry and native mouse events at the supported widths."""

import copy
import unittest

import test_paint_tools as fixture
from mac_app.tests.legacy_zone_fixture import setUpModule  # noqa: F401
from mac_app.tests.design_offscreen import AppKit, settle


class CrossingAcceptance(unittest.TestCase):
    release_windows = fixture.PaintTools.release_windows
    shell_windows = fixture.PaintTools.shell_windows
    setUp = fixture.PaintTools.setUp
    build = fixture.PaintTools.build
    build_tools = fixture.PaintTools.build_tools
    event = fixture.PaintTools.event
    click = fixture.PaintTools.click
    tool = fixture.PaintTools.tool
    stroke = fixture.PaintTools.stroke

    def test_title_map_tools_table_order_and_geometry(self):
        control = self.build_tools()
        canvas = control.edge_canvas
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            for width in (640, 720, 900, 1100, 1440):
                with self.subTest(appearance=appearance, width=width):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    settle(control.window)
                    page = control.crossing_page
                    document = control.pages['crossing'].documentView()
                    rect = lambda view: view.convertRect_toView_(view.bounds(), document)
                    title = rect(page.stage.arrangedSubviews()[0])
                    map_rect = rect(canvas)
                    tools = rect(control.crossing_tool.view)
                    table = rect(control.edge_key)
                    self.assertLessEqual(AppKit.NSMaxY(title), AppKit.NSMinY(map_rect))
                    self.assertLessEqual(AppKit.NSMaxY(map_rect), AppKit.NSMinY(tools))
                    self.assertLessEqual(AppKit.NSMaxY(tools), AppKit.NSMinY(table))
                    cells = [cell for _value, cell, _words in control.crossing_tool.cells]
                    heights = [cell.frame().size.height for cell in cells]
                    self.assertLessEqual(max(heights) - min(heights), 1)
                    # Map tool buttons use an 8 pt gap.
                    rows = {}
                    for index, cell in enumerate(cells):
                        rows.setdefault(cell.frame().origin.y, []).append((index, cell))
                    for row in rows.values():
                        gaps = [b.frame().origin.x - AppKit.NSMaxX(a.frame())
                                for (_index, a), (_next_index, b) in zip(row, row[1:])]
                        if gaps:
                            self.assertLessEqual(max(gaps) - min(gaps), 1)
                            for gap in gaps:
                                self.assertAlmostEqual(gap, 8, delta=1)
                    self.assertGreaterEqual(len(control._edge_table_rows), 2)
                    for row in control._edge_table_rows:
                        for index, view in enumerate(row):
                            self.assertAlmostEqual(rect(view).origin.x,
                                                   rect(control._edge_table_rows[0][index]).origin.x, delta=1)
                        self.assertEqual(tuple(row[2].frame().size), (56, 28))
                    for stack in (control.edge_editor, page.main, canvas.superview(), control.edge_key):
                        children = [view for view in stack.arrangedSubviews()
                                    if not view.isHiddenOrHasHiddenAncestor() and view.frame().size.height > 0]
                        for index, child in enumerate(children):
                            for other in children[index + 1:]:
                                overlap = AppKit.NSIntersectionRect(child.frame(), other.frame())
                                self.assertFalse(overlap.size.width > 1 and overlap.size.height > 1)
                    self.assertFalse(control.window.isVisible())

    def test_all_tools_click_edges_corners_and_the_notch(self):
        control = self.build_tools()
        control.has_notch = True
        control._show_arrangement()
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        points = [(x, y + height / 2), (x + width, y), (x + width / 2, y)]
        for tool in ('draw',):
            self.tool(tool)
            for point in points:
                self.click(surface, point)
            document = control._local_zone_document()
            self.assertTrue(any(zone.get('path') for zone in document['zones']))
            self.assertTrue(any(zone.get('corner') == 'top_right' and zone['job'] for zone in document['zones']))
            self.assertEqual(document['notches'][0]['job']['kind'], 'cross')
        self.tool('select')
        before = copy.deepcopy(control._local_zone_document())
        for point in points:
            self.click(surface, point)
            self.assertEqual(control._local_zone_document(), before)

    def test_five_computers_select_the_clicked_screen(self):
        from core import protocol
        from test_crossing_page_machines import token
        peers = [(protocol.id_text(bytes([number]) * 16), token(100 + number), f'Computer {number}',
                  {'side': 'right' if number == 1 else ''}) for number in range(1, 5)]
        control = self.build(peers)
        from core import crossing_state
        control._profile_event(crossing_state.set_same_ways, True)
        control.window.setFrame_display_(((100000, 100000), (720, 900)), False)
        settle(control.window)
        canvas = control.edge_canvas
        own = control.own_id()
        x, y, width, height = next(row[3] for row in canvas.map_frames() if row[0] == own)
        self.click(canvas, (x + width / 2, y + height / 2))
        self.assertEqual(canvas.computer, own)
        peer = peers[0][0]
        x, y, width, height = next(row[3] for row in canvas.map_frames() if row[0] == peer)
        self.click(canvas, (x + width / 2, y + height / 2))
        self.assertEqual(canvas.computer, peer)
        self.assertFalse(control.window.isVisible())


if __name__ == '__main__':
    unittest.main()
