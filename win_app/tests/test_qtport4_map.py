"""All-display editing stays local to the selected identity and display."""

import copy
import json
import os
import unittest
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from pathlib import Path
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import test_qt_edge_editor as fixture
from core import desk_zones
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFontMetrics, QTextLayout
from PySide6.QtTest import QTest
import theme


class MapTests(unittest.TestCase):
    setUpClass = classmethod(fixture.EdgeEditorTests.setUpClass.__func__)
    setUp = fixture.EdgeEditorTests.setUp
    save = fixture.EdgeEditorTests.save
    event = fixture.EdgeEditorTests.event
    drag = fixture.EdgeEditorTests.drag
    zone = fixture.EdgeEditorTests.zone

    def atlas(self, count):
        self.context["atlas"] = {"local": {"displays": {"1": {}, "2": {}}}}
        for index in range(count - 1):
            self.context["atlas"][f"peer-{index}"] = {"displays": {"remote": {}}}
        self.context["select_computer"] = self.select_computer
        self.editor.refresh_context()
        self.app.processEvents()

    def select_computer(self, computer):
        self.context["computer"] = computer
        self.context["displays"] = [("remote", "Remote display", 1920, 1080, None)]

    def test_screen_numbers_follow_identify_screens_and_a_click_selects_that_screen(self):
        self.context["atlas"] = {"local": {"displays": {"1": {}, "2": {}}, "display_numbers": {"2": 1, "1": 2}}}
        self.context["select_computer"] = self.select_computer
        self.editor.refresh_context()
        self.editor.resize(900, 1000)
        self.app.processEvents()
        canvas = self.editor.canvas
        frames = canvas.map_frames()
        self.assertEqual([(display, label.splitlines()[1]) for _, display, label, _ in frames],
                         [("2", "Screen 1"), ("1", "Screen 2")])
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=frames[0][3].center().toPoint())
        self.app.processEvents()
        self.assertEqual(canvas.display, "2")

    def test_one_to_five_computers_fit_every_display(self):
        for count in range(1, 6):
            self.atlas(count)
            for width in (400, 640, 1200):
                self.editor.resize(width, 1000)
                self.app.processEvents()
                canvas = self.editor.canvas
                frames = canvas.map_frames()
                self.assertEqual(len(frames), count + 1)
                self.assertEqual(frames[0][:2], ("local", "1"))
                for *_, rect in frames:
                    self.assertGreaterEqual(rect.left(), 0)
                    self.assertLessEqual(rect.right(), canvas.width())
                    self.assertLessEqual(rect.bottom(), canvas.height())
                for i, (*_, rect) in enumerate(frames):
                    self.assertTrue(all(not rect.intersects(other) for *_, other in frames[i + 1:]))

    def test_compact_map_keeps_three_displays_on_one_row(self):
        self.atlas(2)
        self.editor.resize(480, 500)
        self.app.processEvents()
        canvas = self.editor.canvas
        frames = canvas.map_frames()
        self.assertEqual(len(frames), 3)
        self.assertEqual(len({round(rect.center().y()) for *_, rect in frames}), 1)
        middle = frames[1]
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=middle[3].center().toPoint())
        self.app.processEvents()
        self.assertEqual((canvas.computer, canvas.display), middle[:2])

    def test_compact_map_leaves_the_portrait_screen_label_readable(self):
        self.context['atlas'] = {
            'local': {'displays': {'wide': {'w': 3840, 'h': 1080},
                                   'portrait': {'w': 1080, 'h': 1920}}},
            'peer': {'displays': {'remote': {'w': 1920, 'h': 1080}}},
        }
        self.editor.refresh_context()
        canvas = self.editor.canvas
        canvas.setFixedWidth(480)
        self.app.processEvents()
        metrics = QFontMetrics(theme.font(theme.TYPE['note'], 600), canvas)
        for computer, display, label, rect in canvas.map_frames():
            with self.subTest(display=display):
                screen = label.rsplit('\n', 1)[1]
                # 55697e6b1 moves a screen label that the shared display scale leaves no room for
                # out of the tile into its own caption line, so it is read whole either way.
                _machine, caption, _status = canvas._map_captions[computer, display]
                text, origin, _height = caption
                self.assertEqual(text.text(), screen)
                self.assertEqual(text.lineCount(), 1)
                line = text.lineAt(0)
                self.assertGreaterEqual(line.width(), metrics.horizontalAdvance(screen))
                self.assertLessEqual(line.naturalTextWidth(), line.width() + 1)
                bounds = line.naturalTextRect().translated(origin)
                self.assertTrue(QRectF(canvas.rect()).contains(bounds))
                if bounds.top() < rect.bottom():
                    self.assertTrue(rect.adjusted(12, 0, -12, 0).contains(bounds), (bounds, rect))

    def test_every_screen_tile_names_its_computer_and_screen(self):
        self.atlas(5)
        theme.set_dark(True)
        scenes = []
        render_dir = os.environ.get("BEAMER_MAPTILE_RENDER_DIR")
        for width in (640, 1200):
            self.editor.resize(width, 1000)
            self.app.processEvents()
            canvas = self.editor.canvas
            canvas.update()
            self.app.processEvents()
            frames = canvas.map_frames()
            self.assertEqual(len(frames), 6)
            containers = []
            for computer, display, label, rect in frames:
                machine, screen = label.splitlines()
                machine_height = QFontMetrics(theme.font(theme.TYPE["small"], 600)).height()
                screen_height = QFontMetrics(theme.font(theme.TYPE["note"], 600)).height()
                status_height = QFontMetrics(theme.font(theme.TYPE["small"])).height()
                machine_box = rect.__class__(rect.left() + 12, rect.top() + 4,
                                             rect.width() - 24, machine_height)
                screen_y = max(machine_box.bottom() + 2, rect.center().y() - screen_height / 2)
                screen_box = rect.__class__(rect.left() + 12, screen_y,
                                            rect.width() - 24, screen_height)
                status_box = rect.__class__(rect.left() + 12, rect.bottom() - status_height - 4,
                                            rect.width() - 24, status_height)
                with self.subTest(width=width, computer=computer, display=display):
                    self.assertEqual([machine, screen], [canvas.labels.get(computer, computer),
                                                         f"Screen {1 if display in ('1', 'remote') else 2}"])
                    self.assertGreater(rect.width(), 120)
                    for box in (machine_box, screen_box, status_box):
                        self.assertGreaterEqual(box.left(), rect.left())
                        self.assertGreaterEqual(box.top(), rect.top())
                        self.assertLessEqual(box.right(), rect.right())
                        self.assertLessEqual(box.bottom(), rect.bottom())
                    self.assertLessEqual(machine_box.bottom(), screen_box.top())
                    self.assertLessEqual(screen_box.bottom(), status_box.top())
                containers.append({"id": f"{computer}-{display}",
                                   "rect": [rect.x(), rect.y(), rect.width(), rect.height()],
                                   "minInset": 8,
                                   "texts": [{"id": "machine", "rect": [machine_box.x(), machine_box.y(),
                                                                            machine_box.width(), machine_box.height()]},
                                             {"id": "screen", "rect": [screen_box.x(), screen_box.y(),
                                                                         screen_box.width(), screen_box.height()]},
                                             {"id": "status", "rect": [status_box.x(), status_box.y(),
                                                                         status_box.width(), status_box.height()]}]})
            scenes.append({"id": f"map/dark/{width}", "containers": containers})
            if render_dir:
                path = Path(render_dir)
                path.mkdir(parents=True, exist_ok=True)
                self.assertTrue(canvas.grab().toImage().save(str(path / f"qt-map-{width}.png")))
        if render_dir:
            source_sha = os.environ.get("BEAMER_MAPTILE_SOURCE_SHA", "")
            self.assertRegex(source_sha, r"^[a-f\d]{40}$")
            (Path(render_dir) / "qt-geometry.json").write_text(
                json.dumps({"version": 1,
                            "source": {"sha": source_sha, "platform": "Qt-offscreen", "units": "px"},
                            "expectedScenes": [scene["id"] for scene in scenes],
                            "scenes": scenes}, indent=2) + "\n", encoding="utf-8")

    def test_compact_selected_tile_does_not_paint_over_map_identity(self):
        self.atlas(2)
        canvas = self.editor.canvas
        canvas.display_label = "Display 1 · 1920 × 1080"
        rect = canvas.map_frames()[0][-1]
        painter = mock.Mock()
        canvas._paint_selected(painter, rect, compact=True)
        painter.drawText.assert_not_called()

    def test_wide_map_paints_the_complete_paired_computer_name(self):
        name = 'Synthetic workstation with a long machine name'
        self.context['labels'].update({'peer-0': name, 'peer-1': 'Synthetic laptop'})
        self.context['atlas'] = {
            'local': {'displays': {'1': {'w': 1920, 'h': 1080}}},
            'peer-0': {'displays': {'remote': {'w': 1280, 'h': 1024}}},
            'peer-1': {'displays': {'remote': {'w': 1920, 'h': 1080}}},
        }
        painted = []

        class RecordingLayout(QTextLayout):
            # 55697e6b1 lays the map captions out with QTextLayout and paints them with draw().
            def draw(self, painter, position, *args):
                box = self.boundingRect().translated(position)
                ink = QRectF()
                for index in range(self.lineCount()):
                    ink = ink.united(self.lineAt(index).naturalTextRect().translated(position))
                painted.append((self.text(), box, ink))
                return super().draw(painter, position, *args)

        with mock.patch('zone_painter.QTextLayout', RecordingLayout):
            self.editor.refresh_context()
            canvas = self.editor.canvas
            canvas.setFixedWidth(680)
            self.app.processEvents()
            self.assertEqual([computer for computer, *_ in canvas.map_frames()], ['local', 'peer-0', 'peer-1'])
            self.assertFalse(canvas.grab().isNull())
        captions = [next((entry for entry in painted if entry[0] == text), None)
                    for text in ('This PC', name, 'Synthetic laptop')]
        self.assertTrue(all(captions), [text for text, *_ in painted])
        for _, box, ink in captions:
            self.assertTrue(box.adjusted(-1, -1, 1, 1).contains(ink), (box, ink))
        for left, right in zip(captions, captions[1:]):
            self.assertLess(left[1].right(), right[1].left())

    def test_first_remote_stroke_keeps_original_geometry_and_action(self):
        self.atlas(2)
        self.editor._set_mode("paint")
        self.editor.job.setCurrentIndex(self.editor.job.findData("wrap"))
        rect = next(rect for computer, *_rest, rect in self.editor.canvas.map_frames() if computer == "peer-0")
        self.drag((rect.right(), rect.top() + .2 * rect.height()),
                  (rect.right(), rect.top() + .7 * rect.height()))
        zone = self.document["zones"][0]
        self.assertEqual((zone["computer"], zone["display"], zone["job"]),
                         ("peer-0", "remote", {"kind": "wrap"}))
        self.assertAlmostEqual(zone["path"][0]["span"][0], .2)
        self.assertAlmostEqual(zone["path"][0]["span"][1], .7)

    def test_clear_tool_resets_wildcard_only_on_clicked_display(self):
        self.atlas(1)
        self.save({"version": 1, "zones": [self.zone("global", [0, 1], {"kind": "wrap"}, display=None)],
                   "notches": [{"computer": "local", "display": None, "job": {"kind": "blocked"}}]})
        self.editor._set_mode("clear")
        rect = self.editor.canvas.map_frames()[0][-1]
        QTest.mouseClick(self.editor.canvas, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        self.assertTrue(desk_zones.validate(self.document))
        self.assertTrue(self.document["zones"])
        self.assertTrue(all(row["display"] == "2" for row in self.document["zones"] + self.document["notches"]))

    def test_read_only_click_cannot_mutate_and_can_select_other_computer(self):
        self.atlas(2)
        self.context["read_only"] = True
        self.editor.refresh_context()
        before = copy.deepcopy(self.document)
        self.editor._set_mode("clear")
        rect = self.editor.canvas.map_frames()[-1][-1]
        point = rect.center()
        self.editor.canvas.mousePressEvent(self.event((point.x(), point.y())))
        self.assertEqual(self.editor._machine, "peer-0")
        self.editor.clear_display()
        self.assertEqual(self.document, before)


if __name__ == "__main__":
    unittest.main()
