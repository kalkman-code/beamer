"""Qt page acceptance, including regressions for the Features preview."""

import unittest
import os
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage, QPainter, QPalette, QRegion
from PySide6.QtWidgets import QLabel, QComboBox, QScrollArea, QWidget

from win_app.tests.actions_on_fixture import actions_on_for
from win_app.tests.test_settings_layout_acceptance import SettingsLayoutAcceptance


class Batch02QtPageTests(unittest.TestCase):
    setUpClass = classmethod(SettingsLayoutAcceptance.setUpClass.__func__)
    tearDownClass = classmethod(SettingsLayoutAcceptance.tearDownClass.__func__)
    def setUp(self):
        actions_on_for(self, "test_desktop_side_choice_and_effect_preview_fit_default_and_minimum_width")
        SettingsLayoutAcceptance.setUp(self)

    tearDown = SettingsLayoutAcceptance.tearDown
    settle = SettingsLayoutAcceptance.settle
    set_size = SettingsLayoutAcceptance.set_size
    assert_combo_caption_fits = SettingsLayoutAcceptance.assert_combo_caption_fits

    def test_computers_page_does_not_repeat_its_section_heading(self):
        self.window._select_page("computers")
        self.settle()
        page = self.window.stack.widget(self.window._page_indexes["computers"])
        labels = [label.text() for label in page.findChildren(QLabel) if label.isVisibleTo(page)]
        self.assertEqual(labels.count("Paired computers"), 1)
        self.assertEqual(labels.count("Computers"), 1)

    def test_computer_group_actions_fit_when_expanded(self):
        runtime = SimpleNamespace(
            view=lambda: {"enabled": True, "self_id": "local", "groups": [], "peers": [], "pending": []},
            call=lambda *_args, **_kwargs: None,
        )
        self.window._select_page("computers")
        self.settle()
        machines = self.window.machines
        machines.groups.runtime = runtime
        machines.groups.refresh(force=True)
        self.assertFalse(self.window.groups_more.is_open)
        machines.groups_button.click()
        self.settle()
        self.assertTrue(self.window.groups_more.is_open)
        self.assertTrue(machines.groups.form.isVisible())

        for width, height in ((900, 640), (480, 300)):
            with self.subTest(width=width):
                self.set_size(width, height)
                self.settle()
                self.assertTrue(machines.groups.isVisible())
                self.assertEqual(machines.groups.actions[-1].property("vernier"), "destructive")
                footer = machines.groups.action_bar.parentWidget()
                footer_rect = footer.rect()
                action_rects = [button.geometry() for button in machines.groups.actions]
                for rect in action_rects:
                    self.assertGreaterEqual(rect.left(), footer_rect.left())
                    self.assertLessEqual(rect.right(), footer_rect.right())
                    self.assertGreater(rect.height(), 0)
                for index, rect in enumerate(action_rects):
                    for other in action_rects[index + 1:]:
                        self.assertFalse(rect.intersects(other), f"{rect} intersects {other}")

    def test_shared_desk_chevron_follows_pending_requests_and_long_names_stay_in_column(self):
        state = {"enabled": True, "self_id": "local", "peers": [], "pending": [],
                 "groups": [{"id": "g1", "name": "G" * 48, "members": [], "pending_removals": 0}]}
        groups = self.window.machines.groups
        groups.runtime = SimpleNamespace(view=lambda: state, call=lambda *_args, **_kwargs: None)
        self.window._select_page("computers")
        page = self.window.stack.currentWidget()
        readiness = next(widget for widget in (page, *page.findChildren(QWidget))
                         if hasattr(widget, "pending_disclosure"))
        disclosure = readiness.pending_disclosure
        groups.refresh(force=True)
        self.settle()
        # Nothing pending: the row keeps its summary, but no chevron opens an empty well.
        self.assertTrue(disclosure.isVisibleTo(page))
        self.assertFalse(disclosure.button.isVisibleTo(page))
        state["pending"] = [{"id": "r1", "group": "G", "name": "Laptop", "detail": "wants to join", "kind": "offer"}]
        groups.refresh()
        self.settle()
        self.assertTrue(disclosure.button.isVisibleTo(page))
        disclosure.button.click()
        self.settle()
        self.assertTrue(disclosure.is_open)
        state["pending"] = []
        groups.refresh()
        self.settle()
        # The last request going closes the open well along with its chevron.
        self.assertFalse(disclosure.button.isVisibleTo(page))
        self.assertFalse(disclosure.is_open)
        # A 48-character group name elides; it never widens the selector past the 480 px window's viewport.
        groups.group.setCurrentIndex(groups.group.findData("g1"))
        self.set_size(480, 640)
        readiness.select("groups")
        self.window.groups_more.set_open(True)
        self.settle()
        column = groups.parentWidget()
        while column is not None and not hasattr(column, "column_fit"):
            column = column.parentWidget()
        viewport = column.viewport() if column is not None else page
        left = groups.group.mapTo(viewport, QPoint()).x()
        self.assertLessEqual(left + groups.group.width(), viewport.width())

    def test_desktop_side_choice_and_effect_preview_fit_default_and_minimum_width(self):
        for width, height in ((900, 640), (480, 300)):
            with self.subTest(width=width):
                self.set_size(width, height)
                self.window._select_feature_capability("desktop-actions")
                self.settle()
                side = self.window.local_actions_module.edge
                self.assertIsInstance(side, QComboBox)
                side.setCurrentIndex(side.findData("bottom"))
                self.settle()
                self.assertEqual(side.currentText(), "Bottom")
                self.assert_combo_caption_fits(side)

                module = self.window.local_actions_module
                # Grouped Crossing mounts the drawing and its note in separate rows: compare in the module.
                preview_top = module.preview.mapTo(module, QPoint()).y()
                drawing_bottom = module.drawing.mapTo(module, QPoint()).y() + module.drawing.height() - 1
                self.assertGreater(preview_top, drawing_bottom)
                self.assertGreaterEqual(module.preview.height(), module.preview.heightForWidth(module.preview.width()))

    def test_design_effect_size_caption_never_intersects_preview_frame(self):
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width, height in ((900, 640), (480, 300)):
                with self.subTest(appearance=appearance, width=width):
                    self.set_size(width, height)
                    self.window._select_page("design")
                    self.settle()
                    caption = next(label for label in self.window.size_module.findChildren(QLabel)
                                   if label.text() == "Animation depth")
                    frame = self.window.preview_frame
                    self.assertIsInstance(frame, QWidget)
                    page = self.window.stack.currentWidget()
                    caption_rect = caption.rect().translated(caption.mapTo(page, QPoint()))
                    frame_rect = frame.rect().translated(frame.mapTo(page, QPoint()))
                    self.assertFalse(caption_rect.intersects(frame_rect),
                                     f"caption={caption_rect}, frame={frame_rect}")

    def test_render_requested_pages_for_the_before_after_inspection_matrix(self):
        destination = os.environ.get("BEAMER_BATCH02_RENDER_DIR")
        if not destination:
            self.skipTest("render destination not set")
        target = Path(destination)
        target.mkdir(parents=True, exist_ok=True)
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width in (640, 900):
                self.set_size(width, 860)
                for key in ("features", "design", "mobile", "audio", "computers", "readiness"):
                    self.window._select_page(key)
                    self.settle()
                    current = self.window.stack.currentWidget()
                    scroll = current if isinstance(current, QScrollArea) else current.findChild(QScrollArea)
                    document = scroll.widget() if scroll is not None else current
                    image = QImage(document.size(), QImage.Format.Format_ARGB32_Premultiplied)
                    image.fill(self.window.palette().color(QPalette.ColorRole.Window))
                    painter = QPainter(image)
                    document.render(painter, QPoint(), QRegion())
                    painter.end()
                    path = target / f"{key}-{width}-{appearance}.png"
                    self.assertTrue(image.save(str(path)), path)


def load_tests(loader, _tests, _pattern):
    return loader.loadTestsFromTestCase(Batch02QtPageTests)


if __name__ == "__main__":
    unittest.main()
