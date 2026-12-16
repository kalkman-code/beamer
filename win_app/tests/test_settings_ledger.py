import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication, QLabel, QPushButton, QWidget, QAbstractButton, QComboBox, QLineEdit, QScrollArea,
    QStyle, QStyleOptionComboBox, QTreeWidgetItem,
)

import app_config
import feature_ledger
import kvm_bridge_win
import pages_win
import motion
import theme
import tokens
import widgets
from core import feature_flags
from core import protocol
from core import phone_layout
from core.feature_panels import is_repeated_row_label
from core import desktop_shortcuts_wire
from core.tests import responder_harness
from phone_features_fixture import phone_features


def mounted_section_owner(ledger, capability):
    from grouped_design_pages import DesignPage

    if isinstance(ledger, DesignPage) and capability.key != 'appearance':
        return ledger.preview
    return ledger


class SettingsLedgerJourneys(unittest.TestCase):

    def test_delegate_rows_keep_focus_visible_when_selected(self):
        register = feature_ledger.CapabilityRegister(self.window)
        register.setParent(self.window, Qt.WindowType.Window)
        register.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        register.setHeaderHidden(True)
        register.setItemDelegate(feature_ledger._DisclosureDelegate(register))
        register.resize(660, 180)
        register.show()
        navigation = widgets.keyboard_navigation()
        self.addCleanup(navigation.set, False)

        for roomy in (False, True):
            item = QTreeWidgetItem(register)
            capability = feature_ledger.Capability(
                'startup', 'Synthetic capability', QWidget(register), lambda: 'Ready',
                'This computer', 'Synthetic description', 'app', lambda: '',
            )
            item.setData(0, Qt.ItemDataRole.UserRole, capability)
            item.setData(0, Qt.ItemDataRole.UserRole + 2, roomy)
            register.setCurrentItem(item)
            self.assertTrue(item.isSelected())
            QApplication.setActiveWindow(register)
            register.setFocus(Qt.FocusReason.TabFocusReason)
            navigation.set(False)
            self.settle()
            self.assertTrue(register.hasFocus())
            box = register.visualItemRect(item)
            point = QPoint(box.center().x(), box.top() + 1)

            def colour_at_ring():
                image = register.viewport().grab().toImage().scaled(register.viewport().size())
                return image.pixelColor(point)

            selected = colour_at_ring()
            navigation.set(True)
            register.viewport().update()
            self.settle()
            self.assertEqual(colour_at_ring(), QColor(theme.colour("signal")), roomy)
            self.assertNotEqual(selected, colour_at_ring(), roomy)

    def test_design_specimen_leaves_space_for_its_caption(self):
        rect = feature_ledger.QRectF(0, 0, 240, 80)
        frame = feature_ledger.CapabilitySpecimen._design_frame_rect(rect, 20)
        caption_top = rect.bottom() - 4 - theme.font(theme.TYPE["note"], 500).pointSizeF() * 1.6
        self.assertLess(frame.bottom(), caption_top)

    def test_home_shortcut_state_uses_native_names_without_changing_the_saved_chord(self):
        capability = next(capability for _item, capability in self.window.crossing_page._records
                          if capability.key == "home-shortcut")
        self.window._config.home_chord = "ctrl+alt+shift+h"
        recorder = self.window.home_chord_recorder
        recorder.set_value(self.window._config.home_chord)
        self.assertEqual(capability.state(), "Win Alt Shift H")
        recorder._toggle()
        self.assertEqual(capability.state(), "Win Alt Shift H")
        self.assertEqual(self.window._config.home_chord, "ctrl+alt+shift+h")
        recorder.cancel()

    def test_open_rows_hide_body_labels_that_repeat_their_title_or_description(self):
        named = set()
        import app_settings
        import feature_ledger
        from grouped_settings import OptionRow
        grouped_pages = [page for page in (self.window.features_page, *self.window._page_ledgers.values())
                         if not isinstance(page, feature_ledger.CapabilityLedgerPage)]
        if grouped_pages:
            from PySide6.QtTest import QTest
            from grouped_settings import DisclosureRow
            self.window._select_page("features")
            feature_page = self.window.features_page
            disclosures = feature_page.findChildren(DisclosureRow)
            self.assertTrue(disclosures)
            for row in disclosures:
                row.set_open(True)
            QTest.qWait(250)
            self.settle()
            short_details = [row for row in feature_page.findChildren(OptionRow)
                             if row.content_only is not None and row.isVisibleTo(feature_page)]
            self.assertTrue(short_details)
            self.assertTrue(all(row.content_only.isVisibleTo(feature_page) for row in short_details))
            for page in grouped_pages:
                for _root, capability in getattr(page, '_records', ()):
                    if capability.key in {"media-keys", "key-source"}:
                        named.add(capability.key)
                        for label in capability.controls.findChildren(QLabel):
                            if is_repeated_row_label(label.text(), capability.title, capability.description):
                                self.assertTrue(any(row.isAncestorOf(label)
                                                    for row in page.findChildren(OptionRow)),
                                                (capability.key, label.text()))
            self.assertEqual(named, {"media-keys", "key-source"})
            return
        # Only ledgers that draw the row title above its body can repeat it; the App page and the
        # Crossing sections show the module heading as the only title.
        ledgers = [ledger for ledger in (self.window.features_page, *self.window._page_ledgers.values())
                   if isinstance(ledger, feature_ledger.CapabilityLedgerPage)
                   and not isinstance(ledger, app_settings.AppSettingsPage)]
        for ledger in ledgers:
            for item, capability in ledger._records:
                if capability.key in {"media-keys", "key-source"}:
                    named.add(capability.key)
                for label in capability.controls.findChildren(QLabel):
                    if is_repeated_row_label(label.text(), capability.title, capability.description):
                        self.assertTrue(label.isHidden(), (capability.key, label.text()))
        self.assertEqual(named, {"media-keys", "key-source"})

    def test_qt_row_titles_and_media_default_match_the_shared_names(self):
        rows = {capability.key: capability
                for ledger in (self.window.features_page, *self.window._page_ledgers.values())
                for _item, capability in ledger._records}
        self.assertEqual(rows["colour-palette"].title, "Colours")
        self.assertEqual(rows["file-sending"].title, "Sending")
        self.assertEqual(rows["file-receiving"].title, "Receiving")
        self.assertEqual(app_config.default_config().media_policy, "local")

    def test_audio_saved_app_label_fits_the_full_640_pixel_settings_window(self):
        source_name = "Synthetic Studio Player with a Long Descriptive Name"
        long_name = source_name + " (unavailable)"
        settings = app_config.load_settings(self.path)
        settings["audio_follow"] = {"enabled": True, "capture_app": "windows:studio"}
        app_config.write_settings(self.path, settings)
        state = {"sources": [{"id": "windows:studio", "name": source_name}], "outputs": []}
        self.window.audio_page._service = SimpleNamespace(
            available=True,
            snapshot=lambda **_opts: state,
        )
        self.window.audio_page.refresh()
        state["sources"] = []
        self.window.resize(640, 900)
        self.window._select_page("audio")
        self.window.audio_page.refresh()
        self.settle()

        self.window.audio_page.open_more()
        self.settle()
        combo = self.window.audio_page._choices['capture_app']
        self.assertEqual(self.window.width(), 640)
        self.assertTrue(combo.isVisibleTo(self.window))
        self.assertEqual(combo.currentText(), 'Saved choice (unavailable)')
        option = QStyleOptionComboBox()
        combo.initStyleOption(option)
        edit_field = combo.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
        required_width = combo.fontMetrics().horizontalAdvance(combo.currentText())
        geometry = (f"window={self.window.width()}, page={combo.parentWidget().width()}, "
                    f"combo={combo.width()}, edit={edit_field.width()}, text={required_width}")
        self.assertGreater(edit_field.width(), 0, geometry)
        self.assertLessEqual(combo.width(), self.window.width(), geometry)

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.original_beam_enabled = feature_flags.BEAM_ENABLED
        feature_flags.BEAM_ENABLED = True
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise RuntimeError("Settings ledger journeys require the offscreen Qt platform")
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    @classmethod
    def tearDownClass(cls):
        feature_flags.BEAM_ENABLED = cls.original_beam_enabled

    def setUp(self):
        # Inspect settled geometry independently of motion preferences.
        self.enterContext(mock.patch.object(motion, "reduced", return_value=True))
        self.enterContext(mock.patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(mock.patch.object(kvm_bridge_win.capture_win.Hooks, "start",
                                           side_effect=AssertionError("native capture forbidden")))
        self.qt_errors = []
        hook = mock.patch.object(sys, "excepthook", lambda *error: self.qt_errors.append(error))
        hook.start()
        self.addCleanup(hook.stop)
        watcher = mock.patch.object(theme, "watch_system")
        watcher.start()
        self.addCleanup(watcher.stop)
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-settings-ledger-")
        self.path = Path(self.folder.name) / "settings.json"
        settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
        settings["port"] = responder_harness.free_port()
        settings["peers"] = [
            responder_harness.entry(responder_harness.B, "Synthetic computer", side="right"),
            responder_harness.entry(responder_harness.C, "Synthetic phone", platform="android", port=0),
        ]
        app_config.write_settings(self.path, settings)
        self.window = kvm_bridge_win.WindowsApplication(self.path, input_controller_available=False)
        self.window._send_to = lambda _peer, _message: True
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.show()
        # These journeys inspect settled windows; an immediate shrink can interrupt Qt's initial layout.
        self.settle()
        # Offscreen exposure can clear activation during the initial event drain.
        if getattr(self, 'activate_offscreen_window', True):
            self.window.activateWindow()
            QApplication.setActiveWindow(self.window)
            self.assertIs(QApplication.activeWindow(), self.window)

    def tearDown(self):
        self.window._closing = True
        self.window._apply_serial += 1
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        self.window.update_checker.stop()
        if self.window.pairing is not None:
            self.window.pairing.stop()
        self.window.server.stop()
        self.window.sender.stop()
        self.window.hooks.stop()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.tray.hide()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()
        self.assertEqual(self.qt_errors, [], "Qt callbacks must not hide Python exceptions")

    def laid_out(self, layout, widget):
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item.widget() is widget or item.layout() is not None and self.laid_out(item.layout(), widget):
                return True
        return False

    def settle(self):
        for _ in range(5):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def flat_owner(self, ledger, item, capability):
        if not hasattr(ledger, 'register'):
            return capability.controls.parentWidget()
        if ledger.register.itemWidget(item, 0) is capability.controls:
            return ledger.register.viewport()
        inline = ledger._inline_controls.get(item)
        if inline is not None:
            return inline[0].control_well if inline[0].control is capability.controls else ledger
        detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
        return ledger.register.itemWidget(detail_item, 0) if detail_item is not None else ledger

    def assert_flat_row(self, ledger, item, capability):
        if not hasattr(ledger, 'register'):
            from grouped_settings import SectionPanel
            owner = mounted_section_owner(ledger, capability)
            self.assertIs(capability.controls, item)
            self.assertTrue(owner.isAncestorOf(item))
            self.assertFalse(item.isWindow())
            self.assertEqual(item.isHidden(), not feature_ledger.is_available(capability.controls))
            sections = [section for section in (owner, *owner.findChildren(SectionPanel))
                        if isinstance(section, SectionPanel)
                        if section.isAncestorOf(item)]
            self.assertTrue(sections)
            return
        self.assertTrue(ledger.always_open)
        self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsSelectable)
        self.assertIsNone(ledger._active_capability)
        self.assertFalse(ledger._sheet_open)
        self.assertIs(capability.controls.parentWidget(), self.flat_owner(ledger, item, capability))
        inline = ledger._inline_controls.get(item)
        if inline is not None:
            self.assertTrue(inline[0].control.isVisibleTo(ledger))
            self.assertEqual(capability.controls.isHidden(), inline[0].control is not capability.controls)
            self.assertFalse(item.isExpanded())
        elif item.data(0, Qt.ItemDataRole.UserRole + 3) is not None:
            self.assertTrue(item.isExpanded())
            self.assertEqual(capability.controls.isVisibleTo(ledger), feature_ledger.is_available(capability.controls))
        self.assertNotIn("Expanded", item.data(0, Qt.ItemDataRole.AccessibleTextRole))

    def assert_grouped_readiness(self, page):
        from grouped_settings import OptionRow
        self.settle()
        self.assertEqual(set(page.sections), {'access', 'groups'})
        self.assertFalse(page.findChildren(QScrollArea))
        self.assertLessEqual(page.width(), tokens.PAGE_CONTENT_MAX)
        self.assertFalse(page.isAncestorOf(self.window.same_master_switch))
        self.assertFalse(page.isAncestorOf(self.window.hide_switch))
        self.assertTrue(self.window.settings_destinations['computers', 'settings-sharing'][0].isAncestorOf(self.window.same_master_switch))
        self.assertTrue(self.window.settings_destinations['computers', 'connection'][0].isAncestorOf(self.window.hide_switch))
        outer = self.window.stack.currentWidget()
        self.assertIs(page.parentWidget(), outer.column_fit.column)
        self.assertEqual(page.width(), outer.column_fit.column.width())
        self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
        for section, capability in page._records:
            self.assertIs(capability.controls, section)
            self.assertIs(section.parentWidget(), page)
            self.assertFalse(section.isWindow())
        for control in page.findChildren(QWidget):
            if control.isVisibleTo(page) and isinstance(control, (QAbstractButton, QComboBox, QLineEdit)):
                left = control.mapTo(page, QPoint()).x()
                self.assertGreaterEqual(left, -1)
                self.assertLessEqual(left + control.width(), page.width() + 1)
                self.assertGreater(control.height(), 0)
        for section in page.sections.values():
            for row in section.rows:
                if isinstance(row, OptionRow) and row.content_only is not None:
                    self.assertEqual(row.isHidden(), row.content_only.isHidden())

    def row(self, ledger, key):
        return next((item, capability) for item, capability in ledger._records if capability.key == key)

    def row_body(self, ledger, item):
        if not hasattr(ledger, 'register'):
            return item
        direct = ledger.register.itemWidget(item, 0)
        if direct is item.data(0, Qt.ItemDataRole.UserRole).controls:
            return direct
        inline = ledger._inline_controls.get(item)
        if inline is not None:
            return inline[0]
        detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
        return ledger.register.itemWidget(detail, 0)

    def assert_retained_owner(self, ledger, item, capability, parent=None):
        if not hasattr(ledger, 'register'):
            self.assertIs(capability.controls, item)
            self.assertTrue(mounted_section_owner(ledger, capability).isAncestorOf(capability.controls))
            owner = capability.controls.parentWidget()
            self.assertIsNotNone(owner)
            if parent is not None:
                self.assertIs(owner, parent)
            self.assertFalse(capability.controls.isWindow())
            return owner
        if ledger.register.itemWidget(item, 0) is capability.controls:
            self.assertIs(capability.controls.parentWidget(), ledger.register.viewport())
            self.assertEqual(capability.controls.isHidden(), not feature_ledger.is_available(capability.controls))
            self.assertFalse(capability.controls.isWindow())
            return
        inline = ledger._inline_controls.get(item)
        if inline is not None:
            direct = inline[0].control is capability.controls
            owner = inline[0].control_well if direct else ledger
            hidden = not feature_ledger.is_available(capability.controls) if direct else True
        else:
            detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
            owner = self.row_body(ledger, item) if detail is not None else ledger
            hidden = not feature_ledger.is_available(capability.controls) if detail is not None else True
        self.assertIs(capability.controls.parentWidget(), owner, capability.key)
        self.assertEqual(capability.controls.isHidden(), hidden, capability.key)
        self.assertFalse(capability.controls.isWindow(), capability.key)

    def test_desktop_has_one_mobile_beta_badge(self):
        import widgets
        from core import alpha

        badges = [badge for badge in self.window.findChildren(widgets.AlphaBadge)
                  if badge.surface in alpha.BETA_SURFACES]
        self.assertEqual([badge.surface for badge in badges], ["page-mobile"])
        self.assertTrue(all(badge.accessibleName() == "Beta" for badge in badges))
        self.assertFalse(any(button.alpha in alpha.BETA_SURFACES
                             for button in self.window.findChildren(widgets.PageButton)))
        self.assertEqual(self.window.windowTitle(), "Beamer")

    def test_every_page_opens_with_its_owned_controls(self):
        self.assertEqual(len(self.window._capability_ledgers), 6)
        for page in self.window._page_indexes:
            self.window._select_page(page)
            if page == 'overview':
                self.settle()
                column = self.window.stack.currentWidget().column_fit.column
                overview = self.window.overview_page
                self.assertNotIn(page, self.window._page_ledgers)
                self.assertTrue(column.isAncestorOf(overview.panel))
                from core import overview as model
                quick_controls = {key for _group, _name, rows in model.GROUPS
                                  for key, _caption, kind in rows if kind != 'link'}
                self.assertEqual(set(overview.controls), quick_controls | {'profile'})
                profile = overview.controls['profile']
                self.assertIsInstance(profile, QComboBox)
                self.assertTrue(overview.rows['profile'].isAncestorOf(profile))
                self.assertTrue(profile.isVisibleTo(column))
                self.assertTrue(overview.profile_manage.isVisibleTo(column))
                self.assertEqual(tuple(overview.values), ('computers',))
                for key, group in (('computers', 'computers'),):
                    self.assertTrue(overview.groups[group].isVisibleTo(column))
                    self.assertTrue(overview.groups[group].isAncestorOf(overview.values[key]))
                    self.assertIs(overview.headings[group], overview.groups[group].title)
                continue
            if page == 'mobile':
                self.assertTrue(self.window.mobile_page.isVisible())
                self.assertNotIn(page, self.window._page_ledgers)
                continue
            if page == "audio":
                self.assertTrue(self.window.audio_page.isVisible())
                self.assertNotIn(page, self.window._page_ledgers)
                continue
            if page == "parity":
                self.assertTrue(self.window.parity_back.isVisible())
                self.assertNotIn(page, self.window._page_ledgers)
                continue
            if page == "computers":
                owner = self.window._computer_pairing_layout.parentWidget()
                column = self.window.stack.currentWidget().column_fit.column
                self.assertIs(owner, self.window.machines)
                self.assertTrue(column.isAncestorOf(owner))
                self.assertTrue(self.window.stack.currentWidget().widget().isAncestorOf(owner))
                self.assertTrue(column.isAncestorOf(self.window.machines))
                self.assertTrue(self.window.machines.isVisibleTo(owner))
                self.assertTrue(self.window.machine_name_module.isVisibleTo(column))
                self.assertTrue(self.window.sheet.isHidden())
                ledger = self.window._page_ledgers[page]
                self.assertTrue(ledger.isAncestorOf(owner))
                self.assertTrue(ledger.isAncestorOf(self.window.port_entry))
                continue
            ledger = self.window.features_page if page == "features" else self.window._page_ledgers[page]
            with self.subTest(page=page):
                if page == "crossing":
                    self.assertTrue(ledger.main.isVisible())
                    self.assertFalse(ledger.extras.isVisible())
                    self.assertTrue(self.window.atlas_canvas.isVisible())
                    ledger.advanced_edges_button.click()
                    self.settle()
                    self.assertTrue(ledger.showing_advanced_edges)
                    self.assertTrue(ledger.advanced_back_button.isVisible())
                    self.assertTrue(self.window.crossing_zone_editor.isHidden())
                    ledger.advanced_back_button.click()
                    self.settle()
                    self.assertFalse(ledger.showing_advanced_edges)
                    self.assertTrue(self.window.atlas_canvas.isVisible())
                    continue
                self.settle()
                if page == 'readiness':
                    self.assert_grouped_readiness(ledger)
                    continue
                if not hasattr(ledger, 'register'):
                    for item, capability in ledger._records:
                        self.assert_flat_row(ledger, item, capability)
                        self.assert_retained_owner(ledger, item, capability)
                    continue
                self.assertIsNone(ledger.register.currentItem())
                for item, capability in ledger._records:
                    if not item.isHidden():
                        self.assert_flat_row(ledger, item, capability)
                        self.assert_retained_owner(ledger, item, capability)

    def test_grouped_inventory_covers_each_rendered_settings_row(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        from grouped_settings import DisclosureRow, OptionRow
        from onerow_qt_inventory import (describe, grouped_rows, logical_controls, settle,
                                         unowned_controls)

        for page_key in self.window._page_indexes:
            self.window._select_page(page_key)
            settle(self.app)
            page = self.window.stack.currentWidget()
            entries = grouped_rows(page, page_key, self.app)
            seen = set()
            expected = []

            def collect_visible(container):
                for row in container.findChildren(OptionRow):
                    if row.isHidden() or not row.isVisibleTo(page) or row in seen:
                        continue
                    seen.add(row)
                    previous = row.is_open if isinstance(row, DisclosureRow) else None
                    if isinstance(row, DisclosureRow):
                        row.set_open(True)
                        settle(self.app)
                    title = getattr(row.title, "text", None)
                    expected.append((type(row).__name__, title() if callable(title) else "",
                                     tuple((item["type"], item["name"])
                                           for item in map(describe, logical_controls(row)))))
                    if isinstance(row, DisclosureRow):
                        collect_visible(row)
                        row.set_open(previous)
                        settle(self.app)

            collect_visible(page)
            actual = [(entry["row_type"], entry["title"],
                       tuple((item["type"], item["name"]) for item in entry["controls"]))
                      for entry in entries]
            captured_controls = [(item["type"], item["name"])
                                 for entry in entries for item in entry["controls"]]
            captured_controls.extend((item["type"], item["name"])
                                     for item in unowned_controls(page, entries))
            visible_controls = [(type(item).__name__, describe(item)["name"])
                                for item in logical_controls(page)]
            with self.subTest(page=page_key):
                self.assertCountEqual(actual, expected)
                self.assertEqual(len({entry["row"] for entry in entries}), len(expected))
                self.assertTrue(all(captured_controls.count(control) >= visible_controls.count(control)
                                    for control in set(visible_controls)))
                for row in seen:
                    if row.control is not None:
                        self.assertTrue(row.isAncestorOf(row.control))

    def test_features_transfers_readiness_and_app_keep_all_rows_open_inline(self):
        self.window.resize(1400, 1000)
        for page_key in ("features", "transfers", "readiness", "app"):
            self.window._select_page(page_key)
            ledger = self.window.features_page if page_key == "features" else self.window._page_ledgers[page_key]
            self.settle()
            with self.subTest(page=page_key):
                if not hasattr(ledger, 'register'):
                    from grouped_settings import DisclosureRow, OptionRow, SectionPanel
                    self.assertTrue(ledger.findChildren(SectionPanel))
                    for root, capability in ledger._records:
                        self.assertIs(capability.controls, root)
                        self.assertTrue(mounted_section_owner(ledger, capability).isAncestorOf(root))
                        self.assertFalse(root.isWindow())
                        if not feature_ledger.is_available(root):
                            self.assertTrue(root.isHidden())
                        else:
                            self.assertTrue(root.isVisibleTo(ledger))
                        ledger.select(capability.key)
                        self.settle()
                        for row in ledger.findChildren(OptionRow):
                            if isinstance(row, DisclosureRow) and row.isAncestorOf(root):
                                self.assertTrue(row.is_open)
                    continue
                if page_key == 'readiness':
                    self.assert_grouped_readiness(ledger)
                    continue
                self.assertTrue(ledger.inline_rows)
                if page_key == 'app':
                    self.assertEqual(len(ledger._group_roots), 3)
                else:
                    self.assertFalse(ledger._group_roots)
                self.assertTrue(ledger.splitter.isHidden())
                self.assertTrue(ledger.detail_column.isHidden())
                self.assertEqual(ledger.register.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                for item, _capability in ledger._records:
                    self.assertTrue(item.data(0, Qt.ItemDataRole.UserRole + 2))
                    header = ledger.register.itemWidget(item, 0)
                    minimum = (feature_ledger.ROOMY_ROW_HEIGHT
                               if isinstance(header, feature_ledger._InlineCapabilityRow)
                               or isinstance(header, feature_ledger._FlatCapabilityHeader)
                               and widgets.balanced_setting_row(header) else
                               54 if isinstance(header, feature_ledger._FlatCapabilityHeader) else 30)
                    self.assertGreaterEqual(item.sizeHint(0).height(), minimum)
                    if not item.isHidden():
                        self.assertGreaterEqual(item.sizeHint(0).height(), header.minimumSizeHint().height())
                for item, capability in ledger._records:
                    if item.isHidden():
                        continue
                    owner = capability.controls.parentWidget()
                    ledger.select(capability.key)
                    ledger._open_item(item, 0)
                    ledger.collapse_all()
                    self.settle()
                    self.assert_flat_row(ledger, item, capability)
                    self.assertIs(capability.controls.parentWidget(), owner)
                    detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
                    if detail_item is not None:
                        slot = ledger.register.itemWidget(detail_item, 0)
                        self.assertGreaterEqual(slot.mapTo(ledger.register.viewport(), QPoint()).y(),
                                                ledger.register.visualItemRect(item).bottom())
                outer = self.window.stack.currentWidget()
                self.assertEqual(outer.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def test_inactive_controls_and_facades_keep_native_owners_until_window_destruction(self):
        for ledger in self.window._capability_ledgers:
            for item, capability in ledger._records:
                with self.subTest(capability=capability.key):
                    if getattr(ledger, "always_open", False):
                        self.assert_retained_owner(ledger, item, capability)
                        owner = self.flat_owner(ledger, item, capability)
                        if not item.isHidden():
                            self.assert_flat_row(ledger, item, capability)
                    else:
                        active = capability is ledger._active_capability
                        inline = getattr(ledger, '_inline_controls', {}).get(item)
                        header_control = inline is not None and inline[0].control is capability.controls
                        owner = inline[0].control_well if header_control else ledger.detail_content if active else ledger
                    self.assertIs(capability.controls.parentWidget(), owner)
                    self.assertFalse(capability.controls.isWindow())
        self.assertIs(self.window.mobile_page.parentWidget(), self.window.mobile_access_page)
        for facade in self.window._ledger_hosts:
            self.assertIs(facade.parentWidget(), self.window._zoom_content)
            self.assertTrue(facade.isHidden())
            self.assertFalse(facade.isWindow())
        self.assertTrue(self.window._zoom_content.isAncestorOf(self.window.files_page))
        ledger = self.window.crossing_page
        ledger.select("desktop-actions")
        outgoing = ledger._active_capability.controls
        owner = outgoing.parentWidget()
        ledger.select("crossing-profile")
        self.assertIs(outgoing.parentWidget(), owner)
        self.assertTrue(ledger.extras.isAncestorOf(outgoing))
        self.assertFalse(outgoing.isHidden())
        ledger = self.window.features_page
        beam_item, beam = next((item, capability) for item, capability in ledger._records
                               if capability.key == "beam")
        owner = self.flat_owner(ledger, beam_item, beam)
        ledger.select("beam")
        if not hasattr(ledger, 'register'):
            self.assertTrue(owner.isAncestorOf(self.window.beam_settings_page))
        else:
            self.assertIs(self.window.beam_settings_page.parentWidget(), owner)
        self.window.features_page.select("input-mode")
        if not hasattr(ledger, 'register'):
            self.assertTrue(owner.isAncestorOf(self.window.beam_settings_page))
        else:
            self.assertIs(self.window.beam_settings_page.parentWidget(), owner)
        self.assertFalse(self.window.beam_settings_page.isHidden())
        self.assertTrue(self.window._zoom_content.isAncestorOf(self.window.beam_settings_page))

    def test_availability_refresh_never_shows_inactive_controls_and_explains_unavailable_ones(self):
        self.window._select_page("crossing")
        ledger = self.window.crossing_page
        modules = {"drag-protection": self.window.pointer_module, "edge-resistance": self.window.resistance_module,
                   "keyboard-shortcut": self.window.shortcut_module}
        for remote in (False, True):
            with self.subTest(remote=remote), mock.patch.object(self.window, "_profile_remote", lambda: remote):
                ledger.show_extras(False)
                self.window._reflect_ways()
                self.settle()
                self.assertEqual(feature_ledger.is_available(self.window.shortcut_module), not remote)
                for key, controls in modules.items():
                    available = not remote and (key != "drag-protection" or not kvm_bridge_win.platform_parts.WAYLAND)
                    self.assertEqual(feature_ledger.is_available(controls), available, key)
                    if not hasattr(ledger, 'register'):
                        self.assertEqual(controls.isHidden(), not available, key)
                    else:
                        self.assertEqual(controls.isVisibleTo(ledger), available, key)
                ledger.select("edge-resistance")
                self.settle()
                controls = self.window.resistance_module
                self.assertEqual(controls.isHidden(), remote)
                self.assertEqual(ledger.sections["shortcut"][0].isHidden(), remote)
                self.assertEqual(ledger.sections["guard"][0].isHidden(), all(
                    control.isHidden() for control in ledger.sections["guard"][3]))
                self.window._reflect_ways()
                self.settle()
                self.assertEqual(controls.isHidden(), remote, "a refresh keeps the attached owner's availability")

    def test_inspecting_controls_does_not_change_the_saved_preference(self):
        before = app_config.load_config(self.path).input_mode
        self.window._select_page("features")
        self.window.features_page.select("input-mode")
        self.settle()
        item, capability = next((item, capability) for item, capability in self.window.features_page._records
                                if capability.key == "input-mode")
        self.assert_flat_row(self.window.features_page, item, capability)
        if not hasattr(self.window.features_page, 'register'):
            self.assertTrue(capability.controls.isAncestorOf(self.window.input_mode_choice.view))
            self.assertEqual(self.window.input_mode_choice.view.isHidden(),
                             not feature_ledger.is_available(capability.controls))
        else:
            self.assertIs(capability.controls, self.window.input_mode_module)
            self.assertTrue(self.window.input_mode_choice.view.isVisibleTo(self.window.features_page))
        self.assertTrue(self.row_body(self.window.features_page, item).isAncestorOf(self.window.input_mode_choice.view))
        self.assertEqual(app_config.load_config(self.path).input_mode, before)
        self.assertEqual(self.window._page, "features")
        self.assertEqual(self.window._inspector_source,
                         "keyboard" if not hasattr(self.window.features_page, 'register') else "")

    def test_profile_switch_save_and_refresh_keep_inactive_controls_hidden(self):
        from core import profiles
        from shiboken6 import getCppPointer, isValid

        window = self.window
        names = ("tray_menu", "input_menu", "profile_menu", "status_action", "header_action",
                 "redirect_action", "pause_action", "lens_action", "send_action", "drive_action", "open_action")
        tray_handles = {name: getattr(window, name) for name in names if hasattr(window, name)}
        tray_pointers = {name: getCppPointer(handle)[0] for name, handle in tray_handles.items()}
        settings = app_config.load_settings(self.path)
        window._design_peer_caps = lambda: {
            peer["id"]: {"layout", "profiles"} for peer in settings["peers"]}
        window.resize(1300, 900)
        window._select_page("crossing")
        ledger = window.crossing_page
        grouped_owners = {
            (page, capability.key): capability.controls.parentWidget()
            for page in window._capability_ledgers if not hasattr(page, 'register')
            for _item, capability in page._records
        }

        def check_retained_owners():
            self.settle()
            for name, handle in tray_handles.items():
                self.assertIs(getattr(window, name), handle)
                self.assertTrue(isValid(handle), name)
                self.assertEqual(getCppPointer(handle)[0], tray_pointers[name], name)
            for page in window._capability_ledgers:
                for item, capability in page._records:
                    if not hasattr(page, 'register'):
                        self.assert_retained_owner(
                            page, item, capability, grouped_owners[(page, capability.key)])
                        continue
                    if getattr(page, "always_open", False):
                        self.assert_retained_owner(page, item, capability)
                        self.assertIs(capability.controls.parentWidget(), self.flat_owner(page, item, capability),
                                      capability.key)
                        if hasattr(page, 'detail_content_layout'):
                            self.assertEqual(page.detail_content_layout.indexOf(capability.controls), -1)
                        continue
                    if capability is not page._active_capability:
                        inline = page._inline_controls.get(item)
                        header_control = inline is not None and inline[0].control is capability.controls
                        owner = inline[0].control_well if header_control else page
                        self.assertIs(capability.controls.parentWidget(), owner, capability.key)
                        self.assertEqual(page.detail_content_layout.indexOf(capability.controls), -1)
                        self.assertEqual(capability.controls.isHidden(), not header_control, capability.key)

        ledger.select("crossing-profile")
        self.settle()
        self.assertFalse(window.same_ways_switch.isChecked())
        window._select_page("readiness")
        window._page_ledgers["readiness"].select("settings-sharing")
        self.settle()
        # The Ways switch sits with the desk profiles.
        self.assertFalse(window.same_ways_switch.isVisible())
        window._select_page("crossing")
        ledger.select("crossing-profile")
        ledger.show_extras(False)
        self.settle()
        self.assertTrue(window.same_ways_switch.isVisible())
        window.same_ways_switch.click()
        self.assertTrue(profiles.same_ways_on(app_config.load_settings(self.path)))
        check_retained_owners()

        window.crossing_page.show_extras(False)
        window._select_page("overview")
        self.settle()
        overview = window.overview_page
        for name in ("k", "jj"):
            self.assertTrue(overview.profile_manage.isVisible())
            menu = overview._profile_menu()
            menu.actions()[0].trigger()
            menu.deleteLater()
            self.settle()
            self.assertTrue(overview.profile_name_row.isVisible())
            overview.profile_name.setText(name)
            save, = (button for button in overview.profile_name_row.findChildren(QPushButton)
                     if button.text() == "Create profile")
            save.click()
            self.assertTrue(overview.profile_name_row.isHidden())
        self.assertEqual([profile["name"] for profile in profiles.profile_list(
            app_config.load_settings(self.path))], ["Desk", "k", "jj"])

        window._select_page("crossing")
        ledger.select("crossing-profile")
        self.settle()
        check_retained_owners()
        module = window.profile_override
        self.assertIs(module.parentWidget(), window.profile_controls)
        self.assertTrue(ledger.sections['profiles'][0].isAncestorOf(window.profile_controls))
        self.assertTrue(ledger.showing_extras)
        self.assertFalse(ledger.main.isVisible())
        self.assertTrue(ledger.extras.isVisible())
        self.assertTrue(module.isVisible())
        bounds = window.profile_controls.contentsRect()
        rectangle = module.rect().translated(module.mapTo(window.profile_controls, QPoint()))
        self.assertTrue(bounds.contains(rectangle),
                        f"content={bounds!r}, module={rectangle!r}, root={window.profile_controls.geometry()!r}, "
                        f"root hint={window.profile_controls.sizeHint()!r}, "
                        f"root minimum={window.profile_controls.minimumSizeHint()!r}, "
                        f"deck={ledger.main.geometry()!r}")
        ledger.select("crossing-ways")
        check_retained_owners()
        window._reflect_ways()
        check_retained_owners()

        ledger.select("crossing-profile")
        window.same_ways_switch.click()
        self.assertFalse(profiles.same_ways_on(app_config.load_settings(self.path)))
        check_retained_owners()
        window._select_page("design")
        window._page_ledgers["design"].select("colour-palette")
        self.settle()
        self.assertFalse(module.isVisible())

    def test_own_ways_availability_survives_inspector_changes_and_remote_refresh(self):
        window = self.window
        window._select_page("crossing")
        ledger = window.crossing_page
        for older_note, remote in ((False, False), (True, False), (True, True), (True, False)):
            with self.subTest(older_note=older_note, remote=remote), mock.patch.object(
                    window, "_profile_remote", return_value=remote):
                window._profile_older_note = older_note
                ledger.show_extras(False)
                ledger.select("crossing-ways")
                window._reflect_ways()
                self.settle()
                self.assertFalse(window.profile_override.isVisible())
                ledger.select("crossing-profile")
                self.settle()
                available = older_note and not remote
                self.assertEqual(window.profile_override.isVisible(), available)
                self.assertFalse(ledger.main.isVisible())
                self.assertTrue(ledger.extras.isVisible())
                self.assertTrue(ledger.showing_extras)
                self.assertTrue(ledger.extras.isAncestorOf(window.profile_override))
                window._reflect_ways()
                self.settle()
                self.assertEqual(window.profile_override.isVisible(), available)

    def test_action_editor_keeps_its_unsaved_draft_when_inspector_changes(self):
        from core.beam_editor import FlowEditor

        ledger = self.window.features_page
        self.window._select_page("features")
        ledger.select("beam")
        editor = self.window.beam_settings_page
        self.assertTrue(editor._open_editor(FlowEditor(), None, 0, set_id="synthetic-set", bindings={}))
        editor.name.setText("Synthetic unsaved draft")
        self.assertTrue(editor._is_dirty())

        ledger.select("input-mode")
        ledger.select("beam-draft")

        self.assertEqual(editor.name.text(), "Synthetic unsaved draft")
        self.assertTrue(editor._is_dirty())
        self.assertIsNotNone(editor.editor)

    def test_beam_activation_library_and_drafts_have_separate_rows(self):
        self.window._select_page("features")
        ledger = self.window.features_page
        records = [(item, capability) for item, capability in ledger._records
                   if capability.key in {"beam", "beam-library", "beam-draft"}]
        self.assertEqual([capability.key for _item, capability in records], ["beam", "beam-library", "beam-draft"])
        if not hasattr(ledger, 'register'):
            self.assertTrue(records[0][1].controls.isAncestorOf(self.window.beam_settings_page))
        else:
            self.assertIs(records[0][1].controls, self.window.beam_settings_page)
        self.assertFalse(self.window.beam_settings_page.capture_toggle.isChecked())
        ledger.select("beam")
        self.settle()
        if not hasattr(ledger, 'register'):
            self.assertEqual(ledger._active_capability.key, "beam")
        else:
            self.assertIsNone(ledger._active_capability)
        for item, capability in records:
            self.assert_flat_row(ledger, item, capability)
        if not hasattr(ledger, 'register'):
            self.assertTrue(self.row(ledger, "beam")[1].controls.isAncestorOf(
                self.window.beam_settings_page))
        else:
            self.assertIs(self.row(ledger, "beam")[1].controls, self.window.beam_settings_page)
        self.assertTrue(self.window.beam_settings_page.isVisible())
        self.assertTrue(self.window.beam_settings_page.library_module.isVisible())
        ledger.select("beam-library")
        self.settle()
        self.assertTrue(self.window.beam_settings_page.library_module.isVisible())
        self.assertTrue(self.window.beam_settings_page.capture_toggle.isVisibleTo(ledger))
        self.assertFalse(self.window.beam_settings_page.library_feature.isAncestorOf(
            self.window.beam_settings_page.capture_toggle))

    def test_disabled_beam_has_no_feature_capability(self):
        with mock.patch.object(feature_flags, "BEAM_ENABLED", False):
            self.assertIsNone(self.window._beam_capability(app_config.load_config(self.path)))

    def test_feature_jobs_keep_separate_control_owners_without_changing_saved_values(self):
        before = self.path.read_bytes()
        self.window._select_page("crossing")
        ledger = self.window.crossing_page
        controls = {
            "crossing-overview": self.window.atlas_canvas,
            "crossing-ways": self.window.crossing_ledger,
            "home-shortcut": self.window.home_chord_recorder,
            "desktop-shortcuts": self.window.local_actions_module.numbered_recorder,
            "desktop-permissions": self.window.local_actions_module.accept_remote,
        }
        for key, control in controls.items():
            with self.subTest(key=key):
                self.window._select_feature_capability(key)
                self.settle()
                if key == "crossing-ways":
                    owner = ledger.sections["ways"][0]
                    if not hasattr(ledger, 'register'):
                        self.assertTrue(ledger._active_capability.controls.isAncestorOf(control))
                        self.assertTrue(owner.isAncestorOf(control))
                    else:
                        self.assertIs(ledger._active_capability.controls, self.window.profile_ledger_module)
                        self.assertTrue(owner.isAncestorOf(self.window.profile_ledger_module))
                else:
                    owner = (self.window.crossing_stage if key == "crossing-overview"
                             else self.window.settings_destinations['crossing', 'desktop-actions'][0] if key == 'desktop-shortcuts'
                             else ledger._active_capability.controls)
                self.assertTrue(owner is control or owner.isAncestorOf(control))
        self.window._select_feature_capability('fullscreen-hold')
        self.settle()
        self.assertTrue(self.window.crossing_page.sections['guard'][0].isAncestorOf(self.window.hold_switch))
        self.assertEqual(self.window.hold_switch.isVisibleTo(self.window.crossing_page),
                         feature_ledger.is_available(self.window.features_page.fullscreen_row))
        self.window._select_page("features")
        for key, control in (("media-keys", self.window.route_media_target),
                             ("idle-pointer", self.window.pointer_switch)):
            page = self.window.features_page
            page.select(key)
            self.settle()
            item, capability = next((item, cap) for item, cap in page._records if cap.key == key)
            if not hasattr(page, 'register'):
                from grouped_settings import OptionRow
                self.assertTrue(page.isAncestorOf(control))
                self.assertTrue(any(row.isAncestorOf(control)
                                    for row in page.findChildren(OptionRow)))
                self.assertEqual(control.isVisibleTo(page), feature_ledger.is_available(capability.controls))
                continue
            inline = page._inline_controls.get(item)
            header = page._header_toggles.get(item)
            available = feature_ledger.is_available(capability.controls)
            if not available and control.isHidden():
                self.assertTrue(item.isHidden())
                self.assertTrue(capability.controls.isAncestorOf(control))
                self.assertNotIn(control, page.row_controls(item))
            elif header is not None and header[0] is control:
                self.assertIs(capability.toggle, control)
                owners = (page.register.viewport(),)
                if inline is not None:
                    owners += (inline[0].control_well,)
                self.assertIn(control.parentWidget(), owners)
            else:
                owner = inline[0] if inline is not None else capability.controls
                self.assertTrue(owner is control or owner.isAncestorOf(control))
            self.assertEqual(control.isVisibleTo(page), available)
        self.assertEqual(self.path.read_bytes(), before)

    def test_zone_disclosure_cancels_a_hidden_desktop_trigger_recorder(self):
        self.window._select_page("crossing")
        self.window.crossing_page.select("desktop-actions")
        self.settle()
        control = self.window.local_actions_module
        if not hasattr(self.window.crossing_page, 'register'):
            from PySide6.QtTest import QTest
            from grouped_settings import DisclosureRow
            row, = (row for row in self.window.crossing_page.findChildren(DisclosureRow)
                    if row.title.text() == "Where or how this action starts")
            row.set_open(True)
            control.hotkey._toggle()
            self.assertTrue(control.hotkey.armed)
            row.set_open(False)
            self.assertFalse(control.hotkey.armed)
            return
        disclosure, = (button for button in control.findChildren(QPushButton)
                       if button.text() == "Where or how this action starts")
        disclosure.click()
        control.hotkey._toggle()
        self.assertTrue(control.hotkey.armed)
        disclosure.click()
        self.assertFalse(control.hotkey.armed)

    def test_unavailable_feature_row_and_empty_group_are_hidden(self):
        ledger = self.window._page_ledgers["design"]
        self.assertNotIn("trackpad-feedback", [capability.key for _item, capability in ledger._records])
        ledger = self.window.features_page
        item, beam = next((item, capability) for item, capability in ledger._records
                          if capability.key == "beam")
        if not hasattr(ledger, 'register'):
            kvm_bridge_win.feature_ledger.set_available(beam.controls, False)
            self.settle()
            self.assertTrue(item.isHidden())
            kvm_bridge_win.feature_ledger.set_available(beam.controls, True)
            self.settle()
            self.assertFalse(item.isHidden())
            return
        self.assertFalse(ledger._group_roots)
        kvm_bridge_win.feature_ledger.set_available(beam.controls, False)
        self.settle()
        self.assertTrue(item.isHidden())
        kvm_bridge_win.feature_ledger.set_available(beam.controls, True)
        self.assertFalse(item.isHidden())

    def test_phone_and_computer_pairing_stay_on_their_exact_pages(self):
        self.window._select_page("mobile")
        self.settle()
        self.assertEqual(self.window._page, "mobile")
        self.assertTrue(self.window.mobile_page.pair_button.isVisible())
        self.assertFalse(self.window.machines.pair_button.isVisible())
        self.assertEqual([row.name.text() for row in self.window.phone_machines.rows.values()], ["Synthetic phone"])
        self.assertNotIn("Synthetic phone", [row.name.text() for row in self.window.machines.rows.values()])
        self.window.mobile_page.pair_button.click()
        self.settle()
        self.assertEqual(self.window._pairing_owner, "phone")
        self.assertIs(self.window.pocket_pairing.parentWidget(), self.window.mobile_page.connection_module)
        self.assertTrue(self.window.pocket_pairing.isVisible())
        self.assertIsNotNone(self.window.pairing.code)
        self.assertIn(self.window.pairing.code, self.window.pocket_pairing.manual.text())
        self.window.mobile_page.pair_button.click()
        self.assertIsNotNone(self.window.pairing.code)
        self.window.pocket_pairing.cancel_button.click()
        self.assertIsNone(self.window.pairing.code)
        self.assertFalse(self.window.sheet.isVisible())

        self.window._select_page("readiness")
        self.window._select_page("computers")
        self.settle()
        self.assertEqual(self.window._page, "computers")
        self.assertEqual(self.window._inspector_source, "computers")
        self.assertTrue(self.window.machines.pair_button.isVisible())
        self.assertFalse(self.window.mobile_page.pair_button.isVisible())
        self.assertEqual([row.name.text() for row in self.window.machines.rows.values()], ["Synthetic computer"])
        self.assertFalse(self.window.phone_machines.isVisible())
        self.window.machines.pair_button.click()
        self.settle()
        computer_owner = self.window._page_ledgers["computers"]
        self.assertIs(self.window.sheet.parentWidget(), computer_owner)
        self.assertEqual(computer_owner.layout().indexOf(self.window.sheet) + 1,
                         computer_owner.layout().indexOf(computer_owner.sections["paired"]))
        self.assertTrue(self.window.sheet.isVisible())
        self.assertEqual(self.window._pairing_owner, "computer")
        self.window.sheet.show_button.click()
        self.assertTrue(self.window.sheet.code_showing)
        self.window.machines.pair_button.click()
        self.assertFalse(self.window.sheet.isVisible())

    def test_nearby_and_repair_restore_attached_pairing_owner_after_phone_pairing(self):
        self.window._pair_mobile()
        self.settle()
        self.window._select_page("features")
        with mock.patch.object(self.window.pairing, "begin_nearby") as begin:
            self.window._start_nearby()
        begin.assert_called_once_with()
        self.settle()
        owner = self.window._page_ledgers["computers"]
        self.assertIs(self.window.sheet.parentWidget(), owner)
        self.assertEqual(owner.layout().indexOf(self.window.sheet) + 1,
                         owner.layout().indexOf(owner.sections["paired"]))
        self.assertTrue(self.window.sheet.isVisible())
        self.assertEqual(self.window._page, "computers")
        with mock.patch.object(self.window.pairing, "begin_nearby") as begin:
            self.window._start_nearby()
        begin.assert_called_once_with()
        self.settle()
        self.assertIs(self.window.sheet.parentWidget(), owner)
        self.assertTrue(self.window.sheet.isVisible(), "reparenting an already open sheet must show it again")
        computer = next(peer for peer in self.window._peer_entries if peer.get("port") != 0)
        phone = next(peer for peer in self.window._peer_entries if peer.get("port") == 0)
        self.window._pair_mobile()
        self.window._re_pair(computer["token"])
        self.settle()
        self.assertEqual(self.window._pairing_owner, "computer")
        self.assertIs(self.window.sheet.parentWidget(), owner)
        self.assertTrue(self.window.sheet.isVisible())
        self.window._re_pair(phone["token"])
        self.settle()
        self.assertEqual(self.window._page, "mobile")
        self.assertTrue(self.window.pocket_pairing.isVisible())
        self.assertEqual(self.window._pairing_owner, "phone")
        self.assertIs(self.window.pocket_pairing.parentWidget(), self.window.mobile_page.connection_module)
        self.assertIn(self.window.pairing.code, self.window.pocket_pairing.manual.text())

    def test_legacy_destinations_keep_navigation_and_reveal_owned_flat_controls(self):
        routes = {
            "crossing": ("crossing", "crossing", "crossing-overview"),
            "keyboard": ("features", "", "input-mode"),
            "design": ("design", "design", "animation-styles"),
            "beam": ("features", "", "beam"),
            "files": ("transfers", "files", "file-sending"),
            "overview": ("overview", "overview", None),
            "computers": ("computers", "computers", None),
            "connection": ("computers", "connection", "connection"),
        }
        for destination, (navigation, source, capability) in routes.items():
            with self.subTest(destination=destination):
                self.window._select_page(destination)
                self.settle()
                self.assertEqual(self.window._page, navigation)
                if not hasattr(self.window.features_page, 'register') and destination in (
                        "keyboard", "beam", "connection"):
                    expected_source = navigation if destination == 'connection' else destination
                elif not hasattr(self.window.features_page, 'register') and destination == "overview":
                    expected_source = navigation
                else:
                    expected_source = source
                self.assertEqual(self.window._inspector_source, expected_source)
                if capability is not None:
                    ledger = (self.window.features_page if navigation == "features"
                              else self.window._page_ledgers[navigation])
                    if getattr(ledger, "always_open", False):
                        item, record = next((item, record) for item, record in ledger._records
                                            if record.key == capability)
                        self.assert_flat_row(ledger, item, record)
                    else:
                        self.assertEqual(ledger._active_capability.key, capability)
                self.assertIs(self.window.stack.currentWidget(), self.window.stack.widget(
                    self.window._page_indexes[navigation]))

    def test_flat_register_selection_is_inert_and_crossing_keeps_deck_routing(self):
        routes = (
            ("transfers", "file-sending", "files"),
            ("app", "appearance", "app"),
        )
        for page_key, capability_key, inspector_source in routes:
            with self.subTest(page=page_key, capability=capability_key):
                self.window._select_page(page_key)
                ledger = self.window._page_ledgers[page_key]
                ledger.select(next(cap.key for _item, cap in ledger._records if cap.key != capability_key))
                seen = []
                callback = ledger._on_select

                def capture(key, original=callback):
                    seen.append(key)
                    original(key)

                ledger._on_select = capture
                ledger.select(capability_key)
                self.settle()

                self.assertEqual(self.window._page, page_key)
                self.assertEqual(self.window._inspector_source, inspector_source)
                if not hasattr(ledger, 'register'):
                    self.assertEqual(seen, [capability_key])
                    item, capability = next((item, capability) for item, capability in ledger._records
                                            if capability.key == capability_key)
                    self.assert_flat_row(ledger, item, capability)
                    self.assert_retained_owner(ledger, item, capability)
                    self.assertTrue(capability.controls.isVisibleTo(ledger))
                    continue
                self.assertEqual(seen, [])
                self.assertIsNone(ledger.register.currentItem())
                self.assertEqual(self.window._active_inspector, page_key)
                item, capability = next((item, capability) for item, capability in ledger._records
                                        if capability.key == capability_key)
                self.assert_flat_row(ledger, item, capability)
                self.assertEqual(item.data(0, Qt.ItemDataRole.UserRole).key, capability_key)
                self.assert_retained_owner(ledger, item, capability)

        self.window._select_page("crossing")
        ledger = self.window.crossing_page
        ledger.select("crossing-profile")
        seen = []
        callback = ledger.on_select

        def capture_feature(key, original=callback):
            seen.append(key)
            original(key)

        ledger.on_select = capture_feature
        ledger.select("crossing-overview")
        self.settle()
        self.assertEqual(seen, ["crossing-overview"])
        self.assertIs(type(seen[0]), str)
        self.assertEqual(self.window._page, "crossing")
        self.assertEqual(self.window._active_inspector, "crossing-overview")

    def test_leaving_flat_features_and_switching_crossing_decks_cancel_recorders(self):
        self.window._select_page("features")
        self.window.features_page.select("input-mode")
        self.window.ignored_recorder._toggle()
        self.assertTrue(self.window.ignored_recorder.armed)

        self.window.features_page.select("pointer-speed")
        if not hasattr(self.window.features_page, 'register'):
            self.assertFalse(self.window.ignored_recorder.isVisible())
            self.window._select_page("crossing")
            self.assertFalse(self.window.ignored_recorder.armed)
            self.assertEqual(self.window._page, "crossing")
            self.assertEqual(self.window._inspector_source, "crossing")
            self.window.crossing_page.select("desktop-actions")
            recorder = self.window.local_actions_module.hotkey
            recorder._toggle()
            self.assertTrue(recorder.armed)
            self.window.crossing_page.select("keyboard-shortcut")
            self.assertFalse(recorder.armed)
            self.assertFalse(self.window.sender.jump_recording)
            return
        self.assertTrue(self.window.ignored_recorder.armed)
        self.assertEqual(self.window._page, "features")
        self.assertEqual(self.window._inspector_source, "")
        self.assertTrue(self.window.ignored_recorder.armed)
        self.window._select_page("crossing")
        self.assertFalse(self.window.ignored_recorder.armed)
        self.assertEqual(self.window._page, "crossing")
        self.assertEqual(self.window._inspector_source, "crossing")

        self.window._select_page("crossing")
        self.assertFalse(self.window.ignored_recorder.armed)
        self.window.crossing_page.select("desktop-actions")
        recorder = self.window.local_actions_module.hotkey
        recorder._toggle()
        self.assertTrue(recorder.armed)
        self.assertTrue(self.window.sender.jump_recording)

        self.window.crossing_page.select("keyboard-shortcut")

        self.assertFalse(recorder.armed)
        self.assertFalse(self.window.sender.jump_recording)

    def test_closing_a_feature_drawer_cancels_its_armed_recorder(self):
        self.window._select_page("crossing")
        ledger = self.window.crossing_page
        ledger.select("desktop-actions")
        recorder = self.window.local_actions_module.hotkey
        recorder._toggle()
        self.assertTrue(recorder.armed)
        ledger.back_button.click()
        self.assertFalse(recorder.armed)
        self.assertFalse(ledger.showing_extras)
        self.assertEqual(self.window._inspector_source, "crossing")
        ledger.select("desktop-actions")
        self.assertTrue(ledger.showing_extras)
        self.assertEqual(self.window._active_inspector, "desktop-actions")
        self.assertEqual(self.window._inspector_source, "crossing")

    def test_leaving_the_page_cancels_every_desktop_action_recorder(self):
        self.window._select_page("crossing")
        self.window.crossing_page.select("desktop-shortcuts")
        controls = self.window.local_actions_module.shortcuts_module
        recorders = [*controls.findChildren(kvm_bridge_win.widgets.InputRecorder),
                     *controls.findChildren(kvm_bridge_win.widgets.JumpKeyRecorder)]
        self.assertGreaterEqual(len(recorders), 4)
        for recorder in recorders:
            recorder._toggle()
        self.assertTrue(all(recorder.armed for recorder in recorders))

        self.window._select_page("mobile")

        self.assertTrue(all(not recorder.armed for recorder in recorders))

    def test_execution_requires_review_while_drafts_remain_editable(self):
        self.window._select_page("features")
        ledger = self.window.features_page
        ledger.select("beam")
        self.settle()
        page = self.window.beam_settings_page
        self.assertIsNotNone(page.runtime)
        self.assertTrue(any("only after a local review" in label.text().lower()
                            for label in page.runtime_module.findChildren(QLabel)))
        self.assertIs(page.runtime, self.window.beam_endpoint.runtime)
        self.assertFalse(page.run_button.isEnabled())
        self.assertTrue(page.stop_button.isEnabled())
        beam_item, beam = next((item, capability) for item, capability in ledger._records
                               if capability.key == "beam")
        self.assert_flat_row(ledger, beam_item, beam)
        if not hasattr(ledger, 'register'):
            self.assertGreater(beam_item.height(), 0)
        else:
            self.assertGreater(ledger.register.visualItemRect(beam_item).height(), 0)
        self.assertTrue(page.save_draft.isEnabled())
        self.assertEqual(page.save_draft.text(), "Save disabled draft")
        self.assertTrue(any(capability.key == "beam" for _item, capability in ledger._records))

    def test_off_phone_and_effect_specimens_follow_saved_geometry_values(self):
        self.assertTrue(self.window.set_phone_zone(enabled=False, size="xlarge"))
        self.window._select_page("mobile")
        self.settle()
        supported = self.window.phone_zone_state()["supported"]
        self.assertFalse(self.window.mobile_page.phone_zone_enabled.isChecked())
        self.assertEqual(self.window.mobile_page.phone_zone_size.currentData(), 'xlarge')
        self.assertIn("480 × 192", self.window.mobile_page.phone_zone_preview_target.accessibleName())
        self.assertEqual(self.window.mobile_page.phone_zone_preview.isHidden(), not supported)

        self.window.glow_toggle.setChecked(False)
        self.window.size_choice.set_numeric(0.12)
        self.window._apply_look()
        self.assertEqual(app_config.load_config(self.path).effect_size_fraction, 0.12)
        self.window._select_page("design")
        self.window._page_ledgers["design"].select("effect-pace")
        self.settle()
        playback = next(capability for _item, capability in self.window._page_ledgers["design"]._records
                        if capability.key == "effect-pace")
        self.assertTrue(playback.controls.isAncestorOf(self.window.size_choice.view))
        self.assertEqual(self.window.size_choice.numeric_value(), 0.12)
        self.assertEqual(self.window.effect_preview.effect_size_fraction, 0.12)

        return_home = next(capability for _item, capability in self.window.crossing_page._records
                           if capability.key == "return-home")
        # Shake to come home is on by default (core.profiles migration), so turn it off through its real switch first.
        self.assertTrue(self.window.shake_home_switch.isChecked())
        self.assertEqual(return_home.state(), "On")
        self.window.shake_home_switch.setChecked(False)
        self.settle()
        self.assertEqual(return_home.state(), "Off")
        self.assertFalse(return_home.specimen_values()["shake"])
        self.window.shake_home_switch.setChecked(True)
        self.settle()
        self.assertEqual(return_home.state(), "On")
        self.assertTrue(return_home.specimen_values()["shake"])

    def test_mobile_open_sections_handle_legacy_messages_without_a_ledger(self):
        phone_id = protocol.id_text(responder_harness.C)
        self.window._select_page("mobile")
        self.assertNotIn('mobile', self.window._page_ledgers)
        self.assertTrue(self.window.mobile_page.connection_module.isVisible())
        self.assertTrue(self.window.mobile_page.zone_section.isVisible())
        self.assertTrue(self.window.mobile_page.shortcuts_module.isVisible())
        request_id = "00000000-0000-4000-8000-000000000001"
        for kind in phone_layout.LEGACY_WIRE_TYPES:
            self.window._on_phone_layout(phone_id, {"type": kind, "request_id": request_id})

    def test_mobile_shortcuts_save_updates_provider_and_page_and_publishes(self):
        items = [desktop_shortcuts_wire.new_shortcut(
            name, "keyboard", {"key": key, "modifiers": ["primary"]})
            for name, key in (("Copy", "c"), ("Paste", "v"), ("Cut", "x"))]
        with mock.patch.object(self.window.server, "send_shortcuts") as publish:
            stored = self.window.set_mobile_shortcuts(items)
            publish.assert_called_once_with()
        self.assertEqual(stored, {"revision": 1, "shortcuts": items})
        self.assertEqual(self.window.server._shortcuts_provider(), stored)
        self.assertEqual(app_config.load_config(self.path, unpaired_ok=True).mobile_shortcuts, stored)
        self.window.mobile_page.refresh()
        self.window._select_page("mobile")
        self.settle()
        self.assertEqual(self.window.mobile_page.shortcut_rows.count(), 3)
        self.assertEqual(len(self.window.mobile_page._shortcut_document()["shortcuts"]), 3)
        stored["shortcuts"].clear()
        self.assertEqual(len(self.window.mobile_shortcuts()["shortcuts"]), 3)

    def test_mobile_shortcuts_failed_save_does_not_publish_or_change_current_document(self):
        previous = self.window.mobile_shortcuts()
        with mock.patch.object(app_config, "set_mobile_shortcuts", side_effect=app_config.ConfigError("Bad shortcut")), \
                mock.patch.object(self.window.server, "send_shortcuts") as publish:
            with self.assertRaises(app_config.ConfigError):
                self.window.set_mobile_shortcuts([{}])
            publish.assert_not_called()
        self.assertEqual(self.window.mobile_shortcuts(), previous)

    def test_mobile_shortcuts_pairing_gate_prevents_storage_and_publish(self):
        with mock.patch.object(self.window, "_mobile_unlocked", return_value=False), \
                mock.patch.object(app_config, "set_mobile_shortcuts") as save, \
                mock.patch.object(self.window.server, "send_shortcuts") as publish:
            with self.assertRaises(app_config.ConfigError):
                self.window.set_mobile_shortcuts([])
            save.assert_not_called()
            publish.assert_not_called()

    def test_register_reflows_at_narrow_width_and_zoom_without_horizontal_scrolling(self):
        self.window._select_page("features")
        ledger = self.window.features_page
        if not hasattr(ledger, 'register'):
            from grouped_settings import SectionPanel
            for zoom in (1.0, 1.5, 2.0):
                self.window._zoom_view.set_zoom(zoom)
                self.window.resize(480, 300)
                self.settle()
                outer = self.window.stack.currentWidget()
                self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                self.assertTrue(ledger.findChildren(SectionPanel))
                for control in ledger.findChildren(QWidget):
                    if not control.isVisibleTo(ledger) or not isinstance(
                            control, (QAbstractButton, QComboBox, QLineEdit)):
                        continue
                    self.assertGreaterEqual(control.width(), 12)
                    self.assertGreater(control.height(), 8)
                    outer.ensureWidgetVisible(control, 0, 0)
                    self.settle()
                    point = control.mapTo(outer.viewport(), QPoint())
                    self.assertLess(point.y(), outer.viewport().height())
                    self.assertGreater(point.y() + control.height(), 0)
            return
        ledger.select("beam")
        self.settle()
        self.window.resize(1400, 900)
        self.window._zoom_view.set_zoom(1.0)
        self.settle()
        self.assertTrue(ledger.inline_rows)
        self.assertTrue(ledger.splitter.isHidden())
        self.assertTrue(ledger.always_open)
        self.assertIsNone(ledger.register.currentItem())
        item, _capability = self.row(ledger, "beam")
        body = self.row_body(ledger, item)
        self.assertEqual(body.width(), ledger.register.visualItemRect(item).width())

        for zoom in (1.0, 1.5, 2.0):
            with self.subTest(zoom=zoom):
                self.window._zoom_view.set_zoom(zoom)
                self.window.resize(480, 300)
                self.settle()
                self.assertEqual(self.window.minimumWidth(), round(480 * zoom))
                self.assertEqual(self.window.minimumHeight(), round(300 * zoom))
                self.assertEqual(self.window._zoom_view.transform().m11(), zoom)
                self.assertGreaterEqual(self.window._zoom_content.width(), 480)
                self.assertFalse(hasattr(self.window, "page_choice"))
                self.assertTrue(self.window.sidebar.isVisible())
                sidebar = self.window.sidebar
                navigation = sidebar.navigation_scroll
                chrome = (navigation.contentsRect().width() - navigation.viewport().width()
                          if navigation.verticalScrollBar().maximum() > 0 else 0)
                self.assertEqual(sidebar.width(), 56 + chrome)
                self.assertEqual({button.width() for button in sidebar._buttons.values()}, {44})
                self.assertTrue(ledger._narrow)
                self.assertTrue(ledger.splitter.isHidden())
                self.assertFalse(ledger.register_column.isHidden())
                self.assertTrue(ledger.detail_column.isHidden())
                self.assertIsNone(ledger.register.currentItem())
                self.assertEqual(ledger.register.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.assertEqual(ledger.register.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.assertFalse(isinstance(ledger.detail_content.parentWidget(), QScrollArea))
                for item, capability in ledger._records:
                    if item.isHidden():
                        continue
                    self.assert_flat_row(ledger, item, capability)
                    detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
                    if detail_item is not None:
                        slot = ledger.register.itemWidget(detail_item, 0)
                        row = ledger.register.visualItemRect(item)
                        self.assertEqual(slot.width(), row.width())
                        self.assertEqual(slot.mapTo(ledger.register.viewport(), QPoint()).y(), row.bottom() + 1)

    def test_inline_pages_use_only_the_page_scroll_range_without_height_drift(self):
        self.window.resize(1800, 1000)
        if not hasattr(self.window.features_page, 'register'):
            from grouped_settings import SectionPanel
            for page_key in ("crossing", "features", "transfers", "readiness", "app"):
                self.window._select_page(page_key)
                page = self.window.stack.currentWidget()
                self.settle()
                self.assertIsInstance(page, QScrollArea)
                outer = page
                self.assertIs(outer.column_fit.scroll, outer)
                self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                column = outer.column_fit.column
                self.assertIs(column.parentWidget(), outer.widget())
                sections = page.findChildren(SectionPanel)
                for section in sections:
                    self.assertTrue(column.isAncestorOf(section))
                    self.assertLessEqual(section.width(), column.width())
                    self.assertLessEqual(section.width(), tokens.CROSSING_CONTENT_MAX if page_key == "crossing"
                                         else tokens.PAGE_CONTENT_MAX)
                extent = outer.verticalScrollBar().maximum()
                for ledger in self.window._capability_ledgers:
                    ledger.refresh_states()
                self.settle()
                self.assertEqual(outer.verticalScrollBar().maximum(), extent)
            return
        for page_key in ("crossing", "features", "transfers", "readiness", "app"):
            self.window._select_page(page_key)
            ledger = self.window._page_ledgers[page_key]
            self.settle()
            with self.subTest(page=page_key):
                if page_key == "crossing":
                    outer = self.window.crossing_deck_scroll
                    for extras in (False, True):
                        ledger.show_extras(extras)
                        self.settle()
                        deck = ledger.extras if extras else ledger.main
                        self.assertTrue(deck.isVisibleTo(outer))
                        self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                        extent = outer.verticalScrollBar().maximum()
                        for _ in range(10):
                            ledger.refresh_states()
                            self.settle()
                        self.assertEqual(outer.verticalScrollBar().maximum(), extent)
                    continue
                self.assertLessEqual(ledger.width(), 720)
                if page_key == 'readiness':
                    self.assert_grouped_readiness(ledger)
                    continue
                self.assertIsInstance(ledger.detail_column, QScrollArea)
                self.assertFalse(ledger.detail.findChildren(QScrollArea))
                self.assertTrue(ledger.inline_rows)
                self.assertTrue(ledger.detail_column.isHidden())
                self.assertTrue(ledger.splitter.isHidden())
                self.assertEqual(ledger.register.verticalScrollBarPolicy(),
                                 Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.assertTrue(all(item.parent() is None for item, _ in ledger._records))
                for item, _capability in ledger._records:
                    if item.isHidden():
                        continue
                    rect = ledger.register.visualItemRect(item)
                    self.assertGreater(rect.height(), 0)
                    ledger.register.scrollToItem(item)
                    self.settle()
                    self.assertTrue(ledger.register.viewport().rect().intersects(
                        ledger.register.visualItemRect(item)))
                outer = self.window.stack.currentWidget()
                if page_key == "crossing":
                    outer = self.window.crossing_deck_scroll
                extent = outer.verticalScrollBar().maximum()
                for _ in range(10):
                    ledger.refresh_states()
                    self.settle()
                self.assertEqual(outer.verticalScrollBar().maximum(), extent)
                for root, records in ledger._group_roots:
                    self.assertEqual(root.isHidden(), not any(not item.isHidden() for item, _ in records))
                    for item, capability in records:
                        self.assertEqual(item.isHidden(), not kvm_bridge_win.feature_ledger.is_available(
                            capability.controls))

    def test_wide_flat_rows_keep_controls_top_aligned_at_natural_heights(self):
        self.window.resize(1800, 1000)
        if not hasattr(self.window.features_page, 'register'):
            for page_key, capability_key in (("features", "beam"), ("features", "input-mode"),
                                              ("design", "effect-pace")):
                self.window._select_page(page_key)
                page = self.window.features_page if page_key == "features" else self.window._page_ledgers[page_key]
                page.select(capability_key)
                self.settle()
                root, capability = next((root, capability) for root, capability in page._records
                                        if capability.key == capability_key)
                self.assertIs(capability.controls, root)
                owner = mounted_section_owner(page, capability)
                self.assertTrue(owner.isAncestorOf(root))
                self.assertTrue(root.isVisibleTo(owner))
                for control in (root, *root.findChildren(QWidget)):
                    if control.isVisibleTo(owner) and isinstance(
                            control, (QAbstractButton, QComboBox, QLineEdit)):
                        self.assertTrue(control.parentWidget().rect().contains(control.geometry()))
                        natural_height = max(control.sizeHint().height(), control.minimumSizeHint().height(),
                                             control.minimumHeight())
                        self.assertLessEqual(control.height(), natural_height + 1)
            return
        for page_key, capability_key in (
                                         ("features", "beam"),
                                         ("features", "input-mode"),
                                         ("design", "effect-pace")):
            self.window._select_page(page_key)
            ledger = self.window._page_ledgers[page_key]
            ledger.select(capability_key)
            self.settle()
            with self.subTest(page=page_key):
                item, capability = next((item, capability) for item, capability in ledger._records
                                        if capability.key == capability_key)
                self.assert_flat_row(ledger, item, capability)
                row = ledger.register.visualItemRect(item)
                detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
                if detail_item is None:
                    inline = ledger._inline_controls.get(item)
                    control = inline[0].control if inline is not None else capability.controls
                    self.assertTrue(control.parentWidget().rect().contains(control.geometry()))
                    natural_height = max(control.sizeHint().height(), control.minimumSizeHint().height(),
                                         control.minimumHeight())
                    self.assertLessEqual(control.height(), natural_height + 1)
                    continue
                slot = ledger.register.itemWidget(detail_item, 0)
                details = slot.mapTo(ledger.register.viewport(), QPoint())
                self.assertTrue(ledger.inline_rows)
                self.assertTrue(ledger.splitter.isHidden())
                self.assertEqual(details.y(), row.bottom() + 1)
                self.assertEqual(details.x(), row.left())
                self.assertEqual(slot.width(), row.width())
                natural_height = max(capability.controls.sizeHint().height(),
                                     capability.controls.minimumSizeHint().height(),
                                     capability.controls.minimumHeight())
                self.assertEqual(capability.controls.mapTo(slot, QPoint()).y(), 0)
                self.assertLessEqual(capability.controls.height(), natural_height + 1)
                body_height = max(slot.sizeHint().height(), slot.minimumSizeHint().height(),
                                  slot.minimumHeight())
                self.assertLessEqual(slot.height(), body_height + 1)

    def test_compact_phone_open_sections_keep_controls_reachable(self):
        self.window._zoom_view.set_zoom(1.0)
        self.window.resize(480, 300)
        self.window._select_page("mobile")
        self.settle()
        outer = self.window.stack.currentWidget()
        root = self.window.mobile_page
        self.assertTrue(root.connection_module.isVisible())
        self.assertTrue(root.zone_section.isVisible())
        for control in root.findChildren(QWidget):
            if not isinstance(control, (QAbstractButton, QComboBox, QLineEdit)) or not control.isVisibleTo(root):
                continue
            container = control.parentWidget().layout() if control.parentWidget() else None
            if container is None or not self.laid_out(container, control):
                continue
            with self.subTest(control=type(control).__name__):
                outer.ensureWidgetVisible(control, 0, 0)
                self.settle()
                top = control.mapTo(outer.viewport(), QPoint()).y()
                self.assertLess(top, outer.viewport().height())
                self.assertGreater(top + control.height(), 0)

    def test_all_six_pages_keep_selected_controls_usable_and_reachable_at_minimum_and_zoom(self):
        if not hasattr(self.window.features_page, 'register'):
            for zoom in (1.0, 1.5, 2.0):
                self.window._zoom_view.set_zoom(zoom)
                self.window.resize(480, 300)
                for page_key in ("features", "transfers", "readiness", "app"):
                    self.window._select_page(page_key)
                    page = self.window.features_page if page_key == "features" else self.window._page_ledgers[page_key]
                    self.settle()
                    outer = self.window.stack.currentWidget()
                    self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                    for root, capability in page._records:
                        if root.isHidden():
                            continue
                        page.select(capability.key)
                        self.settle()
                        self.assertTrue(page.isAncestorOf(root))
                        self.assertFalse(root.isWindow())
                        for control in (root, *root.findChildren(QWidget)):
                            if not control.isVisibleTo(page) or not isinstance(
                                    control, (QAbstractButton, QComboBox, QLineEdit)):
                                continue
                            self.assertGreaterEqual(control.width(), 12)
                            self.assertGreater(control.height(), 8)
                            outer.ensureWidgetVisible(control, 0, 0)
                            self.settle()
                            point = control.mapTo(outer.viewport(), QPoint())
                            self.assertGreaterEqual(point.x(), -1)
                            self.assertLessEqual(point.x() + control.width(),
                                                 outer.viewport().width() + 1)
                            self.assertLess(point.y(), outer.viewport().height())
                            self.assertGreater(point.y() + control.height(), 0)
            return
        for zoom in (1.0, 1.5, 2.0):
            self.window._zoom_view.set_zoom(zoom)
            self.window.resize(480, 300)
            for page_key in ("features", "transfers", "readiness", "app"):
                self.window._select_page(page_key)
                ledger = self.window._page_ledgers[page_key]
                if page_key == 'readiness':
                    self.assert_grouped_readiness(ledger)
                    continue
                for item, capability in ledger._records:
                    if item.isHidden():
                        continue
                    with self.subTest(zoom=zoom, page=page_key, capability=capability.key):
                        ledger.select(capability.key)
                        self.settle()
                        inline = ledger._inline_controls.get(item)
                        if inline is not None:
                            control = inline[0].control
                            self.assertTrue(control.isVisibleTo(ledger))
                            self.assertFalse(item.isExpanded())
                            self.assertGreaterEqual(control.width(), 12)
                            self.assertGreater(control.height(), 8)
                            outer = self.window.stack.currentWidget()
                            outer.ensureWidgetVisible(control, 0, 0)
                            self.settle()
                            point = control.mapTo(outer.viewport(), QPoint())
                            self.assertGreaterEqual(point.x(), -1)
                            self.assertLessEqual(point.x() + control.width(), outer.viewport().width() + 1)
                            self.assertLess(point.y(), outer.viewport().height())
                            self.assertGreater(point.y() + control.height(), 0)
                            self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                            continue
                        self.assert_flat_row(ledger, item, capability)
                        self.assert_retained_owner(ledger, item, capability)
                        self.assertIs(ledger._adapt_timer.parent(), ledger)
                        self.assertTrue(ledger.inline_rows)
                        self.assertTrue(ledger.splitter.isHidden())
                        self.assertTrue(ledger.detail_column.isHidden())
                        self.assertGreaterEqual(self.flat_owner(ledger, item, capability).width(), 200)
                        available = kvm_bridge_win.feature_ledger.is_available(capability.controls)
                        self.assertEqual(capability.controls.isHidden(), not available)
                        self.assertEqual(item.isHidden(), not available)
                        if available:
                            self.assertGreaterEqual(capability.controls.width(), 200)
                        actions = []
                        for control in capability.controls.findChildren(QWidget) if available else ():
                            if not control.isVisibleTo(ledger):
                                continue
                            # Measure against the content of the nearest scroll area that contains the
                            # control; a scroll area's own viewport and bars belong to the next owner up.
                            owner = capability.controls
                            parent = control.parentWidget()
                            while parent is not None and parent is not capability.controls:
                                if isinstance(parent, QScrollArea) and parent.widget() is not None \
                                        and parent.widget().isAncestorOf(control):
                                    owner = parent.widget()
                                    break
                                parent = parent.parentWidget()
                            left = control.mapTo(owner, QPoint()).x()
                            right = control.mapTo(owner, QPoint(control.width(), 0)).x()
                            self.assertGreaterEqual(left, -1, control.objectName())
                            self.assertLessEqual(right, owner.width() + 1, control.objectName())
                            container = control.parentWidget().layout() if control.parentWidget() else None
                            if container is None or not self.laid_out(container, control):
                                # Owner-placed overlays (the Crossing chips' 9 px thirds segments) keep the
                                # fixed geometry their owner draws at every width; only bounds apply.
                                continue
                            if isinstance(control, (QAbstractButton, QComboBox, QLineEdit)):
                                self.assertGreaterEqual(control.width(), 12, control.objectName())
                                self.assertGreater(control.height(), 8, control.objectName())
                                actions.append(control)
                        if actions:
                            final = max(actions, key=lambda widget: widget.mapTo(capability.controls, QPoint()).y())
                            parent = final.parentWidget()
                            outer = self.window.stack.currentWidget()
                            while parent is not None:
                                if isinstance(parent, QScrollArea):
                                    parent.ensureWidgetVisible(final, 0, 0)
                                parent = parent.parentWidget()
                            self.settle()
                            point = final.mapTo(outer.viewport(), QPoint())
                            owners = []
                            parent = final
                            while parent is not None and parent is not ledger:
                                owners.append((type(parent).__name__, parent.geometry().getRect(),
                                               parent.sizeHint().height(), parent.minimumHeight(),
                                               parent.heightForWidth(parent.width()) if parent.hasHeightForWidth() else None))
                                parent = parent.parentWidget()
                            self.assertLess(point.y(), outer.viewport().height(),
                                            f"control={type(final).__name__}:{final.objectName()}, "
                                            f"bar={outer.verticalScrollBar().value()}/{outer.verticalScrollBar().maximum()}, "
                                            f"register={ledger.register.height()}, detail={ledger.detail.height()}, "
                                            f"row={ledger.register.visualItemRect(item)}, owners={owners}")
                            self.assertGreater(point.y() + final.height(), 0)
                        ledger.select(capability.key)
                        self.settle()
                        self.assertIsNone(ledger.register.currentItem())
                        self.assertEqual(self.app.platformName(), "offscreen")
                        # Resizing the undrawn window can deactivate it; keyboard return starts in an active window.
                        QApplication.setActiveWindow(self.window)
                        self.assertTrue(self.window.isActiveWindow())
                        ledger._show_register()
                        self.settle()
                        self.assertTrue(ledger.register.hasFocus(),
                                        ("active", self.window.isActiveWindow(),
                                         "focus", self.app.focusWidget(),
                                         "content-focus", self.window._zoom_content.focusWidget(),
                                         "scene-focus", self.window._zoom_view.scene().focusItem(),
                                         "policy", ledger.register.focusPolicy()))
                        self.assertIsNone(ledger.register.currentItem())
                        self.assertTrue(ledger.register.isVisible())
                        ledger.register.scrollToItem(item)
                        self.settle()
                        self.assertTrue(ledger.register.visualItemRect(item).intersects(ledger.register.viewport().rect()))

    def test_transfer_send_card_fits_its_adapted_buttons_and_help_inside_the_inspector(self):
        for width in (900, 1300, 2560, 1300):
            self.window.resize(width, 900)
            self.window._select_page("transfers")
            ledger = self.window._page_ledgers["transfers"]
            ledger.select("file-sending")
            self.settle()
            module = self.window.files_page.send_module
            with self.subTest(width=width):
                # Wrapped labels keep their construction-time sizeHint; compare the current width's demand.
                item, capability = next((item, capability) for item, capability in ledger._records
                                        if capability.key == "file-sending")
                self.assert_flat_row(ledger, item, capability)
                content = self.flat_owner(ledger, item, capability)
                content_height = (content.heightForWidth(content.width())
                                  if content.hasHeightForWidth() else content.sizeHint().height())
                module_height = (module.heightForWidth(module.width()) if module.hasHeightForWidth()
                                 else module.sizeHint().height())
                self.assertGreaterEqual(content.height(), content_height)
                self.assertGreaterEqual(module.height(), module_height)
                for control in (self.window.files_page.send_files, self.window.files_page.send_folder,
                                self.window.files_page.paste, self.window.files_page.send_note):
                    rect = control.rect().translated(control.mapTo(module, QPoint()))
                    self.assertTrue(module.contentsRect().contains(rect), control.text())
                note = self.window.files_page.send_note
                self.assertGreaterEqual(note.height(), note.heightForWidth(note.width()))

    def test_beam_library_action_labels_keep_one_line_beside_a_hidden_editor(self):
        from PySide6.QtCore import QRect
        page = self.window.beam_settings_page
        for width in (900, 1300, 2560, 1300):
            self.window.resize(width, 900)
            self.window._select_page("features")
            ledger = self.window.features_page
            ledger.select("beam-library")
            self.settle()
            # An editor retained from another selection must not impose its old width
            # on the visible library's action row.
            page.editor_module.resize(1000, page.editor_module.height())
            page.adapt_to_width(1000)
            self.settle()
            for button in (page.new_action, page.edit_action, page.delete_action):
                with self.subTest(width=width, action=button.text()):
                    room = button.width() - button._chrome()
                    metrics = button.fontMetrics()
                    drawn = metrics.boundingRect(QRect(0, 0, room, 10000),
                                                 int(Qt.TextFlag.TextWordWrap), button.text())
                    self.assertLessEqual(drawn.height(), metrics.height() + 1)
                    self.assertGreaterEqual(button.width(), button.sizeHint().width())

    def test_width_walk_from_default_to_minimum_keeps_every_page_and_control_reachable(self):
        self.window._zoom_view.set_zoom(1.0)
        with mock.patch.object(self.window, "_settings_window_active", return_value=True), \
                mock.patch.object(self.window, "_header_response_time",
                               return_value=("Synthetic computer", None, False)):
            self.window._refresh_window()
            for width in (1100, 1000, 900, 800, 760, 720, 640):
                self.window.resize(width, 740)
                self.settle()
                with self.subTest(width=width):
                    self.assertEqual(self.window.minimumWidth(), 640)
                    self.assertEqual(self.window.width(), width)
                    self.assertTrue(self.window.sidebar.isVisible())
                    self.assertFalse(hasattr(self.window, "page_choice"))
                    self.assertFalse(hasattr(self.window, "quit_button"), "Quit lives in the tray menu (a21578bf2)")
                    expected_sidebar = 56 if width < 680 else 144 if width < 800 else 176
                    self.assertEqual(self.window.sidebar.width(), expected_sidebar)
                    self.assertEqual(self.window.sidebar._rail, width < 680)
                    self.assertTrue(self.window.sidebar.link_led.isVisible())
                    self.assertIn("Synthetic computer", self.window.sidebar.link_led.toolTip())
                    self.assertIn("Synthetic computer", self.window.sidebar.link_led.accessibleName())
                    for page_key in kvm_bridge_win.pages_win.KEYS:
                        button = self.window.sidebar._buttons[page_key]
                        self.assertTrue(button.isVisible())
                        self.assertTrue(button.toolTip())
                        self.assertTrue(button.accessibleName())
                        self.window._select_page(page_key)
                        self.settle()
                        self.assertEqual(self.window.footer_note.isVisible(), page_key != "overview", page_key)
                        outer = self.window.stack.currentWidget()
                        if page_key == "crossing" and not hasattr(self.window.features_page, 'register'):
                            outer = self.window.crossing_deck_scroll
                        elif page_key in ("crossing", "design"):
                            scroll = outer if isinstance(outer, QScrollArea) else outer.findChild(QScrollArea)
                            if scroll is not None:
                                outer = scroll
                        self.assertEqual(outer.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                        if page_key == 'overview':
                            overview = self.window.overview_page
                            self.assertTrue(outer.column_fit.column.isAncestorOf(overview.panel))
                            self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                            for row in overview.rows.values():
                                if not row.isVisibleTo(outer):
                                    # The profile menu and the attention row show only when they apply.
                                    self.assertIn(row, (overview.rows['profile'], overview.rows['readiness']))
                                    continue
                                outer.ensureWidgetVisible(row, 0, 0)
                                self.settle()
                                self.assertTrue(row.isVisibleTo(outer))
                                point = row.mapTo(outer.viewport(), QPoint())
                                self.assertGreaterEqual(point.x(), 0)
                                self.assertLessEqual(point.x() + row.width(), outer.viewport().width())
                                self.assertLess(point.y(), outer.viewport().height())
                                self.assertGreater(point.y() + row.height(), 0)
                            continue
                        if page_key == "log":
                            self.assertTrue(self.window.log_view.isVisibleTo(outer))
                            continue
                        if page_key == 'mobile':
                            self.assertTrue(self.window.mobile_page.isVisibleTo(outer))
                            self.assertLessEqual(self.window.mobile_page.width(), outer.viewport().width())
                            continue
                        if page_key == "audio":
                            self.assertTrue(self.window.audio_page.isVisibleTo(outer))
                            continue
                        if page_key == "computers":
                            owner = self.window._computer_pairing_layout.parentWidget()
                            if not hasattr(self.window.features_page, 'register'):
                                self.assertTrue(owner is self.window.machines
                                                or owner.isAncestorOf(self.window.machines))
                            else:
                                self.assertIs(owner, self.window.machines)
                            self.assertTrue(outer.column_fit.column.isAncestorOf(owner))
                            self.assertTrue(outer.widget().isAncestorOf(owner))
                            self.assertTrue(self.window.machines.isVisibleTo(outer))
                            self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                            for control in owner.findChildren(QWidget):
                                if (not control.isVisibleTo(owner) or
                                        not isinstance(control, (QAbstractButton, QComboBox, QLineEdit))):
                                    continue
                                left = control.mapTo(owner, QPoint()).x()
                                self.assertGreaterEqual(left, -1)
                                self.assertLessEqual(left + control.width(), owner.width() + 1)
                                container = control.parentWidget().layout()
                                if container is None or not self.laid_out(container, control):
                                    continue
                                self.assertGreaterEqual(control.width(), 12)
                                self.assertGreater(control.height(), 8)
                                outer.ensureWidgetVisible(control, 0, 0)
                                self.settle()
                                point = control.mapTo(outer.viewport(), QPoint())
                                self.assertLess(point.y(), outer.viewport().height())
                                self.assertGreater(point.y() + control.height(), 0)
                            continue
                        ledger = (self.window.features_page if page_key == "features"
                                  else self.window._page_ledgers[page_key])
                        self.assertTrue(ledger.isVisibleTo(outer))
                        if page_key == "crossing":
                            for extras in (False, True):
                                ledger.show_extras(extras)
                                self.settle()
                                deck = ledger.extras if extras else ledger.main
                                self.assertTrue(deck.isVisibleTo(outer))
                                self.assertEqual(outer.horizontalScrollBar().maximum(), 0)
                                for control in deck.findChildren(QWidget):
                                    if (control.isVisibleTo(deck) and
                                            isinstance(control, (QAbstractButton, QComboBox, QLineEdit))):
                                        left = control.mapTo(deck, QPoint()).x()
                                        self.assertGreaterEqual(left, 0)
                                        self.assertLessEqual(left + control.width(), deck.width() + 1)
                                        container = control.parentWidget().layout()
                                        if container is None or not self.laid_out(container, control):
                                            continue
                                        self.assertGreaterEqual(control.width(), 12)
                                        self.assertGreater(control.height(), 8)
                            continue
                        if page_key == 'readiness':
                            self.assert_grouped_readiness(ledger)
                            continue
                        if not hasattr(ledger, 'register'):
                            from grouped_settings import SectionPanel
                            self.assertTrue(ledger.findChildren(SectionPanel))
                            for root, capability in ledger._records:
                                self.assert_retained_owner(ledger, root, capability)
                                if root.isHidden():
                                    continue
                                self.assert_flat_row(ledger, root, capability)
                                mount = mounted_section_owner(ledger, capability)
                                for control in (root, *root.findChildren(QWidget)):
                                    if (control.isVisibleTo(mount) and isinstance(
                                            control, (QAbstractButton, QComboBox, QLineEdit))):
                                        container = control.parentWidget().layout() if control.parentWidget() else None
                                        if container is None or not self.laid_out(container, control):
                                            continue
                                        left = control.mapTo(mount, QPoint()).x()
                                        self.assertGreaterEqual(left, -1)
                                        self.assertLessEqual(left + control.width(), mount.width() + 1)
                                        self.assertGreaterEqual(control.width(), 12)
                                        self.assertGreater(control.height(), 8)
                            continue
                        self.assertTrue(ledger.always_open)
                        self.assertIsNone(ledger.register.currentItem())
                        self.assertFalse(ledger.register_column.isHidden())
                        self.assertTrue(ledger.inline_rows)
                        self.assertTrue(ledger.detail_column.isHidden())
                        self.assertTrue(ledger.splitter.isHidden())
                        self.assertIsNone(ledger._active_capability)
                        for item, capability in ledger._records:
                            self.assert_retained_owner(ledger, item, capability)
                            if item.isHidden():
                                continue
                            self.assert_flat_row(ledger, item, capability)
                            inline = ledger._inline_controls.get(item)
                            root = inline[0].control if inline is not None else capability.controls
                            for control in (root, *root.findChildren(QWidget)):
                                if (control.isVisibleTo(ledger) and
                                        isinstance(control, (QAbstractButton, QComboBox, QLineEdit))):
                                    container = control.parentWidget().layout()
                                    if container is None or not self.laid_out(container, control):
                                        continue
                                    self.assertGreaterEqual(control.width(), 12)
                                    self.assertGreater(control.height(), 8)
            # Each resize preserves the current position within its new range. A real clamp
            # becomes the next resize's starting position.
            self.window._select_page("features")
            self.window.resize(900, 420)
            self.settle()
            outer = self.window.stack.currentWidget()
            bar = outer.verticalScrollBar()
            self.assertGreater(bar.maximum(), 0)
            bar.setValue(min(120, bar.maximum()))
            saved = bar.value()
            for width in (800, 720, 640, 560, 480):
                self.window.resize(width, 420)
                self.settle()
                self.assertEqual(bar.value(), min(saved, bar.maximum()))
                saved = bar.value()
