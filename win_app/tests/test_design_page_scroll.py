"""The Design page scrolls as one page, and its gallery plays only the cards that are wanted."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QScrollArea
import effect_library
import theme
import tokens
from test_settings_layout_acceptance import SyntheticWindow, responder_harness, write_synthetic_settings


class DesignPageScrollTest(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.app.setFont(theme.font(theme.TYPE["body"]))
        self.folder = tempfile.TemporaryDirectory()
        with mock.patch.object(responder_harness, "free_port", return_value=24820):
            self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window._select_page("design")
        self.window.show()
        self.settle()
        self.window._open_design_picker()
        self.settle()

    def tearDown(self):
        self.window.quit()
        runtime = self.window.beam_endpoint.runtime if self.window.beam_endpoint is not None else None
        if runtime is not None:
            runtime.journal.close()
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.folder.cleanup()

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def nested_scrolls(self):
        """Every visible scroll area inside another one that has anything to scroll."""
        found = []
        for area in self.window.findChildren(QAbstractScrollArea):
            if not area.isVisible() or area.verticalScrollBar().maximum() == 0:
                continue
            parent, depth = area.parentWidget(), 0
            while parent is not None:
                depth += isinstance(parent, QAbstractScrollArea)
                parent = parent.parentWidget()
            # The window's own zoom view is the outermost; the page scroll is the one below it.
            if depth > 1:
                found.append(type(area).__name__)
        return found

    def test_design_settings_scroll_only_with_the_page(self):
        ledger = self.window._page_ledgers["design"]
        minimum = self.window.minimumSize().toTuple()
        for width, height in ((1227, 1333), (1100, 900), minimum):
            self.window.resize(width, height)
            self.settle()
            for key in ("colour-palette", "effect-pace", "on-screen-rate"):
                with self.subTest(size=(width, height), setting=key):
                    # Grouped Design (3d35429a6) shows every key unfiltered: _visible_keys is None.
                    if ledger._visible_keys is not None and key not in ledger._visible_keys:
                        self.window.design_extra_button.click()
                    ledger.select(key)
                    self.settle()
                    self.assertEqual(self.nested_scrolls(), [])
                    item, capability = next(record for record in ledger._records if record[1].key == key)
                    controls = capability.controls
                    self.assertIs(controls, item)
                    self.assertTrue(controls.isVisible())
                    if key == "effect-pace":
                        self.assertTrue(self.window.size_module.isVisible())
                        self.assertTrue(controls.isAncestorOf(self.window.size_module))
                    # The register/detail split is gone; the selected panel scrolls into the page's
                    # own viewport instead of an inner one.
                    viewport = ledger.scroll.viewport()
                    self.assertTrue(viewport.rect().intersects(
                        controls.rect().translated(controls.mapTo(viewport, QPoint()))))

    def test_preview_stage_scrolls_with_the_page_at_all_window_sizes(self):
        # The selected animation stays in the document so it cannot cover the first family row.
        ledger = self.window._page_ledgers["design"]
        stage = ledger.preview
        self.assertTrue(stage.isAncestorOf(self.window.design_preview_stage))
        minimum = self.window.minimumSize().toTuple()
        self.window.resize(1227, 1333)
        self.settle()
        self.assertTrue(ledger.scroll.widget().isAncestorOf(stage))
        header = self.window.page_subtitles['design'].parentWidget()
        self.assertGreater(stage.y(), header.y())
        self.window.resize(*minimum)
        self.settle()
        self.assertTrue(ledger.scroll.widget().isAncestorOf(stage))
        self.window.resize(1227, 1333)
        self.settle()
        self.assertTrue(ledger.scroll.widget().isAncestorOf(stage))

    def test_replay_can_scroll_into_the_viewport_at_the_minimum_window(self):
        self.window.resize(*self.window.minimumSize().toTuple())
        self.window._select_page("design")
        scroll = self.window._page_ledgers["design"].scroll
        scroll.verticalScrollBar().setValue(0)
        self.settle()
        replay = self.window.replay_preview
        scroll.ensureWidgetVisible(replay)
        self.settle()
        viewport = scroll.viewport()
        rect = replay.rect().translated(replay.mapTo(viewport, QPoint()))
        self.assertTrue(viewport.rect().contains(rect), f"Replay {rect} outside viewport {viewport.rect()}")

    def test_wide_preview_paints_the_full_preview_column(self):
        self.window._apply_appearance('light')
        self.window.resize(1004, 728)
        self.window._select_page("design")
        self.settle()
        preview = self.window.effect_preview
        stage = self.window.design_preview_stage
        self.assertEqual(preview.width(), self.window.preview_frame.contentsRect().width())
        self.assertEqual(preview.height(), round(preview.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
        self.assertGreater(self.window.length_module.mapTo(stage, QPoint()).x(),
                           preview.mapTo(stage, preview.rect().topRight()).x())
        self.assertEqual(preview.mapTo(stage, QPoint()).x(),
                         self.window.design_target_choice.mapTo(stage, QPoint()).x())
        image = preview.grab().toImage()
        middle = image.height() // 2
        self.assertEqual(image.pixelColor(4, middle).name(), theme.colour('well'))
        self.assertEqual(image.pixelColor(image.width() - 5, middle).name(), theme.colour('well'))

    def test_sidebar_keyboard_label_fits_one_line_at_compact_width(self):
        self.assertIn('QPushButton[vernier="page"][compact="true"] { font-size: 10.5px; }', theme.stylesheet())
        self.window.resize(*self.window.minimumSize().toTuple())
        self.settle()
        button = self.window.sidebar._buttons["features"]
        self.assertTrue(button._rail)
        self.assertEqual(button.accessibleName(), button.text())
        self.window.resize(680, self.window.minimumHeight())
        self.settle()
        self.window.sidebar._fit_navigation()
        self.assertTrue(button._compact)
        required = button.heightForWidth(button.width())
        self.assertEqual(required, 32,
                         f"text={button.text()!r}, width={button.width()}, text_width={button._text_rect().width()}, "
                         f"font={button.font().pointSizeF()}, advance={button.fontMetrics().horizontalAdvance(button.text())}")
        self.assertLessEqual(button.fontMetrics().horizontalAdvance(button.text()), button._text_rect().width())

    def test_design_filter_segments_have_equal_widths_at_minimum_and_large_sizes(self):
        library = self.window.glow_style_choice
        for width in (self.window.minimumSize().width(), 1227):
            with self.subTest(width=width):
                self.window.resize(width, 900)
                self.settle()
                sizes = [library.category_buttons[name].width() for name in ("All", "Favourites")]
                self.assertLessEqual(max(sizes) - min(sizes), 1)

    def test_design_footer_stays_on_one_line_at_the_minimum_window(self):
        self.window.resize(*self.window.minimumSize().toTuple())
        self.settle()
        note = self.window.footer_note
        self.assertLessEqual(note.fontMetrics().horizontalAdvance(note.text()), note.width())

    def test_gallery_plays_only_the_pointed_at_cards_and_stops_when_closed(self):
        self.window._open_design_picker()
        library = self.window.glow_style_choice
        library.disclosure.setChecked(True)
        library.category_buttons["All"].click()
        self.window.resize(1100, 900)
        self.settle()
        cards = library._family_cards
        chosen = next(name for name, entries in library._family_entries.items()
                      if any(key == library.value for key, _name, _detail in entries))
        picture = cards[chosen][2]
        parent = picture.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(picture, 0, 0)
            parent = parent.parentWidget()
        self.settle()
        self.assertFalse(picture.visibleRegion().isEmpty())
        other = next(name for name, (card, _star, picture) in cards.items()
                     if name != chosen and picture is not None and picture.isVisible()
                     and not picture.visibleRegion().isEmpty())
        far = QPoint(-10000, -10000)
        with mock.patch.object(effect_library, "system_reduced_motion", return_value=False), \
             mock.patch.object(effect_library.QCursor, "pos", return_value=far):
            library._gallery_tick()
        playing = {name for name, (_card, _star, picture) in cards.items()
                   if picture is not None and picture.playing_since is not None}
        self.assertEqual(playing, set())
        card = cards[other][0]
        near = card.mapToGlobal(QPoint(card.width() + effect_library.NEAR // 2, card.height() // 2))
        with mock.patch.object(effect_library, "system_reduced_motion", return_value=False), \
             mock.patch.object(effect_library.QCursor, "pos", return_value=near):
            library._gallery_tick()
        self.assertIsNotNone(cards[other][2].playing_since)
        with mock.patch.object(effect_library.QCursor, "pos", return_value=far):
            library._gallery_tick()
        self.assertIsNone(cards[other][2].playing_since)
        self.window._select_page("app")
        self.settle()
        self.assertFalse(library._gallery_timer.isActive())
        self.assertTrue(all(picture.playing_since is None for _card, _star, picture in cards.values()
                            if picture is not None))


if __name__ == "__main__":
    unittest.main()
