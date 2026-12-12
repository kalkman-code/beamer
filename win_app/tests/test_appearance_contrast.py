"""Every settings page, rendered offscreen in Light and in Dark, read back as pixels: each piece of
text against what is behind it, the module cards against the palette, and both after the
appearance changes with the window already built and another page open. The Mac twin of this
check caught 1.5.0-rc.5 leaving the hidden pages' cards dark after Light was chosen on Design.

BEAMER_RENDERS=<folder> also writes each page at 900 DIP in both appearances."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor, QPalette, QPixmap, QRegion  # noqa: E402
from PySide6.QtWidgets import QAbstractButton, QApplication, QComboBox, QLabel, QScrollArea, QStyle, QStyleOptionButton, QWidget  # noqa: E402

import motion  # noqa: E402
import pages_win  # noqa: E402
import theme  # noqa: E402
import tokens  # noqa: E402
import widgets  # noqa: E402
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings  # noqa: E402
from phone_features_fixture import phone_features
from contrast_fixture import grayscale_text

WIDTH = 900


def _luminance(rgb):
    def channel(value):
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(value) for value in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first, second):
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _rgb(colour: QColor):
    return colour.redF(), colour.greenF(), colour.blueF()


class AppearanceContrast(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.enterClassContext(grayscale_text(cls.app, theme.font(theme.TYPE["body"])))
        cls.folder = tempfile.TemporaryDirectory(prefix="beamer-contrast-")
        cls.window = SyntheticWindow(write_synthetic_settings(Path(cls.folder.name)))
        cls.window.full_screen_timer.stop()
        cls.window.refresh_timer.stop()
        cls.window._live = lambda _peer: True
        cls.window._reflect_ways()
        cls.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        cls.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        cls.window.resize(WIDTH, 900)
        cls.window.show()
        cls.renders = os.environ.get("BEAMER_RENDERS")
        # The cross-fade's ghost of the old palette would sit over the grab; measured is the
        # settled window, as with reduced motion.
        cls.still = mock.patch.object(motion, "reduced", return_value=True)
        cls.still.start()

    @classmethod
    def tearDownClass(cls):
        cls.still.stop()
        cls.window.server.stop()
        cls.window.close()
        cls.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        cls.app.processEvents()
        theme.set_dark(True)
        cls.folder.cleanup()

    def settle(self):
        for _ in range(7):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def choose(self, choice):
        self.window.appearance_choice.set_value(choice)
        self.window._apply_appearance(choice)
        self.settle()

    def show_page(self, key):
        """Inspect the actual viewport; each inspector owns its own scroll range."""
        window = self.window
        window._select_page(key)
        window.resize(WIDTH, 900)
        self.settle()
        return window.grab().toImage()

    def visible_rect(self, widget):
        rect = widget.rect().translated(widget.mapTo(self.window, QPoint()))
        rect = rect.intersected(self.window.rect())
        parent = widget.parentWidget()
        while parent is not None:
            rect = rect.intersected(parent.rect().translated(parent.mapTo(self.window, QPoint())))
            if isinstance(parent, QScrollArea) and parent.widget() is not None \
                    and (parent.widget() is widget or parent.widget().isAncestorOf(widget)):
                viewport = parent.viewport()
                rect = rect.intersected(viewport.rect().translated(viewport.mapTo(self.window, QPoint())))
            parent = parent.parentWidget()
        return rect

    @staticmethod
    def ground(image, rect, ratio):
        counts = Counter()
        steps_x, steps_y = 24, 8
        for i in range(steps_x):
            for j in range(steps_y):
                x = int((rect.x() + rect.width() * (i + 0.5) / steps_x) * ratio)
                y = int((rect.y() + rect.height() * (j + 0.5) / steps_y) * ratio)
                x = min(max(x, 0), image.width() - 1)
                y = min(max(y, 0), image.height() - 1)
                counts[image.pixelColor(x, y).rgb()] += 1
        return QColor.fromRgb(counts.most_common(1)[0][0])

    @staticmethod
    def strongest(image, rect, ratio, behind):
        best, best_value = behind, 1.0
        for y in range(int(rect.y() * ratio), int((rect.y() + rect.height()) * ratio)):
            for x in range(int(rect.x() * ratio), int((rect.x() + rect.width()) * ratio)):
                colour = image.pixelColor(min(x, image.width() - 1), min(y, image.height() - 1))
                value = contrast(_rgb(colour), _rgb(behind))
                if value > best_value:
                    best, best_value = colour, value
        return best

    def texts(self):
        for widget in self.window.findChildren(QWidget):
            if isinstance(widget, QLabel):
                text, role = widget.text(), QPalette.ColorRole.WindowText
                if widget.textFormat() == Qt.TextFormat.RichText or "<" in text:
                    continue
            elif isinstance(widget, QAbstractButton):
                # WayTile paints its text through child labels, which are measured separately.
                if isinstance(widget, widgets.WayTile):
                    continue
                text, role = widget.text(), QPalette.ColorRole.ButtonText
            else:
                continue
            if not text.strip() or not widget.isVisibleTo(self.window) or not widget.isEnabled():
                continue
            if widget.width() < 2 or widget.height() < 2:
                continue
            yield widget, text, role

    def test_native_links_and_register_selection_follow_both_palettes(self):
        for appearance in ("light", "dark", "light"):
            with self.subTest(appearance=appearance):
                self.choose(appearance)
                self.window._select_page("crossing")
                self.settle()
                link = self.window.profile_shortcut
                for role in (QPalette.ColorRole.Link, QPalette.ColorRole.LinkVisited):
                    self.assertGreaterEqual(contrast(_rgb(link.palette().color(role)),
                        _rgb(QColor(theme.colour("panel")))), 4.5)
                features = self.window.features_page
                if hasattr(features, "register"):
                    self.assert_selection_reads(features.register, "register")
                    continue
                # Grouped Keyboard and mouse has no capability register (f05af31a1); its native
                # selections are the open lists of its enabled choices.
                self.window._select_page("features")
                self.settle()
                choices = [choice for choice in features.findChildren(QComboBox)
                           if choice.isEnabled() and choice.isVisibleTo(features)]
                self.assertTrue(choices)
                for choice in choices:
                    choice.showPopup()
                    self.settle()
                    try:
                        self.assert_selection_reads(choice.view(), choice.accessibleName())
                    finally:
                        choice.hidePopup()
                        self.settle()

    def assert_selection_reads(self, view, name):
        ink = view.palette().color(QPalette.ColorRole.HighlightedText)
        ground = view.palette().color(QPalette.ColorRole.Highlight)
        self.assertGreaterEqual(contrast(_rgb(ink), _rgb(ground)), 4.5,
                                f"{name}: {ink.name()} on {ground.name()}")

    def check_text(self, image, label, seen=None):
        failures, checked = [], 0
        ratio = image.devicePixelRatio()
        for widget, text, role in self.texts():
            identity = (widget, text)
            if seen is not None and identity in seen:
                continue
            rect = self.visible_rect(widget)
            full = widget.rect().translated(widget.mapTo(self.window, QPoint()))
            if isinstance(widget, widgets.ActionButton):
                option = QStyleOptionButton()
                widget.initStyleOption(option)
                contents = widget.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, widget)
                rect = rect.intersected(contents.translated(widget.mapTo(self.window, QPoint())))
                full = full.intersected(contents.translated(widget.mapTo(self.window, QPoint())))
            if rect.width() < 2 or rect.height() < 2:
                continue
            if seen is not None and rect.height() < full.height():
                # A sliver at the viewport's edge samples whatever sits beside it as the ground
                # (readiness 'On Crossing, Getting back' read 2.33 on the field below it). Measure
                # it once it is fully in view (revisit_clipped); sweep() fails any text that never is.
                self.clipped_texts.add(identity)
                continue
            if seen is not None:
                seen.add(identity)
            behind = self.ground(image, rect, ratio)
            ink = widget.palette().color(role)
            if isinstance(widget, widgets.Switch):
                # Switch paints its own text in ink; :checked never recolours it.
                ink = QColor(theme.colour("ink"))
            elif isinstance(widget, QAbstractButton) and widget.isChecked():
                # A :checked rule recolours the text without touching the palette, so the ink is
                # read off the pixels: the one that stands out most from the ground.
                ink = self.strongest(image, rect, ratio, behind)
            size = widget.font().pointSizeF() if widget.font().pointSizeF() > 0 else widget.font().pixelSize() * 0.75
            bold = widget.font().weight() >= 700
            needed = 3.0 if size >= 18 or (size >= 14 and bold) else 4.5
            value = contrast(_rgb(ink), _rgb(behind))
            checked += 1
            if value < needed:
                failures.append(f"{label}: {type(widget).__name__} {text[:40]!r} {value:.2f} < {needed}")
        return checked, failures

    def revisit_clipped(self, area, label, seen):
        """Scroll each text this pass only saw cut by the viewport fully into view and read it there.
        Stops overlap by 40 px, so a wrapped reading taller than that can straddle every stop."""
        checked, failures = 0, []
        for widget, text in list(self.clipped_texts - seen):
            if (widget, text) in seen or not area.widget().isAncestorOf(widget) \
                    or not widget.isVisibleTo(self.window):
                continue
            area.ensureWidgetVisible(widget, 0, 0)
            self.settle()
            count, text_failures = self.check_text(self.window.grab().toImage(), f"{label}/revisit", seen)
            checked += count
            failures += text_failures
        return checked, failures

    def check_cards(self, image, label, seen=None):
        """Every module card in view measures as `panel` in the palette in use."""
        palette = getattr(self, "expected_card_palette", None)
        if palette is None:
            palette = tokens.PALETTE if theme.is_dark() else tokens.PALETTE_LIGHT
        panel = QColor(palette["panel"])
        rule = QColor(palette["rule"])
        ratio = image.devicePixelRatio()
        page = self.window.stack.currentWidget()
        failures, cards = [], 0
        for widget in page.findChildren(QWidget):
            grouped = widget.property("grouped")
            # Audio's ruled rows share the section's card background (402ffa866).
            audio_section = grouped == "audio-section"
            module_card = widget.property("vernier") == "module" and grouped not in ("audio-row", "audio-row-last")
            if not (module_card or audio_section) or not widget.isVisibleTo(self.window):
                continue
            if seen is not None and widget in seen:
                continue
            header = next((child for child in widget.children()
                           if isinstance(child, QWidget) and child.property("vernier") == "rack"), None)
            if header is not None:
                header_point = header.mapTo(self.window, QPoint(6, 6))
                if self.visible_rect(header).contains(header_point):
                    # Rack headings start at (0, 0), so the composite's (6, 6) can be ink.
                    background = QPixmap(header.size() * ratio)
                    background.setDevicePixelRatio(ratio)
                    background.fill(Qt.GlobalColor.transparent)
                    header.render(background, QPoint(), QRegion(), QWidget.RenderFlag.DrawWindowBackground)
                    measured = background.toImage().pixelColor(int(6 * ratio), int(6 * ratio))
                    composite = image.pixelColor(int(header_point.x() * ratio), int(header_point.y() * ratio))
                    if max(abs(a - b) for a, b in zip(_rgb(composite), _rgb(measured))) > 3 / 255:
                        owner = header.childAt(QPoint(6, 6))
                        text = owner.text() if isinstance(owner, QLabel) else ""
                        print(f"HEADER_SAMPLE {label}: composite={composite.name()} background={measured.name()} "
                              f"descendant={type(owner).__name__} text={text!r}", flush=True)
                    if max(abs(a - b) for a, b in zip(_rgb(measured), _rgb(rule))) > 3 / 255:
                        failures.append(f"{label}: header measures {measured.name()} not {rule.name()}")
            point = widget.mapTo(self.window, QPoint(6, widget.height() - 6 if header is not None or audio_section else 6))
            if not self.visible_rect(widget).contains(point):
                continue
            if seen is not None:
                seen.add(widget)
            cards += 1
            measured = image.pixelColor(int(point.x() * ratio), int(point.y() * ratio))
            if max(abs(a - b) for a, b in zip(_rgb(measured), _rgb(panel))) > 3 / 255:
                failures.append(f"{label}: card at {point.x()},{point.y()} measures {measured.name()} not {panel.name()}")
        return cards, failures

    def page_scroll(self):
        # Design pins its preview stage above the page scroll, so its stack page is a wrapper
        # holding that scroll (678148d3f).
        current = self.window.stack.currentWidget()
        if isinstance(current, QScrollArea):
            return current
        return next(view for view in current.findChildren(QScrollArea) if hasattr(view, "column_fit"))

    def sweep(self, appearance):
        checked = cards = 0
        failures = []
        seen_texts, seen_cards = set(), set()
        self.clipped_texts = set()
        for key in pages_win.KEYS:
            self.show_page(key)
            if key in ("overview", "audio", "mobile", "computers"):
                area = self.window.stack.currentWidget()
                bar = area.verticalScrollBar()
                maximum = bar.maximum()
                step = max(1, area.viewport().height() - 40)
                for position in dict.fromkeys((*range(0, maximum + 1, step), maximum)):
                    bar.setValue(position)
                    self.settle()
                    image = self.window.grab().toImage()
                    label = f"{appearance}/{key}/{position}"
                    count, text_failures = self.check_text(image, label, seen_texts)
                    panels, card_failures = self.check_cards(image, label, seen_cards)
                    checked += count
                    cards += panels
                    failures += text_failures + card_failures
                count, text_failures = self.revisit_clipped(area, f"{appearance}/{key}", seen_texts)
                checked += count
                failures += text_failures
                if key == "audio":
                    for section in (self.window.audio_page.automatic, self.window.audio_page.preferences):
                        if section.isVisibleTo(self.window) and section not in seen_cards:
                            failures.append(f"{appearance}/audio: {section.title.text()!r} card was never sampled")
                continue
            ledger = self.window._page_ledgers[key]
            if key == "crossing":
                for extras, deck_name in ((False, "main"), (True, "extras")):
                    ledger.show_extras(extras)
                    self.settle()
                    area = self.window.crossing_deck_scroll
                    bar = area.verticalScrollBar()
                    maximum = bar.maximum()
                    step = max(1, area.viewport().height() - 40)
                    for position in dict.fromkeys((*range(0, maximum + 1, step), maximum)):
                        bar.setValue(position)
                        self.settle()
                        image = self.window.grab().toImage()
                        label = f"{appearance}/{key}/{deck_name}/{position}"
                        count, text_failures = self.check_text(image, label, seen_texts)
                        panels, card_failures = self.check_cards(image, label, seen_cards)
                        checked += count
                        cards += panels
                        failures += text_failures + card_failures
                    count, text_failures = self.revisit_clipped(area, f"{appearance}/{key}/{deck_name}", seen_texts)
                    checked += count
                    failures += text_failures
                continue
            for _item, capability in ledger._records:
                ledger.select(capability.key)
                self.settle()
                area = ledger.detail_column if hasattr(ledger, 'detail_column') else self.page_scroll()
                bar = area.verticalScrollBar()
                maximum = bar.maximum()
                step = max(1, area.viewport().height() - 40)
                for position in dict.fromkeys((*range(0, maximum + 1, step), maximum)):
                    bar.setValue(position)
                    self.settle()
                    image = self.window.grab().toImage()
                    label = f"{appearance}/{key}/{capability.key}/{position}"
                    count, text_failures = self.check_text(image, label, seen_texts)
                    panels, card_failures = self.check_cards(image, label, seen_cards)
                    checked += count
                    cards += panels
                    failures += text_failures + card_failures
                    if self.renders:
                        folder = Path(self.renders)
                        folder.mkdir(parents=True, exist_ok=True)
                        image.save(str(folder / f"qt-{key}-{capability.key}-{appearance}-{WIDTH}-{position}.png"))
                count, text_failures = self.revisit_clipped(area, f"{appearance}/{key}/{capability.key}", seen_texts)
                checked += count
                failures += text_failures
        failures += [f"{appearance}: {type(widget).__name__} {text[:40]!r} never fully in view"
                     for widget, text in self.clipped_texts - seen_texts]
        return checked, cards, failures

    def test_every_page_reads_in_dark_and_in_light_chosen_from_another_page(self):
        self.choose("dark")
        self.window._select_page("design")
        self.choose("light")
        self.assertFalse(theme.is_dark())
        checked, cards, failures = self.sweep("light")
        self.assertGreater(checked, 100)
        self.assertGreaterEqual(cards, 10)
        self.assertEqual(failures, [])
        self.window._select_page("crossing")
        self.choose("dark")
        checked, cards, failures = self.sweep("dark")
        self.assertGreater(checked, 100)
        self.assertGreaterEqual(cards, 10)
        self.assertEqual(failures, [])

    def test_system_switching_while_the_window_exists_repaints_pages_out_of_view(self):
        self.choose("system")
        for dark in (False, True, False):
            self.window._select_page("overview" if dark else "keyboard")
            with mock.patch.object(theme, "system_dark", return_value=dark):
                self.window._apply_appearance()
            self.settle()
            self.assertEqual(theme.is_dark(), dark)
            image = self.show_page("crossing")
            _count, text_failures = self.check_text(image, f"system-{dark}/crossing")
            _cards, card_failures = self.check_cards(image, f"system-{dark}/crossing")
            self.assertEqual(text_failures + card_failures, [])
        self.choose("dark")


if __name__ == "__main__":
    unittest.main()
