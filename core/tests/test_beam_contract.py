"""Synthetic contract and compatibility proofs; no native adapters."""

import copy
import json
import unittest
from pathlib import Path

from core import beam, beam_wire as wire, protocol

OWNER = protocol.id_text(bytes(range(16)))
IDENT = '00000000-0000-4000-8000-000000000001'


def action():
    return {'version': 1, 'name': 'Undo', 'steps': [
        {'kind': 'chord', 'key': 'z', 'modifiers': ['primary'], 'app': 'editor'}]}


def invocation():
    return {'type': 'beam_invoke', 'data': dict(owner_id=OWNER, request_id=IDENT,
        set_id=IDENT, action_id=IDENT, revision=1, collection_revision=1,
        content_hash=beam.content_hash(action()), run_id=IDENT, route_generation=0)}


class ActionTests(unittest.TestCase):
    def test_native_text_subclasses_normalise_without_relaxing_text_bounds(self):
        class NativeText(str):
            pass

        self.assertIs(type(beam.text(NativeText('Undo'))), str)
        self.assertEqual(beam.text(NativeText('x' * 64)), 'x' * 64)
        self.assertEqual(beam.text(NativeText(''), empty=True), '')
        for value in ('', 'x' * 65, 'hidden\u202ecommand', 'line\nbreak', '\ud800'):
            with self.subTest(value=repr(value)), self.assertRaises(beam.BeamError):
                beam.text(NativeText(value))
        for value in (None, 1, b'Undo'):
            with self.subTest(value=value), self.assertRaises(beam.BeamError):
                beam.text(value)

    def test_native_step_strings_validate_as_plain_json_with_all_budgets(self):
        class NativeText(str):
            pass

        value = dict(version=1, name=NativeText('Native fields'), steps=[
            {'kind': 'chord', 'key': NativeText('z'), 'modifiers': [NativeText('primary')],
             'app': NativeText('editor')},
            {'kind': 'text', 'text': NativeText('Hello')},
            {'kind': 'open_url', 'url': NativeText('https://example.com')},
            {'kind': 'if', 'condition': {'kind': 'frontmost_app', 'is': NativeText('editor')},
             'then': [{'kind': 'open_file', 'binding': NativeText('document')}], 'else': []}])
        validated = beam.validate_action(value)
        self.assertEqual(validated, value)
        self.assertIs(type(validated['steps'][0]['key']), str)
        self.assertIs(type(validated['steps'][1]['text']), str)
        for step in ({'kind': 'key', 'key': NativeText('unknown_key')},
                     {'kind': 'text', 'text': NativeText('x' * 4097)},
                     {'kind': 'open_url', 'url': NativeText('file:///example')},
                     {'kind': 'open_file', 'binding': NativeText('bad slot')}):
            with self.subTest(step=step), self.assertRaises(beam.BeamError):
                beam.validate_action(dict(version=1, name='Invalid', steps=[step]))

    def test_neutral_action_vectors(self):
        data = json.loads((Path(__file__).parents[2] / 'tools/beam_action_vectors.json').read_text())
        for case in data['cases']:
            with self.subTest(case=case['id']):
                if case['valid']:
                    self.assertEqual(beam.validate_action(case['action']), case['action'])
                else:
                    with self.assertRaises(beam.BeamError):
                        beam.validate_action(case['action'])

    def test_hash_is_canonical_detached_and_binds_local_bindings(self):
        source = action()
        validated = beam.validate_action(source)
        validated['steps'][0]['key'] = 's'
        self.assertEqual(source['steps'][0]['key'], 'z')
        self.assertEqual(beam.content_hash(source), beam.content_hash(dict(reversed(list(source.items())))))
        self.assertNotEqual(beam.content_hash(source), beam.content_hash(source, {'editor': {'kind': 'app', 'identity': 'editor.app'}}))

    def test_strict_parser_rejects_ambiguous_or_unbounded_json(self):
        for raw in (b'{"version":1,"version":1}', b'{"value":NaN}', b'{"x":1e999}',
                    b'{}{}', b'\xef\xbb\xbf{}', b'\xff', b'{"x":"\\ud800"}',
                    b'[' * 25 + b'0' + b']' * 25, b' ' * (32768 + 1)):
            with self.subTest(raw=raw[:30]), self.assertRaises(beam.BeamError):
                beam.parse_json(raw)

    def test_arbitrary_shell_uri_unknown_keys_and_invalid_types_reject(self):
        for step in ({'kind': 'shell', 'command': 'anything'},
                     {'kind': 'open_url', 'url': 'file:///tmp/file'},
                     {'kind': 'open_url', 'url': 'https://user:password@example.org'},
                     {'kind': 'chord', 'key': 'z', 'modifiers': [], 'command': 'anything'},
                     {'kind': 'key', 'key': 'invented_key'}, {'kind': 'wait', 'milliseconds': True},
                     {'kind': 'if', 'condition': {'kind': 'expression', 'is': '1'}, 'then': [], 'else': []}):
            value = action(); value['steps'] = [step]
            with self.subTest(step=step), self.assertRaises(beam.BeamError):
                beam.validate_action(value)

    def test_all_branches_count_towards_text_wait_node_and_depth_budgets(self):
        branch = {'kind': 'if', 'condition': {'kind': 'machine', 'is': 'workstation'},
                  'then': [{'kind': 'text', 'text': 'x' * 2100}],
                  'else': [{'kind': 'text', 'text': 'x' * 2100}]}
        cases = [[branch], [{'kind': 'wait', 'milliseconds': 5000}] * 3,
                 [{'kind': 'beamer', 'action': 'show_action_list'}] * 33]
        nested = {'kind': 'beamer', 'action': 'show_action_list'}
        for _ in range(5):
            nested = {'kind': 'if', 'condition': {'kind': 'machine', 'is': 'workstation'}, 'then': [nested], 'else': []}
        cases.append([nested])
        for steps in cases:
            with self.subTest(steps=str(steps)[:70]), self.assertRaises(beam.BeamError):
                beam.validate_action(dict(version=1, name='Budget', steps=steps))

    def test_terminal_switch_cannot_have_a_continuation_in_an_ancestor(self):
        switch = {'kind': 'switch_machine', 'machine': 'workstation'}
        end = {'kind': 'beamer', 'action': 'show_action_list'}
        branch = {'kind': 'if', 'condition': {'kind': 'machine', 'is': 'workstation'}, 'then': [switch], 'else': []}
        for steps in ([switch, end], [branch, end]):
            with self.assertRaises(beam.BeamError):
                beam.validate_action(dict(version=1, name='Switch', steps=steps))
        self.assertEqual(beam.validate_action(dict(version=1, name='Switch', steps=[branch]))['steps'], [branch])


class WireTests(unittest.TestCase):
    def test_null_set_is_only_a_menu_get_selector_and_result_statuses_do_not_overlap_semantics(self):
        bad = invocation(); bad['data']['set_id'] = None
        self.assertIsNone(wire.read(bad))
        base = dict(owner_id=OWNER, request_id=IDENT)
        for kind, data in (
            ('beam_result', dict(operation_id=IDENT, collection_revision=1, status='success')),
            ('beam_invoke_result', dict(run_id=IDENT, status='draft_saved')),
        ):
            self.assertIsNone(wire.read(dict(type=kind, data=dict(base, **data))))

    def test_invocation_is_payload_free_and_identity_direction_strict(self):
        message = invocation()
        self.assertEqual(wire.read(message, direction='to_owner', owner_id=OWNER), message)
        self.assertIsNone(wire.read(message, direction='from_owner'))
        self.assertIsNone(wire.read(message, owner_id=protocol.id_text(bytes(range(1, 17)))))
        for patch in ({'revision': True}, {'source_id': OWNER}, {'steps': []}, {'route_generation': -1}, {'content_hash': 'x' * 64}):
            bad = copy.deepcopy(message); bad['data'].update(patch)
            self.assertIsNone(wire.read(bad))
        message = protocol.parse_message(b'{"type":"beam_menu_get","type":"beam_menu_get","data":{}}')
        self.assertIsNone(wire.read(message))

    def test_neutral_vectors(self):
        data = json.loads((Path(__file__).parents[2] / 'tools/beam_wire_vectors.json').read_text())
        for case in data['cases']:
            with self.subTest(case=case['id']):
                self.assertEqual(wire.read(case['message'], direction=case['direction'], owner_id=OWNER) is not None, case['valid'])
                if case['valid']:
                    malformed = copy.deepcopy(case['message']); malformed['data']['unknown'] = True
                    self.assertIsNone(wire.read(malformed))
                    if 'set_id' in malformed['data'] and malformed['type'] != 'beam_menu_get':
                        del malformed['data']['unknown']; malformed['data']['set_id'] = None
                        self.assertIsNone(wire.read(malformed))
                    self.assertIsNone(wire.read(case['message'], direction='from_owner' if case['direction'] == 'to_owner' else 'to_owner'))
        self.assertEqual({case['message']['type'] for case in data['cases'] if case['valid']}, wire.TYPES)

    def test_capability_planner_preserves_base_and_old_peer_offers(self):
        base = ['clipboard', 'clipboard_image', 'gestures', 'media_keys', 'text', 'settings',
                'design_sync', 'layout', 'profiles', 'displays', 'ping_rtt', 'phone_layout_v1',
                'files_v1', 'files_v2', 'clipboard_v2', 'desktop_context_v1', 'desktop_actions_v1']
        for platform in ('ios', 'android', 'macos', 'windows', 'linux'):
            legacy = protocol.caps_for_peer(base, platform)
            self.assertEqual(wire.capability_offer(legacy, [], platform, enabled=True, flows=True), legacy)
            offered = wire.capability_offer(legacy, ['beam_v1', 'beam_flows_v1'], platform, enabled=True, flows=True)
            self.assertEqual(len(offered), len(legacy) + 1)
            self.assertTrue(set(legacy) <= set(offered))
            self.assertTrue(wire.supports_beam(offered)); self.assertIn('beam_flows_v1', offered)
            self.assertNotIn('beam_v1', offered)
            self.assertIn('layout', offered) if platform not in ('ios', 'android') else None
            self.assertIn('phone_layout_v1', offered) if platform in ('ios', 'android') else None
        self.assertEqual(wire.capability_offer(base[:16], ['beam_v1'], 'macos'), base[:16])
        mobile = [item for item in protocol.caps_for_peer(base, 'ios') if item != 'profiles'] + ['phone_layout_macros_v1']
        offered = wire.capability_offer(mobile, ['beam_v1'], 'ios', enabled=True)
        self.assertIn('phone_layout_macros_v1', offered)
        self.assertIn('phone_layout_v1', offered)
        self.assertEqual(len(offered), len(mobile) + 1)
        full = ['feature' + str(i) for i in range(16)]
        self.assertEqual(wire.capability_offer(full, ['beam_v1'], 'linux', enabled=True), full + ['beam_v1'])

    def test_frame_bounds_and_malformed_containers_fail_closed(self):
        valid = invocation()
        raw = json.dumps(valid, separators=(',', ':')).encode()
        self.assertEqual(wire.parse(raw), valid)
        for bad in (raw + b'{}', b' ' * 65537, raw.replace(b'"revision":1', b'"revision":1,"revision":2')):
            self.assertIsNone(wire.parse(bad))
        for bad in (None, [], {'type': [], 'data': {}}, {'type': 'beam_menu', 'data': []}):
            self.assertIsNone(wire.read(bad))

    def test_initial_offer_bootstraps_without_cached_caps_and_negotiates_superset_semantically(self):
        for platform, spare in (('ios', 'settings'), ('windows', 'phone_layout_v1')):
            base = ['layout', spare] + ['feature' + str(i) for i in range(14)]
            for flows, expected in ((False, wire.CAPABILITY), (True, wire.FLOW_CAPABILITY)):
                offer = wire.capability_offer(base, None, platform, enabled=True, flows=flows)
                self.assertIn(expected, offer)
                self.assertIn('layout', offer)
                self.assertEqual(len(offer), 17)
                self.assertEqual(wire.capability_offer(base, [], platform, enabled=True, flows=flows), base)
                hello = protocol.hello_v6(bytes(range(16)), 'Synthetic', platform, '1.6.0', offer, 24820)
                self.assertEqual(protocol.read_hello(hello)['caps'], offer)
        for local, peer in (([wire.FLOW_CAPABILITY], [wire.CAPABILITY]), ([wire.CAPABILITY], [wire.FLOW_CAPABILITY])):
            self.assertEqual(wire.negotiated_capability(local, peer), wire.CAPABILITY)
        self.assertEqual(wire.negotiated_capability([wire.FLOW_CAPABILITY], [wire.FLOW_CAPABILITY]), wire.FLOW_CAPABILITY)
        self.assertIsNone(wire.negotiated_capability([wire.FLOW_CAPABILITY], []))
        self.assertEqual(wire.capability_offer(base, None, None, enabled=True), base)

    def test_menu_rows_are_strict_plain_labels_and_never_bodies(self):
        row = dict(action_id=IDENT, revision=1, content_hash=beam.content_hash(action()), shape='z', label='Undo',
                   available=True, confirmation_required=True, requires_flows=False)
        message = dict(type='beam_menu', data=dict(owner_id=OWNER, request_id=IDENT, set_id=IDENT,
                       collection_revision=1, entries=[row], deleted=[], next_offset=None))
        self.assertIsNotNone(wire.read(message))
        for change in ({'action': action()}, {'label': 'hidden\u202ecommand'}, {'available': 1}, {'shape': []}):
            bad = copy.deepcopy(message); bad['data']['entries'][0].update(change)
            self.assertIsNone(wire.read(bad))

    def test_ordinary_input_and_layout_are_unchanged_with_optional_beam_caps(self):
        for caps in (['layout'], ['layout', 'beam_v1']):
            hello = protocol.hello_v6(bytes(range(16)), 'Synthetic', 'windows', '1.6.0', caps, 24820)
            self.assertEqual(protocol.read_hello(hello)['caps'], caps)
            key = {'type': 'keydown', 'data': {'key': 'z'}}
            self.assertEqual(protocol.parse_message(protocol.dumps_message(key)), key)
            settings = protocol.settings_msg({'timestamp': 1, 'layout': {'test': 'ordinary'}})
            self.assertEqual(protocol.parse_message(protocol.dumps_message(settings)), settings)


if __name__ == '__main__':
    unittest.main()
