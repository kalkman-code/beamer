"""Session activation and visit return negotiation use only the shared Python core."""

import copy
import unittest
from unittest import mock

from core import beam_wire, display_peers, owner, protocol, receiver, return_edge
from core.tests import made_up_time
from core.tests.test_display_peers import HOST, VM, settings
from core.tests.responder_harness import HERE, B, Machine, entry, reset_receiver_cursor
from core.tests.test_link import Side
from core.tests.test_headless_media_security import MODE


def assigned():
    held = settings()
    held['peers'][0]['caps'].append('display_peer_v1')
    return display_peers.assign(held, '1', VM, 'guest')[0]


@made_up_time.each_test
class RuntimeTests(unittest.TestCase):
    def runtime(self):
        from core.display_peer_runtime import Runtime
        return Runtime('mac', lambda _: True)

    def test_inactive_refresh_does_not_copy_unrelated_settings(self):
        class Unrelated:
            def __deepcopy__(self, memo):
                raise AssertionError('inactive runtime copied unrelated settings')

        from core.display_peer_runtime import Runtime
        for platform in ('mac', 'windows', 'x11'):
            with self.subTest(platform=platform):
                held = assigned()
                held['unrelated'] = Unrelated()
                runtime = Runtime(platform, lambda _: True)
                self.assertEqual(runtime.refresh(held)['routes'], [])
                self.assertEqual(runtime._settings, {})

    def test_active_snapshot_is_frozen_and_released_after_revocation(self):
        runtime, held = self.runtime(), assigned()
        self.assertTrue(runtime.activate(held, '1'))
        route = runtime.refresh(held)['routes'][0]
        held['peers'].clear()
        self.assertEqual(runtime.begin(route), route['return_zone'])
        self.assertEqual(runtime.refresh(held)['routes'], [])
        self.assertEqual(runtime._settings, {})
        self.assertIsNone(runtime.begin(route))

    def test_saved_assignment_needs_session_confirmation_and_begin_rechecks(self):
        runtime = self.runtime()
        held = assigned()
        self.assertEqual(runtime.refresh(held)['inactive'], {'1': 'confirmation_required'})
        self.assertTrue(runtime.activate(held, '1'))
        route = runtime.refresh(held)['routes'][0]
        self.assertEqual(runtime.begin(route), route['return_zone'])
        runtime.live = lambda _: False
        self.assertIsNone(runtime.begin(route))
        self.assertEqual(runtime.cancel(), route)
        runtime.live = lambda _: True
        self.assertEqual(runtime.refresh(held)['routes'], [])

    def test_binding_topology_pause_and_restart_disarm(self):
        for change in ('topology', 'pause', 'capability'):
            runtime, held = self.runtime(), assigned()
            self.assertTrue(runtime.activate(held, '1'))
            if change == 'topology':
                held['layout'][HOST]['displays']['0']['w'] = 99
            if change == 'capability':
                held['peers'][0]['caps'].remove('display_peer_v1')
            self.assertEqual(runtime.refresh(held, paused=change == 'pause')['routes'], [])
            self.assertEqual(runtime.refresh(assigned())['routes'], [])
        self.assertEqual(self.runtime().refresh(assigned())['routes'], [])

    def test_malformed_saved_state_disarms_without_raising(self):
        for saved in (None, [], {'assignments': None}):
            runtime, held = self.runtime(), assigned()
            runtime.activate(held, '1')
            held['display_peers'] = saved
            held['peers'] = None
            self.assertEqual(runtime.refresh(held)['routes'], [])

    def test_malformed_unrelated_peer_ids_do_not_break_confirmed_vm_routes(self):
        from core.display_peer_runtime import Runtime
        for platform in ('mac', 'windows', 'x11'):
            for identifier in ([], {}, None, 1, True):
                with self.subTest(platform=platform, identifier=identifier):
                    runtime, held = Runtime(platform, lambda _: True), assigned()
                    self.assertTrue(runtime.activate(held, '1'))
                    route = runtime.refresh(held)['routes'][0]
                    held['peers'].append({'id': identifier})
                    self.assertEqual(runtime.refresh(held)['routes'], [route])
                    self.assertEqual(runtime.begin(route), route['return_zone'])
                    held['peers'][0]['caps'].remove('display_peer_v1')
                    self.assertEqual(runtime.refresh(held)['routes'], [])

    def test_unconfirmed_display_remains_an_ordinary_host_source(self):
        held = assigned()
        held['layout'][HOST]['displays']['1']['h'] = 200
        held['layout'][HOST]['displays']['2'] = dict(x=0, y=100, w=100, h=100)
        held['layout'][VM]['displays']['other'] = dict(x=200, y=0, w=100, h=100)
        held = display_peers.assign(held, '1', VM, 'guest')[0]
        held = display_peers.assign(held, '2', VM, 'other')[0]
        runtime = self.runtime()
        self.assertTrue(runtime.activate(held, '1'))
        self.assertEqual([route['zone']['display'] for route in runtime.refresh(held)['routes']], ['0', '2'])


@made_up_time.each_test
class WireTests(unittest.TestCase):
    def test_display_peer_capability_uses_desktop_only_slot(self):
        caps = ['displays', 'desktop_actions_v1', 'desktop_context_v1', 'phone_layout_v1', 'display_peer_v1']
        self.assertEqual(protocol.caps_for_peer(caps, 'windows'),
                         ['displays', 'desktop_actions_v1', 'phone_layout_v1', 'display_peer_v1'])
        self.assertEqual(protocol.caps_for_peer(caps, 'ios'), ['displays', 'desktop_context_v1', 'phone_layout_v1'])

    def test_vm_audio_and_beam_offers_respect_legacy_budget(self):
        base = ['clipboard', 'clipboard_image', 'gestures', 'media_keys', 'text', 'settings',
                'design_sync', 'layout', 'profiles', 'displays', 'ping_rtt', 'phone_layout_v1',
                'files_v1', 'files_v2', 'clipboard_v2', 'desktop_context_v1', 'desktop_actions_v1',
                'display_peer_v1']
        for audio in (False, True):
            caps = protocol.caps_for_peer(base + (['audio_follow_v1'] if audio else []), 'windows')
            self.assertLessEqual(len(caps), 16)
            self.assertIn('display_peer_v1', caps)
            if audio:
                self.assertIn('audio_follow_v1', caps)
                self.assertNotIn('ping_rtt', caps)
            offered = beam_wire.capability_offer(caps, None, 'windows', enabled=True)
            self.assertEqual(len(offered), len(caps) + 1)
            self.assertTrue(set(caps) <= set(offered))
            if not audio:
                self.assertIn(beam_wire.CAPABILITY, offered)
                self.assertIn('ping_rtt', offered)
        self.assertIn('display_peer_v1', protocol.caps_for_peer(base + ['audio_follow_v1', 'file_drag_v1'], 'windows'))

    def test_budget_keeps_explicit_vm_clipboard_image_and_file_drag(self):
        alpha = ['clipboard', 'clipboard_image', 'clipboard_v2', 'gestures', 'media_keys', 'text', 'settings',
                 'design_sync', 'layout', 'profiles', 'displays', 'display_peer_v1', 'file_drag_v1',
                 'phone_layout_v1', 'files_v1', 'files_v2', 'desktop_context_v1', 'desktop_actions_v1',
                 'identify_screens', 'motion_path']
        caps = protocol.caps_for_peer(alpha, 'macos')
        self.assertLessEqual(len(caps), 16)
        self.assertIn('files_v1', caps)
        self.assertNotIn('files_v2', caps)
        self.assertIn('display_peer_v1', caps)
        self.assertIn('file_drag_v1', caps)
        self.assertIn('motion_path', caps)
        self.assertIn('clipboard_image', caps)
        self.assertNotIn('identify_screens', caps)
        # Without clipboard_v2 the legacy image capability stays and files_v2 still yields.
        legacy = protocol.caps_for_peer([cap for cap in alpha if cap != 'clipboard_v2'] + ['audio_follow_v1'], 'macos')
        self.assertIn('clipboard_image', legacy)

    def test_outbound_refuses_missing_mutual_capability_without_downgrade(self):
        link = Side().link()
        link._live = True
        link.peer_id = protocol.id_text(HERE)
        zone = dict(peer=protocol.id_text(B), kind='edge', display='guest', side='left',
                    target_display='host', target_side='right', contact_span=[0., 1.], target_span=[0., 1.])
        message = protocol.focus_v6(1, HERE, edge='right', offset=.5,
                                    display='guest', side='left', display_peer=zone)
        link._caps = {'displays', 'display_peer_v1'}
        link._own_caps = {'displays'}
        self.assertFalse(link.post(message))
        link._own_caps = {'displays', 'display_peer_v1'}
        link._caps = {'display_peer_v1'}
        self.assertFalse(link.post(message))
        link._caps = {'displays', 'display_peer_v1'}
        with mock.patch.object(link, '_enqueue', return_value=True) as queued:
            self.assertTrue(link.post(message))
        self.assertIn('display_peer', queued.call_args.args[0]['data'])

    def test_return_geometry_has_strict_bounds_and_identity(self):
        route = display_peers.compile_routes(assigned(), platform='mac', live=lambda _: True)['routes'][0]
        message = protocol.focus_v6(1, protocol.read_id(VM), edge='right', offset=.5,
                                    display='guest', side='left', display_peer=route['return_zone'])
        read = protocol.read_focus(message, protocol.read_id(VM))
        self.assertEqual(read['display_peer'], route['return_zone'])
        for field, value in (('contact_span', [0, 1.01]), ('target_span', [float('nan'), 1]),
                             ('kind', 'corner'), ('target_display', '../bad'),
                             ('side', 'right'), ('peer', 'bad')):
            bad = copy.deepcopy(message)
            bad['data']['display_peer'][field] = value
            self.assertTrue(protocol.read_focus(bad, protocol.read_id(VM))['malformed'], field)

    def test_owner_holds_input_until_guest_acknowledges_return(self):
        own = owner.Owner(HOST, lambda: 0)
        own.link_up(VM, True)
        zone = display_peers.compile_routes(assigned(), platform='mac', live=lambda _: True)['routes'][0]['return_zone']
        actions = own.go(VM, edge='right', offset=.5, display='guest', side='left', display_peer=zone)
        self.assertEqual(next(a.message for a in actions if isinstance(a, owner.Send))['data']['display_peer'], zone)
        key = {'type': 'keydown', 'data': {'key': 'a'}}
        self.assertEqual(own.input(key), [])
        actions = own.accept(VM, {'route': 1, 'display_peer': True})
        self.assertEqual([a.message for a in actions if isinstance(a, owner.Send)], [key])

    def test_missing_ack_returns_home_without_replaying_input(self):
        own = owner.Owner(HOST, lambda: 0)
        own.link_up(VM, True)
        own.go(VM, display_peer={'test': 'pending'})
        own.input({'type': 'keydown', 'data': {'key': 'a'}})
        own.accept(VM, {'route': 1})
        self.assertIsNone(own.on)

    def test_second_pending_vm_take_does_not_flush_unaccepted_input(self):
        own = owner.Owner(HOST, lambda: 0)
        own.link_up(VM, True)
        from core.tests.test_display_peers import OTHER
        own.link_up(OTHER, True)
        own.go(VM, display_peer={'test': 'pending'})
        own.input({'type': 'keydown', 'data': {'key': 'a'}})
        actions = own.go(OTHER, display_peer={'test': 'new pending'})
        self.assertFalse(any(isinstance(action, owner.Send) and action.message['type'] == 'keydown' for action in actions))


@made_up_time.each_test
class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.machine = Machine([entry(B, 'Host')])
        self.responder = self.machine.responder
        self.machine.desktop.display_map = lambda: {'guest': return_edge.Rect(0, 0, 200, 200)}
        self.link = mock.Mock(peer_id=B, own_id=HERE, route=0, allow_drive=True, held={},
                              platform='windows', port=24820,
                              own_caps={'displays', 'display_peer_v1'}, caps={'displays', 'display_peer_v1'})
        self.link.closed.is_set.return_value = False
        self.link.category_held = {'keyboard': {}, 'mouse': {}}
        self.link.key_route_held = set()
        self.link.pointer_gesture = []
        reset_receiver_cursor(self.link)
        self.zone = dict(peer=protocol.id_text(B), kind='edge', display='guest', side='left',
                         target_display='host', target_side='right', contact_span=[0., .5], target_span=[.5, 1.])

    def take(self, **kw):
        self.responder._on_focus(self.link, protocol.focus_v6(1, HERE, edge='right', offset=.25,
                                                            display='guest', side='left',
                                                            display_peer=kw.get('zone', self.zone)))

    def test_guest_installs_exact_return_before_ack_and_discards_on_release(self):
        self.take()
        self.assertEqual(self.responder.owner, B)
        self.assertEqual(self.link.post.call_args_list[0].args[0]['data'], {'route': 1, 'display_peer': True})
        self.assertEqual(len(self.responder._armed), 1)
        model = self.responder._armed[0][1]
        self.assertEqual((model.display, model.target_display, model.contact_span), ('guest', 'host', (0., .5)))
        self.responder._on_focus(self.link, protocol.focus_v6(2, B))
        self.assertEqual(self.responder._armed, [])
        self.assertIsNone(self.responder._display_peer_zone)

    def test_guest_refuses_unsupported_unconsented_spoofed_and_missing_display(self):
        for change in ('caps', 'consent', 'spoof', 'display', 'mobile', 'port', 'missing_model'):
            with self.subTest(change=change):
                self.setUp()
                if change == 'caps':
                    self.link.own_caps = set()
                if change == 'consent':
                    self.link.allow_drive = False
                if change == 'spoof':
                    self.zone['peer'] = HOST
                if change == 'display':
                    self.machine.desktop.display_map = lambda: {}
                if change == 'mobile':
                    self.link.platform = 'ios'
                if change == 'port':
                    self.link.port = 0
                if change == 'missing_model':
                    self.machine.settings.data['peers'][0]['port'] = 0
                self.take()
                self.assertIsNone(self.responder.owner)
                self.assertEqual(self.link.post.call_args.args[0]['type'], 'refuse')

    def test_guest_topology_change_ends_visit_on_rearm(self):
        self.take()
        self.machine.desktop.display_map = lambda: {'guest': return_edge.Rect(0, 0, 300, 200)}
        self.responder.rearm()
        self.assertIsNone(self.responder.owner)
        self.assertIsNone(self.responder._display_peer_zone)
        message = next(call.args[0] for call in self.link.post.call_args_list if call.args[0]['type'] == 'switch')
        self.assertEqual(message['data']['display'], 'host')

    def test_headless_take_resolves_owned_raw_id_and_rechecks_authority(self):
        binding = dict(visit_id='55' * 16, output_id='66' * 16, display_id='9',
                       mode=MODE, generation=1)
        self.machine.desktop.display_map = lambda: {
            '0': return_edge.Rect(0, 0, 200, 200),
            '1': return_edge.Rect(200, 0, 200, 200),
        }
        self.machine.desktop.display_index_for_id = lambda raw: '1' if raw == '9' else None
        service = mock.Mock(role='source')
        service.authorised_input_binding.return_value = True
        self.responder._headless_service = service
        self.link.caps = self.link.own_caps = {'displays', 'display_peer_v1', 'headless_display_v1'}
        zone = dict(self.zone, display='9')
        message = protocol.focus_v6(1, HERE, edge='right', offset=.25,
                                    display='9', side='left', display_peer=zone)
        message['data']['headless_binding'] = binding
        self.responder._on_focus(self.link, message)
        self.assertEqual(self.responder.owner, B)
        self.assertEqual(self.responder._armed[0][1].display, '1')
        service.authorised_input_binding.assert_called_with(protocol.id_text(B), binding)
        service.authorised_input_binding.return_value = False
        self.responder.rearm()
        self.assertIsNone(self.responder.owner)

    def test_headless_raw_id_never_aliases_a_physical_index(self):
        binding = dict(visit_id='55' * 16, output_id='66' * 16, display_id='1',
                       mode=MODE, generation=1)
        self.machine.desktop.display_map = lambda: {'1': return_edge.Rect(0, 0, 200, 200)}
        self.machine.desktop.display_index_for_id = lambda raw: None
        service = mock.Mock(role='source')
        service.authorised_input_binding.return_value = True
        self.responder._headless_service = service
        self.link.caps = self.link.own_caps = {'displays', 'display_peer_v1', 'headless_display_v1'}
        message = protocol.focus_v6(1, HERE, edge='right', offset=.25,
                                    display='1', side='left', display_peer=dict(self.zone, display='1'))
        message['data']['headless_binding'] = binding
        self.responder._on_focus(self.link, message)
        self.assertIsNone(self.responder.owner)
        self.assertEqual(self.link.post.call_args.args[0]['type'], 'refuse')

    def test_headless_deferred_landing_does_not_warp_after_display_reorder(self):
        binding = dict(visit_id='55' * 16, output_id='66' * 16, display_id='9',
                       mode=MODE, generation=1)
        self.machine.desktop.display_map = lambda: {
            '0': return_edge.Rect(0, 0, 200, 200),
            '1': return_edge.Rect(200, 0, 200, 200),
        }
        index = ['1']
        self.machine.desktop.display_index_for_id = lambda raw: index[0] if raw == '9' else None
        pending = []
        def defer(x, y, placed, *, place_if_current):
            pending.append(lambda: place_if_current(
                lambda: (self.machine.desktop.set_cursor_position(x, y), placed())))
        self.machine.desktop.set_cursor_position_with_callback = defer
        service = mock.Mock(role='source')
        service.authorised_input_binding.return_value = True
        self.responder._headless_service = service
        self.link.caps = self.link.own_caps = {'displays', 'display_peer_v1', 'headless_display_v1'}
        message = protocol.focus_v6(1, HERE, edge='right', offset=.25,
                                    display='9', side='left',
                                    display_peer=dict(self.zone, display='9'),
                                    headless_binding=binding)

        self.responder._on_focus(self.link, message)
        self.assertEqual(self.responder.owner, B)
        self.assertEqual(len(pending), 1)
        index[0] = '0'
        pending.pop()()
        self.assertEqual(self.machine.desktop.placed, [])
        self.assertIsNone(self.responder.owner)

    def test_failed_arming_cannot_acknowledge_a_vm_visit(self):
        with mock.patch.object(self.responder, '_arm_locked'):
            self.take()
        self.assertIsNone(self.responder.owner)
        self.assertFalse(any(call.args[0]['type'] == 'accept' for call in self.link.post.call_args_list))

    def test_guest_vm_return_precedes_local_monitor_resistance(self):
        self.take()
        self.responder.local_motion = mock.Mock(return_value=(True, True))
        self.responder._zones_locked = mock.Mock(return_value=True)
        self.assertTrue(self.responder._local_or_zones_locked(self.link, {'dx': -20, 'dy': 0}, []))
        self.responder.local_motion.assert_not_called()
        self.responder._zones_locked.assert_called_once()

    def test_queued_guest_path_keeps_each_return_zone_sample(self):
        self.take()
        self.link.incoming_moves_at = None
        self.link.incoming_move_last_at = 0
        self.responder._zones_locked = mock.Mock(return_value=False)
        message = protocol.mousemove_msg(1, 0, 1)
        for seq in range(2, 7):
            message = protocol.coalesce_mousemove(message, protocol.mousemove_msg(1, 0, seq))
        self.responder._on_input(self.link, message)
        self.assertEqual(self.responder._zones_locked.call_count, 6)
        self.assertEqual([call.args[1]['dx'] for call in self.responder._zones_locked.call_args_list],
                         [1] * 6)


if __name__ == '__main__':
    unittest.main()
