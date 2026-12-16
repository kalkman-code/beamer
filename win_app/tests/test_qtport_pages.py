"""Native Qt render and geometry proof, with synthetic settings and no live services.

BEAMER_QTPORT_RENDERS writes the images and measurements outside the repository.
Run this module alone, with a synthetic HOME and QT_QPA_PLATFORM=offscreen.
"""

from __future__ import annotations

import json
import os
import platform
import sys
import tempfile
import unittest

from core.row_descriptions import SETTINGS_ROW_HEIGHT
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import PySide6

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT), str(Path(__file__).parent)]

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QLabel, QPushButton, QScrollArea,
                               QStyle, QStyleOptionComboBox, QWidget)

import app_config
import motion
import pages_win
import theme
import widgets
from core.tests import responder_harness
from phone_features_fixture import phone_features
from render_settings_layout import capture_document, make_contact_sheet
from test_group_controls import Runtime as GroupFixture
import test_settings_layout_acceptance as layout_fixture


def settle(app):
    for _ in range(8):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        app.processEvents()


def page_parts(window):
    current = window.stack.currentWidget()
    scroll = current if isinstance(current, QScrollArea) else current.findChild(QScrollArea)
    return scroll, scroll.widget() if scroll else current


def segment_caption_fits(combo, room):
    """Measure the label sent to Qt, while the model keeps the full peer name."""
    full = combo.currentText()
    metrics = combo.fontMetrics()
    expected = metrics.elidedText(full, Qt.TextElideMode.ElideRight, room - 2)
    painted = []

    class RecordingPainter(widgets.QStylePainter):
        def drawControl(self, element, option):
            if element == QStyle.ControlElement.CE_ComboBoxLabel:
                painted.append(option.currentText)
            return super().drawControl(element, option)

    with mock.patch.object(widgets, "QStylePainter", RecordingPainter):
        combo.grab()
    return (painted == [expected] and expected.endswith("…") and len(expected) > 1
            and metrics.horizontalAdvance(expected) <= room - 2
            and combo.toolTip() == full and combo.currentText() == full)


def geometry_issues(window, page):
    issues = []
    for ledger in page.findChildren(layout_fixture.kvm.feature_ledger.CapabilityLedgerPage):
        if not ledger.isVisibleTo(page):
            continue
        previous_bottom = -1
        for item, capability in ledger._records:
            if item.isHidden() or item.parent() is not None and item.parent().isHidden():
                continue
            rect = ledger.register.visualItemRect(item)
            if rect.top() < previous_bottom or rect.bottom() >= ledger.register.viewport().height():
                issues.append({"kind": "register_row_clip", "row": capability.key,
                               "top": rect.top(), "bottom": rect.bottom(),
                               "viewport_height": ledger.register.viewport().height(),
                               "row_hint": item.sizeHint(0).height(),
                               "register_height": ledger._register_height})
            previous_bottom = rect.bottom()
    for control in page.findChildren(QWidget):
        if not control.isVisibleTo(page):
            continue
        if isinstance(control, (QPushButton, QComboBox, QLabel)):
            origin = control.mapTo(page, QPoint())
            if origin.x() < -1 or origin.x() + control.width() > page.width() + 1:
                issues.append({"kind": "horizontal_clip", "control": type(control).__name__,
                               "text": control.currentText() if isinstance(control, QComboBox) else control.text(),
                               "left": origin.x(), "width": control.width(), "page_width": page.width()})
        if isinstance(control, QPushButton) and control.text():
            if control.property("vernier") in ("page", "foot", "choice"):
                continue
            if not layout_fixture.SettingsLayoutAcceptance.paints_on_one_line(control):
                issues.append({"kind": "button_text", "text": control.text(),
                               "width": control.width(), "height": control.height()})
        elif isinstance(control, QComboBox) and control.currentText():
            option = QStyleOptionComboBox()
            control.initStyleOption(option)
            room = control.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                QStyle.SubControl.SC_ComboBoxEditField, control).width()
            if control.fontMetrics().horizontalAdvance(control.currentText()) > room:
                bar = getattr(window.crossing_page, "segment_bar", None)
                if bar is not None and control is bar.segment_choice and segment_caption_fits(control, room):
                    continue
                issues.append({"kind": "select_text", "text": control.currentText(),
                               "width": control.width(), "room": room})
        elif isinstance(control, QLabel) and control.text() and control.wordWrap():
            required = control.heightForWidth(control.width())
            if required > control.height() + 2:
                issues.append({"kind": "wrapped_text", "text": control.text(),
                               "height": control.height(), "required": required})
    scroll, _ = page_parts(window)
    if scroll and scroll.horizontalScrollBar().maximum() > 0:
        issues.append({"kind": "horizontal_scroll", "maximum": scroll.horizontalScrollBar().maximum()})
    return issues


class QtPortPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.enterClassContext(mock.patch.object(motion, "reduced", return_value=True))
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        if sys.platform.startswith("linux") and not layout_fixture.kvm.platform_parts.WAYLAND:
            desktop = layout_fixture.kvm.platform_parts.desktop
            self.enterContext(mock.patch.object(desktop, "monitors", return_value=responder_harness.MONITORS))
            self.enterContext(mock.patch.object(desktop, "local_display_map", return_value={
                "synthetic-display": responder_harness.MONITORS[0]}))
        self.folder = self.enterContext(tempfile.TemporaryDirectory(prefix="qtport-"))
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
        self.enterContext(mock.patch.object(self.window.groups, "view", side_effect=fixture.view))
        self.window.machines.groups.refresh(force=True)
        self.addCleanup(self.dispose)
        self.window.show()
        settle(self.app)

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

    def test_every_page_renders_at_both_widths_and_appearances(self):
        output = os.environ.get("BEAMER_QTPORT_RENDERS")
        destination = Path(output) if output else None
        if destination:
            destination.mkdir(parents=True, exist_ok=True)
        records, images = [], []
        for width, height in ((1300, 900), (640, 720)):
            self.window.resize(width, height)
            for appearance in ("light", "dark"):
                self.window._apply_appearance(appearance)
                keys = [key for key, _title, _purpose in pages_win.PAGES]
                if "parity" in self.window._page_indexes and "parity" not in keys:
                    keys.append("parity")
                for key in keys:
                    self.window._select_page(key)
                    settle(self.app)
                    scroll, page = page_parts(self.window)
                    if scroll:
                        scroll.verticalScrollBar().setValue(0)
                    settle(self.app)
                    name = f"{key}-{appearance}-{width}"
                    issues = geometry_issues(self.window, page)
                    record = {"page": key, "appearance": appearance, "width": width,
                              "window": [self.window.width(), self.window.height()],
                              "document": [page.width(), page.height()], "issues": issues}
                    records.append(record)
                    def snapshot(state):
                        settle(self.app)
                        records.append(dict(record, state=state, issues=geometry_issues(self.window, page)))
                        if destination:
                            self.assertTrue(capture_document(page).save(str(destination / f"{name}-{state}.png")))
                    if destination:
                        for suffix, widget in (("viewport", self.window), ("page", page)):
                            path = destination / f"{name}-{suffix}.png"
                            raster = widget.grab().toImage() if suffix == "viewport" else capture_document(widget)
                            self.assertFalse(raster.isNull(), name)
                            self.assertTrue(raster.save(str(path)), str(path))
                            if suffix == "viewport":
                                images.append((name, path))
                        if scroll:
                            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
                            settle(self.app)
                            self.assertTrue(self.window.grab().save(str(destination / f"{name}-bottom.png")))
                    print(f"{name}: document={page.width()}x{page.height()}, issues={len(issues)}", flush=True)
                    ledger = self.window._page_ledgers.get(key)
                    if ledger is not None:
                        for _item, capability in ledger._records:
                            if ledger._visible_keys is not None and capability.key not in ledger._visible_keys:
                                continue
                            ledger.select(capability.key)
                            snapshot(capability.key)
                        if key == "design":
                            ledger.select("animation-styles")
                            library = self.window.glow_style_choice
                            library._set_category("All")
                            snapshot("gallery-all")
                            for family in ("Membrane", "Instrument"):
                                library._family_buttons[family].click()
                                snapshot(f"gallery-{family.lower()}")
                            if not library._family_cards["Membrane"][1].isChecked():
                                library._family_cards["Membrane"][1].click()
                            library._set_category("Favourites")
                            snapshot("gallery-favourites")
                            ledger.select("colour-palette")
                            library._select_card_effect("glow")
                            palette = self.window.glow_colour_choice
                            palette.mode._buttons["packs"].click()
                            for index in range(10):
                                palette.pack_picker.setCurrentIndex(index)
                                settle(self.app)
                                self.assertEqual(10, sum(swatch.isVisibleTo(palette.canvas)
                                                         for swatch in palette._swatches.values()))
                                snapshot(f"colour-pack-{index + 1}")
                            palette.mode._buttons["custom"].click()
                            self.window.custom_colour_mode._buttons["solid"].click()
                            self.window.custom_colour_stops[0].setText("0, 128, 255")
                            snapshot("custom-rgb")
                            self.window.custom_colour_mode._buttons["gradient"].click()
                            self.window.custom_colour_stops[1].setText("#FF8000")
                            snapshot("custom-gradient")
                        if hasattr(ledger, "collapse_all"):
                            ledger.collapse_all()
                    if key == "computers":
                        self.window.machines._toggle_groups()
                        snapshot("available-group")
                        self.window.machines._toggle_groups()
        if destination:
            metadata = {"platform": platform.platform(), "python": sys.version,
                        "qt": PySide6.__version__, "qt_platform": self.app.platformName(),
                        "linux_adapter": os.environ.get("XDG_SESSION_TYPE") if sys.platform.startswith("linux") else None,
                        "font": self.app.font().family(), "pages": records}
            (destination / "measurements.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
            make_contact_sheet(images, destination / "contact-sheet.png", "QTPORT native Qt · wide and narrow", columns=4)
        failures = [(record["page"], record["appearance"], record["width"], issue)
                    for record in records for issue in record["issues"]]
        self.assertEqual([], failures, json.dumps(failures, indent=2))

    def test_sender_notices_show_once_in_the_footer_and_open_only_local_settings(self):
        from core import clipboard, key_routes
        window = self.window
        window.tray = mock.Mock()
        window._select_page("features")
        with mock.patch.object(window, "show_window") as show:
            for message, page in (
                (key_routes.refusal_text("volume_up", "not_allowed", "Desk"), None),
                (key_routes.refusal_text("volume_up", "send_disabled", "Desk"), "features"),
                (clipboard.send_problem_text("Sending clipboard is off.", "Desk"), "transfers"),
            ):
                for _ in range(2):
                    window._on_alert("Beamer", message)
                settle(self.app)
                self.assertTrue(window.footer_note.isVisible())
                self.assertEqual(window.footer_note.text(), message)
                window.tray.showMessage.assert_called_once()
                self.assertEqual(window.tray.showMessage.call_args.args[1], message)
                window.tray.showMessage.reset_mock()
                window._open_audio_notification()
                window._open_audio_notification()
                if page:
                    show.assert_called_once_with(page=page, activation_token=None)
                    show.reset_mock()
                else:
                    show.assert_not_called()

    def test_new_page_selection_starts_at_the_top_of_its_content(self):
        self.window.resize(640, 540)
        for outgoing, incoming in (("features", "app"), ("app", "transfers")):
            self.window._select_page(outgoing)
            settle(self.app)
            scroll, _page = page_parts(self.window)
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            settle(self.app)
            self.assertGreater(scroll.verticalScrollBar().value(), 0, outgoing)
            self.window._select_page(incoming)
            settle(self.app)
            incoming_scroll, _page = page_parts(self.window)
            self.assertEqual(incoming_scroll.verticalScrollBar().value(), 0, incoming)

    def test_response_time_readouts_share_live_value_and_disconnect_state(self):
        peer = responder_harness.B
        link = SimpleNamespace(live=lambda: True, response_time_ms=17)
        sender = SimpleNamespace(owner=peer, links=SimpleNamespace(
            up=lambda ident: ident == peer, _link=lambda ident: link if ident == peer else None))
        server = SimpleNamespace(owner=None, links=lambda: set(), response_time_ms=lambda _peer: None)
        with mock.patch.object(self.window, "sender", sender), mock.patch.object(self.window, "server", server):
            for value in (17, 29, None):
                link.response_time_ms = value
                self.window._refresh_response_time("connected", "good")
                self.assertEqual(self.window.round_trip_readout.text(), f"{value} ms" if value is not None else "— ms")
                self.assertTrue(self.window.sidebar.response_time.isHidden())
                self.assertFalse(self.window.round_trip_row.isHidden())
            sender.links.up = lambda _peer: False
            self.window._refresh_response_time("offline", "quiet")
            self.assertEqual(self.window._header_response_time(), ("", None, False))
            self.assertTrue(self.window.round_trip_row.isHidden())

    def test_app_native_pickers_persist_and_zoom_shortcut_stays_in_sync(self):
        self.window._select_page("app")
        for width in (1300, 640):
            self.window.resize(width, 720)
            settle(self.app)
            _scroll, page = page_parts(self.window)
            for picker in (self.window.window_size_choice, self.window.language_choice):
                self.assertIsInstance(picker, QComboBox)
                self.assertTrue(picker.isVisibleTo(page))
                self.assertFalse(picker.isHidden())
                self.assertGreaterEqual(picker.width(), picker.minimumSizeHint().width())
            ends = [picker.mapTo(page, QPoint(picker.width(), 0)).x()
                    for picker in (self.window.window_size_choice, self.window.language_choice)]
            self.assertLessEqual(abs(ends[0] - ends[1]), 1, ends)
            ledger = self.window._page_ledgers["app"]
            clipped_rows = []
            if hasattr(ledger, "register"):
                for item, capability in ledger._records:
                    rect = ledger.register.visualItemRect(item)
                    print(f"App {width} {capability.key}: rect={rect.getRect()} hint={item.sizeHint(0).height()} "
                          f"register={ledger.register.height()} viewport={ledger.register.viewport().height()} "
                          f"computed={ledger._register_height}", flush=True)
                    if rect.bottom() >= ledger.register.viewport().height():
                        clipped_rows.append((capability.key, rect.getRect(), ledger.register.viewport().height()))
            else:
                from grouped_settings import SectionPanel, OptionRow
                sections = set(ledger.sections.values())
                self.assertTrue(sections)
                for section in sections:
                    self.assertIsInstance(section, SectionPanel)
                    self.assertTrue(section.isVisibleTo(page))
                    self.assertTrue(section.rows)
                    previous_bottom = -1
                    for row in section.rows:
                        self.assertIsInstance(row, OptionRow)
                        if row.isHidden():
                            continue
        # Notes and lone controls keep their own height; never crushed below it.
                        self.assertGreaterEqual(row.height(), SETTINGS_ROW_HEIGHT if row.content_only is None else row.minimumSizeHint().height())
                        rect = row.rect().translated(row.mapTo(section, QPoint()))
                        self.assertGreater(rect.top(), previous_bottom)
                        self.assertTrue(section.rect().contains(rect), (width, rect, section.rect()))
                        previous_bottom = rect.bottom()
                    rect = section.rect().translated(section.mapTo(page, QPoint()))
                    if not page.rect().contains(rect):
                        clipped_rows.append((section.title.text(), rect.getRect(), page.rect().getRect()))
            self.assertEqual([], clipped_rows)
        self.window.window_size_choice.setCurrentIndex(self.window.window_size_choice.findData(1.25))
        settle(self.app)
        self.assertEqual(self.window._ui_zoom, 1.25)
        self.assertEqual(app_config.load_settings(self.window.config_path)["ui_zoom"], 1.25)
        self.window._change_zoom(-1)
        settle(self.app)
        self.assertEqual(self.window.window_size_choice.currentData(), 1.1)
        self.assertEqual(app_config.load_settings(self.window.config_path)["ui_zoom"], 1.1)
        self.window.language_choice.setCurrentIndex(self.window.language_choice.findData("en"))
        settle(self.app)
        self.assertEqual(app_config.load_settings(self.window.config_path)["language"], "en")
        self.assertEqual(app_config.load_settings(self.window.config_path)["ui_zoom"], 1.1)
        self.assertTrue(self.window.language_note.isVisibleTo(page))
        self.assertTrue(self.window.language_relaunch.isVisibleTo(page))
        self.window._set_zoom(1.0)

    def test_repaired_app_rows_and_favourites_keep_their_natural_height(self):
        output = os.environ.get("BEAMER_QTPORT_RENDERS")
        destination = Path(output) if output else None
        if destination:
            destination.mkdir(parents=True, exist_ok=True)
        for width, height in ((1300, 900), (640, 720)):
            self.window.resize(width, height)
            for appearance in ("light", "dark"):
                self.window._apply_appearance(appearance)
                for key in ("app", "design"):
                    self.window._select_page(key)
                    settle(self.app)
                    _scroll, page = page_parts(self.window)
                    if key == "design":
                        ledger = self.window._page_ledgers[key]
                        ledger.select("animation-styles")
                        library = self.window.glow_style_choice
                        library._set_category("All")
                        library._family_buttons["Instrument"].click()
                        if not library._family_cards["Membrane"][1].isChecked():
                            library._family_cards["Membrane"][1].click()
                        library._set_category("Favourites")
                        settle(self.app)
                        for name, widget in (('view', library.view), ('content', library.content),
                                             ('family_area', library.family_area)):
                            natural = max(widget.sizeHint().height(), widget.minimumSizeHint().height())
                            print(f"Favourites {name} {width} {appearance}: {widget.height()}px / "
                                  f"{natural}px natural; visible={widget.isVisibleTo(page)}", flush=True)
                            self.assertLessEqual(widget.height(), natural + 2)
                    self.assertEqual([], geometry_issues(self.window, page), key)
                    if destination:
                        name = f"{key}-{appearance}-{width}-repaired.png"
                        self.assertTrue(capture_document(page).save(str(destination / name)))

    def test_ten_colour_packs_have_ten_visible_tiles_in_every_case(self):
        output = os.environ.get("BEAMER_QTPORT_RENDERS")
        destination = Path(output) if output else None
        if destination:
            destination.mkdir(parents=True, exist_ok=True)
        self.window._select_page("design")
        self.window._page_ledgers["design"].select("colour-palette")
        self.window.glow_style_choice._select_card_effect("glow")
        palette = self.window.glow_colour_choice
        palette.mode._buttons["packs"].click()
        for width in (1300, 640):
            self.window.resize(width, 720)
            for appearance in ("light", "dark"):
                self.window._apply_appearance(appearance)
                for index in range(10):
                    palette.pack_picker.setCurrentIndex(index)
                    settle(self.app)
                    self.assertTrue(palette.canvas.isVisibleTo(palette.view))
                    self.assertEqual(10, sum(swatch.isVisibleTo(palette.canvas)
                                             for swatch in palette._swatches.values()))
                    if destination:
                        name = f"colour-pack-{index + 1}-{appearance}-{width}-tiles.png"
                        self.assertTrue(capture_document(palette.view).save(str(destination / name)))


if __name__ == "__main__":
    unittest.main()
