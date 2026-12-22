"""Page acceptance across the narrow and wide settings columns."""

import os
from pathlib import Path
import unittest

from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from mac_app.tests.design_offscreen import AppKit
from mac_app.tests.design_offscreen import settle
from mac_app.tests.render_gate5 import opaque_capture
from mac_app.tests import test_uibuild
from mac_app.tests.test_uibuild import walk


class Batch02PageTests(unittest.TestCase):
    setUpClass = classmethod(test_uibuild.UIBuildTests.setUpClass.__func__)
    tearDownClass = classmethod(test_uibuild.UIBuildTests.tearDownClass.__func__)
    setUp = test_uibuild.UIBuildTests.setUp
    tearDown = test_uibuild.UIBuildTests.tearDown
    show = test_uibuild.UIBuildTests.show

    def test_mac_side_choice_keeps_the_selected_edge_label(self):
        editor = self.control.local_actions_editor
        for width in (640, 900):
            with self.subTest(width=width):
                self.show("crossing", width)
                editor.edge.value = "bottom"
                self.assertEqual(editor.edge.popup.titleOfSelectedItem(), "Bottom")
                popup = editor.edge.popup
                available = popup.cell().titleRectForBounds_(popup.bounds()).size.width
                ink = popup.attributedTitle().size().width
                self.assertGreaterEqual(available + 1, ink)

    def test_input_choices_keep_one_line_labels_where_the_column_has_room(self):
        selector = self.control.input_mode_select
        for width in (720, 900):
            with self.subTest(width=width):
                self.show("features", width)
                line = AppKit.NSLayoutManager.alloc().init().defaultLineHeightForFont_(
                    selector.cells[0][2].view.font())
                for value, _cell, words in selector.cells:
                    self.assertLess(words.view.frame().size.height, line * 1.5, value)

    def test_requested_pages_remain_inside_their_content_column(self):
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            for width in (640, 900):
                for key in ("readiness", "features", "computers", "mobile", "audio"):
                    with self.subTest(appearance=appearance, width=width, page=key):
                        self.show(key, width)
                        document = self.control.pages[key].documentView()
                        self.assertGreater(document.bounds().size.width, 0)
                        for view in walk(document):
                            rect = view.convertRect_toView_(view.bounds(), document)
                            self.assertGreaterEqual(rect.origin.x, -1, (key, view))
                            self.assertLessEqual(AppKit.NSMaxX(rect), document.bounds().size.width + 1,
                                                 (key, view, rect))

    def test_render_requested_pages_for_the_before_after_inspection_matrix(self):
        destination = os.environ.get("BEAMER_BATCH02_RENDER_DIR")
        if not destination:
            self.skipTest("render destination not set")
        target = Path(destination)
        target.mkdir(parents=True, exist_ok=True)
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            for width in (640, 900):
                for key in ("features", "computers", "readiness", "mobile", "audio", "design"):
                    with self.subTest(appearance=appearance, width=width, page=key):
                        self.show(key, width)
                        scroll = self.control.pages[key]
                        scroll.contentView().scrollToPoint_((0, 0))
                        settle(self.window)
                        image = opaque_capture(scroll.documentView())
                        (target / f"{key}-{width}-{appearance}.png").write_bytes(image)


def load_tests(loader, _tests, _pattern):
    return loader.loadTestsFromTestCase(Batch02PageTests)


if __name__ == "__main__":
    unittest.main()
