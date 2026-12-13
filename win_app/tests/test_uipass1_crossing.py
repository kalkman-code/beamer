"""Crossing hierarchy and real pointer gestures, without an on-screen window."""

import unittest
from unittest import mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

import test_crossing_page_parity as fixture
import test_qt_edge_editor as edge_fixture
import tokens
from core.tests import responder_harness


class CrossingHierarchy(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True))
        fixture.CrossingPageParityTests.setUp(self)

    tearDown = fixture.CrossingPageParityTests.tearDown
    _open_window = fixture.CrossingPageParityTests._open_window
    _close_window = fixture.CrossingPageParityTests._close_window
    _stop_patches = fixture.CrossingPageParityTests._stop_patches

    def test_two_range_area_labels_keep_each_percentage_range_together(self):
        window = self.window
        window.crossing_page.show_advanced_edges(True)
        editor = window.crossing_zone_editor
        zones = [{"path": [
            {"side": "top", "span": [0, 1]},
            {"side": "bottom", "span": [0, 1]},
        ], "job": None}]
        editor._refresh_zone_table(zones, [])
        for appearance in ("light", "dark"):
            window._apply_appearance(appearance)
            for width in (640, 1227):
                with self.subTest(appearance=appearance, width=width):
                    window.resize(width, 900)
                    fixture.settle(window)
                    area = editor.table_cells[1][0]
                    self.assertIn("0–100%", area.text())
                    self.assertEqual(area.text().count("0–100%"), 2)
                    self.assertLessEqual(area.fontMetrics().horizontalAdvance("0–100%"), area.width())

    def test_order_and_spacing_in_one_column_at_every_width_and_appearance(self):
        window = self.window
        editor, page = window.crossing_zone_editor, window.crossing_page
        self.enterContext(mock.patch.object(window, '_own_displays', return_value={'0': responder_harness.MONITORS[0]}))
        window._select_crossing_computer(window._profile_settings()['machine_id'])
        page.show_advanced_edges(True)
        editor.refresh_context()
        editor.canvas.pathFinished.emit([{"side": "left", "span": [.2, .6]}])
        self.assertFalse(editor.zone_rows.isHidden())
        for appearance in ("light", "dark"):
            window._apply_appearance(appearance)
            for width in (640, 720, 900, 1100, 1440, 1920, 2560):
                with self.subTest(appearance=appearance, width=width):
                    window.resize(width, 900)
                    fixture.settle(window)
                    canvas = editor.canvas.geometry()
                    tools = page.mapping_tools.geometry()
                    self.assertLess(canvas.bottom(), tools.top())
                    self.assertLess(tools.bottom(), editor.heading.y())
                    self.assertLess(editor.heading.geometry().bottom(), editor.zone_rows.y())
                    mapping, mode = (page.sections[key][0] for key in ('map', 'mode'))
                    self.assertIs(page.main.layout().itemAt(0).widget(), mapping)
                    self.assertIs(page.main.layout().itemAt(1).widget(), mode)
                    self.assertIs(page.advanced_edges_button.parentWidget(), page.main)
                    self.assertTrue(page.map_editor_row.isAncestorOf(editor))
                    self.assertLess(window.page_subtitles['crossing'].mapTo(window, QPoint()).y(),
                                    editor.mapTo(window, QPoint()).y())
                    buttons = list(window.crossing_tool_buttons.values())
                    self.assertEqual(len({button.height() for button in buttons}), 1)
                    lines = {}
                    for button in buttons:
                        self.assertTrue(button.isVisibleTo(page.mapping_tools))
                        self.assertTrue(page.mapping_tools.isAncestorOf(button))
                        self.assertGreaterEqual(button.x(), 0)
                        self.assertLessEqual(button.geometry().right(), button.parentWidget().width())
                        lines.setdefault((button.parentWidget(), button.y()), []).append(button)
                    self.assertGreater(len(buttons), 1)
                    for line in lines.values():
                        line.sort(key=lambda button: button.x())
                        for first, following in zip(line, line[1:]):
                            gap = 0 if first.property('map_segment') else 8
                            self.assertAlmostEqual(following.x() - first.geometry().right() - 1, gap, delta=1)
                    for parent in {parent for parent, _top in lines}:
                        ordered_lines = sorted((top, line) for (owner, top), line in lines.items() if owner is parent)
                        for (top, line), (following_top, _following_line) in zip(ordered_lines, ordered_lines[1:]):
                            self.assertAlmostEqual(following_top - top - max(button.height() for button in line),
                                                   8, delta=1)
                    host = page.mapping_tools_layout.parentWidget()
                    groups = [page.mapping_tools_layout.itemAt(index).widget()
                              for index in range(page.mapping_tools_layout.count())]
                    self.assertEqual(len(groups), 2)
                    outer_lines = {}
                    for group in groups:
                        self.assertTrue(group.isVisibleTo(page.mapping_tools))
                        self.assertIs(group.parentWidget(), host)
                        outer_lines.setdefault(group.y(), []).append(group)
                    for line in outer_lines.values():
                        line.sort(key=lambda group: group.x())
                        for first, following in zip(line, line[1:]):
                            self.assertAlmostEqual(following.x() - first.geometry().right() - 1, 8, delta=1)
                    ordered_lines = sorted(outer_lines.items())
                    for (top, line), (following_top, _following_line) in zip(ordered_lines, ordered_lines[1:]):
                        self.assertAlmostEqual(following_top - top - max(group.height() for group in line),
                                               8, delta=1)
                    for cells in editor.table_cells[1:]:
                        for index, cell in enumerate(cells):
                            self.assertAlmostEqual(cell.x(), editor.table_cells[0][index].x(), delta=1)
                        self.assertEqual((cells[2].width(), cells[2].height()), (56, 28))
                    for parent in (editor, page.advanced_edges, page.mapping_tools, host):
                        children = [child for child in parent.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
                                    if child.isVisibleTo(parent) and child.width() > 0 and child.height() > 0]
                        for index, child in enumerate(children):
                            self.assertGreaterEqual(child.x(), -1)
                            self.assertLessEqual(child.geometry().right(), parent.width())
                            for other in children[index + 1:]:
                                self.assertFalse(child.geometry().intersects(other.geometry()),
                                                 (type(child).__name__, type(other).__name__))
                    for row in window.crossing_ledger.rows.values():
                        first = next(iter(window.crossing_ledger.rows.values()))
                        for cell, expected in zip(row.cells, first.cells):
                            self.assertAlmostEqual(cell.x(), expected.x(), delta=1)


class CrossingGestures(unittest.TestCase):
    setUpClass = classmethod(edge_fixture.EdgeEditorTests.setUpClass.__func__)
    setUp = edge_fixture.EdgeEditorTests.setUp
    save = edge_fixture.EdgeEditorTests.save

    def stroke(self, tool, points):
        self.editor._set_mode(tool)
        canvas = self.editor.canvas
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(*points[0]))
        for point in points[1:]:
            QTest.mouseMove(canvas, QPoint(*point))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(*points[-1]))
        self.app.processEvents()

    def test_select_paint_erase_draw_edges_corners_and_notch(self):
        editor = self.editor
        editor.display.setCurrentIndex(1)
        editor.job.setCurrentIndex(editor.job.findData('cross'))
        rect = editor.canvas._screen_rect()
        edge = (round(rect.left()), round(rect.center().y()))
        corner = (round(rect.right()), round(rect.top()))
        notch = (round(rect.center().x()), round(rect.top()))
        for tool in ('paint', 'draw'):
            self.stroke(tool, [edge])
            self.assertTrue(any(zone['job'] == {'kind': 'cross', 'target': 'peer'} for zone in self.document['zones']))
            self.stroke(tool, [corner])
            self.assertEqual(next(zone for zone in self.document['zones'] if zone.get('corner') == 'top_right')['job'],
                             {'kind': 'cross', 'target': 'peer'})
            self.stroke(tool, [notch])
            self.assertEqual(self.document['notches'][0]['job'], {'kind': 'cross', 'target': 'peer'})
        before = repr(self.document)
        for point in (edge, corner, notch):
            self.stroke('select', [point])
            self.assertEqual(repr(self.document), before)
        for point in (edge, corner, notch):
            self.stroke('erase', [point])
        self.assertIsNone(next(zone for zone in self.document['zones'] if zone.get('corner') == 'top_right')['job'])
        self.assertEqual(self.document['notches'][0]['job'], {'kind': 'blocked'})
        self.assertTrue(any(zone['job'] is None and zone.get('path') for zone in self.document['zones']))

    def test_five_computers_and_two_displays_select_without_painting(self):
        selected = []
        def choose(computer):
            selected.append(computer)
            self.context['computer'] = computer
        self.context['select_computer'] = choose
        self.context['atlas'] = {computer: {'displays': {'1': {}, '2': {}}}
                                 for computer in ('local', 'peer', 'third', 'fourth', 'fifth')}
        self.editor.refresh_context()
        before = repr(self.document)
        for computer, display in (('peer', '2'), ('local', '1'), ('fifth', '2')):
            rect = next(rect for machine, screen, _label, rect in self.editor.canvas.map_frames()
                        if (machine, screen) == (computer, display))
            self.stroke('select', [(round(rect.center().x()), round(rect.center().y()))])
            self.assertEqual(self.context['computer'], computer)
            self.assertEqual(self.editor.canvas.display, display)
            self.assertEqual(repr(self.document), before)
        self.assertEqual(selected, ['peer', 'local', 'fifth'])


if __name__ == '__main__':
    unittest.main()
