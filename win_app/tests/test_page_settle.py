"""Pages settled in advance during idle render like pages laid out on their first show."""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

import app_config
import kvm_bridge_win as kvm
import theme
from core.map_viewport import map_height
from win_app.tests.test_settings_layout_acceptance import SyntheticWindow

LEDGER_PAGES = ("features", "design", "transfers", "computers", "readiness", "app")


def _no_service_but_group_keyring(thread):
    # Linux opens the group keyring off the GUI thread (core/group_runtime.py). Groups are not
    # under test here, so that setup is left pending; any other service is still a failure.
    if thread.name != "Beamer-groups":
        raise AssertionError("service started")


class SettleWindow(SyntheticWindow):
    def _make_pairing(self):
        return None


class PageSettleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(kvm, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(mock.patch.object(threading.Thread, "start", _no_service_but_group_keyring))
        self.enterContext(mock.patch("core.disk_usage.local_usage", return_value=None))
        self.enterContext(mock.patch("core.audio_service.AudioService", autospec=True, return_value=None))
        self.enterContext(mock.patch.object(theme, "watch_system"))

    def window(self, name):
        path = self.folder / f"{name}.json"
        settings = app_config.load_settings(path)
        settings.update(appearance="dark", check_updates=False)
        app_config.write_settings(path, settings)
        window = SettleWindow(path, input_controller_available=False)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.resize(900, 700)
        window.show()
        self.settle()

        def dispose():
            window._closing = True
            window.server.stop()
            if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
                window.beam_endpoint.runtime.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()
        self.addCleanup(dispose)
        return window

    def settle(self):
        for _ in range(4):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def prewarm(self, window):
        window._theme_prewarm_armed = True
        window._schedule_theme_prewarm()
        window._begin_theme_prewarm()
        for _ in range(100000):
            if not window._theme_prewarm_timer.isActive():
                break
            window._theme_prewarm_step()
            # As the shipped timer does: posted events and zero-delay timers run between slices.
            self.app.processEvents()
        self.assertFalse(window._theme_prewarm_timer.isActive())
        self.settle()

    def test_settled_pages_render_as_pages_laid_out_on_first_show(self):
        if sys.platform.startswith("linux") or (sys.platform == "win32" and self.app.platformName() == "offscreen"):
            # FreeType's shared glyph state (Linux, and Qt's offscreen platform on Windows, which renders
            # text with FreeType too) shifts a badge's outline antialiasing with the text the
            # process has painted before; a throwaway window paints every page so both compare alike.
            glyphs = self.window("glyphs")
            for key in LEDGER_PAGES:
                glyphs._select_page(key)
                self.settle()
                glyphs.stack.currentWidget().grab()
        lazy = self.window("lazy")
        expected = {}
        for key in LEDGER_PAGES:
            lazy._select_page(key)
            self.settle()
            expected[key] = lazy.stack.currentWidget().grab().toImage()
        warm = self.window("warm")
        showing = warm.stack.currentWidget()
        self.prewarm(warm)
        for key in LEDGER_PAGES:
            page = warm.stack.widget(warm._page_indexes[key])
            if page is showing:
                continue
            fits = [widget.column_fit for widget in (page, *page.findChildren(QScrollArea)) if hasattr(widget, "column_fit")]
            self.assertTrue(fits and all(fit.settled_in is not None for fit in fits), f"{key} did not settle while hidden")
        for key in LEDGER_PAGES:
            with self.subTest(page=key):
                warm._select_page(key)
                self.settle()
                self.assertEqual(warm.stack.currentWidget().grab().toImage(), expected[key])

    def test_prewarm_initialises_grouped_crossing_without_live_callbacks(self):
        window = self.window('grouped-crossing')
        window._select_page('app')
        self.settle()
        self.assertFalse(window.grab().isNull())
        ledger = window.crossing_page
        saved = window.config_path.read_bytes()
        with mock.patch.object(ledger, 'refresh_states', wraps=ledger.refresh_states) as refresh, \
             mock.patch.object(ledger, 'select', wraps=ledger.select) as select, \
             mock.patch.object(ledger, 'on_select', wraps=ledger.on_select) as callback:
            self.prewarm(window)
            prepared = ledger._active_capability
            preparation = dict(refresh_calls=refresh.call_count, select_calls=select.call_count,
                               active=prepared.key if prepared is not None else None)
            self.assertEqual(window._page, 'app')
            callback.assert_not_called()
            button = window.sidebar._buttons['crossing']
            window.sidebar.navigation_scroll.ensureWidgetVisible(button)
            began = time.perf_counter()
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            dispatched = time.perf_counter()
            for _ in range(3):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()
            laid_out = time.perf_counter()
            self.assertFalse(window.grab().isNull())
            painted = time.perf_counter()
            print(dict(check='grouped-crossing-prewarm', preparation=preparation,
                       first_live_callbacks=callback.call_count,
                       dispatch_ms=(dispatched - began) * 1000,
                       queued_layout_ms=(laid_out - dispatched) * 1000,
                       raster_ms=(painted - laid_out) * 1000), flush=True)
            self.assertIsNotNone(prepared)
            self.assertEqual(prepared.key, ledger._records[0][1].key)
            self.assertGreater(preparation['refresh_calls'], 0)
            self.assertGreater(preparation['select_calls'], 0)
            self.assertEqual(callback.call_count, 0)
            self.assertEqual(window._page, 'crossing')
            self.assertEqual(window.config_path.read_bytes(), saved)

    def test_crossing_footer_height_change_reuses_identical_measurements(self):
        window = self.window('crossing-height-cache')
        window._select_page('crossing')
        self.settle()
        fit = window.crossing_scroll.column_fit
        ledger = window.crossing_page
        fit.invalidate()
        self.settle()
        before = fit._ledger_fit
        self.assertGreater(fit._crossing_bare_height, fit._available_size()[1] + 2)
        footer_layout = window.footer_note.parentWidget().layout()
        margins = footer_layout.contentsMargins()
        self.assertGreaterEqual(margins.top(), 2)
        eligible = []
        original_fit = fit.fit
        with mock.patch.object(ledger, 'natural_height', wraps=ledger.natural_height) as natural:
            def checked_fit(*args, **kwargs):
                old = fit._ledger_fit
                available = fit._available_size()
                height_only = old is not None and available[1] != old[1]
                if height_only:
                    self.assertFalse(kwargs.get('remeasure', True))
                    self.assertFalse(fit._remeasure)
                    self.assertFalse(fit._register_stale(ledger))
                    self.assertEqual(available[0], old[0])
                    self.assertEqual(fit.column.width(), old[2])
                    self.assertEqual(fit._content_signature(), fit._fitted_content)
                    self.assertEqual(fit._fitted_content, fit._decided_content)
                    eligible.append((old[1], available[1]))
                calls = natural.call_count
                result = original_fit(*args, **kwargs)
                if height_only:
                    self.assertEqual(natural.call_count, calls)
                return result

            with mock.patch.object(fit, 'fit', side_effect=checked_fit):
                footer_layout.setContentsMargins(margins.left(), margins.top() - 2,
                                                margins.right(), margins.bottom())
                self.settle()
        self.assertEqual(eligible, [(before[1], before[1] + 2)])
        self.assertEqual(fit._available_size(), (before[0], before[1] + 2))
        grown = map_height(before[1] + 2) - map_height(before[1])
        self.assertGreater(grown, 0)
        self.assertEqual(fit._ledger_fit[2:], (*before[2:4], before[4] + grown))
        self.assertEqual(ledger.natural_height(), before[4] + grown)
        cached = window.grab().toImage()
        scrollbar = window.crossing_scroll.verticalScrollBar()
        cached_range = (scrollbar.minimum(), scrollbar.maximum())
        fit.invalidate()
        self.settle()
        self.assertEqual(window.grab().toImage(), cached)
        self.assertEqual((scrollbar.minimum(), scrollbar.maximum()), cached_range)

    def test_crossing_height_cache_retries_both_widths_across_scrollbar_boundary(self):
        window = self.window('crossing-height-boundary')
        window._select_page('crossing')
        self.settle()
        fit = window.crossing_scroll.column_fit
        ledger = window.crossing_page
        height = fit._available_size()[1]
        overhead = fit._ledger_fit[3]
        bare_width = round(kvm.page_column_width(
            fit._available_size()[0], bool(fit.column.property('grouped_page')),
            fit.column.property('content_max') or kvm.tokens.PAGE_CONTENT_MAX))

        def natural_height():
            return height + 1 - overhead if ledger.width() >= bare_width else height + 200

        eligible = []
        original_fit = fit.fit

        def checked_fit(*args, **kwargs):
            old = fit._ledger_fit
            available = fit._available_size()
            if old is not None and available[1] != old[1]:
                self.assertFalse(kwargs.get('remeasure', True))
                self.assertFalse(fit._remeasure)
                self.assertFalse(fit._register_stale(ledger))
                self.assertEqual(available[0], old[0])
                self.assertEqual(fit.column.width(), old[2])
                self.assertEqual(fit._content_signature(), fit._fitted_content)
                self.assertEqual(fit._fitted_content, fit._decided_content)
                eligible.append((old[1], available[1], old[3] + old[4]))
            return original_fit(*args, **kwargs)

        with mock.patch.object(ledger, 'natural_height', side_effect=natural_height) as natural:
            fit.invalidate()
            self.settle()
            self.assertEqual(fit._crossing_bare_height, height + 1)
            footer_layout = window.footer_note.parentWidget().layout()
            margins = footer_layout.contentsMargins()
            self.assertGreaterEqual(margins.top(), 2)
            with mock.patch.object(fit, 'fit', side_effect=checked_fit):
                footer_layout.setContentsMargins(margins.left(), margins.top() - 2,
                                                margins.right(), margins.bottom())
                natural.reset_mock()
                self.settle()
                self.assertTrue(eligible)
                self.assertEqual(eligible[0][:2], (height, height + 2))
                self.assertGreater(eligible[0][2], height + 2)
                self.assertGreater(natural.call_count, 0)
                self.assertEqual(ledger.width(), bare_width)
                self.assertEqual(window.crossing_scroll.verticalScrollBar().maximum(), 0)
                eligible.clear()
                footer_layout.setContentsMargins(margins)
                natural.reset_mock()
                self.settle()
                self.assertTrue(eligible)
                self.assertEqual(eligible[0][:2], (height + 2, height))
                self.assertGreater(natural.call_count, 0)
                self.assertLess(ledger.width(), bare_width)
                self.assertGreater(window.crossing_scroll.verticalScrollBar().maximum(), 0)


if __name__ == "__main__":
    unittest.main()
