"""Exercise the native viewer boundary with a synthetic library and no windows."""

import ctypes
import unittest
from unittest.mock import Mock, patch

import headless_viewer
from tests.test_headless_viewer import MODE


class NativeViewerLifecycleTests(unittest.TestCase):
    def native(self):
        library = Mock()
        library.BHViewerCreate.return_value = 42
        library.BHViewerPrepare.return_value = True
        with patch.object(headless_viewer.ctypes, 'CDLL', return_value=library):
            native = headless_viewer.NativeViewer('synthetic-library')
        return native, library

    def output(self):
        return dict(display_id=7, width=2560, height=1440, generation=3)

    def test_prepare_passes_exact_physical_output_and_mode_then_replaces_previous_viewer(self):
        native, library = self.native()
        self.assertTrue(native.prepare(MODE, 'display-seven', 'right', output=self.output()))
        args = library.BHViewerCreate.call_args.args
        self.assertEqual(args, (b'7', 1920, 1080, 1, 2560, 1440,
                                0, 0, 1920, 1080, 60, b'hevc', b'right'))
        self.assertTrue(native.prepare(MODE, 'display-seven', 'left', output=self.output()))
        library.BHViewerClose.assert_called_once_with(42, True)
        library.BHViewerDestroy.assert_called_once_with(42)

    def test_invalid_physical_output_never_creates_a_native_viewer(self):
        for change in (dict(display_id=True), dict(display_id=0), dict(width=0),
                       dict(height=-1), dict(generation=False), dict(generation=0)):
            with self.subTest(change=change):
                native, library = self.native()
                self.assertFalse(native.prepare(MODE, 'display-seven', 'left',
                                                output={**self.output(), **change}))
                library.BHViewerCreate.assert_not_called()

    def test_native_prepare_failure_destroys_the_new_handle(self):
        native, library = self.native()
        library.BHViewerPrepare.return_value = False
        self.assertFalse(native.prepare(MODE, 'display-seven', 'left', output=self.output()))
        library.BHViewerClose.assert_called_once_with(42, True)
        library.BHViewerDestroy.assert_called_once_with(42)
        self.assertFalse(native.open())

    def test_missing_native_handle_never_submits_or_opens(self):
        native, library = self.native()
        library.BHViewerCreate.return_value = None
        self.assertFalse(native.prepare(MODE, 'display-seven', 'left', output=self.output()))
        self.assertFalse(native.submit_access_unit(b'frame', True, 4.5))
        self.assertFalse(native.open())
        self.assertTrue(native.transition_complete())
        library.BHViewerSubmitAccessUnit.assert_not_called()
        library.BHViewerOpen.assert_not_called()

    def test_submission_keeps_payload_bytes_alive_until_the_native_call_returns(self):
        native, library = self.native()
        native.prepare(MODE, 'display-seven', 'left', output=self.output())
        received = []
        def submit(handle, data, size, keyframe, timestamp):
            received.append((handle, ctypes.string_at(data, size), keyframe, timestamp))
            return True
        library.BHViewerSubmitAccessUnit.side_effect = submit
        self.assertTrue(native.submit_access_unit(b'\x00encoded\x00frame', True, 4.5))
        self.assertEqual(received, [(42, b'\x00encoded\x00frame', True, 4.5)])

    def test_animated_close_defers_destroy_until_transition_completion(self):
        native, library = self.native()
        native.prepare(MODE, 'display-seven', 'left', output=self.output())
        self.assertTrue(native.open())
        native.close()
        library.BHViewerClose.assert_called_once_with(42, False)
        library.BHViewerTransitionComplete.return_value = False
        self.assertFalse(native.transition_complete())
        library.BHViewerDestroy.assert_not_called()
        library.BHViewerTransitionComplete.return_value = True
        self.assertTrue(native.transition_complete())
        library.BHViewerDestroy.assert_called_once_with(42)
        self.assertTrue(native.transition_complete())
        self.assertFalse(native.open())
        native.close(True)
        library.BHViewerDestroy.assert_called_once_with(42)

    def test_emergency_close_destroys_the_handle_without_waiting_for_animation(self):
        native, library = self.native()
        native.prepare(MODE, 'display-seven', 'left', output=self.output())
        native.close()
        native.close(True)
        library.BHViewerDestroy.assert_called_once_with(42)
        library.BHViewerTransitionComplete.assert_not_called()
        self.assertFalse(native.submit_access_unit(b'late-frame', True, 5))
