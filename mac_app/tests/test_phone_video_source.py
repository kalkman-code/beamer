import ctypes as c
import unittest

from mac_app.phone_video_source import PhoneVideoSource


class Function:
    def __init__(self, result):
        self.result, self.calls = result, []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


class Library:
    def __init__(self):
        self.BVPhysicalAvailable = Function(1)
        self.BVPhysicalSafe = Function(1)
        self.BVPhysicalPrepare = Function(42)
        self.BVPhysicalStart = Function(1)
        self.BVPhysicalStop = Function(None)


class PhoneVideoSourceTests(unittest.TestCase):
    def test_unqualified_source_never_prepares_or_starts_native_capture(self):
        library = Library()
        source = PhoneVideoSource(library=library)
        self.assertFalse(source.available())
        self.assertFalse(source.prepare('physical-uuid', 'small'))
        with self.assertRaises(RuntimeError):
            source.start(lambda *_: None)
        self.assertEqual(library.BVPhysicalPrepare.calls, [])
        self.assertEqual(library.BVPhysicalStart.calls, [])

    def test_exact_display_and_profile_reach_native_source_and_late_frames_are_dropped(self):
        library = Library()
        source = PhoneVideoSource(library=library, qualified=True)
        self.addCleanup(source.stop)
        self.assertTrue(source.prepare('physical-uuid', 'small'))
        self.assertEqual(library.BVPhysicalPrepare.calls, [(b'physical-uuid', 640, 360, 10, 1200000)])
        frames = []
        source.start(lambda *frame: frames.append(frame))
        callback = library.BVPhysicalStart.calls[-1][1]
        payload = (c.c_uint8*3)(1, 2, 3)
        callback(None, payload, 3, 10, 1)
        self.assertEqual(frames, [(b'\x01\x02\x03', 10, True)])
        source.stop()
        callback(None, payload, 3, 11, 1)
        self.assertEqual(len(frames), 1)
        self.assertEqual(library.BVPhysicalStop.calls, [(42,)])

    def test_native_safety_loss_refuses_frames(self):
        library = Library()
        source = PhoneVideoSource(library=library, qualified=True)
        self.addCleanup(source.stop)
        self.assertTrue(source.prepare('uuid', 'small'))
        frames = []
        source.start(lambda *frame: frames.append(frame))
        callback = library.BVPhysicalStart.calls[-1][1]
        library.BVPhysicalSafe.result = 0
        callback(None, (c.c_uint8*1)(1), 1, 10, 1)
        self.assertFalse(frames)
        self.assertFalse(source.available())


if __name__ == '__main__':
    unittest.main()
