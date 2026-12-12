"""A execution release criterion using the synthetic record-only input backend.

    python -B -m unittest core.tests.beam_a_release_gate -v

Run explicitly alongside the safety matrix. Failure is a release blocker, never an
expectedFailure or evidence that invocation acceptance passed. Native input remains separate.
"""

from core import protocol
from core.tests.beam_a_harness import AcceptanceCase, B, SOURCES
from core.tests.responder_harness import wait_for
from core.beam_consent import ReceiverConfirmation
from core.beam_runtime import BeamRuntime
from core.tests.test_beam_native import Backend


class BeamAReleaseGate(AcceptanceCase):
    def setUp(self):
        super().setUp()
        record = self.store.get_action(self.sets[0], self.actions[0])
        draft = self.store.local_put(self.sets[0], self.actions[0], 'circle',
            {'version': 1, 'name': 'Harmless synthetic key',
             'steps': [{'kind': 'key', 'key': 'b', 'app': 'target_app'}]},
            base_revision=record['revision'], base_collection_revision=self.store.collection_revision,
            bindings={'target_app': {'kind': 'app', 'identity': 'org.example.BeamAcceptance',
                                      'label': 'Synthetic acceptance target'}})
        self.store.approve_draft(draft)
        record = self.store.get_action(self.sets[0], self.actions[0])
        self.store.set_peer_grants(protocol.id_text(B), self.sets[0], read=True, run=True,
                                   run_hashes=[record['content_hash']])
        def backend():
            result = Backend()
            result.focus = 'org.example.BeamAcceptance'
            result.inject_key = self._execution_machine.injector.inject_key
            return result
        runtime = BeamRuntime(self.store, backend, confirmation=ReceiverConfirmation(
            lambda summary, local_choose: local_choose(True), lambda closed: closed()))
        self.endpoint.runtime = runtime
        self.addCleanup(runtime.close)

    def machine(self):
        result = super().machine()
        self._execution_machine = result
        return result

    def test_authorised_published_A_action_runs_on_every_authenticated_source(self):
        for platform in SOURCES:
            with self.subTest(platform=platform):
                machine = self.machine()
                source, _ = self.connect(machine, platform)
                route = source.take()
                self.assertEqual(source.answer(route)[0], protocol.MSG_ACCEPT)
                menu = self.menu(source)
                self.assertTrue(menu['entries'][0]['available'])
                self.assertFalse(menu['entries'][0]['requires_flows'])
                self.assertEqual(self.invoke(source, menu, route_generation=route), 'success',
                                 'A must execute an authorised single action before release')
                self.assertTrue(wait_for(lambda: machine.injected() ==
                    [('key', 'b', True), ('key', 'b', False)]),
                    'A success receipt must include the approved key transaction at the record-only injector')
