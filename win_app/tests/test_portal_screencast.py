import sys
import os
import ctypes
import struct
import time
import unittest
from pathlib import Path
from core.tests import waiting

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class ScreenCastTests(unittest.TestCase):
    def test_fake_bus_drives_explicit_monitor_only_consent_and_stop(self):
        from portal import Portal
        from portal_fakes import FakeBus
        from portal_screencast import ScreenCastCapture, SCREENCAST

        descriptor = os.open(os.devnull, os.O_RDONLY)
        bus = FakeBus(versions={SCREENCAST: 4})
        self.addCleanup(os.close, bus._read)
        self.addCleanup(os.close, bus._write)
        bus.answers["CreateSession"] = (0, {"session_handle": "/test/session"})
        bus.answers["Start"] = (0, {"streams": [(7, {
            "position": (0, 0), "size": (1920, 1080), "source_type": 1,
        })], "restore_token": "synthetic-next-token"})
        bus.returns["OpenPipeWireRemote"] = (descriptor,)
        class Store:
            def read(self): return "synthetic-old-token"
            def write(self, _value): pass

        capture = ScreenCastCapture(connect=lambda: Portal(bus), tokens=Store(), consumer=object(),
                                    safety=lambda: True)
        self.assertTrue(capture.request_permission())
        options = bus.made("SelectSources")[0][1]
        self.assertEqual(options["types"], ("u", 1))
        self.assertEqual(options["multiple"], ("b", True))
        self.assertEqual(options["restore_token"], ("s", "synthetic-old-token"))
        self.assertTrue(capture.available())
        capture.stop()
        self.assertFalse(capture.available())
        self.assertTrue(bus.closed)
        with self.assertRaises(OSError):
            os.fstat(descriptor)

    def test_fake_bus_user_cancellation_closes_portal_without_remote_fd(self):
        from portal import Portal
        from portal_fakes import FakeBus
        from portal_screencast import ScreenCastCapture, SCREENCAST

        bus = FakeBus(versions={SCREENCAST: 4})
        self.addCleanup(os.close, bus._read)
        self.addCleanup(os.close, bus._write)
        bus.answers["CreateSession"] = (0, {"session_handle": "/test/session"})
        bus.answers["SelectSources"] = (1, {})
        capture = ScreenCastCapture(connect=lambda: Portal(bus), consumer=object(), safety=lambda: True)
        self.assertFalse(capture.request_permission())
        self.assertTrue(bus.closed)
        self.assertNotIn("Start", [method for _interface, method, _body in bus.calls])
        self.assertNotIn("OpenPipeWireRemote", [method for _interface, method, _body in bus.calls])

    def test_session_closed_under_its_dialog_ends_the_request(self):
        from portal import SESSION, Portal
        from portal_fakes import FakeBus
        from portal_screencast import ScreenCastCapture, SCREENCAST

        for method in ("SelectSources", "Start"):
            with self.subTest(method=method):
                bus = FakeBus(versions={SCREENCAST: 4})
                self.addCleanup(os.close, bus._read)
                self.addCleanup(os.close, bus._write)
                bus.answers["CreateSession"] = (0, {"session_handle": "/test/session"})
                bus.answers[method] = lambda _body, bus=bus: bus.emit("/test/session", SESSION, "Closed", ())
                deadline = time.monotonic() + waiting.HANG_SECONDS
                capture = ScreenCastCapture(connect=lambda: Portal(bus, lambda: time.monotonic() > deadline),
                                            consumer=object(), safety=lambda: True)
                self.assertFalse(capture.request_permission())
                self.assertLess(time.monotonic(), deadline)
                self.assertTrue(bus.closed)

    def test_pull_converts_bounded_synthetic_jpeg_to_frame(self):
        from portal_screencast import PipeWireConsumer
        from core.portal_peek import Frame

        data = (b"\xff\xd8\xff\xc0\x00\x0b\x08" + struct.pack(">HH", 96, 160)
                + b"\x01\x01\x11\x00\xff\xd9")
        class Gst:
            def __init__(self): self.released = []
            def gst_parse_launch(self, _description, _error): return "pipeline"
            def gst_bin_get_by_name(self, _pipeline, _name): return "sink"
            def gst_element_set_state(self, _element, _state): return 1
            def gst_object_unref(self, element): self.released.append(element)
            def gst_sample_get_buffer(self, _sample): return "buffer"
            def gst_buffer_get_size(self, _buffer): return len(data)
            def gst_buffer_extract(self, _buffer, _offset, output, count):
                ctypes.memmove(output, data, count)
                return count
            def gst_sample_unref(self, _sample): pass
        class App:
            def gst_app_sink_try_pull_sample(self, _sink, _timeout): return "sample"

        consumer = PipeWireConsumer.__new__(PipeWireConsumer)
        consumer.gst, consumer.app = Gst(), App()
        frame = consumer._pull("synthetic source")
        self.assertIsInstance(frame, Frame)
        self.assertEqual((frame.width, frame.height, frame.codec), (160, 96, "jpeg"))
        self.assertEqual(frame.data, data)
        self.assertEqual(consumer.gst.released, ["sink", "pipeline"])

    def test_stream_mapping_requires_exact_unambiguous_monitor(self):
        from portal_screencast import matching_stream
        streams = [(4, {"position": (0, 0), "size": (1920, 1080), "source_type": 1})]
        self.assertEqual(matching_stream(streams, (4, 5, 160, 96))[0], 4)
        self.assertIsNone(matching_stream(streams, (1900, 0, 160, 96)))
        self.assertIsNone(matching_stream(streams * 2, (4, 5, 160, 96)))
        self.assertIsNone(matching_stream([(4, {"size": (1920, 1080)})], (4, 5, 160, 96)))
        self.assertIsNone(matching_stream([(4, {"position": (0, 0), "size": (1920, 1080),
                                                "source_type": 2})], (4, 5, 160, 96)))

    def test_stream_cannot_reuse_stale_display_geometry(self):
        from portal_screencast import matching_stream
        streams = [(4, {"position": (0, 0), "size": (1920, 1080), "source_type": 1})]
        self.assertIsNone(matching_stream(streams, (4, 5, 160, 96), screens=[(0, 0, 2560, 1440)]))
        self.assertEqual(matching_stream(streams, (4, 5, 160, 96), screens=[(0, 0, 1920, 1080)])[0], 4)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux GStreamer ABI")
    def test_pipewire_consumer_encodes_only_synthetic_source_in_memory(self):
        from portal_screencast import PipeWireConsumer
        consumer = PipeWireConsumer()
        frame = consumer._pull("videotestsrc num-buffers=1 pattern=black ! "
                               "video/x-raw,width=160,height=96 ! videoconvert ! jpegenc quality=55 ! "
                               "appsink name=portal_sink max-buffers=1 drop=true sync=false")
        self.assertIsNotNone(frame)
        self.assertEqual((frame.width, frame.height, frame.codec), (160, 96, "jpeg"))
        self.assertLessEqual(len(frame.data), 12288)

    def test_enabling_does_not_open_a_permission_dialog(self):
        from portal_screencast import ScreenCastCapture
        capture = ScreenCastCapture(connect=lambda: self.fail("restored opt-in prompted"),
                                    consumer=object(), safety=lambda: True)
        capture.set_enabled(True)
        self.assertFalse(capture.available())
        self.assertIsNone(capture.capture((0, 0, 160, 96)))
        capture.stop()

    def test_capture_owns_fd_lease_when_permission_session_closes(self):
        from portal_screencast import ScreenCastCapture
        descriptor, write = os.pipe()
        inode = os.fstat(descriptor).st_ino
        seen = []
        class Portal:
            def signals(self, _timeout): return []
            def call(self, *args, **kwargs): return ()
            def close(self): pass
        class Consumer:
            def capture(self, fd, _stream, _region):
                capture.stop()
                seen.append(os.fstat(fd).st_ino)
                return None
        capture = ScreenCastCapture(consumer=Consumer(), safety=lambda: True,
                                    screens=lambda: [(0, 0, 1920, 1080)])
        capture.set_enabled(True)
        capture._portal, capture._session, capture._fd = Portal(), "/test/session", descriptor
        capture._streams = [(4, {"position": (0, 0), "size": (1920, 1080), "source_type": 1})]
        try:
            self.assertIsNone(capture.capture((4, 5, 160, 96)))
            self.assertEqual(seen, [inode])
        finally:
            capture.stop()
            os.close(write)

    def test_explicit_permission_creates_monitor_only_session_and_rotates_token(self):
        from portal_screencast import ScreenCastCapture, SCREENCAST
        class Store:
            value = "old"
            def read(self): return self.value
            def write(self, value): self.value = value
        class Bus:
            closed = False
            def close(self): self.closed = True
        class Portal:
            def __init__(self): self.bus = Bus(); self.calls = []; self.options = {}
            def version(self, _interface): return 4
            def token(self): return "session1"
            def request(self, interface, method, signature, body, session=None):
                args = body("request1")
                self.calls.append(method)
                self.options[method] = args[-1]
                if method == "CreateSession": return {"session_handle": "/test/session"}
                if method == "Start":
                    return {"streams": [(4, {"position": (0, 0), "size": (1920, 1080),
                                              "source_type": 1})], "restore_token": "new"}
                return {}
            def call(self, interface, method, signature="", body=(), path=None):
                self.calls.append(method)
                return (17,) if method == "OpenPipeWireRemote" else ()
            def signals(self, _timeout=0): return []
            def close(self): self.bus.close()
        portal, store = Portal(), Store()
        capture = ScreenCastCapture(connect=lambda: portal, tokens=store, consumer=object(),
                                    safety=lambda: True, close_fd=lambda _fd: None)
        self.assertTrue(capture.request_permission())
        self.assertEqual(portal.options["SelectSources"]["types"], ("u", 1))
        self.assertEqual(portal.options["SelectSources"]["restore_token"], ("s", "old"))
        self.assertEqual(store.value, "new")
        self.assertTrue(capture.available())
        capture.stop()
        self.assertFalse(capture.available())
        self.assertTrue(portal.bus.closed)


if __name__ == "__main__":
    unittest.main()
