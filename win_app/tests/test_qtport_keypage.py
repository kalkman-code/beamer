"""Offscreen parity for the Mac's keypage placement and contextual feature pictures."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT), str(Path(__file__).parent)]

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea

import app_config
import feature_ledger
from core.row_descriptions import SETTINGS_ROW_HEIGHT
import feature_previews
import pages_win
import theme
from core import profiles, settings_sync
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


class QtPortKeypageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory(prefix="qtport-keypage-"))
        self.path = write_synthetic_settings(Path(self.folder))
        self.window = SyntheticWindow(self.path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.resize(900, 720)
        self.window.show()
        self.settle()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        self.settle()
        theme.set_dark(True)

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_frame_rate_is_one_inline_control_in_the_animation_group(self):
        keys = lambda page: {cap.key for _, cap in self.window._page_ledgers[page]._records}
        self.assertIn("frame-rate", keys("design"))
        self.assertNotIn('advanced', self.window._page_ledgers)
        self.window._select_page("design")
        self.settle()
        ledger = self.window._page_ledgers["design"]
        if not hasattr(ledger, "register"):
            self.assert_grouped_frame_rate(ledger)
            return
        self.assertEqual([group.text(0) for group, _records in ledger._group_roots],
                         ["Connection", "Animation"])
        animation_group = next(group for group, _records in ledger._group_roots
                               if group.text(0) == "Animation")
        group_header = ledger.register.itemWidget(animation_group, 0)
        scope_caption = next(label for label in group_header.findChildren(QLabel)
                             if label.text() == "This PC")
        self.assertEqual(scope_caption.property("vernier"), "eyebrow")
        item, capability = next((item, capability) for item, capability in ledger._records
                                if capability.key == "frame-rate")
        header = ledger._inline_controls[item][0]
        self.assertEqual(header.height(), SETTINGS_ROW_HEIGHT)
        self.assertEqual(ledger.register.visualItemRect(item).height(), SETTINGS_ROW_HEIGHT)
        self.assertIs(header.control, self.window.frame_rate_choice.view)
        self.assertFalse(isinstance(header.control_well, feature_ledger.widgets.SettingValuePill))
        self.assertEqual(feature_ledger.row_controls(header), [header.control])
        self.assertGreater(header.control_well.geometry().left(), header.words.geometry().right())
        right_inset = header.width() - header.control_well.geometry().right() - 1
        self.assertAlmostEqual(right_inset, 36, delta=4)
        self.assertTrue(header.scope_badge.isHidden())

    def assert_grouped_frame_rate(self, page):
        # Design retains the same local control in Playback and placement.
        view = self.window.frame_rate_choice.view
        row = self.window.settings_destinations['design', 'frame-rate'][0]
        self.assertIs(row, page.frame_rate)
        self.assertEqual(view.accessibleName(), "Animation frame rate")
        self.assertTrue(row.isAncestorOf(view))
        self.assertTrue(view.isVisibleTo(row))
        origin = view.mapTo(row, QPoint())
        self.assertGreaterEqual(origin.x(), 0)
        self.assertLessEqual(origin.x() + view.width(), row.width())
        self.assertLessEqual(origin.y() + view.height(), row.height())

    def test_choosing_half_persists_and_reloads_from_disk(self):
        self.window._select_page("design")
        self.settle()
        menu = self.window.frame_rate_choice.view
        self.assertTrue(menu.isVisibleTo(self.window))
        QTest.keyClick(menu, Qt.Key.Key_Down)
        self.settle()
        self.assertEqual(self.window.frame_rate_choice.value, "half")
        self.assertEqual(app_config.load_settings(self.path)["frame_rate"], "half")

        original = self.window
        original.server.stop()
        original.close()
        original.deleteLater()
        self.settle()
        self.window = SyntheticWindow(self.path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.show()
        self.settle()
        self.assertEqual(self.window.frame_rate_choice.value, "half")

    def test_ways_sits_beside_profiles_and_master_table_counts_it(self):
        self.window._select_page("computers")
        ledger = self.window._page_ledgers["computers"]
        ledger.select("settings-sharing")
        checks = self.window.same_checks
        self.assertEqual(set(checks), {"crossing", "design", "ways", "shortcut", "names", "everything"})
        self.assertTrue(self.window.ways_module.isAncestorOf(checks["ways"]))
        self.assertTrue(self.window.same_table.isAncestorOf(self.window.same_state_labels["ways"]))
        checks["everything"].click()
        self.settle()
        saved = app_config.load_settings(self.path)
        self.assertEqual(set(saved["same_groups"]), set(settings_sync.ALL_GROUPS))
        self.assertTrue(profiles.same_ways_on(saved))
        self.assertTrue(self.window.same_master_switch.isChecked())
        checks["ways"].click()
        self.settle()
        self.assertFalse(profiles.same_ways_on(app_config.load_settings(self.path)))
        self.assertFalse(self.window.same_master_switch.isChecked())
        self.assertTrue(all(checks[key].isChecked() for key in settings_sync.ALL_GROUPS))
        self.window.same_master_switch.click()
        self.window.same_master_switch.click()
        self.settle()
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["same_groups"], [])
        self.assertFalse(profiles.same_ways_on(saved))

    def test_all_nine_feature_pictures_are_contextual_and_do_not_change_settings(self):
        if not hasattr(self.window._page_ledgers["features"], "register"):
            self.assert_grouped_pictures()
            return
        before = self.path.read_bytes()
        for width in (640, 1300):
            self.window.resize(width, 720)
            for appearance in ("light", "dark"):
                self.window._apply_appearance(appearance)
                for page in ("features", "transfers"):
                    self.window._select_page(page)
                    ledger = self.window._page_ledgers[page]
                    for _item, capability in ledger._records:
                        if capability.key not in feature_previews.PICTURES:
                            continue
                        ledger.select(capability.key)
                        self.settle()
                        picture = ledger._feature_pictures[capability.key]
                        self.assertTrue(picture.isVisibleTo(ledger), (width, appearance, capability.key))
                        self.assertGreaterEqual(picture.height(), picture.heightForWidth(picture.width()))
                        self.assertIn(feature_previews.PICTURES[capability.key][2], picture.accessibleName())
                        raster = picture.grab().toImage()
                        colours = {raster.pixelColor(x, y).rgba()
                                   for x in range(0, raster.width(), 3) for y in range(0, raster.height(), 3)}
                        self.assertGreater(len(colours), 5)
        shown = {key for page in ("features", "transfers")
                 for key in self.window._page_ledgers[page]._feature_pictures}
        self.assertEqual(shown, set(feature_previews.PICTURES))
        self.assertIsNone(feature_previews.picture("support"))
        self.assertEqual(before, self.path.read_bytes())

    def assert_picture_reads(self, picture, key, context):
        self.assertGreaterEqual(picture.height(), picture.heightForWidth(picture.width()), context)
        self.assertIn(feature_previews.PICTURES[key][2], picture.accessibleName(), context)
        raster = picture.grab().toImage()
        colours = {raster.pixelColor(x, y).rgba()
                   for x in range(0, raster.width(), 3) for y in range(0, raster.height(), 3)}
        self.assertGreater(len(colours), 5, context)

    def assert_grouped_pictures(self):
        # The Grouped pages (f05af31a1, 9b8133da6) mount a picture only above Transfers' sending and
        # receiving sections, as the AppKit Grouped pages do; Keyboard and mouse carries none.
        before = self.path.read_bytes()
        mounted = {"file-sending", "file-receiving"}
        shown = set()
        for width in (640, 1300):
            self.window.resize(width, 720)
            for appearance in ("light", "dark"):
                self.window._apply_appearance(appearance)
                self.window._select_page("features")
                self.settle()
                self.assertEqual(self.window.features_page.findChildren(feature_previews.FeaturePicture), [])
                self.window._select_page("transfers")
                ledger = self.window._page_ledgers["transfers"]
                for _section, capability in ledger._records:
                    ledger.select(capability.key)
                    self.settle()
                    pictures = ledger.sections[capability.key].findChildren(feature_previews.FeaturePicture)
                    context = (width, appearance, capability.key)
                    self.assertEqual(len(pictures), int(capability.key in mounted), context)
                    for picture in pictures:
                        self.assertTrue(picture.isVisibleTo(ledger), context)
                        self.assert_picture_reads(picture, capability.key, context)
                        shown.add(capability.key)
        self.assertEqual(shown, mounted)
        for key in feature_previews.PICTURES:
            picture = feature_previews.picture(key)
            picture.resize(480, picture.heightForWidth(480))
            self.assert_picture_reads(picture, key, key)
        self.assertIsNone(feature_previews.picture("support"))
        self.assertEqual(before, self.path.read_bytes())

    def test_page_purposes_and_three_hundred_percent_zoom_remain_available(self):
        self.window._select_page("app")
        self.window._page_ledgers["app"].select("window-size")
        self.settle()
        QTest.keyClick(self.window.window_size_choice, Qt.Key.Key_End)
        self.settle()
        self.assertEqual(self.window._ui_zoom, 3.0)
        self.assertEqual(app_config.load_settings(self.path)["ui_zoom"], 3.0)
        self.window._set_zoom(1.0)
        for key, title, purpose in pages_win.PAGES:
            self.window.sidebar._buttons[key].click()
            self.settle()
            page = self.window.stack.currentWidget()
            labels = [label.text() for label in page.findChildren(QLabel) if label.isVisibleTo(page)]
            if key == "overview":
                # The Profile and its scope caption take the generic subtitle's place in the heading row.
                self.assertIn(title, labels, key)
                self.assertIn(self.window.overview_page.profile_scope.text(), labels, key)
                self.assertTrue(self.window.overview_page.profile_scope.isVisibleTo(page), key)
            elif key == "audio":
                self.assertIn(title, labels)
                self.assertFalse(self.window.page_subtitles[key].isVisibleTo(page))
            else:
                self.assertIn(purpose, labels, key)

    def test_long_sidebar_names_keep_the_complete_text_at_both_widths(self):
        sidebar = self.window.sidebar
        name = "A synthetic workstation with a deliberately long computer name for narrow windows"
        for width in (680, 1300):
            self.window.resize(width, 720)
            for appearance in ("light", "dark"):
                self.window._apply_appearance(appearance)
                sidebar.set_link("signal", "Connected", name, response_time_ms=12, connected=True)
                self.settle()
                self.assertEqual(sidebar.link_peer.text().replace("\n", ""), name)
                self.assertEqual(sidebar.link_peer.accessibleName(), name)
                required = sidebar.link_peer.fontMetrics().boundingRect(sidebar.link_peer.text()).height()
                self.assertGreaterEqual(sidebar.link_peer.height(), required)
                for label in (sidebar.link_peer, sidebar.response_time):
                    self.assertGreater(label.width(), 0)
                current = self.window.stack.currentWidget()
                if isinstance(current, QScrollArea):
                    self.assertEqual(current.horizontalScrollBar().maximum(), 0)


if __name__ == "__main__":
    unittest.main()
