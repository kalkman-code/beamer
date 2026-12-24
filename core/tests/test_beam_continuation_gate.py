"""Record-only continuation feasibility and the existing fail-closed fallback."""

import copy
from pathlib import Path
import tempfile
import threading
import unittest

from core import beam, beam_wire, owner, protocol
from core.beam_runtime import BeamRuntime
from core.beam_store import BeamStore
from core.tests.test_beam_native import Backend, action
from core.tests import made_up_time, waiting


OWNER = protocol.id_text(bytes(range(16)))
TARGET = protocol.id_text(bytes(range(16, 32)))
SET = '00000000-0000-4000-8000-000000000001'
ACTION = '00000000-0000-4000-8000-000000000002'
SWITCH = {'kind': 'switch_machine', 'machine': 'workstation'}
EFFECT = {'kind': 'beamer', 'action': 'show_action_list'}


def nested(steps, depth, branch='then'):
    for _ in range(depth):
        steps = [{'kind': 'if', 'condition': {'kind': 'machine', 'is': 'here'},
                  'then': steps if branch == 'then' else [],
                  'else': steps if branch == 'else' else []}]
    return steps


@made_up_time.each_test
class ContinuationGateTests(unittest.TestCase):
    def test_terminal_structure_is_allowed_at_each_supported_branch_depth(self):
        for depth in range(5):
            for branch in ('then', 'else'):
                body = action(*nested([copy.deepcopy(SWITCH)], depth, branch))
                with self.subTest(depth=depth, branch=branch):
                    self.assertEqual(beam.validate_action(body), body)

    def test_following_effect_is_rejected_in_same_or_any_ancestor_sequence(self):
        for inner in range(5):
            for outer in range(5 - inner):
                for branch in ('then', 'else'):
                    steps = nested(nested([copy.deepcopy(SWITCH)], inner, branch)
                                   + [copy.deepcopy(EFFECT)], outer, branch)
                    with self.subTest(inner=inner, outer=outer, branch=branch):
                        with self.assertRaisesRegex(beam.BeamError, 'Switch computer must be the last step'):
                            beam.validate_action(action(*steps))

    def test_last_result_cannot_turn_switch_into_a_continuation(self):
        following = {'kind': 'if', 'condition': {'kind': 'last_result', 'is': 'failure'},
                     'then': [copy.deepcopy(EFFECT)], 'else': []}
        with self.assertRaisesRegex(beam.BeamError, 'Switch computer must be the last step'):
            beam.validate_action(action(copy.deepcopy(SWITCH), following))

    def test_native_switches_preflight_before_any_effect_even_in_inactive_branch(self):
        bindings = {
            'here': {'kind': 'machine', 'identity': OWNER, 'label': 'Here'},
            'workstation': {'kind': 'machine', 'identity': TARGET, 'label': 'Target'},
        }
        cases = [[copy.deepcopy(SWITCH)], nested([copy.deepcopy(SWITCH)], 4),
                 nested([copy.deepcopy(SWITCH)], 4, 'else')]
        for platform in ('macos', 'windows', 'linux'):
            for index, steps in enumerate(cases):
                with self.subTest(platform=platform, case=index), tempfile.TemporaryDirectory() as directory:
                    store = BeamStore(Path(directory) / 'beam.json', OWNER)
                    store.create_set(SET, 'Local')
                    draft = store.local_put(SET, ACTION, 'circle', action(copy.deepcopy(EFFECT), *steps),
                        base_revision=0, base_collection_revision=store.collection_revision,
                        bindings=bindings)
                    store.approve_draft(draft)
                    backend = Backend(); backend.platform = platform
                    runtime = BeamRuntime(store, lambda: backend)
                    done = threading.Event(); results = []
                    try:
                        self.assertEqual(runtime.invoke_local(SET, ACTION,
                            complete=lambda result: (results.append(result), done.set())), 'accepted')
                        self.assertTrue(waiting.happened(done))
                        self.assertEqual(results[0].status, 'unsupported_context')
                        self.assertEqual(backend.events, [])
                    finally:
                        runtime.close()

    def test_routing_moved_does_not_prove_target_acceptance(self):
        routing = owner.Owner(OWNER, lambda: 0)
        routing.link_up(TARGET, True)
        actions = routing.go(TARGET)
        self.assertTrue(any(isinstance(item, owner.Moved) and item.to == TARGET for item in actions))
        self.assertEqual(routing.on, TARGET)
        self.assertEqual(routing.accept(TARGET, {'route': routing.route + 1}), [])
        refusal = routing.refuse(TARGET, {'route': routing.route, 'why': 'not_allowed'})
        self.assertIsNone(routing.on)
        self.assertTrue(any(isinstance(item, owner.Moved) and item.to is None for item in refusal))

    def test_existing_invoke_cannot_carry_an_unreviewed_segment_or_plan(self):
        message = {'type': 'beam_invoke', 'data': {
            'owner_id': OWNER, 'request_id': ACTION, 'set_id': SET, 'action_id': ACTION,
            'revision': 1, 'collection_revision': 1, 'content_hash': 'a' * 64,
            'run_id': SET, 'route_generation': 0}}
        self.assertIsNotNone(beam_wire.read(message))
        for fields in ({'plan_hash': 'a' * 64}, {'segment_id': ACTION},
                       {'steps': [copy.deepcopy(EFFECT)]}, {'source_id': TARGET}):
            candidate = copy.deepcopy(message); candidate['data'].update(fields)
            with self.subTest(fields=tuple(fields)):
                self.assertIsNone(beam_wire.read(candidate))
        self.assertIsNone(beam_wire.read({'type': 'beam_continue', 'data': message['data']}))


if __name__ == '__main__':
    unittest.main()
