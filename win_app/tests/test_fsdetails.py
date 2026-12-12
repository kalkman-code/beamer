"""Grouped help disclosures and short descriptions, with synthetic offscreen controls."""

import unittest
import json
import os
from unittest.mock import patch
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton
import feature_details
import feature_ledger
import platform_parts
import grouped_settings
import theme
import widgets


class DetailsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_grouped_disclosure_keeps_controls_after_200_clicks_and_refresh(self):
        view, body = feature_details.details("Options")
        first, second = QPushButton("First"), QPushButton("Second")
        body.addWidget(first)
        body.addWidget(second)
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        view.resize(400, 300)
        view.show()
        self.addCleanup(view.deleteLater)
        self.settle()
        self.assertIsInstance(view.grouped_row, grouped_settings.DisclosureRow)
        for _ in range(200):
            QTest.mouseClick(view.toggle, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertTrue(view.content.isHidden())
        QTest.mouseClick(view.toggle, Qt.MouseButton.LeftButton)
        view.reconcile()
        self.settle()
        self.assertTrue(first.isVisibleTo(view))
        self.assertTrue(second.isVisibleTo(view))
        view.toggle.setChecked(False)
        self.assertTrue(view.content.isHidden())

    def test_short_notes_stay_beside_the_option_and_long_notes_use_grouped_rows(self):
        module = widgets.Module("Protection")
        short = widgets.label("This screen decides for every pointer on it. Full-screen apps hold pointer crossings; shortcuts and jump keys still work.", "note", wrap=True)
        long = widgets.label("Create another desktop first. " * 20, "note", wrap=True)
        module.body.addWidget(short)
        module.body.addWidget(long)
        feature_details.fold_notes(module)
        self.addCleanup(module.deleteLater)
        self.settle()
        self.assertGreaterEqual(module.body.indexOf(short), 0)
        folds = module.findChildren(feature_details._Details)
        self.assertEqual(len(folds), 1)
        self.assertIsInstance(folds[0].grouped_row, grouped_settings.DisclosureRow)


class PageDetailsTests(unittest.TestCase):
    from test_settings_ledger import SettingsLedgerJourneys as Fixture
    setUpClass = classmethod(Fixture.setUpClass.__func__)
    tearDownClass = classmethod(Fixture.tearDownClass.__func__)
    def setUp(self):
        from core import feature_flags
        self.enterContext(patch.object(feature_flags, 'MODIFIER_CROSSING_ENABLED', True))
        self.Fixture.setUp(self)
    tearDown = Fixture.tearDown
    settle = Fixture.settle

    def test_full_screen_description_survives_search_switch_refresh_and_page_return(self):
        window = self.window
        if platform_parts.WAYLAND:
            # Wayland does not let Beamer see or hold a full-screen app, so the app marks full-screen
            # hold unavailable and builds no modifier-crossing choice (kvm_bridge_win).
            self.assertFalse(feature_ledger.is_available(window.fullscreen_hold_module))
            self.assertIsNone(window.crossing_modifier_choice)
            return
        records = []
        for appearance in ("light", "dark"):
            window._apply_appearance(appearance)
            for width in (640, 900):
                window.resize(width, 700)
                window._select_page("overview")
                search = window.settings_filter
                search.set_query("pointer crossings")
                self.assertFalse(any(entry.page == "features" and "pointer crossings" in " ".join(entry.labels)
                                     for entry in search.matches))
                index = next(index for index, entry in enumerate(search.matches)
                             if entry.page == "crossing" and entry.key == "section:protection")
                search.list.setCurrentRow(index)
                QTest.keyClick(search.list, Qt.Key.Key_Return)
                QTest.qWait(300)
                self.settle()
                self.assertEqual(window._page, "crossing")
                common = window.features_page.fullscreen_row
                self.assertTrue(window.crossing_page.sections['guard'][0].isAncestorOf(common))
                self.assertTrue(window.crossing_page.isAncestorOf(window.hold_switch))
                self.assertTrue(window.crossing_page.isAncestorOf(window.crossing_modifier_choice.view))
                note = next(label for label in common.findChildren(QLabel)
                            if "When on, a full-screen app here stops pointer crossings" in label.text())
                self.assertTrue(note.isVisibleTo(window))
                self.assertLessEqual(note.font().pixelSize(), 12)
                self.assertGreaterEqual(note.mapTo(common, QPoint()).y(),
                                        window.hold_switch.mapTo(common, QPoint()).y() + window.hold_switch.height())
                ancestor = note.parentWidget()
                while ancestor is not None:
                    self.assertNotIsInstance(ancestor, feature_details._Details)
                    ancestor = ancestor.parentWidget()
                before = window.hold_switch.isChecked()
                QTest.mouseClick(window.hold_switch, Qt.MouseButton.LeftButton)
                self.assertNotEqual(window.hold_switch.isChecked(), before)
                QTest.mouseClick(window.hold_switch, Qt.MouseButton.LeftButton)
                window.crossing_page.refresh_states()
                window._select_page("app")
                window._select_page("crossing")
                self.settle()
                self.assertTrue(note.isVisibleTo(window))
                records.append(dict(appearance=appearance, width=width, text=note.text(),
                                    frame=list(note.geometry().getRect()), font=note.font().pointSizeF()))
        if output := os.environ.get("COMPLAYOUT2_OUT"):
            Path(output, "description.json").write_text(json.dumps(records, indent=2))


class UnavailableProtectionTests(unittest.TestCase):
    from test_settings_ledger import SettingsLedgerJourneys as Fixture
    setUpClass = classmethod(Fixture.setUpClass.__func__)
    tearDownClass = classmethod(Fixture.tearDownClass.__func__)
    tearDown = Fixture.tearDown
    settle = Fixture.settle

    def setUp(self):
        import platform_parts
        self.enterContext(patch.object(platform_parts, 'WAYLAND', True))
        self.Fixture.setUp(self)

    def test_wayland_omits_unavailable_protection_and_its_search_target(self):
        page = self.window.features_page
        self.assertTrue(page.sections['protection'].isVisibleTo(page))
        self.assertTrue(page.fullscreen_row.isHidden())
        self.assertFalse(any(entry.key == 'fullscreen-hold'
                             for entry in self.window.settings_filter.entries()))
        self.assertFalse(any('full-screen app here stops pointer crossings' in ' '.join(entry.labels)
                             for entry in self.window.settings_filter.entries()))


if __name__ == "__main__":
    unittest.main()
