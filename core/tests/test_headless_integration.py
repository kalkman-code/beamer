"""Real paired media admission drives the viewer's existing input owner."""

import unittest

from core import owner, protocol
from core.tests.test_audio_security import A, B, pair


class HeadlessIntegrationTests(unittest.TestCase):
    def test_viewer_receive_grant_gates_ordered_owner_handoff_and_lock(self):
        try:
            from core import headless_media, headless_routes, headless_visit
        except ImportError:
            self.fail('Headless media, overlay routes and visit have not been integrated')

        now = [1.0]
        clock = lambda: now[0]
        source, viewer = pair()
        source.bind_media_peer(A, B)
        viewer.bind_media_peer(B, A)
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        sending = source.headless_media_session(caps, caps, clock=clock)
        receiving = viewer.headless_media_session(caps, caps, clock=clock)
        mode = dict(width=1920, height=1080,
                    visible=dict(x=0, y=0, width=1920, height=1080),
                    scale=1, codec='hevc', profile='main', level='4.1', cadence=60,
                    rate_bps=12_000_000, max_access_unit=1_048_576, colour='bt709-sdr420-8')
        offer = sending.offer('mini-display', '66' * 16, mode, '55' * 16, 1,
                              24830, approved=True, safe=True)
        rx, accepted = receiving.accept(viewer.open(source.seal(offer)[4:]),
                                         peer_host='127.0.0.1', port=24831)
        tx = sending.finish(source.open(viewer.seal(accepted)[4:]), peer_host='127.0.0.1')
        state = headless_media.state_message(offer, 1, safe=True, reason='ready')
        tx.observe(state)
        rx.observe(viewer.open(source.seal(state)[4:]))
        frame = None
        for packet in tx.seal_frame(1, 123, b'synthetic-keyframe', keyframe=True):
            frame = rx.open(packet, ('127.0.0.1', 24830)) or frame
        self.assertIsNotNone(frame)
        self.assertTrue(frame.keyframe)
        self.assertEqual(frame.payload, b'synthetic-keyframe')

        host_id, mini_id = protocol.id_text(B), protocol.id_text(A)
        route = headless_routes.compile_route(
            displays={'panel': dict(x=0, y=0, w=1920, h=1080)},
            machine_id=host_id, peer=mini_id, source_display='panel',
            output_display='mini-display', side='right', contact_span=(0.2, 0.8),
            target_span=(0.1, 0.7), live=True, authorised=True)['route']
        own = owner.Owner(host_id, clock)
        own.link_up(mini_id, True)
        visit = headless_visit.Visit(clock=clock)
        lease = dict(output='panel', foreground='synthetic-editor', pointer=(1919, 500))
        self.assertEqual(visit.start_owner(
            own, route, visit_id=offer['visit'], output_id=offer['output'],
            mode=mode, generation=1, lease=lease, edge_offset=0.5), [])
        move = dict(type='mousemove', data=dict(x=10, y=20))
        self.assertIsNone(own.on)
        self.assertEqual(own.input(move), [owner.LOCAL])
        self.assertFalse(visit.media_ready(receiving, **visit.media_binding,
                                           callback_token=visit.callback_token,
                                           decoded_idr=False, reciprocal_accepted=True))
        self.assertTrue(visit.media_ready(receiving, **visit.media_binding,
                                          callback_token=visit.callback_token,
                                          decoded_idr=True, reciprocal_accepted=True))
        self.assertIsNone(own.on)
        self.assertEqual(own.input(move), [owner.LOCAL])
        self.assertTrue(visit.enter())
        focus = next(action.message for action in visit.take_owner_actions()
                     if isinstance(action, owner.Send) and action.message['type'] == 'focus')
        self.assertEqual(focus['data']['headless_binding'], visit.media_binding)
        self.assertEqual(protocol.read_focus(focus, A)['headless_binding'], visit.media_binding)
        events = [move, dict(type='mousedown', data=dict(button='left')),
                  dict(type='mouseup', data=dict(button='left')),
                  dict(type='mousemove', data=dict(x=30, y=40))]
        for event in events:
            self.assertEqual(own.input(event), [])
        self.assertEqual(own.accept(mini_id, dict(route=own.route, display_peer=True)), [])
        replay = visit.release_owner(receiving, decoded_idr=True, reciprocal_accepted=True)
        self.assertEqual([action.message for action in replay], events)
        self.assertEqual(visit.state, headless_visit.REMOTE)

        locked = headless_media.state_message(offer, 2, safe=False, reason='locked')
        rx.observe(viewer.open(source.seal(locked)[4:]))
        self.assertFalse(receiving.ready_for(offer['visit'], offer['output'], offer['display'],
                                             mode, 1, decoded_idr=True,
                                             reciprocal_accepted=True, direction='receive'))
        self.assertEqual(visit.invalidate('locked'), lease)
        self.assertIsNone(own.on)
        self.assertFalse(visit.local_input_suppressed)
        self.assertEqual(own.input(move), [owner.LOCAL])


if __name__ == '__main__':
    unittest.main()
