"""Mac 5381 edge editing and identity-bound shell choices, without native activation."""

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import platform_parts
import shell_windows
import theme
from core import desk_zones, shell_targets
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from zone_painter import PaintedZoneEditor, _job_key, _job_label, _job_value


class EdgeEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.document = desk_zones.empty()
        self.settings = {"machine_id": "local", "crossing_desk": {
            "active": {"value": "desk"}, "profiles": {"desk": {"zones": {"value": self.document}}}}}
        self.context = {"settings": self.settings, "computer": "local", "targets": ["peer"],
                        "labels": {"local": "This PC", "peer": "Studio"},
                        "displays": [("1", "Display 1", 1920, 1080, None),
                                     ("2", "Display 2", 1920, 1080, [.45, .55])]}
        self.editor = PaintedZoneEditor(None, lambda: self.context, self.save)
        self.editor.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.editor.resize(560, 650)
        self.editor.refresh_context()
        self.editor.show()
        self.app.processEvents()
        self.addCleanup(self.editor.close)
        self.addCleanup(self.editor.deleteLater)

    def save(self, document):
        self.assertTrue(desk_zones.validate(document))
        self.document = copy.deepcopy(document)
        self.settings["crossing_desk"]["profiles"]["desk"]["zones"]["value"] = self.document
        self.editor.refresh()
        return True

    def event(self, point):
        return mock.Mock(position=lambda: QPointF(*point), button=lambda: Qt.MouseButton.LeftButton)

    def drag(self, start, end):
        canvas = self.editor.canvas
        canvas.mousePressEvent(self.event(start))
        canvas.mouseMoveEvent(self.event(end))
        canvas.mouseReleaseEvent(self.event(end))

    def select(self, x, y):
        self.drag((x, y), (x, y))

    def zone(self, ident, span, job=None, display="1"):
        return {"id": ident, "computer": "local", "display": display,
                "path": [{"side": "right", "span": span}], "job": job}

    def test_default_select_can_draw_a_free_edge(self):
        canvas = self.editor.canvas
        rect = canvas._screen_rect()
        self.editor.job.setCurrentIndex(self.editor.job.findData("cross"))
        self.drag((rect.right(), rect.top() + .17 * rect.height()),
                  (rect.right(), rect.top() + .61 * rect.height()))
        self.assertEqual(self.document["zones"][0]["job"], {"kind": "cross", "target": "peer"})
        self.assertEqual(self.document["zones"][0]["path"], [{"side": "right", "span": [.17, .61]}])

    def test_draw_follows_the_perimeter_around_a_corner(self):
        self.editor._set_mode("draw")
        rect = self.editor.canvas._screen_rect()
        self.drag((rect.center().x(), rect.top()), (rect.right(), rect.center().y()))
        self.assertEqual(self.document["zones"][0]["path"], [
            {"side": "top", "span": [.5, 1.]}, {"side": "right", "span": [0., .5]}])

    def test_paint_stays_on_the_start_side_without_thirds_snapping(self):
        self.editor._set_mode("paint")
        rect = self.editor.canvas._screen_rect()
        self.drag((rect.right(), rect.top() + .17 * rect.height()),
                  (rect.right(), rect.top() + .61 * rect.height()))
        span = self.document["zones"][0]["path"][0]["span"]
        self.assertAlmostEqual(span[0], .17)
        self.assertAlmostEqual(span[1], .61)

    def test_select_changes_touching_matching_zones_and_remove_keeps_others(self):
        self.save({"version": 1, "zones": [self.zone("a", [0, .3]), self.zone("b", [.3, .6]),
                                          self.zone("c", [.8, 1])], "notches": []})
        rect = self.editor.canvas._screen_rect()
        self.select(rect.right(), rect.top() + .2 * rect.height())
        self.assertEqual(self.editor.canvas.selected_ids(), {"a", "b"})
        self.editor.job.setCurrentIndex(self.editor.job.findData("next"))
        self.assertEqual([zone["job"] for zone in self.document["zones"]], [{"kind": "next"}, {"kind": "next"}, None])
        self.editor.remove_zone.click()
        self.assertEqual([zone["id"] for zone in self.document["zones"]], ["c"])

    def test_block_here_and_erase_persist_hold_geometry(self):
        self.context["runtime_zones"] = [{"kind": "edge", "side": "right", "peer": "peer", "display": "1"}]
        self.editor.refresh()
        rect = self.editor.canvas._screen_rect()
        self.select(rect.right(), rect.center().y())
        self.assertEqual(self.editor.job.currentData(), "cross")
        self.editor.remove_zone.click()
        self.assertIsNone(self.document["zones"][0]["job"])
        self.assertEqual(self.document["zones"][0]["path"], [{"side": "right", "span": [1 / 3, 2 / 3]}])
        self.editor._set_mode("erase")
        self.drag((rect.right(), rect.top() + .8 * rect.height()),
                  (rect.right(), rect.top() + .9 * rect.height()))
        self.assertTrue(all(zone["job"] is None for zone in self.document["zones"]))

    def test_selection_group_keeps_global_and_display_specific_zones_separate(self):
        self.editor.canvas.zones = [self.zone("global", [0, .3], display=None), self.zone("local", [.3, .6])]
        self.editor.canvas.selected_zone = "local"
        self.assertEqual(self.editor.canvas.selected_ids(), {"local"})

    def test_corner_and_physical_notch_are_selected_without_a_phantom_notch(self):
        rect = self.editor.canvas._screen_rect()
        self.select(rect.left(), rect.top())
        self.assertEqual(self.editor.canvas.selected_feature, "top_left")
        self.editor.job.setCurrentIndex(self.editor.job.findData("next"))
        self.assertEqual(self.document["zones"][0]["shape"], "corner")
        self.editor.canvas.clear_selection()
        self.select(rect.center().x(), rect.top())
        self.assertIsNone(self.editor.canvas.selected_feature)
        self.editor.display.setCurrentIndex(1)
        rect = self.editor.canvas._screen_rect()
        self.select(rect.center().x(), rect.top())
        self.assertEqual(self.editor.canvas.selected_feature, "notch")
        self.editor.job.setCurrentIndex(self.editor.job.findData("cross"))
        self.assertEqual(self.document["notches"][0]["job"], {"kind": "cross", "target": "peer"})
        self.assertEqual(self.document["zones"][0]["display"], "1")
        self.editor.remove_zone.click()
        self.assertTrue(all(row["job"] is None for row in self.document["notches"]))

    def test_changing_display_cancels_selection_and_refresh_does_not_overwrite_new_job(self):
        self.editor.job.setCurrentIndex(self.editor.job.findData("desktop"))
        self.editor.number.setValue(4)
        self.editor.refresh_context()
        self.assertEqual(self.editor._selected_job(), {"kind": "desktop", "number": 4})
        rect = self.editor.canvas._screen_rect()
        self.select(rect.right(), rect.center().y())
        self.editor.display.setCurrentIndex(1)
        self.assertIsNone(self.editor.canvas.selected_part)

    def test_runtime_routes_filter_display_and_off_state(self):
        self.context["runtime_zones"] = [
            {"kind": "part", "parts": ["middle"], "side": "right", "peer": "peer", "display": "1"},
            {"kind": "edge", "side": "left", "peer": "peer", "display": "2"},
            {"kind": "edge", "side": "top", "peer": "peer", "off": True}]
        self.editor.refresh()
        self.assertEqual(self.editor.canvas.runtime_paths, [{"side": "right", "span": [1 / 3, 2 / 3]}])
        self.editor.display.setCurrentIndex(1)
        self.assertEqual(self.editor.canvas.runtime_paths, [{"side": "left", "span": [0, 1]}])

    def shell(self, window="7", title="Work shell", platform="windows"):
        return dict(platform=platform, app="terminal", pid=42, started="123", window=window,
                    session="synthetic-session", title=title)

    def test_saved_shell_zones_keep_duplicate_titles_as_distinct_private_identities(self):
        first, second = self.shell(), self.shell("8")
        with mock.patch.object(shell_windows, "windows", side_effect=AssertionError("window discovery forbidden")) as windows, \
                mock.patch.object(platform_parts, "WAYLAND", False), mock.patch("zone_painter.sys.platform", "win32"), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("process launch forbidden")) as launch, \
                mock.patch.object(shell_windows, "activate") as activate:
            self.assertNotEqual(_job_key(_job_value("shell", shell=first)), _job_key(_job_value("shell", shell=second)))
            self.save({"version": 1, "zones": [
                self.zone("first", [.1, .2], {"kind": "shell", "shell": first}),
                self.zone("second", [.5, .6], {"kind": "shell", "shell": second})], "notches": []})
            before = copy.deepcopy(self.document)
            rect = self.editor.canvas._screen_rect()
            for target, midpoint in ((first, .15), (second, .55)):
                self.select(rect.right(), rect.top() + midpoint * rect.height())
                self.assertEqual(self.editor.job.currentData(), shell_targets.option(target))
                self.assertEqual(self.editor._selected_job(), {"kind": "shell", "shell": target})
                self.assertEqual(self.editor.job.currentText(), "Existing terminal window")
                self.assertEqual(_job_label(self.editor._selected_job(), {}), "Existing terminal window")
                self.assertNotIn(target["title"], " ".join(self.editor.job.itemText(i)
                                                          for i in range(self.editor.job.count())))
            self.assertEqual(self.document, before)
            windows.assert_not_called()
            launch.assert_not_called()
            activate.assert_not_called()

    def test_saved_shell_stays_selectable_without_observing_live_windows(self):
        target = self.shell()
        self.save({"version": 1, "zones": [self.zone("saved", [.1, .2], {"kind": "shell", "shell": target})], "notches": []})
        with mock.patch.object(shell_windows, "windows", return_value=[]) as windows, \
                mock.patch.object(platform_parts, "WAYLAND", False), mock.patch("zone_painter.sys.platform", "win32"), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("process launch forbidden")) as launch, \
                mock.patch.object(shell_windows, "activate") as activate:
            self.editor._refresh_shell_choices()
            self.assertEqual(self.editor.job.findData(shell_targets.option(target)), -1)
            rect = self.editor.canvas._screen_rect()
            self.select(rect.right(), rect.top() + .15 * rect.height())
            self.assertEqual(self.editor._selected_job(), {"kind": "shell", "shell": target})
            self.assertEqual(self.editor.job.currentText(), "Existing terminal window")
            before = copy.deepcopy(self.document)
            self.editor.new_zone.click()
            self.assertEqual(self.editor.job.findData(shell_targets.option(target)), -1)
            self.assertEqual(self.document, before)
            windows.assert_not_called()
            launch.assert_not_called()
            activate.assert_not_called()

    def test_refresh_restores_only_the_selected_saved_shell_identity(self):
        target = self.shell()
        with mock.patch.object(shell_windows, "windows", return_value=[target]) as enumerate_windows, \
                mock.patch.object(platform_parts, "WAYLAND", False), mock.patch("zone_painter.sys.platform", "win32"), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("process launch forbidden")) as launch, \
                mock.patch.object(shell_windows, "activate") as activate:
            self.editor._refresh_shell_choices()
            self.assertEqual(self.editor.job.findData(shell_targets.option(target)), -1)
            self.save({"version": 1, "zones": [self.zone("saved", [.2, .4],
                       {"kind": "shell", "shell": target})], "notches": []})
            rect = self.editor.canvas._screen_rect()
            self.select(rect.right(), rect.top() + .3 * rect.height())
            before = copy.deepcopy(self.document)
            self.editor.refresh_context()
            self.assertEqual(self.editor.job.currentData(), shell_targets.option(target))
            self.assertEqual(self.editor._selected_job(), {"kind": "shell", "shell": target})
            self.assertEqual(self.editor.job.currentText(), "Existing terminal window")
            self.assertEqual(self.document, before)
            self.editor.new_zone.click()
            self.editor.refresh_context()
            self.assertEqual(self.editor.job.findData(shell_targets.option(target)), -1)
            self.assertEqual(self.document, before)
            enumerate_windows.assert_not_called()
            launch.assert_not_called()
            activate.assert_not_called()

    def test_remote_and_wayland_do_not_enumerate_terminal_windows(self):
        with mock.patch.object(shell_windows, "windows") as enumerate_windows:
            self.context["computer"] = "peer"
            self.editor.refresh_context()
            self.editor._refresh_shell_choices()
            enumerate_windows.assert_not_called()
            self.context["computer"] = "local"
            with mock.patch.object(platform_parts, "WAYLAND", True):
                self.editor.refresh_context()
                self.editor._refresh_shell_choices()
                self.assertIn("Wayland", self.editor.shell_note.text())
                enumerate_windows.assert_not_called()

    def test_read_only_rejects_edits_and_all_canvas_states_render(self):
        self.context["read_only"] = True
        self.editor.refresh_context()
        self.editor._path_finished([{"side": "right", "span": [.1, .2]}])
        self.assertEqual(self.document["zones"], [])
        self.context["read_only"] = False
        self.editor.refresh_context()
        for display in (0, 1):
            self.editor.display.setCurrentIndex(display)
            for tool in ("select", "paint", "erase", "draw"):
                self.editor._set_mode(tool)
                image = QImage(self.editor.canvas.size(), QImage.Format.Format_ARGB32)
                self.editor.canvas.render(image)
                self.assertFalse(image.isNull())


if __name__ == "__main__":
    unittest.main()
