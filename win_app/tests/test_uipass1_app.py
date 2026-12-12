"""App properties stay compact without activating a window or starting a listener."""

import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QBoxLayout, QComboBox, QLabel

import app_config
import widgets
from core import ui_zoom
from core.row_descriptions import STATE_PILL_SIZE
from win_app.tests import test_settings_ledger as fixture


class AppPropertiesTests(unittest.TestCase):
    activate_offscreen_window = False
    setUpClass = classmethod(fixture.SettingsLedgerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(fixture.SettingsLedgerJourneys.tearDownClass.__func__)
    tearDown = fixture.SettingsLedgerJourneys.tearDown
    settle = fixture.SettingsLedgerJourneys.settle

    def setUp(self):
        self.enterContext(mock.patch.object(fixture.responder_harness, 'free_port', return_value=24820))
        fixture.SettingsLedgerJourneys.setUp(self)
        self.window._select_page('app')

    def test_three_groups_with_label_and_help_left_and_compact_values_on_one_edge(self):
        window = self.window
        page = window._page_ledgers['app']
        if not hasattr(page, 'register'):
            self.assert_grouped_property_rows(page)
            return
        self.assertEqual(len(page._group_roots), 3)
        self.assertTrue(window.app_setting_rows)
        for appearance in ('light', 'dark'):
            window._apply_appearance(appearance)
            for width in (640, 720, 900, 1440):
                window.resize(width, 900)
                self.settle()
                edges = []
                for title, row in window.app_setting_rows.items():
                    with self.subTest(appearance=appearance, width=width, title=title):
                        self.assertTrue(row.isVisibleTo(page))
                        self.assertEqual(row.heading.text(), title)
                        self.assertTrue(row.heading.wordWrap())
                        self.assertGreaterEqual(row.heading.height(), row.heading.heightForWidth(row.heading.width()))
                        control = row.control
                        self.assertEqual(control.accessibleName(), title)
                        reading = QRect(row.reading.mapTo(row, QPoint()), row.reading.size())
                        well = QRect(row.holder.mapTo(row, QPoint()), row.holder.size())
                        self.assertIsInstance(row.holder, widgets.SettingValuePill)
                        self.assertEqual(row.holder.property("vernier"), "plain")
                        if row.holder.summary is not None:
                            self.assertEqual((well.width(), well.height()), STATE_PILL_SIZE)
                            self.assertTrue(row.holder.details.isAncestorOf(control))
                        else:
                            self.assertTrue(row.holder.isAncestorOf(control))
                        inline = row.line.direction() == QBoxLayout.Direction.LeftToRight
                        if inline:
                            self.assertLessEqual(reading.right() + 15, well.left())
                        else:
                            self.assertLessEqual(reading.bottom() + 15, well.top())
                        self.assertFalse(reading.intersects(well))
                        origin = control.mapTo(row, QPoint())
                        self.assertGreaterEqual(origin.x(), 0)
                        self.assertGreaterEqual(origin.y(), 0)
                        self.assertLessEqual(origin.x() + control.width(), row.width())
                        self.assertLessEqual(origin.y() + control.height(), row.height())
                        self.assertLessEqual(control.height(), 34)
                        self.assertLessEqual(row.height(), 140)
                        self.assertLessEqual(control.width(), 244)
                        self.assertGreater(row.help.width(), 0)
                        self.assertEqual(row.help.isVisibleTo(page), bool(row.help.text()))
                        anchor = QPoint(row.holder.width() if inline else 0, 0)
                        edges.append(row.holder.mapTo(page, anchor).x())
                self.assertEqual(len(edges), len(window.app_setting_rows))
                self.assertLessEqual(max(edges) - min(edges), 1)
                for item, capability in page._records:
                    self.assertLessEqual(page.register.visualItemRect(item).height(), capability.controls.height() + 1)
                last = page._records[-1][0]
                self.assertLessEqual(page.register.visualItemRect(last).bottom(), page.register.height())

    def assert_grouped_property_rows(self, page):
        # Grouped App (9b8133da6) moves each property into an OptionRow under three SectionPanels;
        # the value sits bare in the row's header instead of a SettingValuePill, and the
        # capability register is gone.
        window = self.window
        from grouped_settings import OptionRow, SectionPanel
        panels = list(dict.fromkeys(page.sections.values()))
        self.assertEqual([panel.title.text() for panel in panels],
                         ['This window', 'Keyboard shortcuts', 'Startup and window', 'Support'])
        self.assertTrue(all(isinstance(panel, SectionPanel) for panel in panels))
        self.assertTrue(window.app_setting_rows)
        for appearance in ('light', 'dark'):
            window._apply_appearance(appearance)
            for width in (640, 720, 900, 1440):
                window.resize(width, 900)
                self.settle()
                edges = []
                for title, row in window.app_setting_rows.items():
                    with self.subTest(appearance=appearance, width=width, title=title):
                        self.assertIsInstance(row, OptionRow)
                        self.assertTrue(any(panel.isAncestorOf(row) for panel in panels))
                        self.assertTrue(row.isVisibleTo(page))
                        self.assertEqual(row.heading.text(), title)
                        # OptionRow wraps its title only when the caption is wider than the row
                        # (OptionRow.reflow); a title on one line must show all of its words.
                        if not row.heading.wordWrap():
                            self.assertGreaterEqual(row.heading.width() + 1,
                                                    row.heading.fontMetrics().horizontalAdvance(title))
                        self.assertGreaterEqual(row.heading.height(), row.heading.heightForWidth(row.heading.width()))
                        control = row.control
                        self.assertEqual(control.accessibleName(), title)
                        to_row = row.header.mapTo(row, QPoint())
                        reading = row.reading.geometry().translated(to_row)
        # The control sits bare at the row's
                        # edge at its own size, not in the 264 x 48 pill, which was its ceiling.
                        self.assertIs(control.parentWidget(), row.header)
                        well = QRect(control.mapTo(row, QPoint()), control.size())
                        inline = row.line.direction() == QBoxLayout.Direction.LeftToRight
                        if inline:
                            self.assertLessEqual(reading.right() + row.line.spacing(), well.left())
                        else:
                            self.assertLessEqual(reading.bottom() + row.line.spacing(), well.top())
                        self.assertFalse(reading.intersects(well))
                        origin = control.mapTo(row, QPoint())
                        self.assertGreaterEqual(origin.x(), 0)
                        self.assertGreaterEqual(origin.y(), 0)
                        self.assertLessEqual(origin.x() + control.width(), row.width())
                        self.assertLessEqual(origin.y() + control.height(), row.height())
                        inside = control.mapTo(row.header, QPoint())
                        self.assertGreaterEqual(inside.x(), 0)
                        self.assertGreaterEqual(inside.y(), 0)
                        self.assertLessEqual(inside.x() + control.width(), row.header.width())
                        self.assertLessEqual(inside.y() + control.height(), row.header.height())
                        self.assertLessEqual(control.height(), STATE_PILL_SIZE[1] - 8)
                        self.assertLessEqual(row.height(), 140)
                        # Menus and read-only values keep the pill's inner room as their ceiling;
                        # switches and choices keep their natural width (6e0d668ef).
                        if isinstance(control, (QComboBox, QLabel)):
                            self.assertLessEqual(control.width(), row._control_room)
                        self.assertLessEqual(control.width(), STATE_PILL_SIZE[0])
                        self.assertGreater(row.help.width(), 0)
                        self.assertEqual(row.help.isVisibleTo(page), bool(row.help.text()))
                        edges.append(control.mapTo(page, QPoint(control.width(), 0)).x())
                self.assertEqual(len(edges), len(window.app_setting_rows))
                self.assertLessEqual(max(edges) - min(edges), 1)

    def test_window_size_is_one_popup_and_selection_changes_and_persists_zoom(self):
        window = self.window
        choice = window.window_size_choice
        self.assertIsInstance(choice, QComboBox)
        self.assertEqual([choice.itemData(index) for index in range(choice.count())], list(ui_zoom.LEVELS))
        self.assertLessEqual(choice.width(), 120)
        for zoom in (.75, 1.25, 3.0, 1.0):
            choice.setCurrentIndex(choice.findData(zoom))
            self.settle()
            self.assertEqual(window._ui_zoom, zoom)
            self.assertEqual(window._zoom_view.zoom, zoom)
            self.assertEqual(app_config.load_settings(self.path)[ui_zoom.SETTING], zoom)

    def test_language_relaunch_and_update_status_remain_owned_by_their_rows(self):
        window = self.window
        page = window._page_ledgers['app']
        window.language_choice.setCurrentIndex(1)
        self.settle()
        self.assertTrue(window.language_note.isVisibleTo(page))
        self.assertTrue(window.language_relaunch.isVisibleTo(page))
        self.assertEqual(app_config.load_config(self.path).language, window.language_choice.currentData())
        window.update_status.setText('Synthetic update status')
        self.assertTrue(window.update_status.isVisibleTo(page))

    def test_empty_update_status_does_not_leave_a_gap_before_support(self):
        window = self.window
        page = window._page_ledgers['app']
        window._on_update(None)
        self.settle()
        self.assertFalse(window.update_status.isVisibleTo(page))
        updates = window.app_setting_rows['Updates']
        support = window.app_setting_rows['Support']
        gap = support.mapTo(page, QPoint(0, 0)).y() - updates.mapTo(page, QPoint(0, updates.height())).y()
        self.assertLessEqual(gap, 4)
        window._on_update_check('checking', None)
        self.settle()
        self.assertTrue(window.update_status.isVisibleTo(page))
        self.assertGreater(window.update_status.height(), 0)
        window._on_update(None)
        self.settle()
        self.assertFalse(window.update_status.isVisibleTo(page))

    def test_search_keys_and_group_filtering_preserve_the_actual_properties(self):
        page = self.window._page_ledgers['app']
        entries = self.window.settings_filter.entries()
        from core.shortcut_customiser import entries as shortcut_entries
        application_keys = {'shortcut:' + entry.key
                            for entry in shortcut_entries(self.window.app_shortcuts.snapshot(), 'windows')
                            if entry.key.startswith('application:')}
        self.assertTrue(application_keys)
        self.assertEqual({entry.key for entry in entries if entry.page == 'app'
                          and not entry.key.startswith(('label:', 'section:'))},
                         {'appearance', 'window-size', 'language', 'startup', 'tray', 'updates', 'support',
                          'keyboard-shortcuts'} | application_keys)
        self.assertIn('section:keyboard-shortcuts', {entry.key for entry in entries if entry.page == 'app'})
        if not hasattr(page, 'set_visible_keys'):
            # Grouped App has no group filter (9b8133da6); search opens the property on the full
            # page instead, which must leave every other property where it was.
            language = next(entry for entry in entries if entry.page == 'app' and entry.key == 'language')
            self.window.settings_filter.open_result(language)
            self.settle()
            self.assertEqual(self.window._page, 'app')
            self.assertEqual(page._active_capability.key, 'language')
            self.assertTrue(page._search_targets['language'].isAncestorOf(self.window.language_choice))
            self.assertTrue(self.window.language_choice.isVisibleTo(page))
            self.assertTrue(all(panel.isVisibleTo(page) for panel, _capability in page._records))
            self.assertTrue(all(row.isVisibleTo(page) for row in self.window.app_setting_rows.values()))
            return
        page.set_visible_keys({'language'})
        self.settle()
        self.assertEqual(sum(not root.isHidden() for root, _records in page._group_roots), 1)
        self.assertTrue(self.window.language_choice.isVisibleTo(page))
        page.set_visible_keys(None)
        self.settle()
        self.assertTrue(all(not item.isHidden() for item, _capability in page._records))
