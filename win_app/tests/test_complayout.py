"""Native Qt regressions for COMPLAYOUT wells, machine rows and settings pages."""

from __future__ import annotations

import json
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT), str(Path(__file__).parent)]

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QBoxLayout, QCheckBox, QScrollArea

import app_config
import motion
import pages_win
import theme
import tokens
import widgets
from core import feature_flags
from core.tests import responder_harness
from render_settings_layout import capture_document
from test_group_controls import Runtime as GroupFixture
import test_settings_layout_acceptance as layout_fixture
import machines_win


# The window cannot be narrower than its minimum, so the narrowest case is the minimum itself.
WIDTHS = (tokens.MIN_WINDOW["windows"][0], 760, 900)


def settle(app):
    for _ in range(8):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        app.processEvents()


def page_document(window):
    current = window.stack.currentWidget()
    scroll = current if isinstance(current, QScrollArea) else current.findChild(QScrollArea)
    return scroll, scroll.widget() if scroll else current


class ComplayoutQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch.object(motion, "reduced", return_value=True))
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory(prefix="complayout-qt-"))
        path = layout_fixture.write_synthetic_settings(Path(self.folder))
        settings = app_config.load_settings(path)
        settings["peers"].append(responder_harness.entry(
            responder_harness.D, "Synthetic Android phone", platform="android", port=0))
        app_config.write_settings(path, settings)
        self.window = layout_fixture.SyntheticWindow(path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window._live = lambda _peer: True
        fixture = GroupFixture()
        self.enterContext(patch.object(self.window.groups, "view", side_effect=fixture.view))
        self.window.machines.groups.refresh(force=True)
        self.window.show()
        settle(self.app)
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.server.stop()
        if self.window.audio_service is not None:
            self.window.audio_service.close()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.close()
        self.window.deleteLater()
        settle(self.app)
        theme.set_dark(True)

    def test_simple_setting_value_pills_fit_button_or_switch_and_keep_callbacks(self):
        state = []
        button = widgets.ActionButton("Synthetic action")
        switch = QCheckBox("Synthetic setting")
        button.clicked.connect(lambda: state.append("action"))
        switch.toggled.connect(state.append)
        for control, expected in ((button, "action"), (switch, True)):
            with self.subTest(control=type(control).__name__):
                well = widgets.SettingValuePill(control)
                well.resize(well.sizeHint())
                well.show()
                settle(self.app)
                surplus_x = well.width() - control.width()
                surplus_y = well.height() - control.height()
                self.assertLessEqual(surplus_x, 21, (surplus_x, surplus_y))
                self.assertLessEqual(surplus_y, 13, (surplus_x, surplus_y))
                QTest.mouseClick(control, Qt.MouseButton.LeftButton)
                self.assertEqual(state[-1], expected)
                well.close()

    def test_every_settings_page_has_compact_simple_wells_and_full_page_renders(self):
        expected = ('overview', 'crossing', 'features', 'design',
                    *(('mobile',) if feature_flags.PHONE_FEATURES else ()),
                    'transfers', 'audio', 'computers', 'readiness', 'app')
        self.assertEqual(tuple(key for key, _title, _purpose in pages_win.PAGES), expected)
        output = os.environ.get("COMPLAYOUT_OUT")
        capture_enabled = os.environ.get("COMPLAYOUT_CAPTURE") == "1"
        destination = Path(output) if output and capture_enabled else None
        if destination:
            destination.mkdir(parents=True, exist_ok=True)
        records, failures = [], []
        keys = [key for key, _title, _purpose in pages_win.PAGES]
        if "parity" in self.window._page_indexes and "parity" not in keys:
            keys.append("parity")
        self.assertEqual(len(keys), len(expected) + 1)  # and the parity page
        for width in WIDTHS:
            self.window.resize(width, 640)
            for appearance in ("light", "dark"):
                self.window._apply_appearance(appearance)
                for key in keys:
                    self.window._select_page(key)
                    settle(self.app)
                    self.assertEqual(self.window.width(), width)
                    scroll, page = page_document(self.window)
                    if scroll:
                        scroll.verticalScrollBar().setValue(0)
                        settle(self.app)
                    measured = []
                    for well in page.findChildren(widgets.SettingValuePill):
                        if not well.isVisibleTo(page) or well.summary is not None:
                            continue
                        control = well.control
                        if not isinstance(control, (widgets.ActionButton, QCheckBox)):
                            continue
                        surplus = [well.width() - control.width(),
                                   well.height() - control.height()]
                        if surplus[0] > 21 or surplus[1] > 13:
                            failures.append(dict(page=key, appearance=appearance, width=width,
                                                 control=type(control).__name__, surplus=surplus))
                        measured.append(dict(control=type(control).__name__, surplus=surplus))
                    record = dict(page=key, appearance=appearance, width=width,
                                  document=[page.width(), page.height()], simple_controls=measured)
                    records.append(record)
                    if destination:
                        stem = f"qt-{key}-{appearance}-{width}"
                        self.assertTrue(capture_document(page).save(str(destination / f"{stem}-page.png")))
                        self.assertTrue(self.window.grab().save(str(destination / f"{stem}-viewport.png")))
        if output:
            Path(output).mkdir(parents=True, exist_ok=True)
            Path(output, "qt-geometry.json").write_text(json.dumps(
                dict(pages=keys, records=records, failures=failures), indent=2) + "\n", encoding="utf-8")
        self.assertEqual([], failures, json.dumps(failures[:20], indent=2))
        self.assertEqual(len(keys) * 6, len(records))

    def test_computer_identity_and_flowing_action_groups_fit_at_both_widths(self):
        self.window._select_page("computers")
        row = next(iter(self.window.machines.rows.values()))
        row.more.set_open(True)
        for width in WIDTHS:
            with self.subTest(width=width):
                self.window.resize(width, 640)
                settle(self.app)
                self.assertTrue(row.name.isVisibleTo(row))
                self.assertTrue(row.word.isVisibleTo(row))
                self.assertTrue(row.facts.isVisibleTo(row))
                self.assertFalse(row.state_pill.isVisibleTo(row))
                self.assertEqual(row.controls.direction(), QBoxLayout.Direction.TopToBottom)
                self.assertTrue(row._computer_primary.isVisibleTo(row))
                self.assertTrue(row._direction_row.isAncestorOf(row.direction_choice))
                # State toggles have their own rows outside the action group.
                self.assertTrue(row._toggles.isAncestorOf(row.pin_address))
                viewing = row.screen_view.parentWidget()
                self.assertIsNotNone(viewing)
                self.assertTrue(viewing.isVisibleTo(row))
                controls = [row._computer_primary, viewing]
                rects = []
                for item in controls:
                    rect = item.rect()
                    rect.moveTopLeft(item.mapTo(row, QPoint()))
                    self.assertTrue(row.rect().contains(rect), (width, rect, row.rect()))
                    rects.append(rect)
                for first, second in zip(rects, rects[1:]):
                    self.assertFalse(first.intersects(second), (width, first, second))

    def test_computer_row_actions_keep_their_existing_callbacks(self):
        self.window._select_page("computers")
        row = next(iter(self.window.machines.rows.values()))
        renamed = []
        row._on_rename = lambda token, text: renamed.append((token, text))
        settle(self.app)
        QTest.mouseClick(row.rename_button, Qt.MouseButton.LeftButton)
        self.assertTrue(row.rename_edit.isVisible())
        row.rename_edit.setText("Renamed workstation")
        QTest.keyClick(row.rename_edit, Qt.Key.Key_Return)
        self.assertEqual(renamed, [(row.token, "Renamed workstation")])

    def test_other_computer_switches_keep_the_shared_setting_rows(self):
        import list_rows
        self.window._select_page('computers')
        row = next(iter(self.window.machines.rows.values()))
        row.shortcut_cycle.show()
        list_rows.balance_switches(row)
        settle(self.app)
        # Grouped cards hold state toggles in label-left OptionRows (13798dffa); balancing
        # must keep that one shared row and not wrap the switch in a second FormRow.
        from grouped_settings import OptionRow
        owners = [form for form in row.findChildren(OptionRow) if form.control is row.shortcut_cycle]
        self.assertEqual(len(owners), 1)
        self.assertEqual(owners[0].title.text(), row.shortcut_cycle.property('setting_caption'))
        self.assertTrue(owners[0].isAncestorOf(row.shortcut_cycle))
        self.assertTrue(row._toggles.isAncestorOf(owners[0]))
        self.assertFalse(any(form.control is row.shortcut_cycle
                             for form in row.findChildren(widgets.FormRow)))
        self.assertTrue(row._direction_row.isAncestorOf(row.direction_choice))
        self.assertTrue(row._toggles.isAncestorOf(row._direction_row))
        self.assertTrue(row._toggles.isAncestorOf(row.pin_address))

    def test_one_and_five_computers_fit_each_card(self):
        settings = app_config.load_settings(self.window.config_path)
        phones = [peer for peer in settings['peers'] if peer['port'] == 0]
        template = next(peer for peer in settings['peers'] if peer['port'] != 0)
        for count in (1, 5):
            peers = []
            for index in range(count):
                peer = copy.deepcopy(template)
                peer.update(id=responder_harness.entry(responder_harness.ident(120 + index), 'x')['id'],
                            token=f'synthetic-complayout-{index}',
                            name=f'Synthetic workstation {index + 1} with a long name')
                peers.append(peer)
            settings['peers'] = phones + peers
            app_config.write_settings(self.window.config_path, settings)
            self.window._refresh_peers()
            self.window._select_page('computers')
            self.assertEqual(len(self.window.machines.rows), count)
            for row in self.window.machines.rows.values():
                row.more.set_open(True)
            for width in WIDTHS:
                self.window.resize(width, 640)
                settle(self.app)
                for row in self.window.machines.rows.values():
                    for action in (row.rename_button, row.direction_choice, row.send_input,
                                   row.pin_address, row.left_out, row.remove_button, row.screen_view):
                        rect = action.rect()
                        rect.moveTopLeft(action.mapTo(row, QPoint()))
                        self.assertTrue(row.rect().contains(rect), (width, action.accessibleName(), rect, row.rect()))


if __name__ == "__main__":
    unittest.main()
