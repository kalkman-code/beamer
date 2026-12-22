"""Native event journeys for the older desktop asks, using synthetic local settings."""

import unittest
import json
import os
from pathlib import Path

from mac_app.tests.design_offscreen import AppKit, settle
from mac_app.tests import test_same_on_both
import settings_store
from core import profiles, settings_sync


class OlderAskAcceptanceTests(unittest.TestCase):
    def setUp(self):
        test_same_on_both.SameOnBothTests.setUp(self)
        self.control = self.window

    def visit(self, key):
        self.assertTrue(self.control.sidebar.rows[key][1].accessibilityPerformPress())
        settle(self.control.window)
        self.assertEqual(self.control.page, key)
        self.assertFalse(self.control.window.isVisible())

    def test_one_sharing_section_saves_design_and_ways_through_native_clicks(self):
        self.visit("computers")
        sharing = self.control.computer_settings_panels["settings-sharing"]
        self.assertTrue(self.control.same_master_switch.view.isDescendantOf_(sharing.panel))
        self.assertEqual(len(self.control.same_well.rows), len(settings_sync.MASTER_GROUPS))
        settle(self.control.window)
        # Each group's own switch lives on the page it governs.
        for key in ("design", "ways"):
            self.visit("computers")
            self.control.sharing_more.set_open(True)
            link = self.control.same_group_rows[key].home_link.view
            self.assertFalse(link.isHiddenOrHasHiddenAncestor())
            self.assertTrue(link.isEnabled())
            link.performClick_(None)
            settle(self.control.window)
            self.assertEqual(self.control.page, settings_sync.GROUP_HOMES[key][0])
            switch = self.control.same_checks[key]
            self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(switch.enabled)
            self.assertTrue(switch.view.accessibilityPerformPress())
            settle(self.control.window)
        saved = self.store.current()
        self.assertIn("design", saved["same_groups"])
        self.assertTrue(profiles.same_ways_on(saved))
        self.visit("app")
        self.visit("computers")
        self.assertTrue(self.control.same_checks["design"].value)
        self.assertTrue(self.control.same_checks["ways"].value)
        loaded = settings_store.SettingsStore(self.store.path).current()
        self.assertIn("design", loaded["same_groups"])
        self.assertTrue(profiles.same_ways_on(loaded))
        self.assertEqual(set(self.control.same_checks), set(settings_sync.ALL_GROUPS) | {"ways", "everything"})

    def test_larger_size_keeps_native_navigation_working(self):
        self.control._set_zoom(3.0)
        self.control.window.setFrame_display_(((100000, 100000), (900, 720)), False)
        for key in ("features", "design", "transfers", "computers", "readiness", "app"):
            self.visit(key)
            self.assertTrue(self.control.page_titles[key].view.stringValue())
        content = self.control.window.contentView()
        self.assertAlmostEqual(content.logical_size().width, content.frame().size.width / 3)

    @unittest.skipUnless(os.environ.get("ASKS1_COMPARE_DIR"), "comparison export is opt-in")
    def test_export_current_comparison_views_from_packaged_pages(self):
        from mac_app.tests.render_gate5 import opaque_capture
        from mac_app.tests.test_window_geometry import offscreen_control_window

        self.control = offscreen_control_window(computers=5, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)
        self.addCleanup(self.control.settings_store._test_directory.cleanup)
        directory = Path(os.environ["ASKS1_COMPARE_DIR"]) / "renders/after"
        directory.mkdir(parents=True, exist_ok=True)
        records = []
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            for width in (640, 1400):
                self.control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                for page in ("features", "design", "transfers", "computers", "readiness", "app"):
                    self.visit(page)
                    image = opaque_capture(self.control.window.contentView())
                    self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
                    filename = f"{page}-{appearance}-{width}.png"
                    (directory / filename).write_bytes(image)
                    records.append(dict(page=page, appearance=appearance, width=width, file=filename,
                                        computers=5, pixel_width=int.from_bytes(image[16:20], "big"),
                                        pixel_height=int.from_bytes(image[20:24], "big")))
        self.assertEqual(len(records), 24)
        (directory.parent.parent / "after.json").write_text(json.dumps(records, indent=2) + "\n")
