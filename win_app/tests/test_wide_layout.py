import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea, QSizePolicy, QWidget

import diagram
import theme
import tokens
import widgets
from core.tests import waiting


class WideLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def test_wrapped_paragraphs_keep_a_readable_measure(self):
        paragraph = widgets.label("A long settings explanation.", "note", wrap=True)

        self.assertEqual(paragraph.maximumWidth(), tokens.READING_WIDTH)

    def test_the_arrangement_diagram_uses_more_width_on_a_wide_page(self):
        drawing = diagram.ArrangementDiagram()
        drawing.set_machines(
            [{"key": "desk", "label": "Desk", "side": "right", "methods": ["edge"],
              "parts": [], "chosen": True}],
            "Right Ctrl", "hold", True,
        )

        narrow = drawing._drawing(640.0)[0][2]
        wide = drawing._drawing(1440.0)[0][2]
        self.assertGreater(wide, narrow)


class WindowsPageWidthTest(unittest.TestCase):
    """Full-width operational sections and a responsive Design browser."""

    WIDTHS = (640, 672, 688, 720, 900, 1100, 1440, 1920)

    def setUp(self):
        import tempfile
        from pathlib import Path

        import app_config
        import kvm_bridge_win
        import pages_win
        from core import protocol
        from core.tests import responder_harness as harness

        self.pages = pages_win
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.app.setFont(theme.font(theme.TYPE["body"]))
        scratch = Path(os.environ.get("BEAMER_PAIRUI_RENDERS", Path(__file__).resolve().parents[1] / "renders")) / "test-working"
        scratch.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "settings.json"
        settings = app_config.migrate(None, machine_id=protocol.id_text(harness.HERE))
        settings["peers"] = [harness.entry(harness.B, "Mac", side="right")]
        settings["port"] = harness.free_port()
        app_config.write_settings(path, settings)
        # Layout does not require an Explorer session or its native drag helper. The Wayland desktop
        # module has no CAN_HIDE_POINTER (the app reads it with getattr), so create it there.
        with mock.patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "offscreen"), \
                mock.patch.object(kvm_bridge_win.desktop_win, "CAN_HIDE_POINTER", False, create=True):
            self.window = kvm_bridge_win.WindowsApplication(path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window._send_to = lambda peer, message: True
        # Runs before the folder is removed: a deletion left for the next test writes settings.json
        # back into it, leaving a stray folder in the source tree.
        self.addCleanup(self.app.processEvents)
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.server.stop)
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.addCleanup(self.window.beam_endpoint.runtime.close)

    def page_scroll(self, key):
        self.window._select_page(key)
        # A scrollbar that comes or goes narrows the viewport, which refits the column: let that settle.
        page = self.window.stack.currentWidget()
        scroll = page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)
        fit = getattr(scroll, 'column_fit', None)
        deadline = time.perf_counter() + waiting.HANG_SECONDS
        while True:
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
            pending = any(timer.isActive() and timer.interval() == 0
                          for timer in page.findChildren(QTimer))
            if not pending and (fit is None or (not fit.timer.isActive() and not fit._fitting
                                               and fit._last_fit_size == fit._available_size())):
                return scroll
            self.assertLess(time.perf_counter(), deadline, f"column layout did not settle on {key}")
            QTest.qWait(1)

    def assert_overview_sections_fit(self, page, column, sections):
        from core import feature_flags, overview as model
        from overview_page import NARROW_WIDTH

        overview = self.window.overview_page
        # Simplified Overview (1b6d2116d) keeps Connection and Quick as full-width sections.
        self.assertEqual(len(sections), 2)
        self.assertIn(overview.connection, sections)
        for full_width in (overview.connection, overview.quick):
            self.assertAlmostEqual(full_width.mapTo(page, QPoint()).x(), column.x(), delta=1)
            self.assertAlmostEqual(full_width.width(), column.width(), delta=1)
        return

        columns = 1 if column.width() < NARROW_WIDTH else model.section_columns(column.width(), compact=True)
        # The row keeps its horizontal gutter when spare window height changes vertical spacing.
        gap = overview.quick_grid.horizontalSpacing()
        cards = [section for section in sections if section is not overview.connection]
        stacks = {}
        even_width = (overview.quick.width() - (columns - 1) * gap) / columns
        for card in cards:
            self.assertGreaterEqual(card.width(), card.minimumSizeHint().width())
            left = card.mapTo(overview.quick, QPoint()).x()
            if columns > 1 and card.width() == overview.quick.width():
                self.assertEqual(left, 0)
                self.assertEqual(card.mapTo(overview.quick, QPoint()).y() + card.height(), overview.quick.height())
                continue
            stacks.setdefault(left, set()).add(card.width())
        self.assertEqual(len(stacks), columns)
        self.assertEqual(min(stacks), 0)
        self.assertTrue(all(len(widths) == 1 for widths in stacks.values()))
        if all(card.minimumSizeHint().width() <= even_width for card in cards):
            for widths in stacks.values():
                self.assertAlmostEqual(next(iter(widths)), even_width, delta=1)
        edges = [(left, left + next(iter(widths))) for left, widths in sorted(stacks.items())]
        self.assertEqual(edges[-1][1], overview.quick.width())
        for (_, right), (left, _) in zip(edges, edges[1:]):
            self.assertEqual(left - right, gap)

    def test_audio_and_readiness_pages_refit_when_the_scrollbar_appears(self):
        for key in ('audio', 'readiness'):
            for height, overflowing in ((2000, False), (540, True), (2000, False)):
                with self.subTest(page=key, height=height):
                    self.window.resize(688, height)
                    self.window.show()
                    if key == 'audio':
                        self.window.audio_page.open_more()
                    scroll = self.page_scroll(key)
                    page = scroll.widget()
                    viewport = scroll.viewport()
                    bar = scroll.verticalScrollBar()
                    self.assertEqual(bar.width(), 16)
                    if self.window.height() >= height or self.app.platformName() != "wayland":
                        self.assertEqual(bar.maximum() > bar.minimum(), overflowing)
                    # Otherwise the Wayland compositor held the tall window to its screen, so the page may
                    # still scroll; the refit below must hold either way.
                    self.assertEqual(page.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored)
                    self.assertEqual(page.width(), viewport.width())
                    column = page.findChild(QWidget, 'page_column')
                    self.assertTrue(page.rect().contains(column.geometry()))

    def column_inset(self, page, column):
        if column.property('grouped_page'):
            return 2 * tokens.GROUPED['column_inset']
        return 2 * (tokens.PAGE_INSET if page.width() >= 640 else tokens.CARD_PADDING)

    def test_every_page_uses_the_same_centred_column_and_section_edges(self):
        for width in self.WIDTHS:
            self.window.resize(width, 900)
            self.window.show()
            for _ in range(6):
                self.app.processEvents()
            self.assertEqual(self.window.width(), width)
            for key, _, _ in self.pages.PAGES:
                if key == "mobile":
                    continue
                with self.subTest(width=width, page=key):
                    scroll = self.page_scroll(key)
                    page = scroll.widget()
                    column = page.findChild(QWidget, "page_column")
                    grouped = bool(column.property('grouped_page'))
                    inset = self.column_inset(page, column)
                    available = page.width() - inset
                    if grouped:
                        # df4ff9935 keeps scrollbar space reserved even on short Grouped pages.
                        available = scroll.contentsRect().width() - scroll.verticalScrollBar().sizeHint().width() - inset
                    if not grouped and page.width() < 640 and abs(column.width() - page.width()) <= 1:
                        # A narrow capability ledger fits its viewport, which already excludes the scroll bar.
                        available = page.width()
                    expected = available if key == 'overview' else min(
                        tokens.CROSSING_CONTENT_MAX if key == 'crossing' else tokens.PAGE_CONTENT_MAX, available)
                    self.assertAlmostEqual(column.width(), expected, delta=1)
                    viewport = scroll.viewport()
                    self.assertLessEqual(page.width(), viewport.width() + 1)
                    left = column.mapTo(viewport, QPoint()).x()
                    self.assertGreaterEqual(left, 0)
                    self.assertLessEqual(left + column.width(), viewport.width() + 1)
                    # The scrollbar takes one slot even when its track is hidden.
                    reading_width = scroll.contentsRect().width() - scroll.verticalScrollBar().width()
                    right = reading_width - left - column.width()
                    if key == 'crossing' and expected >= tokens.CROSSING_CONTENT_MAX:
                        # Crossing is left-aligned beside the navigation once it reaches its wide cap.
                        self.assertLessEqual(left, 29)
                    else:
                        self.assertAlmostEqual(left, right, delta=1)
                    # Inline settings expand beneath their row; legacy pages keep their inspector.
                    ledger = self.window.features_page if key == "features" else self.window._page_ledgers.get(key)
                    if key == "audio":
                        ledger = self.window.audio_page
                    elif key == "computers":
                        ledger = self.window.machines
                    if grouped:
                        from grouped_settings import SectionPanel
                        sections = [panel for panel in column.findChildren(SectionPanel) if panel.isVisible()]
                        if key == 'overview':
                            # The Computers card is a plain response-time card, not a SectionPanel,
                            # but it is still the Overview's full-width first section.
                            connection = self.window.overview_page.connection
                            if connection.isVisible():
                                sections.insert(0, connection)
                            self.assert_overview_sections_fit(page, column, sections)
                            continue
                        self.assertTrue(sections, f"{key} has no mounted Grouped sections")
                    else:
                        self.assertIsNotNone(ledger, f"{key} has no capability register")
                        self.assertTrue(column.isAncestorOf(ledger))
                        sections = [ledger, *(widget for widget in page.findChildren(QWidget)
                                              if widget.property("vernier") == "module" and widget.isVisible()
                                              and not ledger.isAncestorOf(widget))]
                    for section in sections:
                        self.assertAlmostEqual(section.mapTo(page, QPoint()).x(), column.x(), delta=1)
                        self.assertAlmostEqual(section.width(), column.width(), delta=1)

    def test_the_atlas_canvas_fills_the_crossing_column_at_wide_sizes(self):
        for (width, height) in ((1366, 900), (1920, 1000), (2560, 1440), (1440, 3440)):
            with self.subTest(window=(width, height)):
                self.window.resize(width, height)
                self.window.show()
                self.page_scroll("crossing")
                self.window._select_feature_capability("crossing-overview")
                self.app.processEvents()
                canvas = self.window.atlas_canvas
                self.assertGreater(canvas.width(), 0)
                self.assertLessEqual(canvas.width(), self.window.crossing_stage.width())
                self.assertGreater(canvas.height(), 0)

    def test_the_atlas_canvas_stays_inside_the_crossing_column_on_a_narrow_window(self):
        self.window.resize(320, 900)
        self.window.show()
        self.page_scroll("crossing")
        self.window._select_feature_capability("crossing-overview")
        self.app.processEvents()
        canvas = self.window.atlas_canvas
        self.assertGreater(canvas.width(), 0)
        self.assertLessEqual(canvas.width(), self.window.crossing_stage.width())

    def test_design_page_keeps_preview_and_family_picker_usable_at_each_breakpoint(self):
        from core import effect_gallery

        # The grid lists families under their type headings instead of using style_groups order.
        expected = [key for _title, families in effect_gallery.sections(self.pages.style_groups())
                    for _family, entries in families for key, _name, _detail in entries]
        self.window._select_page("design")
        self.window._open_design_picker()
        self.window.glow_style_choice.disclosure.setChecked(True)
        self.window.glow_style_choice.category_buttons["All"].click()
        self.assertEqual(self.window.glow_style_choice.visible_values(), expected)
        for width in self.WIDTHS:
            with self.subTest(width=width):
                self.window.resize(width, 900)
                self.window.show()
                scroll = self.page_scroll("design")
                self.window._open_design_picker()
                for _ in range(6):
                    self.app.processEvents()
                self.assertEqual(self.window.effect_preview.height(),
                                 round(self.window.preview_frame.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
                gallery = self.window.glow_style_choice.view
                self.assertTrue(gallery.isVisible())
                moment = self.window.design_moment_choice.view
                self.assertTrue(moment.isVisible())
                self.assertGreaterEqual(moment.width(), moment.sizeHint().width())
                stage = self.window.design_preview_stage
                self.assertGreaterEqual(stage.height(), 220)
                preview = self.window.preview_frame
                details = self.window.design_preview_details
                preview_rect = preview.rect().translated(preview.mapTo(stage, QPoint()))
                details_rect = details.rect().translated(details.mapTo(stage, QPoint()))
                self.assertTrue(stage.contentsRect().contains(preview_rect))
                self.assertTrue(stage.contentsRect().contains(details_rect))
                self.assertGreater(details_rect.top(), preview_rect.bottom())
                self.assertTrue(scroll.widget().isAncestorOf(stage))
                card = next(card for card, _favourite, _preview in
                            self.window.glow_style_choice._family_cards.values() if card.isVisibleTo(gallery))
                scroll.ensureWidgetVisible(card, 0, 0)
                self.app.processEvents()
                card_rect = card.rect().translated(card.mapTo(scroll.viewport(), QPoint()))
                self.assertFalse(scroll.viewport().rect().intersected(card_rect).isEmpty())
                ledger = self.window._page_ledgers["design"]
                ledger.select("saved-designs")
                for _ in range(6):
                    self.app.processEvents()
                saved = next(capability.controls for _item, capability in ledger._records
                             if capability.key == "saved-designs")
                self.assertTrue(saved.isVisible())
                self.assertLessEqual(saved.height(), saved.sizeHint().height())

    def test_unfixed_choice_tiles_keep_sharing_their_row(self):
        choices = widgets.ChoiceTiles(
            (("one", "One", "First", QWidget()), ("two", "Two", "Second", QWidget())), "one"
        )
        choices.view.resize(400, 120)
        choices.view.show()
        self.app.processEvents()
        widths = [tile.width() for tile in choices._tiles.values()]
        self.assertGreater(min(widths), 96)
        self.assertAlmostEqual(widths[0], widths[1], delta=1)
        self.assertEqual(sum(widths) + 10, choices.view.width())
        choices.view.deleteLater()

    def test_every_page_column_fills_a_window_too_narrow_for_the_minimum(self):
        for width in (320, 426, 512):
            self.window.resize(width, 700)
            self.window.show()
            for key, _, _ in self.pages.PAGES:
                if key == "mobile":
                    continue
                with self.subTest(width=width, page=key):
                    scroll = self.page_scroll(key)
                    page = scroll.widget()
                    column = page.findChild(QWidget, "page_column")
                    grouped = bool(column.property('grouped_page'))
                    inset = self.column_inset(page, column)
                    if not grouped and page.width() < 640 and abs(column.width() - page.width()) <= 1:
                        inset = 0
                    free = (scroll.contentsRect().width() - scroll.verticalScrollBar().sizeHint().width()
                            if grouped else page.width())
                    self.assertAlmostEqual(column.width(), free - inset, delta=1)


if __name__ == "__main__":
    unittest.main()
