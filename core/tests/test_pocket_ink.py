"""Synthetic PNGs and authenticated loopback only; no screen or file exports."""
import copy
import struct
import unittest
import zlib

from core import protocol
from core.portal_peek import Frame
from core.tests import test_screen_channel


def png(width=2, height=1):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress((b'\0' + b'\x11\x22\x33\xff' * width) * height))
            + chunk(b'IEND', b''))


class PocketInkTests(unittest.TestCase):
    attach = test_screen_channel.ScreenChannelTests.attach
    start = test_screen_channel.ScreenChannelTests.start
    connect = test_screen_channel.ScreenChannelTests.connect
    accepted = test_screen_channel.ScreenChannelTests.accepted

    def setUp(self):
        test_screen_channel.ScreenChannelTests.setUp(self)
        from core.video_source_service import VideoSourceService
        self.service.close()
        self.service = VideoSourceService(self.capture, local_approval=lambda serial: serial == 7,
            safe=lambda: True, indicator=self.indicators.append, ink_enabled=True)
        self.addCleanup(self.service.close)
        self.caps.append('pocket_ink_v1')
        self.attach()
        self.frozen = Frame(png(), 2, 1, 'png')
        self.captures, self.composites, self.exports = [], [], []
        self.capture.capture_still = lambda: self.captures.append(True) or self.frozen
        self.capture.composite_still = lambda frame, strokes: self.composites.append((frame, strokes)) or frame
        self.service.export_allowed = lambda key, peer: True
        self.service.export_still = lambda peer, frame, current: self.exports.append((peer, frame, current())) or True
        self.sock, self.session, _ = self.accepted()

    def message(self, kind='ink_freeze', **fields):
        offer = self.posts[0]
        binding = {key: offer[key] for key in ('version', 'stream', 'source', 'destination', 'grant', 'epoch')}
        return dict(type='phone_screen', data=dict(kind=kind, stream='a' * 32,
            direction='computer-to-phone', video=binding, still='c' * 32, **fields))

    def send(self, message):
        protocol.send_msg(self.sock, self.session, message)
        return self.session.open(protocol.recv_frame(self.sock))['data']

    def test_authenticated_freeze_then_return_uses_retained_pixels_without_recapture(self):
        reply = self.send(self.message())
        self.assertEqual((reply['kind'], reply['status'], reply['width'], reply['height']),
                         ('ink_state', 'frozen', 2, 1))
        self.assertNotIn('data', reply)
        self.capture.capture_still = lambda: self.fail('Return recaptured the screen')
        reply = self.send(self.message('ink_return', strokes=[[[0, 0], [1, 1]]]))
        self.assertEqual(reply['status'], 'exported')
        self.assertEqual(self.composites, [(self.frozen, (((0., 0.), (1., 1.)),))])
        self.assertEqual(self.exports, [('62626262626262626262626262626262', self.frozen, True)])
        self.assertEqual(len(self.captures), 1)

    def test_snapshot_unavailable_is_explicit_and_retains_no_pixels(self):
        self.capture.capture_still = lambda: None
        self.assertEqual(self.send(self.message())['status'], 'snapshot-unavailable')
        self.assertFalse(self.service.handle_ink('link', self.message('ink_return', strokes=[])))
        self.assertEqual(self.exports, [])

    def test_source_without_snapshot_abi_refuses_without_capture_fallback(self):
        del self.capture.capture_still
        self.assertEqual(self.send(self.message())['status'], 'snapshot-unavailable')
        self.assertEqual(self.captures, [])

    def test_replayed_freeze_cannot_take_new_pixels_after_single_use_return(self):
        self.send(self.message())
        self.send(self.message('ink_return', strokes=[]))
        self.assertFalse(self.service.handle_ink('link', self.message()))
        self.assertEqual(self.captures, [True])

    def test_return_requires_independent_export_permission(self):
        self.send(self.message())
        self.service.export_allowed = lambda *_: False
        self.assertEqual(self.send(self.message('ink_return', strokes=[]))['status'], 'export-unavailable')
        self.assertEqual(self.composites, [])
        self.assertEqual(self.exports, [])

    def test_exact_active_grant_request_peer_and_still_are_required(self):
        self.send(self.message())
        good = self.message('ink_return', strokes=[])
        for key, value in (('grant', 'd' * 32), ('source', 'd' * 32),
                           ('destination', 'd' * 32), ('stream', 'd' * 32), ('epoch', 2)):
            changed = copy.deepcopy(good)
            changed['data']['video'][key] = value
            self.assertFalse(self.service.handle_ink('link', changed))
        changed = copy.deepcopy(good)
        changed['data']['stream'] = 'd' * 32
        self.assertFalse(self.service.handle_ink('link', changed))
        changed = copy.deepcopy(good)
        changed['data']['still'] = 'd' * 32
        self.assertFalse(self.service.handle_ink('link', changed))
        self.assertFalse(self.service.handle_ink('wrong-link', good))
        self.assertEqual(self.exports, [])

    def test_revocation_and_stop_discard_retained_still_and_late_return(self):
        self.send(self.message())
        good = self.message('ink_return', strokes=[])
        self.allowed = False
        self.assertFalse(self.service.handle_ink('link', good))
        self.service.stop()
        self.assertFalse(self.service.handle_ink('link', good))
        self.assertEqual(self.exports, [])

    def test_stop_during_snapshot_discards_late_pixels(self):
        def capture():
            self.service.stop()
            return self.frozen
        self.capture.capture_still = capture
        self.assertFalse(self.service.handle_ink('link', self.message()))
        self.assertEqual(self.exports, [])

    def test_revocation_during_composite_prevents_export(self):
        self.send(self.message())
        def composite(frame, _strokes):
            self.allowed = False
            return frame
        self.capture.composite_still = composite
        self.assertFalse(self.service.handle_ink('link', self.message('ink_return', strokes=[])))
        self.assertEqual(self.exports, [])

    def test_still_geometry_bytes_and_decode_memory_are_bounded(self):
        from core import pocket_ink
        self.assertTrue(pocket_ink.valid_still(self.frozen))
        for frame in (Frame(self.frozen.data, True, 1, 'png'),
                      Frame(self.frozen.data, 3, 1, 'png'),
                      Frame(self.frozen.data, 4096, 4096, 'png'),
                      Frame(self.frozen.data + b'\0' * (8 * 1024 * 1024), 2, 1, 'png')):
            self.assertFalse(pocket_ink.valid_still(frame))

    def test_malformed_wire_json_and_extra_fields_are_refused(self):
        from core import pocket_ink
        self.assertIsNone(pocket_ink.read(protocol.parse_message(
            b'{"type":"phone_screen","type":"phone_screen","data":{}}')))
        message = self.message()
        message['data']['extra'] = True
        self.assertFalse(self.service.handle_ink('link', message))

    def test_nan_boolean_outside_and_oversized_strokes_never_reach_compositor(self):
        self.send(self.message())
        for strokes in ([[[True, 0]]], [[[float('nan'), 0]]], [[[float('inf'), 0]]],
                        [[[-.1, 0]]], [[[0, 1.1]]], [[[0, 0]]] * 129,
                        [[[0, 0]] * 2049]):
            self.assertFalse(self.service.handle_ink('link', self.message('ink_return', strokes=strokes)))
        self.assertEqual(self.composites, [])

    def test_mutual_capability_is_required_even_on_current_authenticated_channel(self):
        self.service._links['link']['caps'] = ('video-v1', 'phone_screen_v1')
        self.assertFalse(self.service.handle_ink('link', self.message()))
        self.assertEqual(self.captures, [])

    def test_peer_capability_alone_cannot_enable_ink_without_local_opt_in(self):
        from core.video_source_service import VideoSourceService
        source = VideoSourceService(self.capture, local_approval=lambda _: True,
            safe=lambda: True, indicator=lambda _: None)
        self.addCleanup(source.close)
        source._links = self.service._links.copy()
        source._active = self.service._active
        self.assertFalse(source.handle_ink('link', self.message()))
        self.assertEqual(self.captures, [])
        source._active = None

    def test_export_guard_fails_after_stop_and_return_is_single_use(self):
        self.send(self.message())
        guards = []
        self.service.export_still = lambda peer, frame, current: guards.append(current) or True
        self.assertEqual(self.send(self.message('ink_return', strokes=[]))['status'], 'exported')
        self.assertFalse(self.service.handle_ink('link', self.message('ink_return', strokes=[])))
        self.service.stop()
        self.assertFalse(guards[0]())

    def test_writer_discards_ink_state_whose_grant_was_revoked_while_queued(self):
        listener = self.service._active['socket']
        self.assertTrue(listener.ink_state('c' * 32, 'frozen', current=lambda: False))
        self.capture.callback(b'next-synthetic-frame', 123, True)
        self.service.tick()
        received = self.session.open(protocol.recv_frame(self.sock))
        self.assertEqual(received['data']['kind'], 'packet')

    def test_existing_preview_envelope_is_unchanged(self):
        from core import picture_in_picture as pip
        self.assertIsNone(pip.frame_dimensions(png(1920, 1080)))
        self.assertFalse(pip.read(dict(type=pip.MESSAGE, action='frame', request='a' * 32,
            width=1920, height=1080, data='AAAA')))


if __name__ == '__main__':
    unittest.main()
