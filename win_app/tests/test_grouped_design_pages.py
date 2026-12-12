"""Grouped Design journeys use synthetic settings and offscreen native events."""

import unittest

from core.row_descriptions import SETTINGS_ROW_HEIGHT
import sys
from unittest import mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QLabel, QScrollArea

import test_qtport_pages as fixture
import grouped_settings as grouped
import app_config
import tokens


class GroupedDesign(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def enter_design(self):
        QTest.mouseClick(self.window.sidebar._buttons['design'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        return self.window._page_ledgers['design']

    def reveal(self, control):
        scroll = next(view for view in self.window.stack.currentWidget().findChildren(QScrollArea)
                      if hasattr(view, 'column_fit'))
        scroll.ensureWidgetVisible(control)
        fixture.settle(self.app)
        origin = control.mapTo(scroll.viewport(), QPoint())
        self.assertTrue(scroll.viewport().rect().intersects(control.rect().translated(origin)))
        self.assertTrue(control.isVisible())
        return scroll

    def test_grouped_column_and_retained_control_geometry(self):
        page = self.enter_design()
        self.assertTrue(hasattr(page, 'sections'), 'Design still uses the legacy register')
        self.assertFalse(page.findChildren(QScrollArea))
        self.assertEqual(set(page.sections), {
            'animation-styles', 'effect-pace', 'colour-palette', 'shuffle', 'saved-designs',
            'on-screen-rate', 'shortcut-arrival', 'follow-design', 'appearance'})
        self.assertEqual({capability.key for _section, capability in page._records},
                         {*page.sections, 'frame-rate'})
        scroll = next(view for view in self.window.stack.currentWidget().findChildren(QScrollArea)
                      if hasattr(view, 'column_fit'))
        column = scroll.column_fit.column
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (640, 900, 1800):
                self.window.resize(width, 900)
                fixture.settle(self.app)
                self.assertLessEqual(column.width(), tokens.PAGE_CONTENT_MAX)
                self.assertAlmostEqual(column.width(), min(tokens.PAGE_CONTENT_MAX, scroll.viewport().width() - 56), delta=1)
                search = self.window.settings_filter.holders[0]
                self.assertAlmostEqual(search.width(), column.width(), delta=1)
                for section in (page.preview, page.sharing, page.sections['appearance']):
                    self.assertEqual(section.title.font().pixelSize(), 15)
                    self.assertEqual(section.title.mapTo(section, QPoint()).x(), 0)
                    for row in section.rows:
                        if isinstance(row, grouped.OptionRow) and not row.isHidden():
                            minimum = (SETTINGS_ROW_HEIGHT if row.content_only is None
                                       else row.minimumSizeHint().height())
                            self.assertGreaterEqual(row.height(), minimum)
                            if row.title.text():
                                self.assertAlmostEqual(row.title.mapTo(row, QPoint()).x(), 16, delta=1)
                self.assertTrue(page.sections['animation-styles'].isAncestorOf(self.window.glow_style_choice.view))
                self.assertTrue(page.sections['effect-pace'].isAncestorOf(self.window.length_choice.view))
                self.assertTrue(page.sections['colour-palette'].isAncestorOf(self.window.glow_colour_choice.view))
                self.assertTrue(page.sections['appearance'].isAncestorOf(self.window.design_appearance_link))
                self.assertFalse(self.window.design_appearance_choice.view.isVisibleTo(page))
        self.reveal(self.window.design_appearance_link)
        QTest.mouseClick(self.window.design_appearance_link, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(self.window._page, 'app')
        self.assertTrue(self.window.appearance_choice.view.isVisibleTo(self.window))
        expected = ("System follows your Linux desktop's light or dark setting." if sys.platform.startswith('linux')
                    else "System follows Windows' light or dark setting.")
        self.assertIn(expected, [label.text() for label in self.window._page_ledgers['app'].findChildren(QLabel)])

    def test_moment_switch_return_and_delayed_refresh_keep_controls_and_values(self):
        page = self.enter_design()
        original = self.window.config_path.read_bytes()
        retained = self.window.design_follow_choice
        moment = self.window.design_moment_choice._buttons
        stage = self.window.design_preview_stage
        crossing = self.window.glow_style_choice.view
        shortcut = self.window.switch_style_choice.view
        self.reveal(moment['switch'])
        for _ in range(2):
            QTest.mouseClick(moment['switch'], Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertTrue(shortcut.isVisibleTo(stage))
            self.assertFalse(crossing.isVisibleTo(stage))
            QTest.mouseClick(moment['crossing'], Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertTrue(crossing.isVisibleTo(stage))
            self.assertFalse(shortcut.isVisibleTo(stage))
        self.assertEqual(self.window.config_path.read_bytes(), original)
        self.assertTrue(retained.isVisibleTo(stage))
        self.reveal(retained)
        QTest.qWait(1000)
        self.window._reflect_look()
        fixture.settle(self.app)
        self.assertTrue(retained.isVisibleTo(stage))
        QTest.mouseClick(self.window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        self.assertIs(self.enter_design(), page)
        self.assertIs(self.window.design_follow_choice, retained)
        self.assertTrue(retained.isVisibleTo(stage))
        shuffle = self.window.shuffle_styles_toggle
        self.reveal(shuffle)
        before = shuffle.isChecked()
        QTest.mouseClick(shuffle, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(shuffle.isChecked(), not before)
        QTest.qWait(1000)
        self.window._reflect_look()
        fixture.settle(self.app)
        self.assertEqual(shuffle.isChecked(), not before)
        QTest.mouseClick(self.window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        self.enter_design()
        self.assertEqual(shuffle.isChecked(), not before)
        saved = app_config.load_config(self.window.config_path, unpaired_ok=True)
        self.assertEqual(saved.surprise_style, not before)

    def test_match_design_with_words_appear_once_in_the_section(self):
        page = self.enter_design()
        section = page.sections['follow-design']
        for size in ((640, 540), (1227, 800)):
            self.window.resize(*size)
            fixture.settle(self.app)
            labels = [label.text() for label in section.findChildren(QLabel) + section.findChildren(QAbstractButton)
                      if label.isVisibleTo(section)]
            self.assertEqual(labels.count('Match design with'), 1, (size, labels))
            self.assertEqual(self.window.design_follow_choice.accessibleName(), 'Match design with')

    def test_child_geometry_and_master_disabled_state(self):
        page = self.enter_design()
        child = page.sections['shortcut-arrival']
        master = page.sections['on-screen-rate']
        self.assertIs(child.control, self.window.landing_toggle)
        self.assertIs(master.control, self.window.glow_toggle)
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (640, 900, 1800):
                with self.subTest(appearance=appearance, width=width):
                    self.window.resize(width, 900)
                    fixture.settle(self.app)
                    self.assertGreaterEqual(child.height(), child.minimumHeight())
                    self.assertEqual(child.title.mapTo(page.activation, QPoint()).x(),
                                     master.title.mapTo(page.activation, QPoint()).x())
                    self.assertTrue(child.header.rect().contains(child.control.geometry()))
        toggle = self.window.glow_toggle
        self.reveal(toggle)
        if toggle.isChecked():
            QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertFalse(self.window.landing_toggle.isEnabled())
        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertTrue(self.window.landing_toggle.isEnabled())

    def test_follow_refresh_hides_and_restores_note_through_live_callback(self):
        page = self.enter_design()
        self.assertTrue(hasattr(page, 'sections'), 'Design still uses the legacy register')
        note = self.window.design_follow_note
        self.assertTrue(page.sections['follow-design'].isAncestorOf(note))
        peer = self.window._peer_entries[0]['id']
        self.enterContext(mock.patch.object(self.window, '_design_peer_caps', return_value={peer: {'design_sync'}}))
        self.window._config.same_on_both = False
        self.window._config.design_follow_peer = peer
        self.window._refresh_design_follow()
        fixture.settle(self.app)
        self.assertEqual(note.text(), '')
        self.assertTrue(note.isHidden())
        QTest.qWait(1000)
        self.window._config.design_follow_peer = ''
        self.window._refresh_design_follow()
        fixture.settle(self.app)
        self.assertTrue(note.text())
        self.assertFalse(note.isHidden())

    def test_search_uses_current_section_roots(self):
        page = self.enter_design()
        self.assertTrue(hasattr(page, 'sections'), 'Design still uses the legacy register')
        for section, capability in page._records:
            self.assertIs(capability.controls, section)
        entry = next(entry for entry in self.window.settings_filter.entries()
                     if entry.page == 'design' and entry.key == 'follow-design')
        self.window.settings_filter.open_result(entry)
        fixture.settle(self.app)
        self.assertEqual(self.window._page, 'design')
        self.assertTrue(self.window.design_follow_choice.isVisibleTo(page))

    def test_follow_note_is_visible_next_to_its_control(self):
        page = self.enter_design()
        section = page.sections['follow-design']
        self.assertTrue(section.isAncestorOf(self.window.design_follow_choice))
        self.assertTrue(section.isAncestorOf(self.window.design_follow_note))
        self.assertTrue(self.window.design_follow_note.isVisibleTo(section))
        if not self.window._peer_entries:
            self.assertFalse(self.window.design_follow_choice.isEnabled())

    def test_gallery_stays_mounted_after_favourites_and_legacy_refresh(self):
        page = self.enter_design()
        library = self.window.glow_style_choice
        retained = (library.view, library.content, library.family_area)
        section = page.sections['animation-styles']
        legacy = page.legacy_ledger
        self.assertEqual(legacy._records, [])
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (640, 900, 1300):
                with self.subTest(appearance=appearance, width=width):
                    self.window.resize(width, 900)
                    library._set_category('All')
                    fixture.settle(self.app)
                    library._family_buttons['Instrument'].click()
                    if not library._family_cards['Membrane'][1].isChecked():
                        library._family_cards['Membrane'][1].click()
                    library._set_category('Favourites')
                    legacy.refresh_states()
                    self.window._reflect_look()
                    fixture.settle(self.app)
                    self.assertEqual((library.view, library.content, library.family_area), retained)
                    for widget in retained:
                        self.assertTrue(section.isAncestorOf(widget))
                        self.assertTrue(widget.isVisibleTo(page.scroll.widget()))
                        self.assertFalse(legacy.isAncestorOf(widget))
                        self.assertGreater(widget.width(), 0)
                        self.assertGreater(widget.height(), 0)
                    self.assertTrue(library._family_cards['Membrane'][0].isVisibleTo(section))
                    self.reveal(library._family_buttons['Membrane'])
                    for mounted, capability in page._records:
                        self.assertIs(capability.controls, mounted)


if __name__ == '__main__':
    unittest.main()
