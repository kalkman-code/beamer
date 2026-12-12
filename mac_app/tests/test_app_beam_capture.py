"""Synthetic ScreenCaptureKit boundary; no permission requests or real windows."""
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app_beam_capture import AppWindowCapture, _MacWindows, window_key


class AppBeamCaptureTests(unittest.TestCase):
    def native(self, pid=34, present=True):
        native = _MacWindows.__new__(_MacWindows)
        native._cancel = threading.Event()
        native.safe = lambda: True
        native.available = lambda: True
        owner = NS(processID=lambda: pid, applicationName=lambda: 'Synthetic editor')
        window = NS(windowID=lambda: 12, owningApplication=lambda: owner, windowLayer=lambda: 0,
                    isOnScreen=lambda: True, frame=lambda: NS(size=NS(width=1200, height=800)),
                    title=lambda: 'Synthetic notes')
        native._content = lambda: NS(windows=lambda: [window] if present else [])
        config = Mock()
        filter_class = Mock()
        def screenshot(_filter, _config, complete):
            complete('synthetic-image', None)
        native.sc = NS(SCStreamConfiguration=NS(alloc=lambda: NS(init=lambda: config)),
                       SCContentFilter=filter_class,
                       SCScreenshotManager=NS(captureImageWithFilter_configuration_completionHandler_=screenshot))
        native._encode_window = Mock(return_value=b'synthetic-jpeg')
        return native, window, config, filter_class

    def test_only_exact_window_and_process_are_captured(self):
        native, window, config, filters = self.native()
        self.assertEqual(window_key(window), '12:34')
        self.assertEqual(native.capture('12:34', 'balanced'), b'synthetic-jpeg')
        filters.alloc().initWithDesktopIndependentWindow_.assert_called_once_with(window)
        self.assertEqual(filters.alloc().initWithDisplay_excludingWindows_.call_count, 0)
        config.setWidth_.assert_called_once_with(900)
        config.setHeight_.assert_called_once_with(600)
        config.setShowsCursor_.assert_called_once_with(False)

    def test_window_exit_or_reused_identifier_does_not_capture_another_app(self):
        for pid, present in ((99, True), (34, False)):
            native, _window, _config, filters = self.native(pid, present)
            self.assertIsNone(native.capture('12:34', 'balanced'))
            filters.alloc.assert_not_called()

    def test_revoked_session_discards_async_image(self):
        native, _window, _config, _filters = self.native()
        def screenshot(_filter, _config, completed):
            native._cancel.set()
            completed('synthetic-image', None)
        native.sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_ = screenshot
        self.assertIsNone(native.capture('12:34', 'low'))
        native._encode_window.assert_not_called()

    def test_enumeration_keeps_app_names_and_does_not_request_permission(self):
        native, _window, _config, _filters = self.native()
        self.assertEqual(native.windows(), [('12:34', 'Synthetic editor — Synthetic notes')])

    def test_adapter_is_lazy_reused_and_stopped_on_close(self):
        native = Mock()
        with patch('app_beam_capture._MacWindows', return_value=native) as factory:
            capture = AppWindowCapture()
            capture.close()
            factory.assert_not_called()
            self.assertIs(capture.available(), native.available.return_value)
            self.assertIs(capture.request_permission(), native.request_permission.return_value)
            self.assertIs(capture.windows(), native.windows.return_value)
            self.assertIs(capture.capture('12:34', 'low'), native.capture.return_value)
            native.capture.assert_called_once_with('12:34', 'low')
            capture.close()
            factory.assert_called_once_with()
            native.stop.assert_called_once_with()

    def test_shareable_content_is_discarded_when_permission_changes_in_callback(self):
        native, _window, _config, _filters = self.native()
        del native._content
        native.safe = Mock(side_effect=[True, False])
        def completed_content(_desktop, _onscreen, completed):
            completed(NS(windows=lambda: []), None)
        native.sc.SCShareableContent = NS(
            getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=completed_content)
        self.assertIsNone(native._content())

    def test_unavailable_content_does_not_attempt_capture_or_enumerate_windows(self):
        native, _window, _config, filters = self.native()
        native._content = lambda: None
        self.assertEqual(native.windows(), [])
        self.assertIsNone(native.capture('12:34', 'balanced'))
        filters.alloc.assert_not_called()

    def test_unknown_quality_never_constructs_a_capture_filter(self):
        native, _window, _config, filters = self.native()
        self.assertIsNone(native.capture('12:34', 'unknown'))
        filters.alloc.assert_not_called()
