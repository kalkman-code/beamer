"""Portal lifecycle through real lease models, using synthetic screen frames."""
import unittest
from core import portal_peek
from core.portal_runtime import PortalRuntime, crop_for_arrival, near_route
from core.return_edge import Rect, ReturnEdge, PartEdge

ARRIVAL = dict(edge='left', offset=.5, display=None, side=None)
PEER = 'ab' * 16
CAPS = ('portal_peek_v2',)


class Capture:
    def __init__(self):
        self.calls = []
        self.enabled = False
        self.permission = True
    def set_enabled(self, value): self.enabled = value
    def available(self): return self.enabled and self.permission
    def safe(self): return True
    def capture(self, region):
        self.calls.append(region)
        return portal_peek.Frame(b'jpeg', 160, 96, 'jpeg')
    def stop(self): self.enabled = False


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.now = 1.
        self.capture = Capture()
        self.sent, self.jobs = [], []
        self.runtime = PortalRuntime(self.capture, lambda peer, arrival: (0, 0, 640, 384),
            lambda peer: True, clock=lambda: self.now, submit=self.jobs.append)
        self.key = object()
        self.runtime.attach(self.key, self.key, PEER, CAPS, self.sent.append)
        self.addCleanup(self.runtime.close)
    def enable(self):
        self.runtime.set_enabled(True)
        self.runtime.handle(self.key, dict(type='portal_peek', data=dict(kind='state', enabled=True)))
    def request(self):
        return dict(type='portal_peek', data=dict(kind='request', token='a'*32, generation=1, arrival=ARRIVAL))
    def test_default_off_never_captures_or_schedules_capture(self):
        self.sent.clear()
        self.runtime.handle(self.key, self.request())
        self.assertFalse(self.runtime.approach(PEER, ARRIVAL))
        self.assertEqual((self.capture.calls, self.jobs, self.sent), ([], [], []))
    def test_enabled_requires_remote_opt_in(self):
        self.runtime.set_enabled(True)
        self.assertFalse(self.runtime.approach(PEER, ARRIVAL))
        self.runtime.handle(self.key, self.request())
        self.assertEqual(self.jobs, [])
    def test_capture_runs_on_worker_and_only_one_pending_job(self):
        self.enable()
        self.runtime.handle(self.key, self.request())
        self.runtime.handle(self.key, self.request())
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(self.capture.calls, [])
        self.jobs.pop()()
        self.assertEqual(self.capture.calls, [(0, 0, 640, 384)])
    def test_disable_cancels_queued_worker(self):
        self.enable()
        self.runtime.handle(self.key, self.request())
        self.runtime.set_enabled(False)
        self.jobs.pop()()
        self.assertEqual(self.capture.calls, [])
    def test_detached_session_cannot_schedule_or_revive(self):
        self.enable()
        self.runtime.detach(self.key)
        self.runtime.handle(self.key, self.request())
        self.assertEqual(self.jobs, [])
    def test_writer_rejects_request_after_leave_or_disable(self):
        self.enable()
        self.assertTrue(self.runtime.approach(PEER, ARRIVAL))
        message = self.sent[-1]
        self.assertTrue(self.runtime.may_send(self.key, message, self.key))
        self.runtime.leave()
        self.assertFalse(self.runtime.may_send(self.key, message, self.key))
    def test_approach_renewal_is_bounded_to_three_per_second(self):
        self.enable()
        self.runtime.approach(PEER, ARRIVAL)
        count = len(self.sent)
        self.runtime.approach(PEER, ARRIVAL)
        self.assertEqual(len(self.sent), count)
        self.now += .34
        self.runtime.approach(PEER, ARRIVAL)
        self.assertEqual(len(self.sent), count+1)
    def test_moving_along_same_route_cannot_bypass_request_cadence(self):
        self.enable()
        self.runtime.approach(PEER, ARRIVAL)
        count = len(self.sent)
        self.runtime.approach(PEER, dict(ARRIVAL, offset=.6))
        self.assertEqual(len(self.sent), count)
    def test_queued_worker_cannot_capture_after_lease_deadline(self):
        self.enable()
        self.runtime.handle(self.key, self.request())
        self.now += .61
        self.jobs.pop()()
        self.assertEqual(self.capture.calls, [])
    def test_source_route_revocation_discards_capture_completing_late(self):
        self.enable()
        def capture(region):
            self.runtime.leave(force=True)
            return portal_peek.Frame(b'jpeg', 160, 96, 'jpeg')
        self.capture.capture = capture
        self.runtime.handle(self.key, self.request())
        self.sent.clear()
        self.jobs.pop()()
        self.assertEqual(self.sent, [])
    def test_idle_local_pointer_updates_do_not_cancel_remote_source_worker(self):
        self.enable()
        self.runtime.handle(self.key, self.request())
        self.runtime.leave()
        self.jobs.pop()()
        self.assertEqual(self.capture.calls, [(0, 0, 640, 384)])
    def test_capture_completing_after_received_request_deadline_sends_nothing(self):
        self.enable()
        def capture(region):
            self.now += .02
            return portal_peek.Frame(b'jpeg', 160, 96, 'jpeg')
        self.capture.capture = capture
        self.runtime.handle(self.key, self.request())
        self.now += .59
        self.sent.clear()
        self.jobs.pop()()
        self.assertEqual(self.sent, [])
    def test_permission_revocation_invalidates_pending_writer(self):
        self.enable()
        self.runtime.approach(PEER, ARRIVAL)
        message = self.sent[-1]
        self.capture.permission = False
        self.runtime.refresh()
        self.assertFalse(self.runtime.may_send(self.key, message, self.key))

    def test_receiver_authority_can_be_revoked_during_capture(self):
        self.enable()
        self.runtime.capture_allowed = lambda peer: False
        self.runtime.handle(self.key, self.request())
        for job in self.jobs:
            job()
        self.assertEqual(self.capture.calls, [])

    def test_capture_cadence_is_global_across_authenticated_sessions(self):
        self.enable()
        self.runtime.handle(self.key, self.request())
        self.jobs.pop()()
        second = object()
        self.runtime.attach(second, second, 'second-peer', CAPS, self.sent.append)
        self.runtime.handle(second, dict(type='portal_peek', data=dict(kind='state', enabled=True)))
        self.runtime.handle(second, self.request())
        self.assertEqual(self.jobs, [])


class RouteTests(unittest.TestCase):
    def test_disabled_last_route_does_not_revert_to_legacy_edge_authority(self):
        from core.portal_runtime import local_arrival_allowed
        self.assertFalse(local_arrival_allowed(dict(edge='right', offset=.5, display=None, side=None),
            [dict(peer=PEER, kind='edge', side='right', off=True)], PEER, 'right', [Rect(0,0,1000,600)], {}))
    def test_capture_authority_is_bound_to_local_display_and_span(self):
        from core.portal_runtime import local_arrival_allowed
        monitors = [Rect(0,0,1000,600), Rect(1000,0,1000,600)]
        displays = {'0':monitors[0], '1':monitors[1]}
        zones = [dict(peer=PEER, kind='edge', side='left', display='0', contact_span=[.2,.4])]
        arrival = dict(edge='left', side='left', display='0', offset=.3)
        self.assertTrue(local_arrival_allowed(arrival, zones, PEER, 'left', monitors, displays))
        self.assertFalse(local_arrival_allowed({**arrival, 'display':'1'}, zones, PEER, 'left', monitors, displays))
        self.assertFalse(local_arrival_allowed({**arrival, 'offset':.7}, zones, PEER, 'left', monitors, displays))
    def test_crop_clamps_to_resolved_negative_coordinate_screen(self):
        screen = Rect(-1200, -100, 1200, 800)
        self.assertEqual(crop_for_arrival(ARRIVAL, [screen], {}), (-1200, 108, 640, 384))
    def test_unknown_requested_display_is_rejected(self):
        self.assertIsNone(crop_for_arrival({**ARRIVAL, 'display':'missing', 'side':'left'}, [Rect(0,0,800,600)], {}))
    def test_near_route_obeys_parts_and_arrival_mapping_without_feeding_pressure(self):
        model = PartEdge('right', parts=('middle',))
        screens = [Rect(0, 0, 1000, 600)]
        self.assertIsNone(near_route([(PEER, model)], screens, (985, 30), {}))
        hit = near_route([(PEER, model)], screens, (985, 300), {})
        self.assertEqual(hit['arrival'], ARRIVAL)
        self.assertEqual(hit['point'], (999, 300))
        self.assertEqual(model.pressure, 0)
    def test_route_leave_beyond_approach_distance(self):
        self.assertIsNone(near_route([(PEER, ReturnEdge('right'))], [Rect(0,0,1000,600)], (900,300), {}))


class PresentationTests(unittest.TestCase):
    def test_image_is_inside_oval_before_energy_rim(self):
        from core import effects, fx_two_portals
        frame = portal_peek.Frame(b'jpeg', 160, 96, 'jpeg')
        state = effects.state(1000, 600, 'windows', 'edge', ['#187bcd'],
            point=effects.point(999, 300), region=type('R', (), dict(edge='right', kind='edge'))(),
            since=None, pressure=.5, portal_frame=frame)
        pen = effects.Pen()
        fx_two_portals._portal(pen, state, True)
        kinds = [op[0] for op in pen.ops]
        self.assertIn('image', kinds)
        self.assertLess(kinds.index('image'), kinds.index('stroke'))
        image = pen.ops[kinds.index('image')]
        self.assertEqual(image[1][-1], ('Z',))
        self.assertIs(image[2], frame)
