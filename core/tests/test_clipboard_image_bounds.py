"""clipboard_v2 holds images to the same bounds as the legacy clipboard message.

A PNG of a few hundred bytes can claim a 16384 by 16384 canvas or carry an iCCP chunk that inflates
to hundreds of megabytes; whatever decodes the pasteboard next pays for it. The legacy path refuses
such a PNG with protocol.png_fits; the v2 bundle path must too, on both the way out and the way in.
"""

import base64
import hashlib
import struct
import unittest
import zlib

from core import clipboard, protocol

PEER = b"p" * 16
IDENT = "ab" * 16


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _png(width, height, extra=b""):
    return (protocol.PNG_SIGNATURE + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + extra + _chunk(b"IDAT", zlib.compress(b"\x00", 9)) + _chunk(b"IEND", b""))


BOMB = _png(16384, 16384)
ICCP = _png(100, 100, _chunk(b"iCCP", b"p\x00\x00" + zlib.compress(b"\x00" * (8 * 1024 * 1024), 9)))
SMALL = _png(2, 2)


class Receiver:
    def __init__(self):
        self.applied = []
        self.wire = []
        self.channel = clipboard.ClipboardChannel(self._post, self._apply, allowed=lambda peer, token: True)

    def _post(self, peer, message):
        self.wire.append(message["data"]["kind"])
        return True

    def _apply(self, peer, bundle, token):
        self.applied.append(dict(bundle["representations"]))
        return True

    def deliver(self, reps):
        payload = b"".join(reps.values())
        formats = [{"mime": mime, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                   for mime, raw in reps.items()]
        self.channel.receive(PEER, {"type": clipboard.MESSAGE, "data": {"kind": "offer", "id": IDENT, "formats": formats}}, token=1)
        offset = 0
        while offset < len(payload):
            piece = payload[offset:offset + clipboard.CHUNK_BYTES]
            self.channel.receive(PEER, {"type": clipboard.MESSAGE, "data": {
                "kind": "chunk", "id": IDENT, "offset": offset, "bytes": base64.b64encode(piece).decode()}}, token=1)
            offset += len(piece)
        self.channel.receive(PEER, {"type": clipboard.MESSAGE, "data": {"kind": "finish", "id": IDENT}}, token=1)


class ImageBoundsTests(unittest.TestCase):
    def test_the_legacy_bounds_refuse_the_fixtures(self):
        self.assertFalse(protocol.png_fits(BOMB))
        self.assertFalse(protocol.png_fits(ICCP))
        self.assertTrue(protocol.png_fits(SMALL))

    def test_a_received_png_outside_the_bounds_never_reaches_the_adapter(self):
        for bad in (BOMB, ICCP):
            with self.subTest(size=len(bad)):
                receiver = Receiver()
                receiver.deliver({"image/png": bad, "text/plain": b"hello"})
                self.assertEqual(receiver.applied, [{"text/plain": b"hello"}])
                self.assertEqual(receiver.wire[-1], "ack")

    def test_a_bundle_of_only_a_bad_image_is_cancelled(self):
        receiver = Receiver()
        receiver.deliver({"image/png": BOMB})
        self.assertEqual(receiver.applied, [])
        self.assertEqual(receiver.wire[-1], "cancel")

    def test_other_image_types_must_at_least_carry_their_signature(self):
        receiver = Receiver()
        receiver.deliver({"image/tiff": b"II*\x00" + b"\x00" * 100, "image/jpeg": b"not a jpeg",
                          "image/bmp": b"BM" + b"\x00" * 40, "image/webp": b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 20})
        self.assertEqual(sorted(receiver.applied[0]), ["image/bmp", "image/tiff", "image/webp"])

    def test_a_small_png_still_passes(self):
        receiver = Receiver()
        receiver.deliver({"image/png": SMALL})
        self.assertEqual(receiver.applied, [{"image/png": SMALL}])

    def test_the_sending_side_never_puts_the_same_images_on_the_wire(self):
        offers = []
        def post(peer, message):
            offers.append(message["data"])
            return True
        channel = clipboard.ClipboardChannel(post, lambda peer, bundle, token: True, allowed=lambda peer, token: True)
        self.assertTrue(channel.send(PEER, {"representations": {"image/png": BOMB, "text/plain": b"x"}}, [clipboard.CAPABILITY]))
        self.assertEqual([item["mime"] for item in offers[0]["formats"]], ["text/plain"])
        self.assertFalse(channel.send(PEER, {"representations": {"image/png": ICCP}}, [clipboard.CAPABILITY]))
        # The local adapters go through normalise_bundle with whatever the OS gave them; the
        # gate sits on the wire, not there.
        bundle = clipboard.normalise_bundle({"representations": {"image/jpeg": b"compressed"}})
        self.assertEqual(bundle["representations"], {"image/jpeg": b"compressed"})


if __name__ == "__main__":
    unittest.main()
