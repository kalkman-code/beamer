"""Grouped Crossing owns retained controls across native event journeys."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tokens
from PySide6.QtCore import Qt, QPoint, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QScrollArea

import test_qtport_pages as fixture
import grouped_settings
from core import profiles
import app_config
import feature_ledger
import platform_parts


class GroupedCrossing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.QtPortPages.setUpClass.__func__(cls)

    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_unavailable_shortcut_switch_keeps_its_grouped_row_hidden(self):
        self.window._select_page('crossing')
        fixture.settle(self.app)
        row = next(row for row in self.window.crossing_page.module_rows
                   if row.control is self.window.home_shortcut_switch)
        self.assertEqual(self.window.home_shortcut_switch.isHidden(), not platform_parts.WAYLAND)
        self.assertEqual(row.isHidden(), not platform_parts.WAYLAND)

    def enable_shared_ways(self):
        window = self.window
        if window.same_ways_switch.isChecked():
            return
        window.crossing_deck_scroll.ensureWidgetVisible(window.same_ways_switch)
        fixture.settle(self.app)
        self.assertTrue(window.same_ways_switch.isVisibleTo(window.crossing_page))
        QTest.mouseClick(window.same_ways_switch, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertTrue(window.same_ways_switch.isChecked())

    def test_grouped_document_and_real_disclosure_events(self):
        window = self.window
        window._select_page('crossing')
        fixture.settle(self.app)
        page = window.crossing_page
        scroll = window.stack.currentWidget()
        self.assertIsInstance(scroll, QScrollArea)
        self.assertFalse(page.findChildren(QScrollArea))
        own_screens = next(row for row in page.sections["ways"][0].rows if getattr(row, "control", None) is window.own_screens_drag_bypass_switch)
        for note in (window.own_screens_drag_bypass_note,):
            self.assertIn(note, own_screens.notes)
            self.assertTrue(own_screens.isAncestorOf(note))
        self.assertEqual([page.sections[key][1].text() for key in ('map', 'ways', 'mode', 'back', 'shortcut', 'guard')],
            ['Map', "This PC's edges", 'How you cross', 'Getting back', 'Switch with a shortcut', 'Protection'])
        saved = window.config_path.read_bytes()
        disclosure = page.other_disclosure
        for width in (640, 900, 1800):
            window.resize(width, 860)
            fixture.settle(self.app)
            self.assertAlmostEqual(page.width(), min(tokens.CROSSING_CONTENT_MAX, scroll.viewport().width() - 56), delta=1)
            self.assertAlmostEqual(window.crossing_title_row.mapTo(scroll.widget(), QPoint()).x(),
                                   page.mapTo(scroll.widget(), QPoint()).x(), delta=1)
            preceding = None
            for section in (page.sections[key][0] for key in ('map', 'ways', 'mode', 'back', 'shortcut', 'guard')):
                if not section.isVisibleTo(page):
                    continue
                self.assertEqual(section.x(), 0)
                self.assertEqual(section.width(), page.width())
                if preceding is not None:
                    self.assertEqual(section.y() - (preceding.y() + preceding.height()),
                                     round(tokens.GROUPED['section_gap']))
                preceding = section
            for section, heading, _, _ in page.sections.values():
                self.assertEqual(heading.font().pixelSize(), 15)
                self.assertAlmostEqual(heading.mapTo(section, QPoint()).x(), 0, delta=1)
                for row in section.findChildren(grouped_settings.OptionRow):
                    if row.property('grouped') == 'card' and row.title.text() and row.isVisibleTo(page):
                        self.assertAlmostEqual(row.title.mapTo(row, QPoint()).x(), 16, delta=1)
            for module in page.legacy_hosts:
                self.assertEqual(getattr(module, 'body', module.layout()).contentsMargins().left(), 0)
                for row in page.module_rows:
                    if row.parentWidget() is module and row.title.text() and row.isVisibleTo(page):
                        self.assertAlmostEqual(row.title.mapTo(module, QPoint()).x(), 16, delta=1)
            for well in (page.shake_well, page.shortcut_well):
                for row in well.rows:
                    if row.property('grouped') == 'child' and row.title.text():
                        self.assertGreaterEqual(row.height(), 48)
                        self.assertAlmostEqual(row.title.mapTo(well, QPoint()).x(), 40, delta=1)
            page.show_advanced_edges(True)
            fixture.settle(self.app)
            scroll.ensureWidgetVisible(disclosure)
            fixture.settle(self.app)
            QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertTrue(disclosure.is_open)
            self.assertTrue(window.crossing_ledger.isVisibleTo(page))
            QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertFalse(disclosure.is_open)
            self.assertFalse(window.crossing_ledger.isVisibleTo(page))
        for _ in range(200):
            QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertFalse(disclosure.is_open)
        page.show_advanced_edges(False)
        fixture.settle(self.app)
        self.assertEqual(window.config_path.read_bytes(), saved)
        for width, height in ((1400, 1200), (820, 700), (640, 600), (640, 420), (1400, 1200)):
            window.resize(width, height)
            fixture.settle(self.app)
            self.assertGreaterEqual(scroll.viewport().height(), 100)
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
            self.assertTrue(window.atlas_canvas.isVisibleTo(page))
            self.assertGreaterEqual(window.atlas_canvas.height(), 150)
            scroll.ensureWidgetVisible(page.advanced_edges_button)
            fixture.settle(self.app)
            QTest.mouseClick(page.advanced_edges_button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertTrue(page.advanced_edges.isVisibleTo(page))
            self.assertTrue(window.crossing_zone_editor.isHidden())
            QTest.mouseClick(page.advanced_back_button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
        if not window.shortcut_tile.isChecked():
            QTest.mouseClick(window.shortcut_tile, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
        self.assertGreaterEqual(len(page.disclosures), 4)
        for row in page.disclosures:
            in_advanced = page.advanced_edges.isAncestorOf(row)
            page.show_advanced_edges(in_advanced)
            fixture.settle(self.app)
            scroll.ensureWidgetVisible(row.button)
            fixture.settle(self.app)
            self.assertTrue(row.button.isVisibleTo(page), row.title.text())
            self.assertTrue(row.button.isEnabled(), row.title.text())
            self.assertGreater(row.button.width(), 0, row.title.text())
            self.assertGreater(row.button.height(), 0, row.title.text())
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertTrue(row.is_open, row.title.text())
            self.assertTrue(row.well.isVisibleTo(page), row.title.text())
            QTest.qWait(1050)
            window._reflect_ways()
            fixture.settle(self.app)
            self.assertTrue(row.is_open, row.title.text())
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertFalse(row.is_open, row.title.text())
        page.show_advanced_edges(False)
        fixture.settle(self.app)

    def test_delayed_refresh_and_page_return_keep_controls_and_values(self):
        window = self.window
        window._select_page('crossing')
        fixture.settle(self.app)
        page = window.crossing_page
        held = (window.shake_home_switch, window.trigger_recorder,
                window.home_chord_recorder, window.crossing_ledger)
        window.crossing_deck_scroll.ensureWidgetVisible(window.shake_home_switch)
        fixture.settle(self.app)
        before = window.shake_home_switch.isChecked()
        QTest.mouseClick(window.shake_home_switch, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(window.shake_home_switch.isChecked(), not before)
        self.assertEqual(page.shake_well.isEnabled(), not before)
        page.show_advanced_edges(True)
        fixture.settle(self.app)
        QTest.mouseClick(page.other_disclosure.button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertTrue(page.other_disclosure.is_open)
        QTimer.singleShot(0, window, window._reflect_ways)
        QTest.qWait(1050)
        fixture.settle(self.app)
        self.assertTrue(page.other_disclosure.is_open)
        self.assertTrue(window.crossing_ledger.isVisibleTo(page))
        page.show_advanced_edges(False)
        fixture.settle(self.app)
        self.assertEqual(page.shake_well.isEnabled(), window.shake_home_switch.isChecked())
        window.crossing_deck_scroll.ensureWidgetVisible(window.home_chord_recorder)
        fixture.settle(self.app)
        QTest.mouseClick(window.home_chord_recorder, Qt.MouseButton.LeftButton)
        self.assertTrue(window.home_chord_recorder.armed)
        QTest.keyClick(window.home_chord_recorder, Qt.Key.Key_Escape)
        self.assertFalse(window.home_chord_recorder.armed)
        QTest.mouseClick(window.home_chord_recorder, Qt.MouseButton.LeftButton)
        self.assertTrue(window.home_chord_recorder.armed)
        QTest.mouseClick(window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(window._page, 'app')
        QTest.mouseClick(window.sidebar._buttons['crossing'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertFalse(page.other_disclosure.is_open)
        self.assertFalse(window.home_chord_recorder.armed)
        self.assertEqual(window.shake_home_switch.isChecked(), not before)
        self.assertEqual(held, (window.shake_home_switch, window.trigger_recorder,
                               window.home_chord_recorder, window.crossing_ledger))
        self.assertTrue(all(page.isAncestorOf(control) for control in held))
        self.assertTrue(window.shake_home_switch.isVisibleTo(page))
        self.enable_shared_ways()
        window.crossing_deck_scroll.ensureWidgetVisible(window.crossing_mode_buttons['shortcut'])
        fixture.settle(self.app)
        self.assertTrue(window.crossing_mode_buttons['shortcut'].isVisibleTo(page))
        QTest.mouseClick(window.crossing_mode_buttons['shortcut'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertTrue(window.crossing_mode_buttons['shortcut'].isChecked())
        window._reflect_ways()
        QTest.mouseClick(window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(window._page, 'app')
        QTest.mouseClick(window.sidebar._buttons['crossing'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertTrue(window.crossing_mode_buttons['shortcut'].isChecked())
        self.assertEqual(profiles.runtime_mode(app_config.load_settings(window.config_path)), 'shortcut')
        self.assertTrue(page.sections['map'][0].isHidden())
        self.assertTrue(page.arrange_button.isHidden())
        self.assertFalse(window.crossing_zone_editor.isVisibleTo(page))

    def test_remote_and_solo_availability_reaches_extracted_rows(self):
        window = self.window
        window._select_page('crossing')
        fixture.settle(self.app)
        page = window.crossing_page
        self.enable_shared_ways()
        peer = app_config.load_settings(window.config_path)['peers'][0]['id']
        window._select_crossing_computer(peer)
        fixture.settle(self.app)
        self.assertTrue(window._profile_remote())
        self.assertFalse(window.resistance_strip.isVisibleTo(page))
        self.assertFalse(window.trigger_recorder.isVisibleTo(page))
        self.assertFalse(window.shortcut_tile.isVisibleTo(page))
        self.assertIn(window._profile_machine_name(window._profile_settings(), peer), page.sections['ways'][1].text())
        self.assertEqual(page.sections['ways'][2].text(), 'Shared desk')
        window._profile_viewed = None
        settings = app_config.load_settings(window.config_path)
        settings['peers'] = []
        app_config.write_settings(window.config_path, settings)
        window._read_crossing()
        window._reflect_ways()
        fixture.settle(self.app)
        self.assertFalse(window._profile_remote())
        self.assertFalse(window.shake_home_switch.isVisibleTo(page))
        self.assertFalse(window.home_pill_switch.isVisibleTo(page))
        self.assertFalse(window.trigger_recorder.isVisibleTo(page))
        for original, rows in page.extracted_rows.items():
            if not feature_ledger.is_available(original):
                self.assertTrue(all(row.isHidden() for row in rows))

    def test_jump_link_uses_canonical_recorder_and_back_restores_disclosure(self):
        window = self.window
        window._select_page('crossing')
        fixture.settle(self.app)
        page = window.crossing_page
        page.show_advanced_edges(True)
        fixture.settle(self.app)
        disclosure = page.other_disclosure
        scroll = window.crossing_deck_scroll
        scroll.ensureWidgetVisible(disclosure.button)
        QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        jump = next(row.jump for row in window.crossing_ledger.rows.values()
                        if row.jump.isVisibleTo(page) and row.jump.isEnabled())
        peer = next(row.peer for row in window.crossing_ledger.rows.values() if row.jump is jump)
        scroll.ensureWidgetVisible(jump)
        fixture.settle(self.app)
        QTest.mouseClick(jump, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        recorder = window.switching_shortcuts.rows['peer:' + peer]['recorder']
        self.assertFalse(recorder.armed)
        QTest.mouseClick(recorder, Qt.MouseButton.LeftButton)
        self.assertTrue(recorder.armed)
        QTest.keyClick(recorder, Qt.Key.Key_Escape)
        self.assertFalse(recorder.armed)
        active_before = self.app.activeWindow() is window
        focused_before = recorder.hasFocus()
        self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
        self.app.setActiveWindow(window)
        recorder.setFocus(Qt.FocusReason.OtherFocusReason)
        fixture.settle(self.app)
        self.assertTrue(window.isActiveWindow())
        self.assertTrue(recorder.hasFocus())
        print('GROUPED_CROSSING_SHORTCUT', dict(active_before=active_before, focused_before=focused_before,
            active_after=self.app.activeWindow() is window, focused_after=recorder.hasFocus()), flush=True)
        QTest.keyClick(recorder, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        fixture.settle(self.app)
        self.assertTrue(disclosure.is_open)
        self.assertFalse(recorder.armed)
        scroll.ensureWidgetVisible(disclosure.button)
        QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertFalse(disclosure.is_open)

    def test_search_capability_roots_belong_to_grouped_sections(self):
        page = self.window.crossing_page
        panels = {record[0] for record in page.sections.values()}
        self.assertTrue(all(root in panels and capability.controls is root
                            for root, capability in page._records))
        entries = self.window.settings_filter.entries()
        entry = next(entry for entry in entries if entry.page == 'crossing' and entry.key == 'crossing:back')
        self.window.settings_filter.open_result(entry)
        fixture.settle(self.app)
        self.assertEqual(self.window._page, 'crossing')
        self.assertTrue(self.window.resistance_strip.isVisibleTo(page))

    def test_shortcut_only_explains_hidden_map_and_returns_to_edges(self):
        window = self.window
        window._select_page('crossing')
        fixture.settle(self.app)
        page = window.crossing_page
        self.assertTrue(page.sections['map'][0].isVisibleTo(page))
        self.assertFalse(page.shortcut_map_hidden_view.isVisibleTo(page))
        self.assertFalse(page.shortcut_map_hidden_row.isVisibleTo(page))

        self.enable_shared_ways()
        window.crossing_deck_scroll.ensureWidgetVisible(window.crossing_mode_buttons['shortcut'])
        fixture.settle(self.app)
        QTest.mouseClick(window.crossing_mode_buttons['shortcut'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)

        self.assertTrue(page.sections['map'][0].isHidden())
        self.assertTrue(page.shortcut_map_hidden_row.isVisibleTo(page))
        self.assertTrue(page.shortcut_map_hidden_view.isVisibleTo(page))
        labels = [label.text() for label in page.shortcut_map_hidden_view.findChildren(QLabel)]
        buttons = page.shortcut_map_hidden_view.findChildren(QPushButton)
        self.assertIn('The screen map is hidden because Shortcut only is on.', labels)
        self.assertEqual([btn.text() for btn in buttons], ['Use edges and shortcut'])

        # No visible shortcut line on Crossing ends in a stray middle-dot separator.
        for label in page.findChildren(QLabel):
            if label.isVisibleTo(page) and 'shortcut' in label.text().casefold():
                self.assertFalse(label.text().rstrip().endswith('·'), repr(label.text()))
        self.assertFalse(window.profile_shortcut.text().rstrip().endswith('·'))

        window.crossing_deck_scroll.ensureWidgetVisible(buttons[0])
        fixture.settle(self.app)
        QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)

        self.assertEqual(profiles.runtime_mode(app_config.load_settings(window.config_path)), 'edges')
        self.assertTrue(window.crossing_mode_buttons['edges'].isChecked())
        self.assertTrue(page.sections['map'][0].isVisibleTo(page))
        self.assertFalse(page.shortcut_map_hidden_view.isVisibleTo(page))
        self.assertFalse(page.shortcut_map_hidden_row.isVisibleTo(page))
