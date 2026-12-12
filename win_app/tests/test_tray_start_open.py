"""A tray start's idle prewarm must leave the first open laid out at the window's size,
and the Crossing Map draws this PC's own screens as present, not as an offline computer.

On a hidden sign-in start, the prewarm settled the never-shown Crossing page
through a zoom view still at Qt's default 100x30, and the first open drew the top two thirds only."""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_WIN_APP = Path(__file__).resolve().parents[1]
_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_WIN_APP), str(_REPO_ROOT)]
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QApplication
import app_config
import kvm_bridge_win as kvm
import theme
from core.desktop_context import DesktopContextFeed
from core.return_edge import Rect
from phone_features_fixture import phone_features


def _no_service_but_group_keyring(thread):
    # Linux opens the group keyring off the GUI thread (core/group_runtime.py). Groups are not
    # under test here, so that setup is left pending; any other service is still a failure.
    if thread.name != "Beamer-groups":
        raise AssertionError("service started")


class TrayStartOpenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.enterContext(phone_features())
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "tray-start.json"
        saved = app_config.load_settings(path)
        saved["check_updates"] = False
        app_config.write_settings(path, saved)
        blockers = [
            patch("core.locale.is_us_region", return_value=False),
            patch.object(threading.Thread, "start", _no_service_but_group_keyring),
            patch.object(kvm.feature_flags, "AUDIO_FOLLOW_ENABLED", False),
            patch.object(kvm.WindowsApplication, "_make_pairing", lambda self: None),
            # A paired desk opens on Crossing, as the PC did.
            patch.object(kvm.WindowsApplication, "_opening_page", lambda self, last: "crossing"),
            patch.object(DesktopContextFeed, "start", return_value=None),
            patch.object(kvm.autostart_win, "installed_exe", return_value=None),
        ]
        if sys.platform == "win32":
            blockers.append(patch.object(kvm.secure_desktop_win, "input_desktop_name", return_value="Default"))
            blockers.append(patch("file_drag_win.NativeFileDrag", return_value=Mock(
                handing_off=False, native_running=threading.Event())))
        for blocker in blockers:
            blocker.start()
            self.addCleanup(blocker.stop)
        self.window = kvm.WindowsApplication(path)
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()

    def tearDown(self):
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.hide()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _prewarm_while_hidden(self):
        window = self.window
        # What start() arms for a tray start; the idle steps run here without the 2 s delay.
        window._theme_prewarm_armed = True
        window._schedule_theme_prewarm()
        window._begin_theme_prewarm()
        window._theme_prewarm_timer.stop()
        for _ in range(100000):
            if not window._theme_prewarm_queue:
                break
            window._theme_prewarm_step()
        self.assertFalse(window._theme_prewarm_queue, "the prewarm did not finish")
        self.app.processEvents()
        self.assertFalse(window.isVisible())

    def _open(self):
        self.window.show_window()
        for _ in range(10):
            self.app.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_first_open_after_tray_prewarm_fills_the_window(self):
        self._prewarm_while_hidden()
        self._open()
        window = self.window
        content = window._zoom_content
        self.assertEqual(window._page, "crossing")
        self.assertEqual(content.size(), window._zoom_view.viewport().size())
        footer = window.footer_note.parentWidget()
        footer_top = footer.mapTo(content, QPoint()).y()
        # The footer sits at the bottom at its own height, its note readable, not stretched over a blank third.
        self.assertEqual(footer_top + footer.height(), content.height())
        self.assertLessEqual(footer.height(), footer.sizeHint().height() + 4)
        self.assertGreater(window.footer_note.width(), 200)
        # The sidebar and the page run down to the footer.
        self.assertEqual(window.sidebar.mapTo(content, QPoint()).y() + window.sidebar.height(), footer_top)
        self.assertEqual(window.stack.mapTo(content, QPoint()).y() + window.stack.height(), footer_top)

    def test_zoomed_prewarm_fits_hidden_proxy_content_to_the_window(self):
        window = self.window
        zoom = 1.5
        window.resize(1350, 960)
        window._ui_zoom = zoom
        window._zoom_view.set_zoom(zoom)
        self._prewarm_while_hidden()

        content = window._zoom_content
        self.assertEqual(content.width(), round(window.width() / zoom))
        self.assertEqual(content.height(), round(window.height() / zoom))
        self.assertGreater(window.stack.width(), 200)
        self.assertGreater(window.stack.height(), 200)

    def test_first_open_after_tray_prewarm_keeps_the_crossing_header_together_and_the_map_in_view(self):
        self._prewarm_while_hidden()
        self._open()
        window = self.window
        content = window._zoom_content
        purpose = window.page_subtitles["crossing"]
        # The description keeps its own height under the title; the PC's was stretched to about
        # 200 px with its line centred in it, the observed gap.
        natural = purpose.heightForWidth(purpose.width()) if purpose.hasHeightForWidth() else purpose.sizeHint().height()
        self.assertLessEqual(purpose.height(), natural + 4)
        canvas = window.atlas_canvas
        self.assertTrue(canvas.isVisible())
        canvas_bottom = canvas.mapTo(content, QPoint()).y() + canvas.height()
        footer_top = window.footer_note.parentWidget().mapTo(content, QPoint()).y()
        self.assertLessEqual(canvas_bottom, footer_top, "the Map's screen tile is cut off below the page")

    def test_this_pc_screen_tile_is_never_drawn_offline(self):
        window = self.window
        # The PC's single 3840x2160 screen; offscreen Qt has none of its own.
        window._own_display_map = {"0": Rect(0, 0, 3840, 2160)}
        local = window._profile_settings().get("machine_id")
        context = window._zone_editor_context()
        self.assertEqual(context["computer"], local)
        # No link ever runs to this PC itself; the Mac map already counts its own machine as linked.
        self.assertIs(context["atlas"][local]["linked"], True)
        window.crossing_zone_editor.refresh_context()
        frames = window.crossing_zone_editor.canvas.map_frames()
        self.assertTrue(frames)
        self.assertTrue(all(window.crossing_zone_editor.canvas.atlas[computer].get("linked") is not False
                            for computer, _display, _label, _rect in frames if computer == local))


if __name__ == "__main__":
    unittest.main()
