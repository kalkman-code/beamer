from __future__ import annotations

import itertools
import json
import os
import re
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSignalBlocker, QStandardPaths, Qt
from PySide6.QtGui import QAction, QAccessible, QPainter, QTextDocumentFragment
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractButton, QComboBox, QGroupBox, QLabel, QLineEdit, QScrollArea, QStyle, QStyleOptionButton, QStyleOptionComboBox, QToolButton, QWidget

import motion
import pages_win
import theme
import app_config
import kvm_bridge_win
from crossing_ledger import _Segment
from effect_library import _FamilyButton, _StarButton
from feature_details import _Details
from widgets import ActionButton, ElidingLabel, PageButton, WayTile
from core import effects, i18n, mobile_access
from core import protocol
from core.tests import responder_harness
from win_app.tests.test_settings_layout_acceptance import SyntheticWindow


# Language names stay self-named; the remaining text is test data, brand, glyphs, or units.
# Key names are recorded values, the synthetic row supplies its peer name, and the machine running
# the test shows its own name as this machine's.
ALLOWED_TEXT = {
    "Beamer",
    "English", "Italiano", "Español", "Deutsch", "Français",
    "Português (Brasil)", "简体中文", "Русский", "Türkçe",
    "Synthetic workstation",
    socket.gethostname(), socket.gethostname().split(".", 1)[0],
    str(Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)) / "Beamer"),
    "Right Ctrl",
    "Win Alt Shift H",
    "Win Page Up", "Win Page Down",
    "Win Alt Shift H",
    "https://kalkmancode.co.uk/beamer",
    "beamerapp.co.uk/pocket",
    mobile_access.DOWNLOAD_URL,
    "⌘", "⌥", "⌃", "⇧", "⌫", "↵", "⎋", "←", "→", "↑", "↓", "›", "+",
    "Ctrl", "Win", "Alt", "Shift", "Q", "W",
    "px", "ms", "s", "Hz", "DIP",
}
# A recorded desktop shortcut joins modifier and key names.
_MODIFIERS = ("Ctrl", "Win", "Alt", "Shift")
ALLOWED_TEXT.update(" ".join(chord) for count in (2, 3) for chord in itertools.permutations(
    _MODIFIERS + ("Left", "Right", "Up", "Down"), count))


class LocalisedPages(unittest.TestCase):
    maxDiff = None
    FIT_LANGUAGES = tuple(i18n.LANGUAGES)
    FIT_PAGES = None
    FIT_INSPECTORS = True

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.enterContext(mock.patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(mock.patch.object(kvm_bridge_win.capture_win.Hooks, "start",
                                           side_effect=AssertionError("native capture forbidden")))
        os.environ["BEAMER_LANGUAGE"] = "qps"
        i18n.install("auto")
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-i18n-")
        settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
        settings.update(port=49152, appearance="dark", check_updates=False)
        settings["peers"] = [
            responder_harness.entry(responder_harness.B, "Synthetic workstation", side="right"),
        ]
        settings["zones"] = [{"peer": protocol.id_text(responder_harness.B), "kind": "part", "parts": ["middle"]}]
        config_path = Path(self.folder.name) / "settings.json"
        self.config_path = config_path
        app_config.write_settings(config_path, settings)
        self.window = SyntheticWindow(config_path, input_controller_available=False)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(max(320, self.window.minimumWidth()), 900)
        self.window.show()
        self.settle()

    def tearDown(self):
        self._close_window()
        self.folder.cleanup()
        os.environ.pop("BEAMER_LANGUAGE", None)
        i18n.install("en")

    def _close_window(self):
        if not hasattr(self, "window"):
            return
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _window_in_language(self, code):
        self._close_window()
        os.environ["BEAMER_LANGUAGE"] = code
        i18n.install(code)
        self.window = SyntheticWindow(self.config_path, input_controller_available=False)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(max(320, self.window.minimumWidth()), 900)
        self.window.show()
        self.settle()

    def test_compact_offline_timing_keeps_its_full_translation(self):
        for language in ("de", "pt_BR", "ru"):
            with self.subTest(language=language):
                self._window_in_language(language)
                window = self.window
                # On Wayland the window opens on Readiness while the input portal is ungranted.
                window._select_page("overview")
                window.resize(640, 540)
                self.settle()
                page = window.overview_page
                with mock.patch.object(window, "_header_response_time",
                                       return_value=("Synthetic computer 1", 31, True)) as response:
                    page.refresh(measurement=True)
                    self.settle()
                    response.return_value = ("", None, False)
                    page.refresh(measurement=True)
                    self.assertEqual(page.history.samples, [])
                    self.assertEqual(page.delay.text(), i18n.tr("Not measured"))
                    self.assertTrue(page.delay.isVisible())
                    self.assertEqual(page.delay.displayed_text(), page.delay.text())

    def test_sidebar_fits_whole_words_in_every_language(self):
        for language in self.FIT_LANGUAGES:
            self._window_in_language(language)
            sidebar = self.window.sidebar
            sidebar.set_link("signal", i18n.tr("Connected"), "Synthetic computer 1")
            sidebar.set_dots({"readiness": "signal"})
            for width, height in ((680, 540), (900, 640), (1440, 900)):
                self.window.resize(width, height)
                self.settle()
                if width == 680:
                    # Without the footer button some languages fit; the bar must show exactly when needed.
                    bar = sidebar.navigation_scroll.verticalScrollBar()
                    self.assertEqual(bar.isVisible(), bar.maximum() > 0, language)
                for key, button in sidebar._buttons.items():
                    with self.subTest(language=language, width=width, page=key):
                        room = button._text_rect().width()
                        caption = button.text()
                        longest = max(map(button.fontMetrics().horizontalAdvance, caption.split()))
                        self.assertLessEqual(longest, room)
                        layout = button._caption_layout(room)
                        for index in range(1, layout.lineCount()):
                            start = layout.lineAt(index).textStart()
                            self.assertTrue(caption[start - 1].isspace() or caption[start].isspace())

    def settle(self):
        self._flush()
        # The page fits its column when a sliding row lands, not during the slide (ensure_fit). A fit
        # read part-way finds the column short of its contents, and whichever section gives way
        # reads as cut: a list box hid that, a wrapped label does not.
        window = getattr(self, "window", None)
        limit = time.monotonic() + 2
        waited = False
        while window is not None and motion.slides_within(window) and time.monotonic() < limit:
            QTest.qWait(10)
            waited = True
        if waited:
            QTest.qWait(motion.DURATION // 10)
            self._flush()

    def _flush(self):
        for _ in range(5):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def visible_text(self):
        values = []
        for widget in self.window.findChildren(QLabel) + self.window.findChildren(QAbstractButton):
            if widget.isVisible() and widget.text().strip():
                text = widget.text().strip()
                if isinstance(widget, QLabel) and widget.textFormat() == Qt.TextFormat.RichText:
                    text = QTextDocumentFragment.fromHtml(text).toPlainText()
                values.append((widget, "text", text))
        for widget in self.window.findChildren(QGroupBox):
            if widget.isVisible() and widget.title().strip():
                values.append((widget, "title", widget.title().strip()))
        for widget in self.window.findChildren(QLineEdit):
            if widget.isVisible() and widget.placeholderText().strip():
                values.append((widget, "placeholder", widget.placeholderText().strip()))
        for combo in self.window.findChildren(QComboBox):
            if combo.isVisible():
                values.extend((combo, "choice", combo.itemText(index).strip()) for index in range(combo.count()))
        for action in self.window.findChildren(QAction):
            if action.isVisible() and action.text().strip():
                values.append((action, "action", action.text().strip()))
        for widget in self.window.findChildren(QWidget):
            if not widget.isVisible():
                continue
            for field in ("toolTip", "statusTip", "whatsThis", "accessibleName", "accessibleDescription"):
                text = getattr(widget, field)().strip()
                if text:
                    values.append((widget, field, text))
        return values

    def test_every_settings_page_and_pairing_sheet_use_pseudo_localised_text(self):
        missing = []
        screen_names = {screen.name() for screen in self.app.screens() if screen.name()}
        audio = getattr(self.window, "audio_page", None)
        placeholders = {i18n.tr("Saved headphones (unavailable)"), i18n.tr("Saved virtual microphone (unavailable)")}
        for key in self.window._page_indexes:
            with self.subTest(page=key):
                self.window._select_page(key)
                self.settle()
                # Audio menus list the computer's own devices (on Linux, PipeWire sinks such as AirPlay
                # speakers on the network) by their own names, which no translation covers.
                device_names = set()
                for combo in ((audio.output, audio._choices['mic_input']) if audio is not None else ()):
                    device_names.update(combo.itemText(index) for index in range(combo.count())
                                        if combo.itemData(index) and combo.itemText(index) not in placeholders)
                if key == "computers":
                    self.window._toggle_pairing_sheet()
                    self.settle()
                for widget, field, text in self.visible_text():
                    full_text = getattr(widget, "full_text", "")
                    if widget is self.window.files_page.destination_note:
                        full_text = widget.toPlainText()
                    if field == "text" and widget.property('overviewText') is not None:
                        full_text = widget.property('overviewText')
                        self.assertIn(full_text, widget.toolTip() or widget.parentWidget().toolTip())
                    if field == "text" and full_text:
                        if text != full_text:
                            self.assertIn(full_text, widget.toolTip() or widget.parentWidget().toolTip())
                        text = full_text
                    if text in ALLOWED_TEXT or not any(char.isalpha() for char in text):
                        continue
                    remainder = text
                    allowed = ALLOWED_TEXT
                    if key == "crossing" and field == "choice" and isinstance(widget, QComboBox):
                        allowed = allowed | screen_names
                    if key in ("overview", "audio") and field == "choice" and isinstance(widget, QComboBox):
                        allowed = allowed | device_names
                    for data in sorted(allowed, key=len, reverse=True):
                        remainder = remainder.replace(data, "")
                    while re.search(r"⟦[^⟦⟧]*⟧", remainder):
                        remainder = re.sub(r"⟦[^⟦⟧]*⟧", "", remainder)
                    remainder = re.sub(r"\d+(?:\.\d+)?\s*(?:px|ms|s|Hz|pt|DIP)?", "", remainder)
                    if remainder.strip(" ,.;:·×()\n"):
                        missing.append(f"{key}: {type(widget).__name__}.{field}: {text}")
        self.assertEqual(missing, [])

    def test_no_page_text_is_translated_twice(self):
        # A tr() over text already translated is one pseudo wrap round another and nothing else; in a
        # real language it would look the translation up as an English msgid. A translated value
        # filling a translated template has text of the template's own beside it.
        twice = []
        for key in pages_win.KEYS:
            self.window._select_page(key)
            self.settle()
            texts = [text for _widget, _field, text in self.visible_text()]
            ledger = self.window._page_ledgers.get(key)
            if ledger is not None:
                texts.extend((item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole)
                              if hasattr(item, 'data') else item.accessibleDescription()) or ""
                             for item, _capability in ledger._records
                             if item is not None and not item.isHidden())
            twice.extend(f"{key}: {text}" for text in texts
                         if re.search(r"⟦⟦[^⟦⟧]*⟧·*⟧", text))
        self.assertEqual(twice, [])

    def test_crossing_design_and_pairing_labels_fit_at_narrow_width(self):
        for key in ("crossing", "design", "computers"):
            self.window._select_page(key)
            self.settle()
            if key == "computers":
                self.window._toggle_pairing_sheet()
                self.settle()
            labels = [label for label in self.window.findChildren(QLabel)
                      if label.isVisible() and label.text().strip()]
            for label in labels:
                with self.subTest(page=key, text=label.text()):
                    if label.wordWrap():
                        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                    else:
                        text = label.displayed_text() if isinstance(label, ElidingLabel) else label.text()
                        self.assertTrue(text.strip())
                        self.assertLessEqual(label.fontMetrics().horizontalAdvance(text), label.width())
                        if text != label.text():
                            self.assertEqual(label.toolTip(), label.text())
            for index, first in enumerate(labels):
                for second in labels[index + 1:]:
                    if first.parentWidget() is second.parentWidget():
                        with self.subTest(page=key, first=first.text(), second=second.text()):
                            self.assertFalse(first.geometry().intersects(second.geometry()))

    def fit_states(self):
        for key in self.window._page_indexes:
            if self.FIT_PAGES is not None and key not in self.FIT_PAGES:
                continue
            self.window._select_page(key)
            self.settle()
            yield key, "page"
            if key == "computers":
                self.window._toggle_pairing_sheet()
                self.settle()
                yield key, "pairing"
                self.window._toggle_pairing_sheet()
            if not self.FIT_INSPECTORS and key != "design":
                continue
            ledger = self.window._page_ledgers.get(key)
            if ledger is not None:
                for _item, capability in ledger._records:
                    if key == "design":
                        ledger.set_visible_keys(self.window.design_extra_keys
                                                if capability.key in self.window.design_extra_keys
                                                else self.window.design_main_keys)
                    ledger.select(capability.key)
                    self.settle()
                    for disclosure in self.window.findChildren(_Details):
                        if disclosure.isVisible():
                            disclosure.toggle.setChecked(True)
                    self.settle()
                    yield key, capability.key

    def test_translated_crossing_action_fits_after_resize(self):
        self._window_in_language("pt_BR")
        # A long target name still fits the capped map's control at the wide breakpoint.
        for width in (480, 1920, 480):
            self.window.resize(max(width, self.window.minimumWidth()), 900)
            self.settle()
            QTest.mouseClick(self.window.sidebar._buttons["crossing"], Qt.MouseButton.LeftButton)
            self.settle()
            self.window.crossing_page.show_advanced_edges(True)
            self.settle()
            editor = self.window.crossing_zone_editor
            combo = editor.job
            if width == 1920:
                QTest.keyClick(combo, Qt.Key.Key_Home)
                QTest.keyClick(combo, Qt.Key.Key_Down)
                self.settle()
                self.assertEqual(combo.currentData(), "cross")
                self.assertTrue(editor.target.isVisibleTo(self.window))
                full_name = "Paired workstation with a long name"
                target_data = editor.target.currentData()
                editor.target.setItemText(0, full_name)
                self.settle()
                target_option = QStyleOptionComboBox()
                editor.target.initStyleOption(target_option)
                target_field = editor.target.style().subControlRect(
                    QStyle.ComplexControl.CC_ComboBox, target_option,
                    QStyle.SubControl.SC_ComboBoxEditField, editor.target)
                self.assertGreater(target_field.width(), 0)
                self.assertEqual(editor.target.currentText(), full_name)
                self.assertEqual(editor.target.currentData(), target_data)
                target_index = editor.target.view().model().index(editor.target.currentIndex(), 0)
                self.assertEqual(editor.target.view().model().data(target_index), full_name)
                interface = QAccessible.queryAccessibleInterface(editor.target)
                self.assertIsNotNone(interface)
                self.assertEqual(interface.text(QAccessible.Text.Value), full_name)
                room = target_field.width() - 2
                if not target_option.currentIcon.isNull():
                    room -= target_option.iconSize.width() + 4
                self.assertGreater(room, 0)
                metrics = editor.target.fontMetrics()
                if metrics.horizontalAdvance(full_name) > room:
                    # Variable computer names use the shared bounded-caption paint contract.
                    displayed = metrics.elidedText(full_name, Qt.TextElideMode.ElideRight, room)
                    self.assertNotEqual(displayed, full_name)
                    self.assertTrue(displayed.endswith('…'))
                    self.assertLessEqual(metrics.horizontalAdvance(displayed), room)
                    editor.target.setToolTip('')
                    self.assertFalse(editor.target.grab().isNull())
                    self.assertEqual(editor.target.toolTip(), full_name)
                else:
                    self.assertGreaterEqual(room, metrics.horizontalAdvance(full_name))
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData("cross"))
            option = QStyleOptionComboBox()
            combo.initStyleOption(option)
            field = combo.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox, option,
                QStyle.SubControl.SC_ComboBoxEditField, combo)
            required = combo.fontMetrics().horizontalAdvance(combo.currentText())
            geometry = dict(check="translated_crossing_action", window_width=width, text=combo.currentText(),
                            combo=combo.geometry().getRect(), required_width=required,
                            field=field.getRect(), label=editor.selection_label.geometry().getRect(),
                            editor=editor.geometry().getRect(), target=editor.target.geometry().getRect())
            print(json.dumps(geometry), flush=True)
            with self.subTest(width=width):
                self.assertTrue(combo.isVisibleTo(self.window))
                self.assertGreaterEqual(field.width(), required, json.dumps(geometry))

    def test_translated_design_group_heading_fits_after_resize(self):
        self._window_in_language("it")
        for width in (480, 1440, 480):
            self.window.resize(max(width, self.window.minimumWidth()), 900)
            self.settle()
            QTest.mouseClick(self.window.sidebar._buttons["design"], Qt.MouseButton.LeftButton)
            self.settle()
            self.assertEqual(self.window._page, "design")
            ledger = self.window._page_ledgers["design"]
            # Grouped Design (3d35429a6) moved this heading from the ledger tree's group item to
            # the title of its own section panel.
            header = ledger.sharing
            caption = header.title
            self.assertEqual(caption.text(), i18n.tr("Shared design"))
            required = caption.heightForWidth(caption.width())
            geometry = dict(check="translated_design_heading", window_width=width, text=caption.text(),
                            caption=caption.geometry().getRect(), required_height=required,
                            header=header.geometry().getRect(),
                            layout_height=header.layout().heightForWidth(header.width()),
                            widget_height=header.heightForWidth(header.width()),
                            contents=header.contentsRect().getRect())
            print(json.dumps(geometry), flush=True)
            with self.subTest(width=width):
                self.assertTrue(caption.isVisibleTo(self.window))
                self.assertGreaterEqual(caption.height(), required, json.dumps(geometry))

    def test_design_effect_line_and_preview_screen_names_are_translated(self):
        # Windows 12023 under Turkish showed "Parıltı, quiet" and drew "This PC" / "Paired screen"
        # on the Design preview: the intensity key went to tr() and the screen names were bare.
        import effect_previews
        drawn = []

        class RecordingPainter(QPainter):
            def drawText(self, *args):
                if args and isinstance(args[-1], str):
                    drawn.append(args[-1])
                return super().drawText(*args)

        for code in ("tr", "de"):
            with self.subTest(language=code):
                self._window_in_language(code)
                QTest.mouseClick(self.window.sidebar._buttons["design"], Qt.MouseButton.LeftButton)
                self.settle()
                self.assertEqual(self.window._page, "design")
                line = self.window.effect_name.text()
                for key, english in effects.INTENSITY_NAMES.items():
                    self.assertNotIn(key, line.split(", ")[-1])
                    self.assertNotIn(english, line)
                self.assertTrue(any(line.endswith(", " + i18n.tr(name).lower())
                                    for name in effects.INTENSITY_NAMES.values()), line)
                drawn.clear()
                preview = self.window.effect_preview
                with mock.patch.object(effect_previews, "QPainter", RecordingPainter):
                    preview._image = None  # the still is cached; draw it afresh
                    preview.grab()
                self.assertIn(i18n.tr("This PC"), drawn)
                self.assertIn(i18n.tr("Paired screen"), drawn)
                self.assertFalse({"This PC", "Paired screen"} & set(drawn), drawn)

    def test_russian_app_appearance_fits_after_resize(self):
        self._window_in_language("ru")
        self.window._select_page("app")
        for width in (480, 1440, 480):
            self.window.resize(max(width, self.window.minimumWidth()), 900)
            self.settle()
            row = self.window.app_setting_rows["Appearance"]
            with self.subTest(width=width):
                self.assertTrue(row.isVisibleTo(self.window))
                for label in (row.heading, row.help):
                    self.assertTrue(label.isVisibleTo(row))
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                    origin = label.mapTo(row, QPoint())
                    self.assertGreaterEqual(origin.x(), 0)
                    self.assertGreaterEqual(origin.y(), 0)
                    self.assertLessEqual(origin.x() + label.width(), row.width())
                    self.assertLessEqual(origin.y() + label.height(), row.height())
                # Grouped App rows (c12a99f6a) are OptionRows: the reading column is a layout in the
        # header and the value sits bare in the header (no control pill).
                text = row.reading.geometry()
                reading = QRect(row.header.mapTo(row, text.topLeft()), text.size())
                self.assertIs(row.control.parentWidget(), row.header)
                value = QRect(row.control.mapTo(row, QPoint()), row.control.size())
                self.assertFalse(reading.intersects(value))
                self.assertTrue(row.rect().contains(value))
                self.assertTrue(row.control.isVisibleTo(row))

    def test_all_shipped_languages_render_and_fit_at_narrow_and_wide_widths(self):
        for code, width in itertools.product(self.FIT_LANGUAGES, (480, 1440)):
            self._window_in_language(code)
            self.window.resize(max(width, self.window.minimumWidth()), 900)
            self.settle()
            for key, state in self.fit_states():
                with self.subTest(language=code, width=width, page=key, state=state):
                    print(f"RENDER Qt {code} {width} {key} {state}", flush=True)
                    self.assertFalse(self.window.grab().isNull())
                    for scroll in self.window.findChildren(QScrollArea):
                        if scroll.isVisible() and scroll.widget() is not None:
                            self.assertFalse(scroll.widget().grab().isNull())
                            self.assertLessEqual(scroll.widget().width(), scroll.viewport().width(),
                                                 f"Horizontal overflow on {key}")
                    widgets = [widget for kind in (QLabel, QAbstractButton, QGroupBox, QLineEdit, QComboBox)
                               for widget in self.window.findChildren(kind)
                               if widget.isVisible()]
                    layout_widgets = [widget for widget in widgets
                                      if not (isinstance(widget, QLabel) and not widget.text().strip())
                                      and not (isinstance(widget, PageButton) and widget._rail)
                                      and not isinstance(widget, (WayTile, _Segment))
                                      and not (isinstance(widget, QToolButton)
                                               and widget.objectName() in {"ScrollLeftButton", "ScrollRightButton"})]
                    for widget in widgets:
                        if ((isinstance(widget, PageButton) and widget._rail)
                                or isinstance(widget, (WayTile, _Segment))
                                or (isinstance(widget, QToolButton)
                                    and widget.objectName() in {"ScrollLeftButton", "ScrollRightButton"})):
                            continue
                        if isinstance(widget, QComboBox):
                            selected = widget.currentIndex()
                            try:
                                with QSignalBlocker(widget):
                                    for index in range(widget.count()):
                                        widget.setCurrentIndex(index)
                                        option = QStyleOptionComboBox()
                                        widget.initStyleOption(option)
                                        room = widget.style().subControlRect(
                                            QStyle.ComplexControl.CC_ComboBox, option,
                                            QStyle.SubControl.SC_ComboBoxEditField, widget).width()
                                        with self.subTest(choice=widget.currentText()):
                                            self.assertLessEqual(widget.fontMetrics().horizontalAdvance(widget.currentText()),
                                                                 room, widget.accessibleName())
                            finally:
                                with QSignalBlocker(widget):
                                    widget.setCurrentIndex(selected)
                            texts = []
                        elif isinstance(widget, QLineEdit):
                            texts = []
                        elif isinstance(widget, QGroupBox):
                            texts = [widget.title()]
                        else:
                            texts = [widget.text()]
                        for text in texts:
                            if not text.strip():
                                continue
                            with self.subTest(language=code, page=key, text=text):
                                if isinstance(widget, ActionButton):
                                    self.assertGreaterEqual(widget.height(), widget.heightForWidth(widget.width()))
                                elif isinstance(widget, QAbstractButton):
                                    if widget.hasHeightForWidth():
                                        self.assertGreaterEqual(widget.height(), widget.heightForWidth(widget.width()))
                                    else:
                                        option = QStyleOptionButton()
                                        widget.initStyleOption(option)
                                        text_room = widget.style().subElementRect(
                                            QStyle.SubElement.SE_PushButtonContents, option, widget).width()
                                        self.assertLessEqual(max(widget.fontMetrics().horizontalAdvance(line)
                                                                 for line in text.splitlines()), text_room)
                                elif isinstance(widget, QLabel):
                                    if widget.wordWrap():
                                        self.assertGreaterEqual(widget.height(), widget.heightForWidth(widget.width()))
                                    else:
                                        displayed = widget.displayed_text() if isinstance(widget, ElidingLabel) else text
                                        if isinstance(widget, ElidingLabel) and displayed != text:
                                            self.assertEqual(widget.toolTip(), text)
                                            interface = QAccessible.queryAccessibleInterface(widget)
                                            self.assertIsNotNone(interface)
                                            self.assertEqual(interface.text(QAccessible.Text.Name), text)
                                        else:
                                            self.assertEqual(displayed, text, f"Truncated: {text}")
                                        self.assertTrue(displayed.strip())
                                        self.assertLessEqual(widget.fontMetrics().horizontalAdvance(displayed),
                                                             widget.contentsRect().width())
                                        if displayed != text:
                                            self.assertEqual(widget.toolTip(), text)
                                elif isinstance(widget, QGroupBox):
                                    self.assertLessEqual(widget.fontMetrics().horizontalAdvance(text),
                                                         max(0, widget.width() - 24))
                    for index, first in enumerate(layout_widgets):
                        for second in layout_widgets[index + 1:]:
                            if first.parentWidget() is second.parentWidget():
                                if first.geometry().intersects(second.geometry()):
                                    if {type(first), type(second)} == {_FamilyButton, _StarButton}:
                                        family, star = (first, second) if isinstance(first, _FamilyButton) else (second, first)
                                        self.assertTrue(family.geometry().contains(star.geometry()))
                                        self.assertIs(star.parentWidget().childAt(star.geometry().center()), star)
                                        continue
                                    details = []
                                    for widget in (first, second):
                                        parent = widget.parentWidget()
                                        origin = widget.mapToGlobal(widget.rect().topLeft())
                                        names = [name for name, value in vars(self.window).items() if value is widget]
                                        details.append(dict(
                                            widget=repr(widget), names=names,
                                            text=(widget.currentText() if isinstance(widget, QComboBox) else
                                                  widget.title() if isinstance(widget, QGroupBox) else widget.text()),
                                            full_text=getattr(widget, "full_text", None),
                                            geometry=widget.geometry().getRect(),
                                            global_rect=(origin.x(), origin.y(), widget.width(), widget.height()),
                                            parent=repr(parent), parent_name=parent.objectName(),
                                            parent_geometry=parent.geometry().getRect(),
                                            layout=type(parent.layout()).__name__))
                                    self.fail(f"{details!r} overlap on {code} {key}")


if __name__ == "__main__":
    unittest.main()
