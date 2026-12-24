"""Settings layout acceptance checks, rendered offscreen with Beamer's actual font."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QAccessible, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QAbstractButton, QAbstractItemView, QBoxLayout, QCheckBox, QComboBox, QFrame, QLabel, QPushButton, QStyle,
                               QScrollArea, QStyleOptionButton, QStyleOptionComboBox, QWidget)

import kvm_bridge_win as kvm
import pages_win
import theme
import tokens
import widgets
import feature_ledger
import app_config
from core.tests.audio_page_fixture import switch_on_for
from core import protocol
from core.tests import responder_harness
from grouped_settings import OptionRow
from actions_on_fixture import actions_on_for
from phone_features_fixture import phone_features


WIDTHS = (480, 560, 640, 720, 900, 1100, 1440, 1920)
SCALES = ("1.0", "1.25", "1.5", "2.0")
RENDER_WIDTHS = (480, 640, 900, 1440, 1920)


class NullSignal:
    def connect(self, _callback):
        pass


class NullAction:
    def __init__(self, text=""):
        self._text = text
        self.triggered = NullSignal()

    def text(self):
        return self._text

    def setText(self, text):
        self._text = text

    def setToolTip(self, _text):
        pass

    def setEnabled(self, _enabled):
        pass

    def setVisible(self, _visible):
        pass

    def setChecked(self, _checked):
        pass

    def isChecked(self):
        return False

    def setCheckable(self, _checkable):
        pass

    def deleteLater(self):
        pass


class NullMenu(QObject):
    def screen(self):
        return None

    def removeAction(self, _action):
        pass

    def insertAction(self, _before, _action):
        pass


class NullTray:
    def setToolTip(self, _text):
        pass

    def setIcon(self, _icon):
        pass

    def hide(self):
        pass

    def show(self):
        pass

    def setVisible(self, _shown):
        pass

    def showMessage(self, *_args):
        pass


class SyntheticWindow(kvm.WindowsApplication):
    def __init__(self, *args, **kwargs):
        # Keep Windows shell helpers and secure-desktop probes out of unordered UI fixtures.
        with mock.patch.object(kvm, "_NATIVE_PLATFORM", "offscreen"), \
                mock.patch.object(kvm.desktop_win, "CAN_HIDE_POINTER", False, create=True):
            super().__init__(*args, **kwargs)

    def _listen(self):
        pass

    def _start_sending(self, _config):
        pass

    def _start_receiver(self, _config):
        pass

    def _build_tray(self):
        self.tray = NullTray()
        for name in ("header_action", "open_action", "status_action", "redirect_action",
                     "pause_action", "drive_action", "send_action"):
            setattr(self, name, NullAction())
        self.tray_menu = NullMenu(self)
        self.input_menu = NullMenu(self)


def write_synthetic_settings(folder):
    settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
    settings.update(port=responder_harness.free_port(), appearance="dark", shortcut_arrival=True,
                    check_updates=False)
    first = protocol.id_text(responder_harness.B)
    settings["peers"] = [
        responder_harness.entry(responder_harness.B, "Synthetic workstation with a long machine name", side="right"),
        responder_harness.entry(responder_harness.C, "Synthetic laptop", side="left"),
    ]
    settings["zones"] = [
        {"peer": first, "kind": "part", "parts": ["start", "middle", "end"]},
        {"peer": first, "kind": "corner", "corner": "top_right", "edge": "right"},
    ]
    path = folder / "settings.json"
    app_config.write_settings(path, settings)
    return path


class SettingsLayoutAcceptance(unittest.TestCase):
    def test_media_key_state_uses_the_visible_choice_without_saving(self):
        before = (Path(self.folder.name) / "settings.json").read_bytes()
        self.window._select_page("features")
        ledger = self.window.features_page
        ledger.select("media-keys")
        item, capability = next((item, cap) for item, cap in ledger._records if cap.key == "media-keys")
        for policy, title in (("local", "This computer"), ("follow", "Follow the pointer"),
                              ("send", "Follow the pointer"), ("receive", "This computer")):
            with self.subTest(policy=policy):
                self.window._config.media_policy = policy
                self.window._refresh_key_routes()
                ledger.refresh_states()
                self.settle()
                self.assertEqual(capability.state(), title)
                menu = self.window.route_media_target
                self.assertTrue(item.isAncestorOf(menu))
                self.assertTrue(menu.isVisibleTo(ledger))
                self.assertEqual(menu.currentText(), title)
                self.assertEqual(menu.accessibleName(), "Media keys go to")
                self.assertTrue(self.window.media_receive.isVisibleTo(ledger))
                self.assertEqual(self.window.media_receive.isChecked(), policy in ("receive", "follow"))
                self.assertEqual(self.window._config.media_policy, policy)
        self.assertEqual((Path(self.folder.name) / "settings.json").read_bytes(), before)

    def test_desktop_action_preview_and_wrapped_caption_do_not_overlap(self):
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width, height in ((1300, 800), (900, 640)):
                with self.subTest(appearance=appearance, width=width):
                    self.set_size(width, height)
                    self.window._select_feature_capability("desktop-actions")
                    self.settle()
                    # Desktop actions live in Grouped Crossing's extras (6a6b28799); render that page.
                    self.assertEqual(self.window._page, "crossing")
                    self.assertTrue(self.window.local_actions_module.isVisible())
                    self.window.stack.currentWidget().grab()
                    module = self.window.local_actions_module
                    # Grouped conversion gives the drawing and its caption a row each, so compare
                    # them in the module's coordinates rather than their own parents'.
                    drawing = QRect(module.drawing.mapTo(module, QPoint()), module.drawing.size())
                    caption = QRect(module.preview.mapTo(module, QPoint()), module.preview.size())
                    self.assertGreater(caption.top(), drawing.bottom(),
                        f"drawing={drawing}, caption={caption}")
                    self.assertGreaterEqual(module.preview.height(),
                                            module.preview.heightForWidth(module.preview.width()))

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.page_keys = pages_win.KEYS
        cls.settings_page_keys = tuple(key for key in cls.page_keys if key != "mobile")
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))
        cls.effective_font = cls.app.font()

    def setUp(self):
        actions_on_for(self, "test_desktop_action_preview_and_wrapped_caption_do_not_overlap")
        switch_on_for(self, "test_audio_minimum_exposes_routing_output_and_microphone_before_more")
        self.assertTrue(self.effective_font.family().lower().startswith("hanken"),
                        f"tests must use the bundled Hanken Grotesk font, got {self.effective_font.family()!r}")
        scratch = Path(tempfile.gettempdir())
        scratch.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-layout-acceptance-", dir=scratch)
        folder = Path(self.folder.name)
        self.window = SyntheticWindow(write_synthetic_settings(folder))
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window._select_page(self.page_keys[0])
        self.window.show()
        self.settle()

    def tearDown(self):
        self.window.design_picker.hide()
        self.window.server.stop()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def settle(self):
        for _ in range(7):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def set_size(self, width, height=900):
        self.window.resize(width, height)
        self.settle()

    def page_scroll(self, key):
        self.window._select_page(key)
        self.settle()
        page = self.window.stack.currentWidget()
        # Grouped Crossing (6a6b28799) mounts its scroll area directly in the stack; Design keeps a
        # pinned header above its scroll area.
        return page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)

    def test_overview_summaries_fit_in_the_default_window(self):
        self.assertEqual(self.window.size().toTuple(), (900, 640))
        # This fixture measures the ready Overview. Offscreen Wayland has no permission portal.
        with mock.patch.object(self.window, '_grants_in', return_value=True):
            scroll = self.page_scroll('overview')
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        vertical = scroll.verticalScrollBar()
        self.assertEqual(vertical.value(), 0)
        overview = self.window.overview_page
        from core import overview as model
        # The global profile is no group row: it heads the page and applies to every group.
        kinds = {key: kind for _group, _name, rows in model.GROUPS for key, _caption, kind in rows}
        self.assertEqual(set(overview.controls), {key for key, kind in kinds.items() if kind != 'link'} | {'profile'})
        self.assertEqual(tuple(overview.values), ('computers',))
        self.assertNotIn('readiness', overview.groups)
        self.assertEqual(set(overview.rows), set(kinds) | {'profile', 'computers', 'readiness'})
        self.assertTrue(overview.header.isAncestorOf(overview.rows['profile']))
        rows = sorted(overview.rows.items(), key=lambda item: item[0] != 'computers')
        for key, row in rows:
            if key == 'readiness':
                # The attention row shows only when something needs fixing.
                self.assertFalse(row.isVisibleTo(scroll), key)
                continue
            with self.subTest(row=key):
                self.assertTrue(row.isVisibleTo(scroll))
                if key != 'computers':
                    scroll.ensureWidgetVisible(row, 0, 0)
                    self.settle()
                origin = row.mapTo(scroll.viewport(), QPoint())
                self.assertTrue(scroll.viewport().rect().contains(QRect(origin, row.size())))
                self.assertTrue(row.visibleRegion().contains(row.rect()))
        for value in overview.values.values():
            self.assertTrue(value.text())

    def test_property_controls_keep_text_and_rows_readable_at_minimum_and_default(self):
        for width, height in ((640, 600), (900, 640)):
            self.set_size(width, height)
            for key, _name, _purpose in pages_win.PAGES:
                page = self.page_scroll(key)
                if isinstance(page, QScrollArea):
                    page = page.widget()
                self.settle()
                rows = [row for row in page.findChildren(widgets.FormRow) if row.isVisible()]
                with self.subTest(page=key, size=(width, height)):
                    for row in rows:
                        self.assertGreater(row.height(), 0, row.heading.text())
                        if widgets.balanced_setting_row(row):
                            self.assertGreaterEqual(row._header.height(),
                                max(24, row.holder.minimumSizeHint().height()), row.heading.text())
                            self.assertTrue(row.rect().contains(row._header.geometry()), row.heading.text())
                            if row.holder.summary is not None:
                                self.assertEqual((row.holder.width(), row.holder.height()), (264, 48))
                            else:
                                self.assertGreaterEqual(row.holder.width(), max(1, row.holder.minimumSizeHint().width()))
                                self.assertGreaterEqual(row.holder.height(), max(1, row.holder.minimumSizeHint().height()))
                            body = row.holder.details
                            if not body.isHidden():
                                self.assertIs(body.parentWidget(), row)
                                self.assertTrue(row.rect().contains(body.geometry()), row.heading.text())
                                self.assertGreaterEqual(body.y(), row._header.geometry().bottom() + 1)
                                self.assertTrue(body.rect().contains(row.control.geometry()), row.heading.text())
                        else:
                            self.assertLessEqual(row.height(), 180, row.heading.text())
                        control = row.control
                        if not control.isVisible():
                            continue
                        self.assertGreater(control.width(), 0, row.heading.text())
                        buttons = getattr(control, "buttons", ())
                        for button in buttons:
                            longest_word = max(
                                (button.fontMetrics().horizontalAdvance(word)
                                 for word in button.text().split()), default=0)
                            self.assertGreaterEqual(button.width(), longest_word + 16,
                                                    f"{row.heading.text()}: {button.text()}")
                        if isinstance(control, QAbstractButton) and control.text():
                            self.assertGreaterEqual(control.width(),
                                control.fontMetrics().horizontalAdvance(control.text()) + 20,
                                row.heading.text())
                        if isinstance(control, QComboBox) and control.currentText():
                            self.assert_combo_caption_fits(control)

    def assert_combo_caption_fits(self, control, text=None):
        option = QStyleOptionComboBox()
        control.initStyleOption(option)
        if text is not None:
            option.currentText = text
        self.assertTrue(option.currentText.strip(), "combo caption is empty")
        style = control.style()
        edit = style.subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                    QStyle.SubControl.SC_ComboBoxEditField, control)
        metrics = option.fontMetrics
        ink = metrics.boundingRect(option.currentText)
        self.assertGreaterEqual(edit.height(), ink.height(), "combo caption height is clipped")

        def label_ink(extra_width):
            drawing = QStyleOptionComboBox(option)
            drawing.rect.setWidth(drawing.rect.width() + extra_width)
            image = QImage(drawing.rect.size(), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            painter.setFont(control.font())
            style.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, drawing, painter, control)
            painter.end()
            reference_edit = style.subControlRect(QStyle.ComplexControl.CC_ComboBox, drawing,
                                                  QStyle.SubControl.SC_ComboBoxEditField, control)
            offset = (edit.right() - reference_edit.right()
                      if option.direction == Qt.LayoutDirection.RightToLeft
                      else edit.left() - reference_edit.left())
            return {(x + offset, y) for y in range(image.height()) for x in range(image.width())
                    if image.pixelColor(x, y).alpha()}

        actual = label_ink(0)
        reference = label_ink(max(metrics.horizontalAdvance(option.currentText), ink.width()))
        self.assertTrue(reference, "combo caption has no painted ink")
        # Advance includes unused bearings; the native glyph mask proves whether anything was lost.
        self.assertFalse(reference - actual,
                         f"combo caption clipped: {len(reference - actual)} missing ink pixels")
        self.assertFalse(actual - reference, "combo caption differs from its complete native label")
        self.assertTrue(all(edit.contains(x, y) for x, y in reference),
                        "combo caption ink exceeds its edit field")

    def test_combo_caption_measurement_rejects_clipped_glyphs(self):
        control = QComboBox(self.window)
        control.addItem("WWWWWWWW")
        control.ensurePolished()
        control.resize(control.sizeHint())
        self.assert_combo_caption_fits(control)
        control.resize(control.width() - 2 * control.fontMetrics().horizontalAdvance("W"), control.height())
        with self.assertRaisesRegex(AssertionError, "clipped"):
            self.assert_combo_caption_fits(control)

    def open_design_page(self, width=900, capability="effect-pace"):
        # Effect depth is the Size control inside Playback and placement; no design ledger has had
        # a separate "effect-depth" row, so the old default selected nothing.
        self.page_scroll("design")
        self.window.resize(width, 900)
        self.window._open_design_picker()
        ledger = self.window._page_ledgers["design"]
        self.assertTrue(ledger.select(capability), capability)
        self.finish_motion(ledger)
        return self.window

    def finish_motion(self, root):
        """Grouped disclosures slide open with motion.set_shown; measure only the settled layout."""
        self.settle()
        while any(getattr(view, "_motion_runs", {}).get("shown") for view in root.findChildren(QWidget)):
            QTest.qWait(10)
        self.settle()

    def test_windows_tray_quit_is_accessible_and_keeps_its_shortcut(self):
        self.assertEqual(self.window.quit_shortcut.key().toString(), "Ctrl+Q")
        # Exercise the actual menu without publishing a tray icon to the desktop shell.
        with mock.patch.object(kvm.QSystemTrayIcon, "setVisible"):
            kvm.WindowsApplication._build_tray(self.window)
        menu = self.window.tray.contextMenu()
        action = next(action for action in menu.actions() if action.text() == "Quit Beamer")
        self.assertTrue(action.isEnabled())
        self.assertTrue(action.isVisible())
        accessible = QAccessible.queryAccessibleInterface(menu)
        self.assertIn("Quit Beamer", [accessible.child(index).text(QAccessible.Text.Name)
                                      for index in range(accessible.childCount())])

    def test_wide_registers_start_below_the_instruction_without_a_blank_band(self):
        for width, height in ((900, 640), (2560, 1380)):
            self.set_size(width, height)
            for key in (key for key in self.page_keys
                        if key in self.window._page_ledgers and hasattr(self.window._page_ledgers[key], "register")):
                self.page_scroll(key)
                ledger = self.window._page_ledgers[key]
                with self.subTest(size=(width, height), page=key):
                    # The instruction may wrap, but must never consume the spare window height.
                    self.assertLessEqual(ledger.register.mapTo(ledger, QPoint()).y(), 60)

    def test_beta2_records_900x640_register_mobile_and_specimen_geometry(self):
        self.set_size(900, 640)
        self.window._select_page("features")
        ledger = self.window.features_page
        ledger.select("media-keys")
        self.settle()
        feature_scroll = self.window.stack.currentWidget()
        # Grouped Keyboard and mouse (f05af31a1) has no register: its rows are mounted widgets in
        # the page's own scroll area, so their geometry is recorded against that viewport.
        register_rows = []
        for item, capability in ledger._records:
            if item.isHidden():
                continue
            rect = QRect(item.mapTo(ledger, QPoint()), item.size())
            page_rect = QRect(item.mapTo(feature_scroll.viewport(), QPoint()), item.size())
            register_rows.append({
                "key": capability.key,
                "rect": [rect.x(), rect.y(), rect.width(), rect.height()],
                "fully_inside_viewport": ledger.rect().contains(rect),
                "rect_in_page_viewport": [page_rect.x(), page_rect.y(), page_rect.width(), page_rect.height()],
                "fully_inside_page_viewport": feature_scroll.viewport().rect().contains(page_rect),
            })
        mobile_scroll = self.page_scroll("mobile")
        pair_button = self.window.mobile_page.pair_button
        pair_rect = QRect(pair_button.mapTo(mobile_scroll.viewport(), QPoint()), pair_button.size())
        specimen_rect = feature_ledger.CapabilitySpecimen._design_frame_rect(
            QRectF(0, 0, 240, 80), 20)
        caption_top = 80 - 4 - theme.font(theme.TYPE["note"], 500).pointSizeF() * 1.6
        evidence = {
            "window": [self.window.width(), self.window.height()],
            "register": {
                "viewport": [ledger.width(), ledger.height()],
                "page_viewport": [feature_scroll.viewport().width(), feature_scroll.viewport().height()],
                "page_scroll": [feature_scroll.verticalScrollBar().value(),
                                feature_scroll.verticalScrollBar().maximum()],
                "rows": register_rows[:3],
            },
            "mobile_pair_button": {
                "rect_in_viewport": [pair_rect.x(), pair_rect.y(), pair_rect.width(), pair_rect.height()],
                "viewport": [mobile_scroll.viewport().width(), mobile_scroll.viewport().height()],
                "fully_inside_viewport": mobile_scroll.viewport().rect().contains(pair_rect),
            },
            "design_specimen": {
                "frame_rect": [specimen_rect.x(), specimen_rect.y(), specimen_rect.width(), specimen_rect.height()],
                "caption_top": caption_top,
                "gap": caption_top - specimen_rect.bottom(),
            },
        }
        destination = os.environ.get("BEAMER_BETA2_GEOMETRY_OUT")
        if destination:
            Path(destination).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        self.assertGreaterEqual(evidence["design_specimen"]["gap"], 0)
        self.assertTrue(evidence["mobile_pair_button"]["fully_inside_viewport"])

    def test_compact_documents_release_space_after_long_to_short_inspectors(self):
        self.set_size(900, 640)
        # The Design page is one long scroll by design: its preview and picker sit above the ledger.
        for key in (key for key in self.page_keys
                    if key not in ("design", "crossing") and key in self.window._page_ledgers):
            scroll = self.page_scroll(key)
            ledger = self.window._page_ledgers[key]
            # Grouped pages (f05af31a1, 9b8133da6) have no inspector: every row stays mounted and long
            # help opens in place in a disclosure. Selecting each row, then opening every disclosure,
            # must leave nothing behind once they fold again.
            ledger.collapse_all()
            self.finish_motion(ledger)
            short_document = scroll.widget().height()
            short_range = scroll.verticalScrollBar().maximum()
            selected = []
            for item, capability in ledger._records:
                if item.isHidden():
                    continue
                self.assertTrue(ledger.select(capability.key), capability.key)
                self.finish_motion(ledger)
                for control in feature_ledger.row_controls(item):
                    self.assertTrue(control.isVisibleTo(ledger), (key, capability.key))
                selected.append(capability.key)
            for disclosure in getattr(ledger, "disclosures", ()):
                if disclosure.isVisibleTo(ledger) and disclosure.has_content:
                    disclosure.set_open(True)
            self.finish_motion(ledger)
            long_document = scroll.widget().height()
            ledger.collapse_all()
            self.finish_motion(ledger)
            with self.subTest(page=key, rows=len(selected)):
                self.assertTrue(selected, f"{key} has no visible rows")
                self.assertAlmostEqual(scroll.widget().height(), short_document, delta=2)
                self.assertAlmostEqual(scroll.verticalScrollBar().maximum(), short_range, delta=2)
                if long_document - short_document > 100:
                    self.assertLess(scroll.widget().height(), long_document)
                extent = scroll.verticalScrollBar().maximum()
                for _ in range(3):
                    ledger.refresh_states()
                    self.settle()
                    scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
                    self.settle()
                self.assertEqual(scroll.verticalScrollBar().maximum(), extent)

    def test_computers_pair_buttons_share_a_row_at_default_and_minimum_window_sizes(self):
        for width, height in ((900, 640), (640, 600), (1100, 760), (320, 300)):
            with self.subTest(size=(width, height)):
                self.set_size(width, height)
                self.page_scroll("computers")
                ledger = self.window._page_ledgers["readiness"]
                self.window._select_page("computers")
                self.settle()
                machines = self.window.machines
                self.assertTrue(machines.isVisible())
                self.assertEqual(machines.pair_actions.direction(), QBoxLayout.Direction.LeftToRight)
                typed = machines.pair_button.geometry()
                nearby = machines.pair_nearby_button.geometry()
                self.assertEqual(typed.y(), nearby.y())
                self.assertLess(typed.right(), nearby.left())

    def test_window_accepts_640_by_540_minimum_at_every_matrix_cell(self):
        width = max(640, int(os.environ.get("BEAMER_LAYOUT_WIDTH", "640")))
        self.set_size(width, 300)
        self.assertEqual(self.window.width(), width,
                         f"requested {width} DIP but window settled at {self.window.width()} DIP")
        self.assertEqual(self.window.height(), 540)
        self.assertEqual(self.window.minimumSize().toTuple(), (640, 540))
        expected_sidebar = 56 if width < 680 else 144 if width < 800 else 176
        self.assertEqual(self.window.sidebar.navigation_scroll.viewport().width(), expected_sidebar)
        if width < 680:
            self.assertEqual(self.window.sidebar.width(), expected_sidebar)
        self.assertFalse(hasattr(self.window, "page_choice"))
        self.assertTrue(self.window.sidebar.isVisible())

    def test_audio_minimum_exposes_routing_output_and_microphone_before_more(self):
        self.set_size(640, 540)
        scroll = self.page_scroll("audio")
        self.assertEqual(scroll.verticalScrollBar().value(), 0)
        audio = self.window.audio_page
        self.assertTrue(audio.local_row.play_on_combo.isVisibleTo(scroll))
        self.assertTrue(audio.output.isVisibleTo(scroll))
        self.assertTrue(audio.automatic.mic.isVisibleTo(scroll))
        self.assertFalse(audio.more.is_open)
        self.assertFalse(audio.automatic.toggle.isVisibleTo(scroll))
        audio.open_more()
        self.app.processEvents()
        self.assertTrue(audio.automatic.toggle.isVisibleTo(scroll))

    def test_compact_navigation_keeps_44_dip_targets_without_scrollbar_chrome(self):
        sidebar = self.window.sidebar
        scroll = sidebar.navigation_scroll
        scroll.setStyleSheet("QScrollBar:vertical { width: 16px; }")
        # Exercise the sidebar's rail independently of the settings window's minimum.
        self.enterContext(mock.patch.dict(tokens.MIN_WINDOW, windows=(480, 300)))
        self.window.setMinimumSize(480, 300)
        for width, height in ((480, 300), (480, 900), (680, 300), (800, 300), (480, 300)):
            with self.subTest(size=(width, height)):
                self.set_size(width, height)
                viewport = scroll.viewport()
                chrome = scroll.contentsRect().width() - viewport.width()
                if width >= 680:
                    self.assertEqual(viewport.width(), 144 if width < 800 else 176)
                    self.assertEqual(sidebar.width(), viewport.width() + chrome)
                    for button in sidebar._buttons.values():
                        self.assertFalse(button._rail)
                        caption = button._text_rect()
                        self.assertLessEqual(button._caption_layout(caption.width()).boundingRect().height(),
                                             caption.height())
                    continue
                self.assertEqual(scroll.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.assertEqual(chrome, 0)
                self.assertEqual(sidebar.width(), 56)
                current = sidebar._buttons[self.window._page]
                for key, button in sidebar._buttons.items():
                    QTest.keyClick(current, Qt.Key.Key_Return if current is button else Qt.Key.Key_Down)
                    self.settle()
                    self.assertEqual(self.window._page, key)
                    self.assertTrue(button.isChecked())
                    self.assertEqual((button.width(), button.height()), (44, 32))
                    self.assertAlmostEqual(button.mapTo(sidebar, QPoint()).x() + button.width() / 2,
                                           viewport.mapTo(sidebar, QPoint()).x() + viewport.width() / 2, delta=1)
                    self.assertTrue(button.toolTip(), f"{key} lost its accessible page-name tooltip")
                    rectangle = QRect(button.mapTo(viewport, QPoint()), button.size())
                    self.assertTrue(viewport.rect().contains(rectangle))
                    self.assertLessEqual(button.mapTo(sidebar, QPoint(0, button.height())).y(),
                                         sidebar.foot.mapTo(sidebar, QPoint()).y())
                    current = button

    def test_follow_banner_keeps_whole_words_and_stop_following_its_natural_size(self):
        page = self.open_design_page(capability="animation-styles")
        self.window._lock_followed_design({"id": "b" * 32}, "Windows workstation")
        label, button = self.window.follow_banner_label, self.window.stop_follow_button
        words = label.text().split()
        for width in WIDTHS:
            with self.subTest(width=width):
                self.set_size(width)
                page.resize(width, 900)
                self.settle()
                self.assertTrue(self.window.follow_banner.isVisible())
                widest = max(label.fontMetrics().horizontalAdvance(word) for word in words)
                self.assertGreaterEqual(label.width(), widest, "a banner word is wider than its column")
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                natural = button.sizeHint()
                self.assertEqual(button.width(), natural.width(), "Stop following lost its natural width")
                self.assertGreaterEqual(button.height(), natural.height())
                self.assertTrue(self.paints_on_one_line(button), "Stop following wraps or truncates its label")

    @classmethod
    def paints_on_one_line(cls, button):
        """ActionButton paints its label word-wrapped into the content rectangle, so the label has
        to leave slack there; a plain QPushButton never wraps and only has to fit."""
        metrics = button.fontMetrics()
        room = cls.button_text_room(button)
        if not isinstance(button, widgets.ActionButton):
            return metrics.size(Qt.TextFlag.TextShowMnemonic, button.text()).width() <= room
        drawn = metrics.boundingRect(QRect(0, 0, room, 10000), int(Qt.TextFlag.TextWordWrap), button.text())
        return drawn.height() <= metrics.height() + 1 and metrics.horizontalAdvance(button.text()) < room

    @staticmethod
    def button_text_room(button):
        option = QStyleOptionButton()
        button.initStyleOption(option)
        return button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button).width()

    def test_no_button_label_wraps_or_clips_on_any_page(self):
        for width in WIDTHS:
            self.set_size(width)
            for key in self.page_keys:
                scroll = self.page_scroll(key)
                page = scroll if key == "mobile" else scroll.widget()
                for button in page.findChildren(QPushButton):
                    text = button.text()
                    if (not text or not button.isVisibleTo(page) or isinstance(button, widgets._Swatch)
                            or button.property("vernier") in ("page", "foot", "choice")):
                        continue
                    with self.subTest(width=width, page=key, button=text):
                        self.assertTrue(self.paints_on_one_line(button), "the label wraps or clips inside its button")
                        self.assertGreaterEqual(button.height(), 24 if button.property("ledger_quiet") else 28)
                        option = QStyleOptionButton()
                        button.initStyleOption(option)
                        content = button.style().subElementRect(
                            QStyle.SubElement.SE_PushButtonContents, option, button)
                        self.assertGreaterEqual(content.height(), button.fontMetrics().height())
                        if button.property("computer_id"):
                            self.assertIn(button.accessibleName(), button.full_text)
                            self.assertIn(button.full_text, button.toolTip())
                            for state in ("Drives others:", "Can be driven:"):
                                self.assertIn(state, button.accessibleDescription())
                                self.assertIn(state, button.toolTip())

    def test_identify_screens_keeps_its_label_and_stays_inside_the_narrow_page(self):
        for width in (480, 560, 640):
            with self.subTest(width=width):
                self.set_size(width)
                self.page_scroll("crossing")
                self.settle()
                page = self.window.stack.currentWidget()
                button = self.window.identify_button
                self.assertTrue(button.isVisibleTo(page))
                self.assertTrue(self.paints_on_one_line(button))
                self.assertGreaterEqual(button.width(), button.sizeHint().width())
                rectangle = QRect(button.mapTo(page, QPoint()), button.size())
                self.assertGreaterEqual(rectangle.left(), 0)
                self.assertLessEqual(rectangle.right(), page.width())

    def test_send_destination_refits_when_the_column_shrinks_and_grows(self):
        scroll = self.page_scroll('computers')
        for candidate in self.window.machines.rows.values():
            candidate.more.set_open(True)
        self.finish_motion(self.window)
        row = next(row for row in self.window.machines.rows.values()
                   if row.send_input.isVisibleTo(self.window.machines))
        button = row.send_input
        self.assertFalse(self.window.redirect_button.isVisibleTo(self.window))
        for width in (480, 640, 480):
            with self.subTest(width=width):
                self.set_size(width)
                scroll.ensureWidgetVisible(button)
                self.settle()
                self.assertFalse(button.visibleRegion().isEmpty())
                self.assertTrue(self.paints_on_one_line(button))
                self.assertGreaterEqual(button.height(), widgets.MIN_TARGET)
                self.assertTrue(button.accessibleName())
                column = scroll.widget().findChild(QWidget, 'page_column')
                self.assertTrue(column.rect().contains(QRect(button.mapTo(column, QPoint()), button.size())))

    def test_visible_wrapping_labels_fit_their_actual_geometry(self):
        for key in self.page_keys:
            current = self.page_scroll(key)
            page = current if key == "mobile" else current.widget()
            if key == "transfers":
                self.window._page_ledgers[key].select("file-receiving")
                self.window.files_page.destination_note.setPlainText(
                    r"E:\DeveloperCache\build\synthetic-layout-acceptance\tests\profiles"
                    r"\win_app.tests.test_settings_layout_acceptance\Downloads\Beamer")
                self.settle()
                note = self.window.files_page.destination_note
                self.assertEqual(note.toPlainText(), note.accessibleDescription())
                self.assertNotIn("\n", note.displayed_text())
                self.assertLessEqual(note.fontMetrics().horizontalAdvance(note.displayed_text()),
                                     note.contentsRect().width())
            for label in page.findChildren(QLabel):
                # Hidden templates have no rendered geometry to accept.
                if not label.wordWrap() or not label.isVisible():
                    continue
                with self.subTest(page=key, label=label.text()[:40]):
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()),
                                            "wrapped text exceeds the label's actual height")
                    words = label.text().split()
                    widest_word = max((label.fontMetrics().horizontalAdvance(word)
                                       for word in words), default=0)
                    self.assertGreaterEqual(label.contentsRect().width() - 2 * label.margin(), widest_word,
                                            "a word exceeds the label's actual content width")

    def test_effective_dpr_matches_the_scale_of_this_process(self):
        expected = float(os.environ.get("QT_SCALE_FACTOR", "1.0"))
        self.assertAlmostEqual(self.window.devicePixelRatioF(), expected, delta=0.01,
                               msg="Qt must apply the requested DPR once while geometry stays in DIP")

    def test_every_page_uses_the_available_section_width(self):
        width = max(480, int(os.environ.get("BEAMER_LAYOUT_WIDTH", "480")))
        self.set_size(width)
        measurements = {}
        for key in self.settings_page_keys:
            # This measures the ready Overview, whose profile shares the title line; on Wayland the
            # ungranted input portal adds the Readiness alert, which moves the profile below the title.
            if key == 'overview':
                with mock.patch.object(self.window, '_grants_in', return_value=True):
                    scroll = self.page_scroll(key)
            else:
                scroll = self.page_scroll(key)
            page = scroll.widget()
            modules = [module for module in page.findChildren(QFrame)
                       if module.property("vernier") == "module" and module.isVisible()]
            column = page.findChild(QWidget, "page_column")
            self.assertIsNotNone(column, f"{key} has no page column")
            ledger = self.window.features_page if key == "features" else self.window._page_ledgers.get(key)
            if key == 'overview':
                overview = self.window.overview_page
                self.assertTrue(column.isAncestorOf(overview.panel))
                self.assertAlmostEqual(overview.panel.width(), column.width(), delta=1)
                self.assertAlmostEqual(overview.connection.width(), overview.panel.width(), delta=1)
                profile = overview.groups['profile']
                self.assertTrue(profile.isVisibleTo(column))
                self.assertTrue(overview.header.isAncestorOf(profile))
                # The global profile shares the header line with the page title and takes the rest
                # of that line: from beside the title to the column's edge, or to the attention link.
                line = overview.header.layout()
                title = line.itemAt(0).widget()
                header = QRect(overview.header.mapTo(column, QPoint()), overview.header.size())
                self.assertEqual((header.x(), header.width()), (0, column.width()))
                bounds = QRect(profile.mapTo(overview.header, QPoint()), profile.size())
                end = (overview.attention.x() - line.spacing() if overview.attention.isVisibleTo(column)
                       else overview.header.width() - line.contentsMargins().right())
                self.assertAlmostEqual(bounds.x(), title.geometry().right() + 1 + line.spacing(), delta=1)
                self.assertAlmostEqual(bounds.right() + 1, end, delta=1, msg=('overview-group-profile', bounds))
                self.assertTrue(overview.header.rect().contains(bounds), ('overview-group-profile', bounds))
                for row in (overview.rows['profile'], overview.profile_name_row, overview.profile_note):
                    if row.isVisibleTo(profile):
                        self.assertEqual((row.x(), row.width()), (0, profile.width()), row.objectName())
                for group_key, section in overview.groups.items():
                    if group_key != 'profile' and section.isVisibleTo(column):
                        bounds = QRect(section.mapTo(overview.panel, QPoint()), section.size())
                        self.assertTrue(overview.panel.rect().contains(bounds), (section.objectName(), bounds))
                        for row in section.rows:
                            if row.isVisibleTo(section):
                                rect = QRect(row.mapTo(section, QPoint()), row.size())
                                self.assertTrue(section.rect().contains(rect), (section.objectName(), rect))
                for row_key, row in overview.rows.items():
                    if row.isVisibleTo(column):
                        self.assertLessEqual(row.width(), column.width())
                    else:
                        self.assertIn(row_key, ('profile', 'readiness'))
                # The section spans the column. Its paired quick controls can share that section.
                modules = [module for module in modules if not overview.panel.isAncestorOf(module)]
            elif key not in ("audio", "computers"):
                self.assertIsNotNone(ledger, f"{key} has no capability register")
                self.assertTrue(ledger._records, f"{key} has no registered capabilities")
            rects = [(module.mapTo(page, QPoint()).x(), module.width()) for module in modules]
            measurements[key] = rects
            # Grouped columns (caa9aae85) keep the reference layout's own inset at every width, and
            # ColumnFit measures their free width as the scroll area less a scrollbar's width
            # whether or not one shows, so a short page's column does not jump when a bar comes.
            if column.property("grouped_page"):
                free = scroll.contentsRect().width() - scroll.verticalScrollBar().sizeHint().width()
                inset = column.property("content_inset")
                if key == "audio":
                    self.assertIsNone(inset)
                expected = min(tokens.PAGE_CONTENT_MAX, free - 2 * (
                    tokens.GROUPED["column_inset"] if inset is None else inset))
            else:
                inset = 2 * (tokens.PAGE_INSET if page.width() >= 640 else tokens.CARD_PADDING)
                expected = min(tokens.PAGE_CONTENT_MAX, page.width() - inset)
            self.assertAlmostEqual(column.width(), expected, delta=1,
                                   msg=f"{key} column {column.width()} vs {expected} at {width} DIP")
            reading_width = (scroll.contentsRect().width() - scroll.verticalScrollBar().width()
                             if key in pages_win.KEYS else page.width())
            self.assertAlmostEqual(column.x(), (reading_width - expected) / 2, delta=1,
                                   msg=f"{key} column is not centred: {column.geometry().getRect()}")
            if ledger is not None:
                self.assertAlmostEqual(ledger.mapTo(page, QPoint()).x(), column.x(), delta=1)
                self.assertAlmostEqual(ledger.width(), column.width(), delta=1)
            details = self.window.overview_page.connection_details
            grid = self.window.overview_page.fields
            cells = [QRect(module.mapTo(grid, QPoint()), module.size())
                     for module in modules if module.parentWidget() is grid]
            if key == "computers":
                self.assertTrue(cells)
                owner = details.parentWidget()
                margins = owner.layout().contentsMargins()
                self.assertAlmostEqual(details.width(), owner.width() - margins.left() - margins.right(), delta=1)
                self.assertEqual(grid.width(), details.width())
                self.assertEqual(min(cell.left() for cell in cells), 0)
                self.assertEqual(max(cell.right() + 1 for cell in cells), grid.width())
                self.assertLessEqual(max(cell.width() for cell in cells) - min(cell.width() for cell in cells), 1)
            for module, (x, module_width) in zip(modules, rects):
                if module.parentWidget() is grid:
                    self.assertGreaterEqual(x, column.x())
                    self.assertLessEqual(x + module_width, column.x() + column.width() + 1)
                    continue
                # A retained module mounted as a Grouped row's content (9b8133da6) sits inside that
                # row's card, which is the section spanning the column.
                in_card = any(isinstance(row, OptionRow) and row.isAncestorOf(module)
                              for row in page.findChildren(OptionRow))
                if (ledger is not None and ledger.isAncestorOf(module)) or in_card:
                    owner = module.parentWidget()
                    local_x = module.mapTo(owner, QPoint()).x()
                    margins = owner.layout().contentsMargins()
                    available = owner.width() - margins.left() - margins.right()
                    expected_x, expected_width = margins.left(), available
                    if isinstance(owner, widgets.SideBySide) and owner.beside():
                        expected_width = (available - owner.gap) / 2
                        if module is owner.second:
                            expected_x += expected_width + owner.gap
                    self.assertAlmostEqual(local_x, expected_x, delta=1)
                    self.assertAlmostEqual(module_width, expected_width, delta=1)
                    self.assertGreaterEqual(x, column.x())
                    self.assertLessEqual(x + module_width, column.x() + column.width() + 1)
                    continue
                self.assertAlmostEqual(x, column.x(), delta=1,
                                       msg=f"{key} section leading edge {x}; column {column.x()}")
                self.assertAlmostEqual(module_width, column.width(), delta=1,
                                       msg=f"{key} section width {module_width}; column {column.width()}")
            self.assertLessEqual(page.width(), scroll.viewport().width() + 1,
                                 f"{key} document width {page.width()} exceeds viewport {scroll.viewport().width()}")

    def test_form_labels_fit_their_reading_track_in_normal_windows(self):
        first = self.window._peer_entries[0]["id"]
        self.assertIn("Synthetic workstation", self.window.crossing_ledger.rows[first].name.full_text)
        self.assertEqual(self.window.crossing_ledger.accessibleName(), 'How each computer is reached')
        self.assertEqual(self.window.atlas_canvas.accessibleName(), "Crossing layout")
        self.set_size(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        for key in self.settings_page_keys:
            scroll = self.page_scroll(key)
            column = scroll.widget().findChild(QWidget, "page_column")
            if column.width() <= 560:
                continue
            labels = [label for label in column.findChildren(QLabel)
                      if label.property("form_label") or label.objectName() == "form_label"]
            for label in labels:
                if not label.isVisible():
                    continue
                with self.subTest(page=key, label=label.text()):
                    if widgets.balanced_setting_row(label):
                        self.assertTrue(label.wordWrap())
                        self.assertLessEqual(label.heightForWidth(label.width()), label.height(),
                                             f"form label is clipped: {label.text()!r}")
                        row = label.parentWidget()
                        while row is not None and not isinstance(row, widgets.FormRow):
                            row = row.parentWidget()
                        if row is not None:
                            self.assertGreaterEqual(row.height(), max(24, row.holder.minimumSizeHint().height()))
                            if row.holder.summary is not None:
                                self.assertEqual((row.holder.width(), row.holder.height()), (264, 48))
                            else:
                                self.assertGreaterEqual(row.holder.width(), max(1, row.holder.minimumSizeHint().width()))
                                self.assertGreaterEqual(row.holder.height(), max(1, row.holder.minimumSizeHint().height()))
                        continue
                    self.assertLessEqual(label.width(), 180)
                    self.assertLessEqual(label.height(), label.fontMetrics().height() + 2,
                                         f"form label wraps: {label.text()!r}")
                    self.assertLessEqual(label.fontMetrics().horizontalAdvance(label.text()), label.width(),
                                         f"form label is clipped: {label.text()!r}")

    def test_segmented_controls_and_menu_controls_obey_their_caps(self):
        self.set_size(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        measured = 0

        def check_menu(control, column):
            owner = control.parentWidget()
            while owner is not None and getattr(owner, "control", None) is not control:
                owner = owner.parentWidget()
            if owner is not None and getattr(owner, "fill_control", False):
                self.assertGreaterEqual(control.width(), 320)
                self.assertLessEqual(control.width(), owner.width())
                self.assert_combo_caption_fits(control)
                return
            pill = next((well for well in column.findChildren(widgets.SettingValuePill)
                         if well.control is control and well.summary is not None
                         and well.details.isAncestorOf(control)), None)
            if not widgets.balanced_setting_row(control) or pill is None:
                self.assertLessEqual(control.width(), 320)
                return
            self.assertEqual((pill.width(), pill.height()), (264, 48))
            body = pill.details
            row = body.parentWidget()
            header = getattr(row, "_header", None) or getattr(row, "header", None)
            self.assertIsNotNone(header)
            floor = 24 if isinstance(row, widgets.FormRow) else 30
            self.assertGreaterEqual(header.height(), max(floor, pill.minimumSizeHint().height()))
            self.assertTrue(body.isVisibleTo(column))
            self.assertEqual(body.x(), header.x())
            self.assertEqual(body.width(), header.width())
            self.assertGreaterEqual(body.y(), header.y() + header.height())
            self.assertTrue(body.rect().contains(QRect(control.mapTo(body, QPoint()), control.size())))
            self.assertTrue(column.rect().contains(QRect(control.mapTo(column, QPoint()), control.size())))
            self.assert_combo_caption_fits(control)
            option = QStyleOptionComboBox()
            control.initStyleOption(option)
            edit = control.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                                QStyle.SubControl.SC_ComboBoxEditField, control)
            chrome = control.width() - edit.width()
            for index in range(control.count()):
                text = control.itemText(index)
                required = max(option.fontMetrics.horizontalAdvance(text),
                               option.fontMetrics.boundingRect(text).width()) + chrome + 2
                if required <= body.width():
                    self.assert_combo_caption_fits(control, text)

        for key in self.settings_page_keys:
            column = self.page_scroll(key).widget().findChild(QWidget, "page_column")
            if key == 'overview':
                overview = self.window.overview_page
                menus = {'profile'}
                self.assertEqual(set(column.findChildren(QComboBox)), {overview.controls[name] for name in menus})
                for name in menus:
                    if overview.controls[name].isVisibleTo(column):
                        check_menu(overview.controls[name], column)
                self.assertFalse(column.findChildren(widgets._SegmentedView))
                for name, control in overview.controls.items():
                    self.assertIsInstance(control, QComboBox if name in menus else QPushButton if name == 'phones' else QCheckBox)
                for button in overview.links.values():
                    self.assertFalse(button.isCheckable())
                continue
            if key in ("audio", "computers"):
                for control in column.findChildren(QComboBox):
                    if not control.isVisibleTo(column):
                        continue
                    measured += 1
                    with self.subTest(page=key, capability="audio", menu=control.objectName()):
                        check_menu(control, column)
                continue
            ledger = self.window.features_page if key == "features" else self.window._page_ledgers[key]
            # Retained controls of inactive capabilities are hidden and never laid out; measure each
            # capability's controls while they are attached to the detail well.
            for _item, capability in ledger._records:
                ledger.select(capability.key)
                self.settle()
                for control in capability.controls.findChildren(QWidget):
                    if not control.isVisibleTo(column):
                        continue
                    if control.property("segmented_choice") or control.objectName() == "segmented_choice":
                        cap = int(control.property("segment_cap") or 360)
                        measured += 1
                        with self.subTest(page=key, capability=capability.key, control=control.objectName()):
                            self.assertLessEqual(control.width(), cap)
                            for segment in control.findChildren(QAbstractButton):
                                self.assertLessEqual(segment.width(), control.cell_width())
                                self.assertGreaterEqual(segment.height(), segment.heightForWidth(segment.width()))
                    elif isinstance(control, QComboBox):
                        measured += 1
                        with self.subTest(page=key, capability=capability.key, menu=control.objectName()):
                            check_menu(control, column)
        self.assertGreater(measured, 0, "no attached segmented control or menu was measured")

    def test_form_controls_never_overlap_their_labels_and_children_fit_the_column(self):
        self.set_size(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        for key in self.settings_page_keys:
            column = self.page_scroll(key).widget().findChild(QWidget, "page_column")
            for row in column.findChildren(widgets.FormRow):
                if not row.isVisible():
                    continue
                point = row.holder.mapTo(row, QPoint())
                with self.subTest(page=key, label=row.heading.text()):
                    if row._box.direction() == QBoxLayout.Direction.LeftToRight:
                        self.assertGreaterEqual(row.heading.width(),
                                                row.heading.fontMetrics().horizontalAdvance(row.heading.text()))
                        self.assertGreaterEqual(point.x(), row.heading.x() + row.heading.width() + 16)
                    else:
                        self.assertGreaterEqual(point.y(), row.heading.y() + row.heading.height() + 8)
            for child in column.findChildren(QWidget):
                if child.isVisible():
                    x = child.mapTo(column, QPoint()).x()
                    with self.subTest(page=key, child=type(child).__name__):
                        self.assertGreaterEqual(x, 0)
                        self.assertLessEqual(x + child.width(), column.width() + 1)

    def test_mobile_panels_fit_the_workbench_without_horizontal_scroll(self):
        settings = app_config.load_settings(self.window.config_path)
        settings['peers'][-1].update(platform='android', port=0)
        app_config.write_settings(self.window.config_path, settings)
        self.window._after_peers_edit()
        for width in WIDTHS:
            self.set_size(width)
            scroll = self.page_scroll("mobile")
            for module in (self.window.mobile_page.connection_module, self.window.mobile_page.phone_zone_module):
                self.settle()
                page = scroll.widget()
                self.assertLessEqual(page.width(), scroll.viewport().width())
                self.assertTrue(module.isVisible())
                self.assertGreater(module.width(), 0)
                self.assertGreater(module.height(), 0)

    def test_unpaired_mobile_stage_fits_the_complete_window_at_minimum_width(self):
        for width in (self.window.minimumWidth(), *WIDTHS):
            self.set_size(width)
            scroll = self.page_scroll('mobile')
            access = self.window.mobile_access_page
            self.assertTrue(access.download.isVisibleTo(scroll))
            self.assertFalse(self.window.mobile_page.zone_section.isVisibleTo(scroll))
            for child in access.findChildren(QWidget):
                if not child.isVisibleTo(scroll):
                    continue
                left = child.mapTo(scroll.viewport(), QPoint()).x()
                with self.subTest(width=width, control=child.objectName() or type(child).__name__):
                    self.assertGreaterEqual(left, 0)
                    self.assertLessEqual(left + child.width(), scroll.viewport().width())

    def test_effect_library_keeps_family_order_and_card_scrolling(self):
        width = int(os.environ.get("BEAMER_LAYOUT_WIDTH", "320"))
        self.set_size(width)
        self.open_design_page(width)
        choice = self.window.glow_style_choice
        choice.disclosure.setChecked(True)
        choice.category_buttons["All"].click()
        expected = [name for name, _items in choice._family_groups]
        self.assertEqual(list(choice._family_cards), expected)
        self.assertEqual(choice.visible_values(), [key for _name, items in choice._family_groups
                                                    for key, _title, _detail in items])
        self.assertTrue(all(card.minimumSizeHint().height() > 0 for card, _fav, _preview
                            in choice._family_cards.values()))
        self.assertEqual(self.window.effect_preview.height(),
                         round(self.window.preview_frame.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))

    def test_colour_strip_preserves_every_palette_and_stays_inside_the_page(self):
        width = max(480, int(os.environ.get("BEAMER_LAYOUT_WIDTH", "480")))
        self.set_size(width)
        self.open_design_page(width, "colour-palette")
        choice = self.window.glow_colour_choice
        view = choice.view
        from core import colour_catalogue
        packs = colour_catalogue.packs()
        expected = [key for _pack, _name, entries in packs for key, _title in entries]
        self.assertEqual(len(packs), 10)
        self.assertTrue(all(len(entries) == 10 for _pack, _name, entries in packs))
        self.assertEqual(list(choice.values), expected)
        self.assertEqual(list(choice._swatches), expected)
        for index, (_pack, _name, entries) in enumerate(packs):
            choice.pack_picker.setCurrentIndex(index)
            self.settle()
            self.assertEqual([key for key, swatch in choice._swatches.items()
                              if swatch.isVisibleTo(view)], [key for key, _title in entries])
            for key, _title in entries:
                swatch = choice._swatches[key]
                self.assertTrue(choice.canvas.rect().contains(swatch.geometry()), key)
        self.assertIn("custom", choice.mode._buttons)
        self.assertLessEqual(view.width(), view.parentWidget().width())

    def test_design_controls_stay_inside_their_logical_width_caps(self):
        self.set_size(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        self.open_design_page(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")), "effect-pace")
        for choice in (self.window.effect_method_choice, self.window.frame_rate_choice):
            self.assert_combo_caption_fits(choice.view)
            self.assertTrue(choice.view.parentWidget().rect().contains(choice.view.geometry()))
        for control in (self.window.length_choice.view, self.window.size_choice.view):
            self.assertLessEqual(control.width(), control.parentWidget().width())
            self.assertGreaterEqual(control.width(), control.minimumSizeHint().width())
        self.assertLessEqual(self.window.design_follow_choice.width(), 320)

    def test_effect_preview_cache_uses_ceil_logical_size_at_effective_dpr(self):
        scale = float(os.environ.get("QT_SCALE_FACTOR", "1.0"))
        self.set_size(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        self.open_design_page(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        preview = self.window.effect_preview
        preview.grab()
        self.assertIsNotNone(preview._image, "preview still was not rasterised")
        image = preview._image
        self.assertEqual(image.devicePixelRatio(), scale)
        self.assertGreaterEqual(image.width(), __import__("math").ceil(preview.width() * scale))
        self.assertGreaterEqual(image.height(), __import__("math").ceil(preview.height() * scale))

    def test_selected_style_detail_and_length_size_stay_with_style_group(self):
        self.set_size(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        page = self.open_design_page(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")), "effect-pace")
        ledger = self.window._page_ledgers["design"]
        capability = next(capability for _item, capability in ledger._records
                          if capability.key == "effect-pace")
        module_top = capability.controls.mapTo(page, QPoint()).y()
        preview = self.window.effect_preview
        preview_bounds = preview.rect().translated(preview.mapTo(page, QPoint()))
        for widget in (self.window.length_choice.slider, self.window.length_readout,
                       self.window.size_choice.slider, self.window.size_readout):
            self.assertTrue(widget.isVisible(),
                            f"{type(widget).__name__}: hidden={widget.isHidden()}, "
                            f"ledger hidden={ledger.isHidden()}, page={self.window._page}")
            self.assertTrue(capability.controls.isAncestorOf(widget))
            bounds = widget.rect().translated(widget.mapTo(page, QPoint()))
            self.assertGreaterEqual(bounds.top(), module_top)
            self.assertFalse(bounds.intersects(preview_bounds))

    def test_sidebar_selection_tracks_keyboard_focus_and_mouse_click(self):
        self.set_size(int(os.environ.get("BEAMER_LAYOUT_WIDTH", "900")))
        sidebar = self.window.sidebar
        selected = [key for key, button in sidebar._buttons.items() if button.isChecked()]
        self.assertEqual(selected, [self.window._page], "selected sidebar page must match displayed page")
        focused = [key for key, button in sidebar._buttons.items() if button.hasFocus()]
        self.assertTrue(not focused or focused == selected,
                        f"focus must be absent or belong to selected page; got {focused}, selected {selected}")
        target = self.page_keys[-1]
        QTest.mouseClick(sidebar._buttons[target], Qt.MouseButton.LeftButton)
        self.settle()
        selected = [key for key, button in sidebar._buttons.items() if button.isChecked()]
        self.assertEqual(selected, [target])
        focused = [key for key, button in sidebar._buttons.items() if button.hasFocus()]
        self.assertNotIn(target, focused, "pointer selection must not leave a keyboard focus ring")
        QApplication.setActiveWindow(self.window)
        QTest.keyClick(sidebar._buttons[target], Qt.Key.Key_Up)
        self.settle()
        current = self.page_keys[self.page_keys.index(target) - 1]
        selected = [key for key, button in sidebar._buttons.items() if button.isChecked()]
        focused = [key for key, button in sidebar._buttons.items() if button.hasFocus()]
        self.assertEqual(selected, [current], "arrow navigation must switch selected page immediately")
        self.assertEqual(focused, [current], "keyboard focus must follow the selected page")
        QCoreApplication.sendEvent(self.window, QEvent(QEvent.Type.WindowActivate))
        self.settle()
        selected = [key for key, button in sidebar._buttons.items() if button.isChecked()]
        self.assertEqual(selected, [current], "window activation must leave one selected page")

    def test_native_library_keyboard_focus_does_not_change_saved_style(self):
        self.set_size(900)
        page = self.open_design_page()
        choice = self.window.glow_style_choice
        family = next(family for family, entries in choice._family_groups
                      if any(key == choice.value for key, _name, _detail in entries))
        control = choice._family_buttons[family]
        self.assertTrue(control.isVisible())
        saved = choice.value
        QApplication.setActiveWindow(page)
        control.setFocus(Qt.FocusReason.TabFocusReason)
        self.settle()
        self.assertIs(QApplication.focusWidget(), control)
        self.assertEqual(choice.value, saved)
        self.assertTrue(control.isChecked())


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--matrix":
        log_root = ROOT / "win_app" / "renders" / "acceptance-matrix"
        log_root.mkdir(parents=True, exist_ok=True)

        def run_cell(cell):
            width, scale = cell
            env = os.environ.copy()
            env["QT_QPA_PLATFORM"] = "offscreen"
            env["QT_SCALE_FACTOR"] = scale
            env["BEAMER_LAYOUT_WIDTH"] = str(width)
            log_path = log_root / f"width-{width}-scale-{scale}.log"
            with log_path.open("w", encoding="utf-8") as log:
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--case"],
                    env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, text=True,
                )
            output = log_path.read_text(encoding="utf-8", errors="replace")
            count = int(re.search(r"Ran (\d+) tests?", output).group(1)) if re.search(
                r"Ran (\d+) tests?", output) else 0
            failed = re.search(r"FAILED \(([^)]*)\)", output)
            failure_count = sum(int(value) for value in re.findall(
                r"(?:failures|errors)=(\d+)", failed.group(1))) if failed else 0
            return {"cell": cell, "returncode": result.returncode, "tests": count,
                    "failures": failure_count, "log": log_path}

        cells = [(width, scale) for width in WIDTHS for scale in SCALES]
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(run_cell, cells))
        failures = [result for result in results if result["returncode"]]
        print(f"acceptance matrix: cells={len(results)} passed={len(results) - len(failures)} "
              f"failed={len(failures)} tests={sum(result['tests'] for result in results)} "
              f"assertion-failures={sum(result['failures'] for result in results)} "
              f"logs={log_root}")
        if failures:
            print("failed cells: " + ", ".join(
                f"{r['cell'][0]}@{r['cell'][1]}x" for r in failures), file=sys.stderr)
            raise SystemExit(1)
    elif len(sys.argv) == 2 and sys.argv[1] == "--case":
        unittest.main(argv=[sys.argv[0]])
    else:
        unittest.main()
