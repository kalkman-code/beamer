"""Beam A safety acceptance; successful execution has its separate, mandatory red gate."""

from dataclasses import replace
import unittest
import uuid

from core import protocol
from core.beam_gestures import BeamCaptureGate, CaptureContext, GateEvent
from core.beam_link import BeamClient
from core.beam_store import BeamStore
from core.tests.beam_a_harness import AcceptanceCase, B, C, CIRCLE, OWNER, SOURCES, request
from win_app.beam_capture import beam_gesture_capability


class BeamASafetyMatrix(AcceptanceCase):
    def test_each_authenticated_source_gets_only_projection_and_refusal_leaves_input_live(self):
        for platform in SOURCES:
            with self.subTest(platform=platform):
                machine = self.machine()
                source, welcome = self.connect(machine, platform)
                self.assertIn('beam_v1', welcome['caps'])
                menu = self.menu(source)
                self.assertEqual(menu['set_id'], self.sets[0])
                self.assertEqual(menu['entries'][0]['label'], 'First phone actions')
                self.assertNotIn('action', menu['entries'][0])
                self.assertTrue(menu['entries'][0]['available'])
                self.assertEqual(self.invoke(source, menu), 'unsupported_context')
                self.assertEqual(machine.injected(), [])
                self.ordinary_input(machine, source)

    def test_two_phones_keep_independent_private_menus_and_never_read_each_others_set(self):
        machine = self.machine()
        first, _ = self.connect(machine, 'ios', B)
        second, _ = self.connect(machine, 'android', C)
        for source, own, other, action in ((first, self.sets[0], self.sets[1], self.actions[0]),
                                            (second, self.sets[1], self.sets[0], self.actions[1])):
            with self.subTest(set_id=own):
                forbidden = request(set_id=other)
                source.send(forbidden)
                menu = self.menu(source)
                self.assertEqual(menu['set_id'], own)
                self.assertEqual([row['action_id'] for row in menu['entries']], [action])
                # The later allowed response is a FIFO barrier for the denied request.
                self.assertFalse(any(message.get('data', {}).get('request_id') == forbidden['data']['request_id']
                                     for message in source.seen))
                other_menu = self.store.menu_snapshot(protocol.id_text(C if source is first else B), other)
                self.assertEqual(self.invoke(source, other_menu), 'permission_denied')

    def test_editing_one_private_set_never_replaces_the_other_phone_menu_or_default(self):
        machine = self.machine()
        first, _ = self.connect(machine, 'ios', B)
        second, _ = self.connect(machine, 'android', C)
        before = self.menu(second)
        record = self.store.get_action(self.sets[0], self.actions[0])
        message = request('beam_put', operation_id=str(uuid.uuid4()),
            set_id=self.sets[0], action_id=self.actions[0], base_revision=record['revision'],
            base_collection_revision=self.store.collection_revision, shape='tick',
            action={'version': 1, 'name': 'First phone changed',
                    'steps': [{'kind': 'beamer', 'action': 'show_action_list'}]})
        first.send(message)
        result = first.expect('beam_result')
        self.assertEqual(result['status'], 'draft_saved')
        self.assertEqual(self.menu(first)['entries'], [])
        self.assertEqual(self.store.get_action(self.sets[0], self.actions[0])['action']['name'], 'First phone actions')
        draft = next(row for row in self.store.owner_snapshot()['drafts'] if row['action_id'] == self.actions[0])
        self.store.approve_draft(draft['draft_id'])
        self.assertEqual(self.menu(first)['entries'][0]['label'], 'First phone changed')
        self.assertFalse(self.menu(first)['entries'][0]['available'])
        self.assertEqual(self.menu(second)['entries'], before['entries'])
        self.assertEqual(self.store.peer_default(protocol.id_text(C)), self.sets[1])
        self.assertEqual(self.store.peer_default(protocol.id_text(B)), self.sets[0])

    def test_revoked_and_stale_invocations_are_refused_without_input_side_effects(self):
        machine = self.machine()
        source, _ = self.connect(machine)
        menu = self.menu(source)
        self.assertEqual(self.invoke(source, menu, revision=menu['entries'][0]['revision'] + 1), 'stale_action')
        self.store.set_peer_grants(protocol.id_text(B), self.sets[0])
        self.assertEqual(self.invoke(source, menu), 'permission_denied')
        self.assertEqual(machine.injected(), [])

    def test_disconnect_discards_pending_menu_and_invoke_with_no_automatic_retry(self):
        client = BeamClient(OWNER)
        get = request(set_id=self.sets[0])
        self.assertIsNotNone(client.prepare(get))
        reply = self.endpoint.receive(protocol.id_text(B), get, capability='beam_v1')
        self.assertIsNotNone(client.receive(reply))
        invoke = client.prepare(self.invocation(reply['data']))
        self.assertIsNotNone(invoke)
        client.invalidate()
        self.assertIsNone(client.menu)
        self.assertFalse(client.pending(invoke))
        self.assertIsNone(client.receive(reply))
        late_result = self.endpoint.receive(protocol.id_text(B), invoke, capability='beam_v1')
        self.assertIsNone(client.receive(late_result))
        self.assertIsNone(client.prepare(self.invocation(reply['data'])))

    def test_older_peer_ignores_beam_and_still_drives_input(self):
        machine = self.machine()
        source, welcome = self.connect(machine, 'windows', caps=['text'])
        self.assertNotIn('beam_v1', welcome['caps'])
        source.send(request(set_id=self.sets[0]))
        self.ordinary_input(machine, source)
        self.assertFalse(any(message.get('type', '').startswith('beam_') for message in source.seen))

    def test_standalone_library_and_capture_survive_without_any_network_link(self):
        reopened = BeamStore(self.store.path, OWNER)
        self.assertEqual(reopened.get_action(self.sets[0], self.actions[0])['action']['name'], 'First phone actions')
        context = CaptureContext(OWNER, OWNER, 0, reopened.collection_revision, (400, 300))
        gate = BeamCaptureGate(enabled=True, clock=lambda: 0)
        self.assertEqual(gate.trigger_down(context, now=0), GateEvent.ARMED)
        for point in CIRCLE:
            gate.pointer(point, now=0.1)
        result = gate.trigger_up(now=0.2)
        self.assertEqual(result.event, GateEvent.RECOGNISED)
        self.assertEqual(result.shape, 'circle')
        self.assertEqual(result.context, context)
        self.assertEqual(gate.trigger_up(now=0.3).event, GateEvent.IGNORED)


class BeamACaptureMatrix(unittest.TestCase):
    def context(self):
        return CaptureContext('physical-source', 'named-destination', 7, 4, (400, 300))

    def test_all_source_roles_hold_and_phone_latch_share_recognition_and_frozen_target(self):
        for source in SOURCES:
            for latched in (False, True) if source in ('ios', 'android') else (False,):
                with self.subTest(source=source, latched=latched):
                    gate = BeamCaptureGate(enabled=True)
                    context = replace(self.context(), source_id=source)
                    start = gate.latch if latched else gate.trigger_down
                    self.assertEqual(start(context, near_edge=True, now=0), GateEvent.ARMED)
                    for point in CIRCLE:
                        gate.pointer(point, now=0.1)
                    finish = gate.complete_latched if latched else gate.trigger_up
                    result = finish(now=0.2)
                    self.assertEqual((result.event, result.shape, result.context),
                                     (GateEvent.RECOGNISED, 'circle', context))
                    self.assertEqual(finish(now=0.3).event, GateEvent.IGNORED)

    def test_drag_and_sticky_modifier_prevent_capture_without_replaying_or_recognising(self):
        for held in (('button:left',), ('key:shift',), ('phone:ctrl',)):
            with self.subTest(held=held):
                gate = BeamCaptureGate(enabled=True)
                self.assertEqual(gate.trigger_down(self.context(), held_inputs=held, now=0), GateEvent.CANCELLED)
                self.assertFalse(gate.is_active)
                self.assertEqual(gate.pointer(CIRCLE[0], now=0.1), GateEvent.IGNORED)
                self.assertEqual(gate.trigger_up(now=0.2).event, GateEvent.IGNORED)

    def test_destination_route_and_menu_changes_cancel_a_frozen_trace(self):
        for changes in ({'destination_id': 'other'}, {'route_generation': 8}, {'menu_revision': 5}):
            with self.subTest(changes=changes):
                gate = BeamCaptureGate(enabled=True)
                gate.trigger_down(self.context(), now=0)
                for point in CIRCLE:
                    gate.pointer(point, now=0.1)
                self.assertEqual(gate.context_changed(replace(self.context(), **changes)), GateEvent.CANCELLED)
                self.assertEqual(gate.trigger_up(now=0.2).event, GateEvent.IGNORED)

    def test_cancel_keeps_crossing_disarmed_until_release_edge_clearance_and_quiet_interval(self):
        for reason in ('escape', 'disconnect', 'sleep', 'permission_loss', 'menu_change', 'second_input'):
            with self.subTest(reason=reason):
                gate = BeamCaptureGate(enabled=True)
                gate.trigger_down(self.context(), near_edge=True, now=0)
                self.assertEqual(gate.cancel(reason), GateEvent.CANCELLED)
                self.assertTrue(gate.needs_rearm)
                self.assertEqual(gate.neutral((400, 300), away_from_edge=True, now=1), GateEvent.IGNORED)
                gate.trigger_up(now=1)
                self.assertEqual(gate.neutral((400, 300), away_from_edge=False, now=1.1), GateEvent.IGNORED)
                self.assertTrue(gate.needs_rearm)
                gate.neutral((400, 300), away_from_edge=True, now=1.2)
                self.assertEqual(gate.complete_rearm(now=1.349), GateEvent.IGNORED)
                self.assertEqual(gate.complete_rearm(now=1.351), GateEvent.READY)
                self.assertEqual(gate.trigger_down(self.context(), now=1.4), GateEvent.ARMED)

    def test_compositor_policy_never_promises_global_capture_through_xwayland(self):
        for platform, environment, expected in (
            ('win32', {}, True), ('linux', {'XDG_SESSION_TYPE': 'x11'}, True),
            ('linux', {'DISPLAY': ':0'}, True),
            ('linux', {'XDG_SESSION_TYPE': 'wayland', 'DISPLAY': ':0'}, False),
            ('linux', {'WAYLAND_DISPLAY': 'wayland-0', 'DISPLAY': ':0'}, False),
        ):
            with self.subTest(platform=platform, environment=environment):
                available, reason = beam_gesture_capability(platform, environment)
                self.assertEqual(available, expected)
                self.assertEqual(bool(reason), not expected)
