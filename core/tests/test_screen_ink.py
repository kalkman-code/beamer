import datetime
import json
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest import mock
import zlib

from core import screen_ink

MAX_SEGMENTS, MAX_SPANS = 2000, 60_000

FIXTURE = Path(__file__).parent / "fixtures" / "screen_ink_vectors.json"


def png_pixels(data):
    offset = 8
    chunks = []
    width = height = None
    while offset < len(data):
        size = struct.unpack_from(">I", data, offset)[0]
        kind = data[offset + 4:offset + 8]
        body = data[offset + 8:offset + 8 + size]
        offset += size + 12
        if kind == b"IHDR":
            width, height, depth, colour, compression, filtering, interlace = struct.unpack(
                ">IIBBBBB", body)
            assert (depth, colour, compression, filtering, interlace) == (8, 6, 0, 0, 0)
        elif kind == b"IDAT":
            chunks.append(body)
        elif kind == b"IEND":
            break
    raw = zlib.decompress(b"".join(chunks))
    stride = width * 4
    rows = [raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)] for y in range(height)]
    return width, height, rows


class ScreenInkTests(unittest.TestCase):
    def test_shared_vectors_accept_exactly_the_valid_messages(self):
        vectors = json.loads(FIXTURE.read_text("utf-8"))["vectors"]
        self.assertTrue(vectors)
        for vector in vectors:
            with self.subTest(vector=vector["name"]):
                self.assertEqual(screen_ink.read(vector["message"]) is not None,
                                 vector["valid"])

    def test_integer_fields_reject_booleans_and_floats(self):
        valid = json.loads(FIXTURE.read_text("utf-8"))["vectors"][0]["message"]
        for field, bad in (("version", True), ("width", 1920.0), ("line_width", 60.0)):
            message = json.loads(json.dumps(valid))
            message["data"][field] = bad
            self.assertIsNone(screen_ink.read(message), field)
        for coordinate in (True, 1.5):
            message = json.loads(json.dumps(valid))
            message["data"]["strokes"][0][0][0] = coordinate
            self.assertIsNone(screen_ink.read(message), coordinate)

    def test_render_is_transparent_except_for_opaque_ink_and_has_round_dot(self):
        strokes = (((5000, 5000),),)
        for width, height in ((1920, 1080), (3840, 2160)):
            with self.subTest(size=(width, height)):
                png = screen_ink.render_png(strokes, width, height)
                got_width, got_height, rows = png_pixels(png)
                self.assertEqual((got_width, got_height), (width, height))
                x, y = width // 2, height // 2
                self.assertEqual(rows[y][x * 4:(x + 1) * 4], bytes((255, 214, 10, 255)))
                self.assertEqual(rows[0][0:4], bytes(4))
                radius = screen_ink.stroke_width(width, height) / 2
                self.assertEqual(rows[y][(x + int(radius) - 1) * 4 + 3], 255)

    def test_a_straight_line_of_8000_points_is_joined_before_painting(self):
        points = tuple((index * screen_ink.SCALE // 7999, 5000) for index in range(8000))
        with mock.patch.object(screen_ink, "_segment", wraps=screen_ink._segment) as painted, \
                mock.patch.object(screen_ink, "_fill_span", wraps=screen_ink._fill_span) as spans:
            png = screen_ink.render_png((points,), 3840, 2160)
        self.assertGreater(len(png), 0)
        self.assertLessEqual(painted.call_count, MAX_SEGMENTS)
        self.assertLessEqual(spans.call_count, MAX_SPANS)

    def test_crafted_full_height_zigzag_is_refused_before_rasterising(self):
        zigzag = (tuple((0 if i % 2 else 10_000, 0 if i % 2 else 10_000) for i in range(8_000)),)
        self.assertGreater(screen_ink.render_rows(zigzag, 3840, 2160), screen_ink.MAX_RENDER_ROWS)
        with mock.patch.object(screen_ink, "_segment") as painted, self.assertRaises(ValueError):
            screen_ink.render_png(zigzag, 3840, 2160)
        painted.assert_not_called()

    def test_render_estimate_covers_both_end_discs_of_every_segment(self):
        short = (tuple((5000, 5000 if i % 2 else 6000) for i in range(8_000)),)
        self.assertGreater(screen_ink.render_rows(short, 3840, 2160), screen_ink.MAX_RENDER_ROWS)

    def test_failed_worker_start_releases_the_save_slot(self):
        import logging
        from unittest import mock
        logger = logging.getLogger("screen-ink-test")
        with mock.patch.object(screen_ink.threading.Thread, "start", side_effect=RuntimeError("no threads")):
            with self.assertRaises(RuntimeError):
                screen_ink.save_drawing_in_background((((1, 1),),), 10, 10, logger, "Pocket")
        self.assertTrue(screen_ink._SAVING.acquire(blocking=False))
        screen_ink._SAVING.release()

    def test_background_save_runs_one_drawing_at_a_time(self):
        import logging
        from unittest import mock
        gate = __import__("threading").Event()
        logger = logging.getLogger("screen-ink-test")
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(screen_ink, "render_png", side_effect=lambda *_a: gate.wait(5) and b"png"), \
                mock.patch.object(screen_ink, "save_png", side_effect=lambda data: str(Path(folder) / "x.png")), \
                self.assertLogs(logger, "INFO") as logs:
            first = screen_ink.save_drawing_in_background((((1, 1),),), 10, 10, logger, "Pocket")
            self.assertIsNotNone(first)
            self.assertIsNone(screen_ink.save_drawing_in_background((((1, 1),),), 10, 10, logger, "Pocket"))
            gate.set()
            first.join(5)
        self.assertTrue(any("still saving" in line for line in logs.output))
        self.assertTrue(any("saved to" in line for line in logs.output))

    def test_save_uses_local_timestamp_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as folder:
            now = datetime.datetime(2026, 11, 3, 14, 5, 9)
            first = screen_ink.save_png(b"first", folder=folder, now=now)
            second = screen_ink.save_png(b"second", folder=folder, now=now)
            self.assertEqual(Path(first).name, "Pocket drawing 03-11-2026 14.05.09.png")
            self.assertEqual(Path(second).name, "Pocket drawing 03-11-2026 14.05.09 2.png")
            self.assertEqual(Path(first).read_bytes(), b"first")
            self.assertEqual(Path(second).read_bytes(), b"second")


if __name__ == "__main__":
    unittest.main()
