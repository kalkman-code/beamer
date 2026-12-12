"""Bounded portal images and the desktop-only capability budget."""

import base64
import struct
import unittest

from core import protocol


def jpeg(width=16, height=9):
    return (b'\xff\xd8\xff\xc0\x00\x0b\x08' + struct.pack('>HH', height, width)
            + b'\x01\x01\x11\x00\xff\xd9')


def request():
    return {'kind': 'request', 'token': 'a' * 32, 'generation': 1,
            'arrival': {'edge': 'left', 'offset': .5, 'display': None, 'side': None}}


def frame(width=16, height=9):
    return {'kind': 'frame', 'token': 'a' * 32, 'generation': 1,
            'image': base64.b64encode(jpeg(width, height)).decode('ascii'),
            'width': width, 'height': height, 'codec': 'jpeg'}


class PortalWireTests(unittest.TestCase):
    def wire(self):
        from core import portal_wire
        return portal_wire

    def test_request_frame_and_exact_boolean_state_round_trip(self):
        wire = self.wire()
        for data in (request(), frame(), {'kind': 'state', 'enabled': False}):
            message = {'type': wire.MESSAGE, 'data': data}
            self.assertEqual(message, wire.envelope(data))
            self.assertEqual(message, wire.read(message))
        self.assertIsNone(wire.envelope({'kind': 'state', 'enabled': 1}))
        self.assertIsNone(wire.envelope({'kind': 'state', 'enabled': True, 'extra': 1}))
        duplicate = protocol.parse_message(
            b'{"type":"portal_peek","data":{"kind":"state","enabled":false,"enabled":true}}')
        self.assertIsNone(wire.read(duplicate))

    def test_invalid_and_oversized_declarations_never_reach_decode(self):
        wire = self.wire()
        for changes in ({'width': 1}, {'width': True}, {'height': 97},
                        {'codec': 'png'}, {'image': '!'}, {'image': 'A' * 20000},
                        {'generation': True}, {'token': 'b' * 31}):
            with self.subTest(changes=changes):
                self.assertIsNone(wire.envelope(dict(frame(), **changes)))
        self.assertIsNone(wire.envelope(frame(161, 9)))
        self.assertIsNone(wire.envelope(dict(request(), arrival={
            'edge': 'left', 'offset': float('nan'), 'display': None, 'side': None})))
        self.assertIsNone(wire.envelope(dict(request(), arrival={
            'edge': 'left', 'offset': 10 ** 400, 'display': None, 'side': None})))

    def test_encoded_image_bounds_are_independent_of_peer_declarations(self):
        wire = self.wire()
        self.assertEqual((16, 9), wire.frame_dimensions(jpeg(), 'jpeg'))
        self.assertIsNone(wire.frame_dimensions(jpeg(65535, 65535), 'jpeg'))
        self.assertIsNone(wire.frame_dimensions(jpeg()[:-2], 'jpeg'))
        self.assertIsNone(wire.frame_dimensions(b'not an image', 'jpeg'))
        self.assertIsNone(wire.frame_dimensions(jpeg() + b'x' * 12288, 'jpeg'))

    def test_webp_requires_matching_still_image_container_and_payload_bounds(self):
        wire = self.wire()
        payload = b'\x00\x00\x00\x9d\x01\x2a' + struct.pack('<HH', 16, 9)
        chunk = b'VP8 ' + struct.pack('<I', len(payload)) + payload
        image = b'RIFF' + struct.pack('<I', 4 + len(chunk)) + b'WEBP' + chunk
        self.assertEqual((16, 9), wire.frame_dimensions(image, 'webp'))
        self.assertIsNone(wire.frame_dimensions(image[:-1], 'webp'))
        self.assertIsNone(wire.frame_dimensions(image + b'x', 'webp'))
        payload = b'\x00\x00\x00\x9d\x01\x2a' + struct.pack('<HH', 65535, 9)
        self.assertIsNone(wire.frame_dimensions(image[:-10] + payload, 'webp'))

    def test_capability_budget_preserves_legacy_and_essential_desktop_features(self):
        wire = self.wire()
        base = ['clipboard', 'clipboard_image', 'gestures', 'media_keys', 'text',
                'settings', 'design_sync', 'layout', 'profiles', 'displays',
                'file_drag_v1', 'files_v1', 'clipboard_v2', 'desktop_actions_v1',
                'identify_screens', 'motion_path']
        self.assertEqual(base, wire.capability_offer(base, None, 'windows', enabled=False))
        self.assertEqual(base, wire.capability_offer(base, (), 'windows', enabled=True))
        offered = wire.capability_offer(base, None, 'windows', enabled=True)
        self.assertEqual(len(base) + 1, len(offered))
        self.assertIn(wire.CAPABILITY, offered)
        self.assertTrue(set(base) <= set(offered))
        self.assertEqual(base, wire.capability_offer(base, None, 'ios', enabled=True))

    def test_reciprocal_frame_uses_identical_encoded_bounds(self):
        wire = self.wire()
        self.assertIsNotNone(wire.envelope(dict(frame(), kind='reciprocal_frame')))
        for changes in ({'width': 161}, {'height': 97}, {'image': 'A' * 20000},
                        {'image': '!'}, {'codec': 'png'}, {'generation': True}):
            with self.subTest(changes=changes):
                self.assertIsNone(wire.envelope(dict(frame(), kind='reciprocal_frame', **changes)))
        self.assertIsNone(wire.envelope(dict(frame(161, 9), kind='reciprocal_frame')))

    def test_v1_only_peer_and_phones_cannot_negotiate_reciprocal_view(self):
        wire = self.wire()
        self.assertEqual([], wire.capability_offer([], ['portal_peek_v1'], 'windows', enabled=True))
        for platform in ('ios', 'android'):
            self.assertNotIn(wire.CAPABILITY, protocol.caps_for_peer([wire.CAPABILITY], platform))


if __name__ == '__main__':
    unittest.main()
