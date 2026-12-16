"""Open Crossing controls, navigation and minimum-window acceptance."""

import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollArea, QTreeWidget

import feature_ledger
import test_winzone as winzone
import widgets
from actions_on_fixture import actions_on_for


class QtCrossTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        winzone.WinzoneTests.setUpClass()

    def setUp(self):
        # Composition reuses the paired desk without discovering WINZONE twice.
        actions_on_for(self, "test_sections_follow_the_crossing_journey_with_scope_beside_heading")
        if self._testMethodName == "test_main_controls_are_open_and_the_map_owns_its_tools":
            self.enterContext(mock.patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True))
        self.fixture = winzone.WinzoneTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.window = self.fixture.window
        self.page = self.window.crossing_page
        self.settle = self.fixture.settle

    def test_sections_follow_the_crossing_journey_with_scope_beside_heading(self):
        # Easy Crossing opens on the Map; the secondary deck holds the advanced edge controls.
        expected = ["map", "advanced-mode", "vm-display", "display-size",
                    "ways", "mode", "back", "shortcut", "guard",
                    "profiles", "desktop-actions", "desktop-shortcuts", "desktop-permissions",
                    "headless-screen", "linux-guidance"]
        self.assertEqual(list(self.page.sections), expected)
        self.assertTrue(self.page.sections["vm-display"][0].isAncestorOf(self.page.vm_disclosure))
        for key in expected:
            with self.subTest(section=key):
                section, heading, scope, _controls = self.page.sections[key]
                header = section.layout().itemAt(0).layout()
                self.assertIs(header.itemAt(0).widget(), heading)
                self.assertTrue(heading.text())
                if key in ("map", "mode", "back", "shortcut", "guard"):
                    self.assertFalse(scope.text())
                    continue
                self.assertIs(header.itemAt(1).widget(), section.scope_chip)
                self.assertTrue(section.scope_chip.isAncestorOf(scope))
                self.assertEqual(scope.text(), "Shared desk" if key in
                                 ("ways", "profiles") else "This PC")
        self.assertTrue(self.page.main.isAncestorOf(self.window.atlas_canvas))
        self.assertFalse(self.page.advanced_edges.isAncestorOf(self.window.crossing_zone_editor))
        main_items = [self.page.main.layout().itemAt(index).widget()
                      for index in range(self.page.main.layout().count())]
        self.assertFalse(self.page.isAncestorOf(self.window.overview_page.rows['profile']))
        self.assertIsNone(self.page.map_editor_row)
        expected_main = [self.page.sections[key][0] for key in ("map", "mode", "back", "shortcut", "guard")]
        self.assertEqual(main_items[:5], expected_main)
        self.assertTrue(self.window.crossing_zone_module.isHidden())
        self.assertTrue(self.window.atlas_canvas.isVisibleTo(self.page))
        self.assertTrue(self.window.crossing_zone_editor.isHidden())

    def test_main_controls_are_open_and_the_map_owns_its_tools(self):
        self.assertFalse(self.page.findChildren(QTreeWidget))
        self.assertFalse(self.page.other_ways_button.isChecked())
        # The ledger now waits inside the closed "Other crossing controls" disclosure.
        self.assertTrue(self.page.other_disclosure.isAncestorOf(self.window.crossing_ledger))
        self.assertFalse(self.window.crossing_ledger.isVisibleTo(self.page))
        self.page.other_ways_button.click()
        self.settle()
        self.assertTrue(self.page.crossing_sharing.isVisibleTo(self.page))
        for _item, capability in self.page._records:
            if (capability.key in self.page.main_keys and capability.key != "crossing-overview"
                    and capability.controls is not self.window.crossing_zone_module
                    and feature_ledger.is_available(capability.controls)):
                with self.subTest(capability=capability.key):
                    self.assertTrue(capability.controls.isVisibleTo(self.page))
        for control in (self.window.crossing_mode_module, self.window.atlas_canvas):
            self.assertTrue(control.isVisibleTo(self.page))
        self.assertTrue(self.window.crossing_zone_module.isHidden())
        self.assertFalse(self.window.crossing_computers.isVisible())
        self.assertFalse(self.window.crossing_computer_detail.isVisible())
        # The Map header holds Identify screens only; Advanced edges… sits with the page's other deck button.
        map_section = self.page.sections["map"][0]
        self.assertTrue(self.page.arrange_button.isHidden())
        self.assertFalse(map_section.isAncestorOf(self.page.advanced_edges_button))
        self.assertTrue(self.page.main.isAncestorOf(self.page.advanced_edges_button))
        self.assertEqual(self.page.advanced_edges_button.text(), "Advanced edges…")
        self.assertFalse(self.page.sections["ways"][0].isAncestorOf(self.page.advanced_edges_button))
        self.window.resize(480, 720)
        self.settle()
        controls = self.window.crossing_title_controls
        self.assertGreaterEqual(self.page.advanced_edges_button.geometry().left(), 0)
        self.assertLessEqual(self.window.pause_button.geometry().right(), controls.width())
        self.assertLessEqual(self.page.advanced_edges_button.geometry().right(), map_section.width())
        self.assertTrue(self.window.crossing_stage.isAncestorOf(self.window.atlas_canvas))
        self.assertFalse(self.window.crossing_stage.isAncestorOf(self.page))
        self.assertFalse(self.window.crossing_stage.isHidden())
        self.assertTrue(self.window.atlas_canvas.isVisible())
        # The compatibility deck holds the painter and its toolbar.
        self.page.advanced_edges_button.click()
        self.settle()
        self.assertTrue(self.page.showing_advanced_edges)
        for control in self.window.crossing_tool_buttons.values():
            self.assertTrue(self.page.mapping_tools.isAncestorOf(control))
            self.assertTrue(self.window.crossing_zone_editor.isAncestorOf(control))
            self.assertTrue(control.isVisibleTo(self.page))
        self.assertTrue(self.window.crossing_zone_editor.isVisibleTo(self.page))
        self.page.advanced_back_button.click()
        self.settle()
        self.assertFalse(self.page.showing_advanced_edges)
        self.assertTrue(self.window.atlas_canvas.isVisible())

    def test_additional_features_replace_the_deck_and_restore_main_scroll(self):
        self.assertTrue(self.window.atlas_canvas.isVisible())
        scroll = self.window.crossing_deck_scroll.verticalScrollBar()
        scroll.setValue(min(180, scroll.maximum()))
        self.assertGreater(scroll.value(), 0)
        saved = scroll.value()
        self.window.crossing_extra_button.click()
        self.settle()
        self.assertTrue(self.page.extras.isVisible())
        self.assertFalse(self.page.main.isVisible())
        self.assertEqual(scroll.value(), 0)
        # Grouped Crossing (6a6b28799) mounts the map as the main deck's first section, so the
        # additional features replace it with the rest of the deck and Back brings it back.
        self.assertTrue(self.page.main.isAncestorOf(self.window.atlas_canvas))
        self.assertFalse(self.window.atlas_canvas.isVisible())
        self.page.back_button.click()
        self.settle()
        self.assertTrue(self.page.main.isVisible())
        self.assertFalse(self.page.extras.isVisible())
        self.assertEqual(scroll.value(), saved)
        self.assertTrue(self.window.atlas_canvas.isVisible())

    def test_navigation_routes_to_the_right_deck_without_writing_settings(self):
        before = self.fixture.path.read_bytes()
        for key, extras in (("desktop-shortcuts", True), ("crossing-ways", False),
                            ("crossing-profile", True), ("edge-resistance", False)):
            self.window._select_feature_capability(key)
            self.settle()
            self.assertEqual(self.page.showing_extras, extras)
            if key == 'crossing-profile':
                self.assertTrue(self.page.showing_extras)
                self.assertTrue(self.window.profile_controls.isVisibleTo(self.page))
                revealed, _outline = self.window.settings_filter.highlighted
                profiles = self.page.sections['profiles'][0]
                self.assertTrue(revealed is profiles or profiles.isAncestorOf(revealed))
            else:
                self.assertEqual(self.page._active_capability.key, key)
        self.page.show_extras(True)
        self.window._open_profile_machine(self.fixture.peer)
        self.settle()
        self.assertFalse(self.page.showing_extras)
        self.assertEqual(self.page._active_capability.key, "crossing-ways")
        self.assertEqual(self.window.atlas_canvas.selected, self.fixture.peer)
        self.assertEqual(self.fixture.path.read_bytes(), before)

    def test_hiding_each_deck_and_leaving_crossing_cancel_recorders(self):
        for extras in (False, True):
            self.page.show_extras(extras)
            self.settle()
            deck = self.page.extras if extras else self.page.main
            recorders = deck.findChildren(widgets.InputRecorder) + deck.findChildren(widgets.JumpKeyRecorder)
            self.assertTrue(recorders)
            for link in [recorder for recorder in recorders if recorder.property('settings_page')]:
                peer = next(peer for peer, row in self.window.crossing_ledger.rows.items() if row.jump is link)
                link.click()
                self.settle()
                self.assertFalse(link.armed)
                canonical = self.window.switching_shortcuts.rows['peer:' + peer]['recorder']
                parent = canonical.parentWidget()
                while parent is not None:
                    if isinstance(parent, QScrollArea):
                        parent.ensureWidgetVisible(canonical)
                    parent = parent.parentWidget()
                self.settle()
                self.assertTrue(canonical.isVisibleTo(self.window))
                self.assertFalse(canonical.visibleRegion().isEmpty())
                QTest.mouseClick(canonical, Qt.MouseButton.LeftButton, pos=canonical.rect().center())
                self.assertTrue(canonical.armed)
                self.page.show_extras(True)
                self.settle()
                self.assertFalse(canonical.armed)
                self.page.show_extras(extras)
                self.settle()
            for recorder in recorders:
                if recorder.property('settings_page'):
                    continue
                recorder._toggle()
                self.assertTrue(recorder.armed)
            self.page.show_extras(not extras)
            self.settle()
            self.assertTrue(all(not recorder.armed for recorder in recorders))
        self.page.show_extras(False)
        self.settle()
        self.window.trigger_recorder._toggle()
        self.assertTrue(self.window.trigger_recorder.armed)
        self.window._select_page("readiness")
        self.settle()
        self.assertFalse(self.window.trigger_recorder.armed)

    def test_small_windows_keep_the_map_and_a_scrollable_deck_usable(self):
        for width, height in ((900, 640), (640, 600)):
            with self.subTest(size=(width, height)):
                self.window.resize(width, height)
                self.settle()
                stage = self.window.crossing_stage
                scroll = self.window.crossing_deck_scroll
                self.assertFalse(stage.isHidden())
                self.assertGreaterEqual(self.window.atlas_canvas.height(), 150)
                canvas = self.window.atlas_canvas
                self.assertTrue(canvas.isVisibleTo(self.window))
                self.assertLessEqual(canvas.mapTo(stage, QPoint(0, canvas.height())).y(), stage.height())
                self.assertTrue(self.window.crossing_ledger.header.isHidden())
                scroll.ensureWidgetVisible(self.page.advanced_edges_button, 0, 0)
                self.settle()
                button_rect = QRect(self.page.advanced_edges_button.mapTo(scroll.viewport(), QPoint()),
                                    self.page.advanced_edges_button.size())
                self.assertTrue(scroll.viewport().rect().contains(button_rect))
                self.assertLessEqual(stage.width(), self.window.width())
                self.assertLessEqual(stage.mapTo(self.window, QPoint()).x() + stage.width(),
                                     self.window.width())
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                for value in (self.window.resistance_readout, self.window.shake_sensitivity):
                    self.assertLessEqual(value.sizeHint().height(), 40)
                    self.assertLessEqual(value.font().pointSizeF(), self.window.font().pointSizeF() + 2)
                self.window.crossing_extra_button.click()
                self.settle()
                back_rect = QRect(self.page.back_button.mapTo(scroll.viewport(), QPoint()),
                                  self.page.back_button.size())
                self.assertTrue(scroll.viewport().rect().contains(back_rect))
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                self.page.back_button.click()
                self.settle()
                self.page.advanced_edges_button.click()
                self.settle()
                self.assertTrue(self.page.advanced_back_button.isVisible())
                self.assertTrue(self.window.crossing_zone_editor.isHidden())
                self.assertGreaterEqual(scroll.viewport().height(), 100)
                self.page.advanced_back_button.click()
                self.settle()

    def test_queued_navigation_is_discarded_when_the_window_is_destroyed(self):
        self.page.select("crossing-profile")
        with mock.patch("sys.excepthook") as errors:
            self.fixture.doCleanups()
            self.fixture.app.processEvents()
        errors.assert_not_called()

    def test_crossing_controls_cannot_create_another_top_level_window(self):
        for _item, capability in self.page._records:
            with self.subTest(capability=capability.key):
                self.assertTrue(self.window._zoom_content.isAncestorOf(capability.controls))
                self.assertFalse(capability.controls.isWindow())

    def test_linux_guidance_only_appears_where_it_applies(self):
        self.page.show_extras(True)
        for applies in (False, True, False):
            with mock.patch("kvm_bridge_win.linux_guidance_applies", return_value=applies):
                self.window._reflect_ways()
            self.settle()
            self.assertEqual(self.page.sections["linux-guidance"][0].isVisible(), applies)

    def test_open_controls_keep_their_natural_height(self):
        self.window._apply_appearance('light')
        for width, height in ((900, 640), (640, 600), (900, 640)):
            self.window.resize(width, height)
            for extras in (False, True):
                self.page.show_extras(extras)
                self.settle()
                bar = self.window.crossing_deck_scroll.verticalScrollBar()
                bar.setValue(bar.maximum())
                self.settle()
                self.window.grab()
                if extras:
                    continue
                for name in ('profile_ledger_module', 'resistance_module',
                             'way_home_module', 'shortcut_module'):
                    control = getattr(self.window, name)
                    preferred = max(control.heightForWidth(control.width()), control.sizeHint().height())
                    with self.subTest(width=width, control=name):
                        self.assertLessEqual(control.height(), preferred * 1.25 + 32)
