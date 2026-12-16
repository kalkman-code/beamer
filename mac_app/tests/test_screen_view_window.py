import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import AppKit
from unittest.mock import patch
from screen_view_window import ScreenViewWindow


class ScreenViewWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = AppKit.NSApplication.sharedApplication()

    def test_computer_action_requests_the_selected_peer_and_controls_fit(self):
        from tests.test_window_geometry import offscreen_control_window
        from tests.design_offscreen import settle
        from screen_view_feature import ScreenViewFeature
        from core.picture_in_picture import CAPABILITY
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        from core.receiver import PeerBook
        control.controller.book = PeerBook(control.settings_store.current, control.settings_store.save_settings)
        feature = ScreenViewFeature(control.controller)
        feature.timer.stop()
        self.addCleanup(feature.close)
        entry = control.settings_store.current()['peers'][0]
        sent = []
        feature.service.attach(object(), entry['id'], entry['name'], {CAPABILITY}, lambda m: sent.append(m) or True)
        for width in (640, 960):
            control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            control._select_page('computers')
            control.panel.refresh()
            for more in control.panel.computer_more.values():
                more.set_open(True)
            settle(control.window)
            row = control.panel.list.arrangedSubviews()[0]
            buttons, stack = [], [row]
            while stack:
                child = stack.pop()
                if child.isHidden():
                    continue
                rect = child.convertRect_toView_(child.bounds(), row)
                self.assertGreaterEqual(rect.origin.x, -1)
                self.assertLessEqual(rect.origin.x + rect.size.width, row.bounds().size.width + 1)
                if isinstance(child, AppKit.NSButton) and child.title() == 'View screen':
                    buttons.append(child)
                stack.extend(child.subviews())
            self.assertEqual(len(buttons), 1)
        with patch.object(ScreenViewWindow, 'show'):
            buttons[0].performClick_(None)
        self.assertEqual(sent[0]['action'], 'request')
        self.assertTrue(feature.service.viewing(entry['id']))

    def test_frame_click_expands_resizes_and_close_clears_pixels(self):
        closed = []
        window = ScreenViewWindow(lambda: closed.append(True))
        image = AppKit.NSImage.alloc().initWithSize_((320, 180))
        self.assertTrue(window.set_image(image))
        self.assertIs(window.image_view.image(), image)
        before = window.window.frame().size.width
        window.image_view.performClick_(None)
        self.assertGreater(window.window.frame().size.width, before)
        window.image_view.performClick_(None)
        self.assertEqual(window.window.frame().size.width, before)
        window.window.setContentSize_((720, 480))
        self.assertEqual(window.window.contentView().frame().size.width, 720)
        self.assertTrue(window.window.styleMask() & AppKit.NSWindowStyleMaskResizable)
        window.window.zoom_(None)
        self.assertTrue(window.window.isZoomed())
        window.window.zoom_(None)
        self.assertFalse(window.window.isZoomed())
        window.close()
        self.assertEqual(closed, [True])
        self.assertIsNone(window.image_view.image())
        self.assertFalse(window.set_image(image))

    def test_capture_error_keeps_viewer_open_with_retry(self):
        from types import SimpleNamespace
        from core import picture_in_picture as pip
        from screen_view_feature import ScreenViewFeature

        feature = ScreenViewFeature(SimpleNamespace(cfg=SimpleNamespace(), links={}))
        self.addCleanup(feature.close)
        peer, key = "a" * 32, object()
        feature.service.attach(key, peer, "Computer", {pip.CAPABILITY}, lambda _: True)
        with patch.object(ScreenViewWindow, "show"), patch.object(ScreenViewWindow, "close") as close:
            feature.toggle(peer)
            request, window = feature.windows[peer]
            feature.service.handle(key, dict(type=pip.MESSAGE, action="status",
                                             request=request, status="unavailable"))
            feature._apply(peer, "unavailable", None, request)
            close.assert_not_called()
            self.assertFalse(window.retry.isHidden())
            self.assertIn("could not capture", window.status.stringValue())
            window.retry_target.retry_(None)
            self.assertIs(feature.windows[peer][1], window)
            self.assertNotEqual(feature.windows[peer][0], request)
            self.assertTrue(window.retry.isHidden())

    def test_viewport_tracks_backing_size_after_resize(self):
        window = ScreenViewWindow()
        self.addCleanup(window.close)
        for width, height in ((480, 320), (800, 520)):
            window.window.setContentSize_((width, height))
            scale = window.window.backingScaleFactor()
            self.assertEqual(window.pixel_size(), (round(width * scale), round((height - 28) * scale)))
