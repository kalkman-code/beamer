import os
import unittest

from win_app.phone_video_source import PhoneVideoSource, pipeline_for
from mac_app.tests.test_phone_video_source import Function


class Library:
    def __init__(self):
        self.BVEncodedAvailable = Function(1)
        self.BVEncodedPrepare = Function(42)
        self.BVEncodedStart = Function(1)
        self.BVEncodedPoll = Function(0)
        self.BVEncodedStop = Function(None)


class Portal:
    def __init__(self, fd):
        self._fd = fd
        self._streams = [(4, {'position': (0, 0), 'size': (1920, 1080), 'pipewire-serial': 11})]
        self.allowed = False

    def request_permission(self):
        self.allowed = True
        return True

    def available(self):
        return self.allowed

    def stop(self):
        self.allowed = False


class PhoneVideoSourceTests(unittest.TestCase):
    def test_windows_uses_wgc_exact_monitor_hardware_h264_and_bounded_profile(self):
        library, selected = Library(), [41, 3840, 2160]
        source = PhoneVideoSource(safe=lambda: True, qualified=True, windows=True, library=library,
                                  displays=lambda _key: tuple(selected))
        self.addCleanup(source.stop)
        self.assertTrue(source.prepare('stable-display-id', 'small'))
        description, width, height = library.BVEncodedPrepare.calls[0]
        self.assertIn(b'capture-api=wgc monitor-handle=41', description)
        self.assertIn(b'show-border=true', description)
        self.assertIn(b'mfh264enc bitrate=1200 bframes=0 cabac=false low-latency=true', description)
        self.assertIn(b'profile=constrained-baseline', description)
        self.assertEqual((width, height), (640, 360))
        self.assertNotIn(b'jpeg', description)
        selected[0] = 42
        self.assertFalse(source.available())

    def test_invalid_windows_monitor_handle_does_not_pin_display(self):
        library = Library()
        selected = [(0, 1920, 1080)]
        source = PhoneVideoSource(safe=lambda: True, qualified=True, windows=True, library=library,
                                  displays=lambda _key: selected[0])

        self.assertFalse(source.prepare('synthetic-display', 'small'))
        selected[0] = (41, 1920, 1080)
        self.assertTrue(source.available())
        self.assertIsNone(source._selected)
        self.assertFalse(library.BVEncodedPrepare.calls)

    def test_stop_releases_started_windows_source(self):
        library = Library()
        source = PhoneVideoSource(safe=lambda: True, qualified=True, windows=True, library=library,
                                  displays=lambda _key: (41, 1920, 1080))
        self.assertTrue(source.prepare('synthetic-display', 'small'))

        source.start(lambda *_frame: None)
        source.stop()

        self.assertEqual(library.BVEncodedStop.calls, [(42,)])
        self.assertIsNone(source._handle)
        self.assertIsNone(source._selected)

    def test_no_unqualified_capture_and_no_unknown_display_fallback(self):
        library = Library()
        source = PhoneVideoSource(safe=lambda: True, windows=True, library=library,
                                  displays=lambda _key: None)
        self.assertFalse(source.prepare('unknown', 'small'))
        self.assertFalse(library.BVEncodedPrepare.calls)
        source._qualified = True
        self.assertFalse(source.prepare('unknown', 'small'))
        self.assertFalse(library.BVEncodedPrepare.calls)

    def test_missing_native_plugins_refuse_before_portal_permission(self):
        library = Library()
        library.BVEncodedAvailable.result = 0
        portal = Portal(None)
        source = PhoneVideoSource(safe=lambda: True, qualified=True, windows=False, library=library,
            displays=lambda _key: (0, 0, 1920, 1080), portal=portal)
        self.assertFalse(source.prepare('local-output', 'small'))
        self.assertFalse(portal.allowed)
        self.assertFalse(library.BVEncodedPrepare.calls)

    def test_wayland_uses_dedicated_portal_lease_then_pipewire_va_h264(self):
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        self.addCleanup(os.close, write)
        library, portal = Library(), Portal(read)
        source = PhoneVideoSource(safe=lambda: True, qualified=True, windows=False, library=library,
            displays=lambda _key: (0, 0, 1920, 1080), portal=portal)
        self.addCleanup(source.stop)
        self.assertTrue(source.prepare('local-output-id', 'small'))
        description = library.BVEncodedPrepare.calls[0][0]
        self.assertIn(b'pipewiresrc fd=', description)
        self.assertIn(b'path=4', description)
        self.assertIn(b'target-object="11"', description)
        self.assertIn(b'vah264enc', description)
        self.assertNotIn(b'ximagesrc', description)
        self.assertNotIn(b'jpeg', description)
        source.stop()
        self.assertFalse(portal.allowed)

    def test_portrait_fits_rotated_envelope_without_stretching(self):
        description, width, height = pipeline_for('synthetic', 1080, 1920, 'small', windows=True)
        self.assertEqual((width, height), (360, 640))
        self.assertIn('width=360,height=640', description)


if __name__ == '__main__':
    unittest.main()
