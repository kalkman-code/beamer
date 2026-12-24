import base64
import unittest

from core import picture_in_picture as pip
from core.portal_peek import Frame
from core.tests import made_up_time, waiting


class Capture:
    def __init__(self):
        self.approve = None
        self.is_safe = True
        self.stops = 0
    def request(self, name, callback):
        self.name, self.approve = name, callback
    def safe(self):
        return self.is_safe
    def capture(self):
        return Frame(JPEG, 1, 1, 'jpeg')
    def stop(self):
        self.stops += 1


# A complete synthetic 1x1 JPEG; its encoded geometry is checked before native decode.
JPEG = base64.b64decode('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAf/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFQEBAQAAAAAAAAAAAAAAAAAAAAX/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCwAB//2Q==')


@made_up_time.each_test
class PictureInPictureTests(unittest.TestCase):
    def tick(self):
        self.service.tick()
        if self.service._worker is not None:
            waiting.ended(self.service._worker)
            self.assertFalse(self.service._worker.is_alive())
    def setUp(self):
        self.now = 0
        self.capture = Capture()
        self.sent, self.states = [], []
        self.service = pip.Service(self.capture, lambda *args: self.states.append(args), clock=lambda: self.now)
        self.key = object()
        self.service.attach(self.key, 'a' * 32, 'Computer A', {pip.CAPABILITY}, lambda m: self.sent.append(m) or True)

    def test_source_requires_current_local_approval_before_any_frame(self):
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.assertTrue(self.service.consent_pending.is_set())
        self.service.tick()
        self.assertFalse(any(m['action'] == 'frame' for m in self.sent))
        self.capture.approve(True)
        self.assertFalse(self.service.consent_pending.is_set())
        self.tick()
        self.assertEqual([m['action'] for m in self.sent], ['status', 'status', 'frame'])
        self.assertEqual(self.sent[-1]['data'], base64.b64encode(JPEG).decode('ascii'))

    def test_input_invalidates_consent_before_a_late_share_click(self):
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.service.consent_pending.clear()
        self.capture.approve(True, "private-display")
        self.tick()
        self.assertEqual(self.sent[-1]['status'], 'declined')
        self.assertFalse(any(m['action'] == 'frame' for m in self.sent))

    def test_viewing_still_works_after_hundreds_of_requests_on_one_link(self):
        for number in range(400):
            request = f'{number:032x}'
            message = {'type': pip.MESSAGE, 'action': 'request', 'request': request}
            self.assertTrue(self.service.handle(self.key, message), number)
            self.service.handle(self.key, dict(message, action='stop'))
            self.assertFalse(self.service.handle(self.key, message))
            self.now += pip.PENDING_TIMEOUT + 1
        self.assertLessEqual(len(self.service._peers[self.key].seen), 128)

    def test_cancel_fences_late_approval_and_stops_capture(self):
        req = {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32}
        self.service.handle(self.key, req)
        self.service.handle(self.key, dict(req, action='stop'))
        self.capture.approve(True)
        self.tick()
        self.assertFalse(any(m['action'] == 'frame' for m in self.sent))
        self.assertFalse(self.service.consent_pending.is_set())
        self.assertGreater(self.capture.stops, 0)

    def test_viewer_close_passes_actual_writer_authority_gate(self):
        delivered = []
        def send(message):
            allowed = self.service.may_send(self.key, message)
            if allowed:
                delivered.append(message)
            return allowed
        self.service._peers[self.key].send = send
        self.assertIsNotNone(self.service.request('a' * 32))
        self.service.cancel('a' * 32)
        self.assertEqual([m['action'] for m in delivered], ['request', 'stop'])

    def test_source_stop_revokes_a_previously_queued_frame_before_write(self):
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.capture.approve(True)
        self.tick()
        frame = self.sent[-1]
        self.assertTrue(self.service.may_send(self.key, frame))
        self.service.cancel('a' * 32)
        self.assertFalse(self.service.may_send(self.key, frame))

    def test_unsafe_capture_revokes_and_requires_a_fresh_request(self):
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.capture.approve(True)
        self.capture.is_safe = False
        self.tick()
        self.assertEqual(self.sent[-1]['status'], 'stopped')
        self.capture.is_safe = True
        self.now += 1
        self.tick()
        self.assertFalse(any(m['action'] == 'frame' for m in self.sent))

    def test_viewer_rejects_unsolicited_bad_geometry_and_stale_link_frames(self):
        request = self.service.request('a' * 32)
        self.assertIsNotNone(request)
        accepted = {'type': pip.MESSAGE, 'action': 'status', 'request': request, 'status': 'live'}
        self.service.handle(self.key, accepted)
        frame = {'type': pip.MESSAGE, 'action': 'frame', 'request': request,
                 'data': base64.b64encode(JPEG).decode('ascii'), 'width': 1, 'height': 1}
        self.service.handle(object(), frame)
        self.service.handle(self.key, dict(frame, width=10000))
        self.assertFalse(any(state[1] == 'frame' for state in self.states))
        self.service.handle(self.key, frame)
        self.assertEqual(self.states[-1][1], 'frame')
        self.now = 2
        self.tick()
        self.assertEqual(self.states[-1][1], 'stopped')

    def test_link_loss_clears_pixels_and_source_and_never_reconnects_grant(self):
        request = self.service.request('a' * 32)
        self.service.detach(self.key)
        self.assertEqual(self.states[-1][1], 'stopped')
        self.assertIsNone(self.service.request('a' * 32))

    def test_unknown_fields_and_boolean_dimensions_are_rejected(self):
        request = self.service.request('a' * 32)
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'status', 'request': request, 'status': 'live'})
        frame = {'type': pip.MESSAGE, 'action': 'frame', 'request': request,
                 'data': base64.b64encode(JPEG).decode('ascii'), 'width': True, 'height': 1}
        self.assertFalse(self.service.handle(self.key, frame))
        self.assertFalse(self.service.handle(self.key, dict(frame, width=1, extra=3)))

    def test_sourcing_and_viewing_cannot_form_capture_cycle(self):
        self.service.request('a' * 32)
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.assertEqual(self.sent[-1]['status'], 'busy')
        self.assertIsNone(self.capture.approve)

    def test_approval_expires_and_duplicate_request_never_reopens_it(self):
        message = {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32}
        self.service.handle(self.key, message)
        approve = self.capture.approve
        self.now = 31
        self.tick()
        approve(True)
        self.service.handle(self.key, message)
        self.assertIs(self.capture.approve, approve)
        self.assertFalse(self.service.consent_pending.is_set())

    def test_incoming_request_publishes_waiting_before_local_consent(self):
        pending = []
        self.service.on_state = lambda *state: pending.append((state, self.capture.approve))
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.assertEqual(pending, [(('a' * 32, 'waiting', None, '1' * 32), None)])
        self.assertIsNotNone(self.capture.approve)
        self.assertFalse(any(message['action'] == 'frame' for message in self.sent))

    def test_tick_demand_keeps_remaining_viewer_request_until_its_cancel(self):
        self.assertTrue(callable(getattr(self.service, 'needs_tick', None)),
                        'Adapters need the current pending/live request demand')
        self.assertFalse(self.service.needs_tick())
        other = object()
        self.service.attach(other, 'b' * 32, 'Computer B', {pip.CAPABILITY}, lambda _: True)
        first = self.service.request('a' * 32)
        self.assertTrue(self.service.needs_tick())
        self.assertIsNotNone(self.service.request('b' * 32))
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'status',
                                      'request': first, 'status': 'live'})
        self.now = 2
        self.tick()
        self.assertFalse(self.service.viewing('a' * 32))
        self.assertTrue(self.service.needs_tick())
        self.service.cancel('b' * 32)
        self.assertFalse(self.service.needs_tick())

    def test_source_tick_demand_survives_approval_and_ends_on_detach(self):
        self.assertTrue(callable(getattr(self.service, 'needs_tick', None)),
                        'Adapters need the current pending/live request demand')
        self.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.assertTrue(self.service.needs_tick())
        self.capture.approve(True)
        self.assertTrue(self.service.needs_tick())
        self.service.detach(self.key)
        self.assertFalse(self.service.needs_tick())


def synthetic_jpeg(width, height, padding=0):
    # Geometry fixture for wire checks only. Native decoder tests use real images.
    start = JPEG.index(b'\xff\xc0')
    return (JPEG[:start + 5] + height.to_bytes(2, 'big') + width.to_bytes(2, 'big')
            + JPEG[start + 9:-2] + b'\0' * padding + JPEG[-2:])


@made_up_time.each_test
class SharpStillsTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.capture = Capture()
        self.sizes = []
        self.frame = Frame(synthetic_jpeg(3840, 2160), 3840, 2160, 'jpeg')

        def capture(viewport, quality):
            self.sizes.append((viewport, quality))
            return self.frame

        self.capture.capture = capture
        self.sent = []
        self.service = pip.Service(self.capture, clock=lambda: self.now)
        self.service.attach('sharp', 'peer', 'Computer', {pip.CAPABILITY, pip.SHARP_CAPABILITY},
                            lambda msg: self.sent.append(msg) or True)
        self.request = dict(type=pip.MESSAGE, action='request', request='a' * 32,
                            version=2, width=3840, height=2160)

    def tick(self, now):
        self.now = now
        self.service.tick()
        if self.service._worker is not None:
            waiting.ended(self.service._worker)
            self.assertFalse(self.service._worker.is_alive())

    def test_contract_bounds_and_native_fit(self):
        self.assertEqual(pip.fit_size(3840, 2160, (4096, 2160)), (3840, 2160))
        self.assertEqual(pip.fit_size(2160, 3840, (1080, 1920)), (1080, 1920))
        self.assertEqual(pip.fit_size(1920, 1080, (800, 800)), (800, 450))
        self.assertIsNotNone(pip.read(self.request))
        for changes in (dict(width=4097), dict(width=True), dict(width=4096, height=4096),
                        dict(version=3), dict(extra=True)):
            self.assertIsNone(pip.read(dict(self.request, **changes)))
        data = self.frame.data
        self.assertIsNone(pip.frame_dimensions(data))
        self.assertEqual(pip.frame_dimensions(data, sharp=True), (3840, 2160))
        self.assertIsNone(pip.frame_dimensions(synthetic_jpeg(4096, 4096), sharp=True))
        data = synthetic_jpeg(480, 270, pip.byte_limit(480, 270))
        self.assertIsNone(pip.frame_dimensions(data, sharp=True))
        data = synthetic_jpeg(3840, 2160, pip.MAX_SHARP_BYTES)
        self.assertIsNone(pip.frame_dimensions(data, sharp=True))

    def test_v1_peer_keeps_unversioned_request_and_rejects_sharp_message(self):
        self.service.attach('old', 'older', 'Old computer', {pip.CAPABILITY},
                            lambda msg: self.sent.append(msg) or True)
        self.assertFalse(self.service.handle('old', self.request))
        self.assertIsNone(self.capture.approve)
        self.assertIsNotNone(self.service.request('older', (3840, 2160)))
        self.assertEqual(set(self.sent[-1]), {'type', 'action', 'request'})
        self.assertEqual(pip.wire_limit({pip.CAPABILITY}, {pip.CAPABILITY, pip.SHARP_CAPABILITY}),
                         4 * ((pip.MAX_BYTES + 2) // 3) + 1024)

    def test_ack_pacing_adapts_quality_and_unchanged_pixels_send_heartbeat(self):
        self.assertTrue(self.service.handle('sharp', self.request))
        self.tick(0)
        self.assertFalse(self.sizes)
        self.capture.approve(True)
        self.tick(0)
        self.assertEqual(self.sizes, [((3840, 2160), 82)])
        self.assertEqual(self.sent[-1]['serial'], 1)
        ack = dict(type=pip.MESSAGE, action='ack', request=self.request['request'], version=2, serial=1)
        self.tick(.02)
        self.assertEqual(len(self.sizes), 1)
        self.assertTrue(self.service.handle('sharp', ack))
        self.tick(.03)
        self.assertEqual(len(self.sizes), 1)
        self.tick(.04)
        self.assertEqual(len(self.sizes), 2)
        self.assertEqual(self.sent[-1]['serial'], 1)
        self.tick(1.05)
        self.assertEqual(self.sent[-1]['status'], 'live')
        self.tick(1.09)
        self.assertEqual(len(self.sizes), 3)

        self.assertTrue(self.service.handle('sharp', dict(self.request, action='resize', width=1280, height=720)))
        self.frame = Frame(synthetic_jpeg(1280, 720), 1280, 720, 'jpeg')
        self.tick(1.1)
        self.assertEqual(self.sent[-1]['serial'], 2)
        self.tick(1.25)
        self.assertEqual(self.sizes[-1], ((1280, 720), 82))
        self.assertFalse(self.service.handle('sharp', ack))
        self.assertTrue(self.service.handle('sharp', dict(ack, serial=2)))
        self.tick(1.26)
        self.assertEqual(self.sizes[-1], ((1280, 720), 74))

    def test_viewer_acks_frames_and_keeps_static_view_alive(self):
        request = self.service.request('peer', (3840, 2160))
        live = dict(type=pip.MESSAGE, action='status', request=request, status='live')
        self.assertEqual(self.sent[-1]['version'], 2)
        self.assertTrue(self.service.handle('sharp', live))
        frame = dict(type=pip.MESSAGE, action='frame', request=request, version=2, serial=1,
                     width=3840, height=2160, data=base64.b64encode(self.frame.data).decode('ascii'))
        self.assertTrue(self.service.handle('sharp', frame))
        self.assertEqual(self.sent[-1]['action'], 'ack')
        self.assertFalse(self.service.handle('sharp', frame))
        self.tick(4)
        self.assertTrue(self.service.handle('sharp', live))
        self.tick(8)
        self.assertTrue(self.service.current('peer', request))
        self.tick(10)
        self.assertFalse(self.service.current('peer', request))
