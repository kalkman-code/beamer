"""Native drag callbacks release bookkeeping without starting a real drag."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import AppKit
import file_drag_mac as native


class CoverageRefusingPromiseView(native.PromiseView):
    def beginDraggingSessionWithItems_event_source_(self, items, event, source):
        raise RuntimeError('Synthetic native drag refusal')


class NativeDragCallbackTests(unittest.TestCase):
    def setUp(self):
        self.panel = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (16, 16)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        self.panel.setReleasedWhenClosed_(False)
        self.addCleanup(self.panel.close)
        self.view = CoverageRefusingPromiseView.alloc().initWithFrame_(((0, 0), (16, 16)))
        self.panel.setContentView_(self.view)
        self.view.items = []
        self.view.begun = self.view.finished = self.view.delivered_down = False
        self.view.down_event = None
        self.view.started, self.view.ended = Mock(), Mock()
        self.view.home = True
        self.view.controller = NS(_drag19_trace_until=10)
        self.event = NS(eventNumber=lambda: 4, windowNumber=lambda: self.panel.windowNumber())
        self.enterContext(patch.object(native.AppKit, 'NSEvent', NS(pressedMouseButtons=lambda: 1)))

    def test_a_drag_without_delivered_physical_down_cannot_begin(self):
        with patch.object(native, 'DRAG19_REAL_DOWN_ONLY', True):
            self.view.mouseDragged_(self.event)
            self.view.mouseDragged_(self.event)
        self.assertFalse(self.view.begun)
        self.assertFalse(self.view.finished)
        self.view.started.assert_not_called()
        self.view.ended.assert_not_called()

    def test_native_refusal_after_a_delivered_down_finishes_without_starting_or_injecting(self):
        self.view.mouseDown_(self.event)
        self.assertTrue(self.view.delivered_down)
        with self.assertLogs('Beamer', level='ERROR'):
            self.view.mouseDragged_(self.event)
        self.assertTrue(self.view.begun)
        self.assertTrue(self.view.finished)
        self.view.started.assert_not_called()
        self.view.ended.assert_called_once_with(False)
        self.view.mouseDragged_(self.event)
        self.view.ended.assert_called_once_with(False)

    def test_a_real_release_disowns_only_the_injected_left_button_and_reports_copy(self):
        with patch.object(native.input_injector_mac, '_buttons_down', {'left', 'right'}):
            self.view.draggingSession_endedAtPoint_operation_(None, AppKit.NSMakePoint(20, 30),
                                                            AppKit.NSDragOperationCopy)
            self.assertEqual(native.input_injector_mac._buttons_down, {'right'})
        self.assertTrue(self.view.finished)
        self.assertEqual(self.view.controller._drag19_trace_until, 0)
        self.view.ended.assert_called_once_with(True)

    def test_edge_hover_keeps_file_paths_until_native_drop_clears_them(self):
        view = native.EdgeView.alloc().initWithFrame_(((0, 0), (16, 16)))
        view.adapter = NS(paths=[], handing_off=False, controller=Mock())
        pasteboard = NS(pasteboardItems=lambda: [object()])
        info = NS(draggingPasteboard=lambda: pasteboard)
        with patch.object(native, '_file_paths', return_value=['/synthetic/document.txt']):
            self.assertEqual(view.draggingEntered_(info), AppKit.NSDragOperationCopy)
        view.adapter.controller.file_drag_captured.assert_called_once_with()
        self.assertEqual(view.draggingUpdated_(info), AppKit.NSDragOperationCopy)
        view.draggingExited_(info)
        self.assertEqual(view.adapter.paths, ['/synthetic/document.txt'])
        self.assertFalse(view.performDragOperation_(info))
        self.assertEqual(view.adapter.paths, [])
        self.assertEqual(view.draggingUpdated_(info), AppKit.NSDragOperationNone)
