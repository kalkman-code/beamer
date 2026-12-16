"""Shared Windows/Linux retained settings card regressions."""

import unittest
import time
from dataclasses import replace
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton, QScrollArea, QVBoxLayout, QWidget

import app_config
from app_settings import AppSettingsPage
import feature_ledger
import widgets
import test_settings_ledger as fixtures


class WinfoldTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.SettingsLedgerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.SettingsLedgerJourneys.tearDownClass.__func__)
    setUp = fixtures.SettingsLedgerJourneys.setUp
    tearDown = fixtures.SettingsLedgerJourneys.tearDown
    settle = fixtures.SettingsLedgerJourneys.settle
    flat_owner = fixtures.SettingsLedgerJourneys.flat_owner
    assert_flat_row = fixtures.SettingsLedgerJourneys.assert_flat_row

    def folding_page(self):
        self.assertEqual(self.app.platformName(), "offscreen")
        capabilities = []
        toggle = widgets.Switch(self.window.independent_sources_switch.text())
        toggle.setChecked(self.window.independent_sources_switch.isChecked())
        toggle.clicked.connect(self.window.independent_sources_switch.click)
        for item, source in self.window.features_page._records:
            if item.isHidden():
                continue
            root = widgets.Module(source.title)
            if source.key == "input-sources":
                root.body.addWidget(toggle)
                for _ in range(2):
                    menu = QComboBox()
                    menu.addItems(("Automatic", "This computer"))
                    root.body.addWidget(menu)
            else:
                root.body.addWidget(QPushButton("First choice"))
                root.body.addWidget(QPushButton("Second choice"))
            capabilities.append(replace(source, controls=root,
                                        toggle=toggle if source.key == "input-sources" else None))
        ledger = feature_ledger.CapabilityLedgerPage(None, [("Input", capabilities)])
        outer = QScrollArea()
        outer.setWidgetResizable(True)
        outer.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.addWidget(ledger)
        outer.setWidget(column)
        outer.column_fit = fixtures.kvm_bridge_win.ColumnFit(outer, column)
        self.window.stack.addWidget(outer)
        self.window.stack.setCurrentWidget(outer)
        outer.column_fit.fit()
        self.settle()
        self.assertFalse(ledger.always_open)
        return ledger, outer, toggle

    # Grouped settings replaced the register's detail sheet with
    # always-open panels and DisclosureRows, so "nothing opened" means no disclosure changed state.
    @staticmethod
    def disclosure_states(ledger):
        return [row.is_open for row in getattr(ledger, "disclosures", ())]

    def assert_nothing_opened(self, ledger, states):
        if hasattr(ledger, "_sheet_open"):
            self.assertFalse(ledger._sheet_open)
        else:
            self.assertEqual(self.disclosure_states(ledger), states)

    def assert_grouped_rows_beneath_owners(self, ledger, page, width):
        from grouped_settings import SectionPanel, OptionRow
        self.assertTrue(ledger._records, page)
        if width == 480:
            print(f"WINFOLD_ROWS {page}: " + ", ".join(
                cap.key + (" (unavailable)" if root.isHidden() else "") for root, cap in ledger._records))
        for root, capability in ledger._records:
            if root.isHidden():
                continue
            with self.subTest(width=width, page=page, row=capability.key):
                ledger.select(capability.key)
                self.settle()
                self.assert_flat_row(ledger, root, capability)
                owner = fixtures.mounted_section_owner(ledger, capability)
                self.assertTrue(root.isVisibleTo(owner))
                section = root if isinstance(root, SectionPanel) else next(
                    panel for panel in (owner, *owner.findChildren(SectionPanel))
                    if isinstance(panel, SectionPanel) and panel.isAncestorOf(root))
                heading = section.title.mapTo(owner, QPoint(0, section.title.height())).y()
                candidates = section.rows or section.findChildren(OptionRow)
                rows = [row for row in candidates if row.isVisibleTo(owner)] if root is section else [root]
                self.assertTrue(rows, capability.key)
                for row in rows:
                    origin = row.mapTo(owner, QPoint())
                    self.assertGreaterEqual(origin.y(), heading)
                    self.assertGreaterEqual(origin.x(), 0)
                    self.assertLessEqual(origin.x() + row.width(), owner.width())
                self.assertFalse(self.qt_errors)
        panels = sorted((panel for panel in ledger.findChildren(SectionPanel)
                         if panel.parentWidget() is ledger and panel.isVisibleTo(ledger)),
                        key=lambda panel: panel.y())
        for above, below in zip(panels, panels[1:]):
            self.assertGreaterEqual(below.y(), above.y() + above.height(), page)

    def test_every_page_opens_beneath_its_owner_at_every_width(self):
        app_blocks = {}
        for width in (480, 640, 900, 1440, 1920):
            self.window.resize(width, 900)
            for page in ("crossing", "features", "design", "transfers", "readiness", "app"):
                self.window._select_page(page)
                ledger = self.window._page_ledgers[page]
                self.settle()
                if page == "crossing":
                    if not ledger.arranging:
                        ledger.arrange_button.click()
                    for extras in (False, True):
                        ledger.show_extras(extras)
                        self.settle()
                        self.assertEqual(ledger.main.isVisible(), not extras)
                        self.assertEqual(ledger.extras.isVisible(), extras)
                        # Grouped Crossing (6a6b28799) retired the pinned stage: the arrangement
                        # map lives in the main deck's Map section, so Additional features hides it.
                        self.assertTrue(ledger.map_stage.isAncestorOf(self.window.atlas_canvas))
                        self.assertEqual(self.window.atlas_canvas.isVisible(), not extras)
                        self.assertLessEqual(self.window.atlas_canvas.width(), ledger.map_stage.width())
                    continue
                if not hasattr(ledger, "register"):
                    self.assert_grouped_rows_beneath_owners(ledger, page, width)
                    continue
                self.assertTrue(ledger.inline_rows, page)
                self.assertTrue(ledger._records, page)
                if width == 480:
                    print(f"WINFOLD_ROWS {page}: " + ", ".join(
                        cap.key + (" (unavailable)" if item.isHidden() else "")
                        for item, cap in ledger._records))
                for item, capability in ledger._records:
                    if item.isHidden():
                        continue
                    with self.subTest(width=width, page=page, row=capability.key):
                        ledger.select(capability.key)
                        self.settle()
                        self.assert_flat_row(ledger, item, capability)
                        inline = ledger._inline_controls.get(item)
                        if inline is not None:
                            self.assertTrue(inline[0].control.isVisibleTo(ledger))
                            self.assertFalse(item.isExpanded())
                            self.assertFalse(ledger._sheet_open)
                            self.assertFalse(self.qt_errors)
                            continue
                        row = ledger.register.visualItemRect(item)
                        direct = ledger.register.itemWidget(item, 0)
                        if direct is capability.controls:
                            self.assertIsInstance(ledger, AppSettingsPage)
                            self.assertIs(direct, app_blocks.setdefault(capability.key, direct))
                            self.assertIs(direct.parentWidget(), ledger.register.viewport())
                            self.assertIsNone(item.data(0, Qt.ItemDataRole.UserRole + 3))
                            self.assertTrue(direct.isVisibleTo(ledger))
                            self.assertIsNotNone(direct.layout())
                            self.assertGreater(direct.layout().count(), 0)
                            origin = direct.mapTo(ledger.register.viewport(), QPoint())
                            self.assertEqual((origin.x(), origin.y()), (row.x(), row.y()))
                            self.assertEqual((direct.width(), direct.height()), (row.width(), row.height()))
                            self.assertEqual(item.childCount(), 0)
                            self.assertFalse(ledger._sheet_open)
                            self.assertFalse(self.qt_errors)
                            continue
                        detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
                        self.assertIsNotNone(detail)
                        panel = ledger.register.itemWidget(detail, 0) if ledger.always_open else ledger.detail
                        self.assertIsNotNone(panel)
                        self.assertIs(capability.controls.parentWidget(), panel)
                        origin = panel.mapTo(ledger.register.viewport(), QPoint())
                        self.assertEqual(origin.x(), row.x())
                        self.assertEqual(panel.width(), row.width())
                        self.assertEqual(origin.y(), row.bottom() + 1)
                        index = ledger.register.indexOfTopLevelItem(item)
                        if index + 1 < ledger.register.topLevelItemCount():
                            following = ledger.register.topLevelItem(index + 1)
                            if not following.isHidden():
                                self.assertGreaterEqual(ledger.register.visualItemRect(following).top(),
                                                        origin.y() + panel.height())
                        self.assertEqual(capability.controls.isVisibleTo(ledger),
                                         feature_ledger.is_available(capability.controls))
                        self.assertTrue(ledger.splitter.isHidden())
                        self.assertFalse(self.qt_errors)

    def test_rapid_clicks_and_owner_changes_preserve_controls(self):
        self.window._select_page("features")
        flat = self.window.features_page
        # Grouped Input (InputPage) has no register items to open; its rapid equivalents are
        # repeated selection and DisclosureRow toggles, which must keep every control's owner.
        for item, capability in flat._records:
            if item.isHidden():
                continue
            owner = capability.controls.parentWidget()
            flat.select(capability.key)
            flat.select(capability.key)
            self.settle()
            self.assertIs(capability.controls.parentWidget(), owner)
            self.assertTrue(capability.controls.isVisibleTo(flat))
            self.assert_flat_row(flat, item, capability)
        for disclosure in flat.disclosures:
            if disclosure.isHidden():
                continue
            opened = disclosure.is_open
            owners = [(view, view.parentWidget()) for view in disclosure.well.findChildren(QWidget)]
            for _ in range(2):
                QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
            self.settle()
            self.assertEqual(disclosure.is_open, opened)
            self.assertEqual(disclosure.well.isHidden(), not opened)
            self.assertEqual([(view, view.parentWidget()) for view, _owner in owners], owners)
        ledger, _outer, _toggle = self.folding_page()
        keys = tuple(cap.key for item, cap in ledger._records
                     if not item.isHidden() and item.data(0, Qt.ItemDataRole.UserRole + 3) is not None)
        self.assertGreaterEqual(len(keys), 2)
        elapsed = []
        for index in range(210):
            started = time.perf_counter()
            key = keys[index % len(keys)]
            ledger.select(key)
            item = ledger.register.currentItem()
            ledger._open_item(item, 0)
            ledger._open_item(item, 0)
            if index % 7 == 0:
                QTest.mouseDClick(ledger.register.viewport(), Qt.MouseButton.LeftButton,
                                 pos=ledger.register.visualItemRect(item).center())
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.settle()
            elapsed.append((time.perf_counter() - started) * 1000)
        ledger.collapse_all()
        ledger.select(keys[0])
        self.settle()
        self.assertTrue(ledger._sheet_open)
        self.assertTrue(ledger.register.currentItem().isExpanded())
        self.assertTrue(ledger._active_capability.controls.isVisibleTo(ledger))
        self.assertGreater(ledger._active_capability.controls.height(), 0)
        self.assertFalse(self.qt_errors)
        print(f"WINFOLD_STRESS iterations=210 toggles=630 max_settle_ms={max(elapsed):.2f} "
              f"p95_settle_ms={sorted(elapsed)[199]:.2f}")

    def test_header_toggle_changes_setting_without_opening(self):
        self.window._select_page("features")
        self.settle()
        flat = self.window.features_page
        item, capability = next((item, cap) for item, cap in flat._records if cap.key == "input-sources")
        real_switch = self.window.independent_sources_switch
        self.assertFalse(real_switch.isVisibleTo(flat))
        flat.select("input-sources")
        self.settle()
        before = real_switch.isChecked()
        owner = capability.controls.parentWidget()
        states = self.disclosure_states(flat)
        self.assertTrue(real_switch.isVisibleTo(flat))
        QTest.mouseClick(real_switch, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertNotEqual(real_switch.isChecked(), before)
        self.assertEqual(app_config.load_config(self.path).independent_sources, not before)
        # Toggling the source switch leaves More open and enables its menus.
        self.assertTrue(flat.sources_well.isVisibleTo(flat))
        self.assertEqual(flat.sources_well.isEnabled(), real_switch.isChecked())
        self.assertIs(capability.controls.parentWidget(), owner)
        self.assert_nothing_opened(flat, states)
        self.assert_flat_row(flat, item, capability)
        QApplication.setActiveWindow(self.window)
        self.assertTrue(self.window.isActiveWindow())
        real_switch.setFocus()
        QTest.keyClick(real_switch, Qt.Key.Key_Space)
        self.settle()
        self.assertEqual(real_switch.isChecked(), before)
        self.assertEqual(app_config.load_config(self.path).independent_sources, before)
        ledger, _outer, switch = self.folding_page()
        ledger.collapse_all()
        self.settle()
        item, capability = next((item, cap) for item, cap in ledger._records if cap.key == "input-sources")
        before = switch.isChecked()
        self.assertTrue(switch.isVisibleTo(ledger))
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertNotEqual(switch.isChecked(), before)
        self.assertEqual(self.window.independent_sources_switch.isChecked(), not before)
        self.assertEqual(app_config.load_config(self.path).independent_sources, not before)
        self.assertFalse(ledger._sheet_open)
        self.assertFalse(item.isExpanded())
        ledger.register.setCurrentItem(item)
        ledger.register.setFocus()
        QTest.keyClick(ledger.register, Qt.Key.Key_Space, Qt.KeyboardModifier.ControlModifier)
        self.settle()
        self.assertEqual(switch.isChecked(), before)
        self.assertEqual(self.window.independent_sources_switch.isChecked(), before)
        self.assertEqual(app_config.load_config(self.path).independent_sources, before)
        self.assertFalse(ledger._sheet_open)

    def test_all_header_toggles_use_the_associated_control_and_respect_disabled_state(self):
        for page, ledger in self.window._page_ledgers.items():
            if page == "crossing":
                continue
            self.window._select_page(page)
            ledger.collapse_all()
            self.settle()
            states = self.disclosure_states(ledger)
            from grouped_settings import DisclosureRow
            for item, capability in ledger._records:
                if item.isHidden() or capability.toggle is None:
                    continue
                if isinstance(item, DisclosureRow) and item.well.isAncestorOf(capability.toggle):
                    continue
                with self.subTest(page=page, row=capability.key):
                    self.assertTrue(capability.toggle.isVisibleTo(ledger))
                    click = mock.Mock()
                    capability.toggle.clicked.connect(click)
                    try:
                        QTest.mouseClick(capability.toggle, Qt.MouseButton.LeftButton)
                        self.assertEqual(click.call_count, int(capability.toggle.isEnabled()))
                        self.assert_nothing_opened(ledger, states)
                    finally:
                        capability.toggle.clicked.disconnect(click)
        home = next(cap for _item, cap in self.window.crossing_page._records if cap.key == "home-shortcut")
        self.assertIsNone(home.toggle)

    def test_empty_controls_have_no_disclosure(self):
        empty = QWidget()
        capability = feature_ledger.Capability("empty", "Empty", empty, lambda: "Off", "", "", "", lambda: "")
        ledger = feature_ledger.CapabilityLedgerPage(None, [("Group", [capability])])
        try:
            ledger.select("empty")
            self.settle()
            self.assertFalse(ledger._sheet_open)
            self.assertEqual(ledger._records[0][0].childCount(), 0)
            item = ledger._records[0][0]
            ledger._open_item(item, 0)
            self.assertFalse(ledger._sheet_open)
            self.assertFalse(item.data(0, Qt.ItemDataRole.UserRole + 1))
            QTest.keyClick(ledger.register, Qt.Key.Key_Space)
            self.assertFalse(item.data(0, Qt.ItemDataRole.UserRole + 1))
        finally:
            ledger.deleteLater()

    def test_keyboard_navigation_reveals_the_title_in_the_outer_page(self):
        self.window.resize(650, 640)
        self.window._select_page("features")
        flat = self.window.features_page
        control = self.window.independent_sources_switch
        flat.select("input-sources")
        self.settle()
        states = self.disclosure_states(flat)
        self.window.stack.currentWidget().ensureWidgetVisible(control, 0, 0)
        self.settle()
        self.assertEqual(self.app.platformName(), "offscreen")
        QApplication.setActiveWindow(self.window)
        self.assertTrue(self.window.isActiveWindow())
        self.assertTrue(control.isVisibleTo(flat))
        self.assertTrue(control.isEnabled())
        control.setFocus(Qt.FocusReason.TabFocusReason)
        self.settle()
        self.assertTrue(control.hasFocus(),
                        ("active", self.window.isActiveWindow(), "focus", self.app.focusWidget(),
                         "visible", control.isVisibleTo(flat), "enabled", control.isEnabled(),
                         "policy", control.focusPolicy(), "content-focus", self.window._zoom_content.focusWidget()))
        self.assert_nothing_opened(flat, states)
        ledger, outer, _toggle = self.folding_page()
        ledger.select("input-mode", reveal=False)
        self.settle()
        ledger.register.keyboardSearch("pointer speed")
        self.settle()
        self.assertEqual(ledger.register.currentItem().data(0, Qt.ItemDataRole.UserRole).key, "pointer-speed")
        ledger.register.setFocus()
        for _ in range(20):
            QTest.keyClick(ledger.register, Qt.Key.Key_Down)
        self.settle()
        rect = ledger.register.visualItemRect(ledger.register.currentItem())
        point = ledger.register.viewport().mapTo(outer.viewport(), rect.topLeft())
        self.assertGreaterEqual(point.y(), -1)
        self.assertLessEqual(point.y() + rect.height(), outer.viewport().height() + 1)
        self.assertFalse(ledger._sheet_open)


    def test_keyboard_navigation_reaches_retained_controls_in_the_outer_page(self):
        self.window.resize(650, 640)
        self.window._select_page("features")
        ledger = self.window.features_page
        ledger.select("input-mode", reveal=False)
        self.assertFalse(self.window.independent_sources_switch.isVisibleTo(ledger))
        ledger.select("input-sources")
        self.settle()
        states = self.disclosure_states(ledger)
        outer = self.window.stack.currentWidget()
        control = self.window.independent_sources_switch
        control.setFocus()
        self.assertTrue(control.hasFocus())
        visited = set()
        for _ in range(20):
            focused = self.app.focusWidget()
            self.assertIsNotNone(focused)
            self.assertTrue(focused.isVisibleTo(self.window))
            visited.add(focused)
            self.settle()
            point = focused.mapTo(outer.viewport(), QPoint())
            self.assertGreaterEqual(point.y(), 0)
            self.assertLessEqual(point.y() + focused.height(), outer.viewport().height(),
                                 f"{type(focused).__name__}:{focused.accessibleName()} "
                                 f"geometry={focused.geometry().getRect()}, top={point.y()}, "
                                 f"scroll={outer.verticalScrollBar().value()}/{outer.verticalScrollBar().maximum()}")
            QTest.keyClick(focused, Qt.Key.Key_Tab)
        self.assertGreater(len(visited), 1)
        self.assert_nothing_opened(ledger, states)

    def test_headless_title_state_tracks_its_switch(self):
        capability = next(cap for _item, cap in self.window.crossing_page._records if cap.key == "headless-screen")
        switch = self.window.headless_viewer_switch
        with mock.patch.object(switch, "isChecked", return_value=False):
            self.assertEqual(capability.state(), "Off")
        with mock.patch.object(switch, "isChecked", return_value=True):
            self.assertEqual(capability.state(), "On")
