"""Idle theming of unvisited pages must look like theming them on first show."""
import os
import sys
import tempfile
import threading
from pathlib import Path
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication

import app_config
import kvm_bridge_win as kvm
import theme
from win_app.tests.test_settings_layout_acceptance import SyntheticWindow


def _no_service_but_group_keyring(thread):
    # Linux opens the group keyring off the GUI thread (core/group_runtime.py). Groups are not
    # under test here, so that setup is left pending; any other service is still a failure.
    if thread.name != "Beamer-groups":
        raise AssertionError("service started")


class ThemeWindow(SyntheticWindow):
    def _make_pairing(self):
        return None


class ThemePrewarmTests(unittest.TestCase):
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
        window = ThemeWindow(path, input_controller_available=False)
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

    def page_image(self, window, key):
        import motion
        with mock.patch.object(motion, "reduced", return_value=True):
            window._select_page(key)
        self.settle()
        return window.stack.currentWidget().grab().toImage()

    def test_prewarmed_pages_match_pages_themed_on_first_show(self):
        if sys.platform.startswith("linux") or (sys.platform in ("win32", "darwin") and self.app.platformName() == "offscreen"):
            # FreeType's shared glyph state (Linux, and Qt's offscreen platform on Windows, which renders
            # text with FreeType too) shifts a badge's outline antialiasing with the text the
            # process has painted before; a throwaway window paints each page so both compare alike.
            glyphs = self.window("glyphs")
            glyphs._apply_appearance("light")
            self.settle()
            for key in ("design", "transfers", "advanced"):
                self.page_image(glyphs, key)
        lazy = self.window("lazy")
        lazy._apply_appearance("light")
        self.settle()
        expected = {key: self.page_image(lazy, key) for key in ("design", "transfers", "advanced")}

        warm = self.window("warm")
        warm._apply_appearance("light")
        self.settle()
        warm._schedule_theme_prewarm()
        warm._begin_theme_prewarm()
        self.assertTrue(warm._theme_prewarm_timer.isActive())
        for _ in range(100000):
            if not warm._theme_prewarm_timer.isActive():
                break
            warm._theme_prewarm_step()
        self.assertFalse(warm._theme_prewarm_timer.isActive(), "prewarm keeps running once every page is done")
        self.assertIsNone(warm._theme_prewarm_queue)
        stamp = (warm._beamer_appearance.token, warm._beamer_appearance.generation)
        design = warm._page_indexes["design"]
        page = warm.stack.widget(design)
        self.assertTrue(all(getattr(widget, "_beamer_colour_generation", None) == stamp
                            for widget in (page, *page.findChildren(type(page)))))
        for key, image in expected.items():
            with self.subTest(page=key):
                self.assertEqual(self.page_image(warm, key), image)


if __name__ == "__main__":
    unittest.main()
