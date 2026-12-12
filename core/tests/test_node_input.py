"""Exercise restricted input lifecycle without native hooks or sockets."""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core import node_input, node_mode
from core.tests.test_node_mode import active, PARENT, OTHER


class NodeInputTests(unittest.TestCase):
    def setUp(self):
        self.saved = active()
        self.saved['node_mode']['policy']['permissions'] = ['input']
        self.saved['node_mode']['digest'] = node_mode.policy_digest(self.saved['node_mode']['policy'])
        self.permissions = ['input']
        self.displays = ['0']
        self.backend = Mock()
        self.backend.connected.side_effect = AssertionError('Readiness must not take a responder lock')
        self.session = SimpleNamespace(_read=lambda: copy.deepcopy(self.saved),
            _change=lambda fn: fn(copy.deepcopy(self.saved)),
            _permissions=lambda: self.permissions, _displays=lambda: self.displays,
            _release=Mock(), supported=[node_mode.CAPABILITY], lock=__import__('threading').RLock(),
            link_ready=Mock(return_value=True))
        self.runtime = node_input.Runtime(self.session, lambda runtime: self.backend)

    def test_start_restricts_services_and_peer_scope(self):
        self.saved['peers'].append(dict(self.saved['peers'][0], id=OTHER))
        self.saved['virtual_desktops'] = [{'id': 'unapproved'}]
        self.saved['key_routes'] = {'f1': OTHER}
        self.runtime.start()
        self.backend.start.assert_called_once()
        value = self.runtime.settings()
        self.assertEqual([peer['id'] for peer in value['peers']], [PARENT])
        self.assertEqual(value['virtual_desktops'], [])
        self.assertEqual(value['key_routes'], {})
        self.assertFalse(value['headless_viewer_enabled'])
        self.assertEqual(value['zones'], [])

    def test_pause_releases_before_refresh_and_resume_revalidates_physical_permission(self):
        self.runtime.start()
        self.assertTrue(self.runtime.input_ready())
        self.session._release()
        self.backend.release.assert_called_once()
        self.saved = node_mode.set_paused(self.saved, True)
        self.runtime.refresh()
        self.assertFalse(self.runtime.input_ready())
        self.assertFalse(self.backend.update.call_args.args[1])
        self.permissions.clear()
        self.saved = node_mode.set_paused(self.saved, False, permissions=['input'])
        self.runtime.refresh()
        self.assertFalse(self.runtime.input_ready())

    def test_native_facts_loss_releases_even_without_a_policy_revision(self):
        self.runtime.start()
        self.runtime.refresh()
        self.backend.reset_mock()
        self.permissions.clear()
        self.runtime.refresh()
        self.backend.release.assert_called_once()
        self.assertFalse(self.backend.update.call_args.args[1])

    def test_recovery_and_full_roles_never_start_backend(self):
        for saved in ({'node_mode': {}}, {'node_mode': node_mode.FULL_RECORD}):
            self.saved = saved
            factory = Mock()
            runtime = node_input.Runtime(self.session, factory)
            runtime.start()
            factory.assert_not_called()

    def test_local_leave_stops_all_node_input_services(self):
        self.runtime.start()
        self.saved = node_mode.leave(self.saved)
        self.runtime.refresh()
        self.backend.close.assert_called_once()
        self.assertFalse(self.runtime.input_ready())
        self.runtime.close()
        self.backend.close.assert_called_once()

    def test_dynamic_book_denies_input_after_permission_loss_but_keeps_lifecycle(self):
        self.runtime.start()
        book = self.runtime.book
        self.assertTrue(book.group_input_allowed(PARENT))
        self.permissions.clear()
        self.assertFalse(book.group_input_allowed(PARENT))
        self.assertFalse(book.group_payload_allowed(PARENT, {'type': 'keydown', 'data': {'key': 'a'}}))
        self.assertTrue(book.group_payload_allowed(PARENT, {'type': 'node_mode', 'action': 'ack', 'data': {}}))

    def test_repeated_refresh_does_not_restart_or_reconfigure_unchanged_engine(self):
        self.runtime.start()
        self.runtime.refresh()
        self.backend.reset_mock()
        for _ in range(200):
            self.runtime.refresh()
        self.backend.assert_not_called()
        self.backend.update.assert_not_called()
        self.backend.release.assert_not_called()

    def test_parent_disconnect_denies_input_before_the_next_shell_tick(self):
        self.runtime.start()
        self.assertTrue(self.runtime.input_ready())
        self.session.link_ready.return_value = False
        self.assertFalse(self.runtime.input_ready())
        self.assertFalse(self.runtime.book.group_input_allowed(PARENT))

    def test_readiness_under_store_lock_does_not_query_native_responder(self):
        self.runtime.start()
        with self.session.lock:
            self.assertTrue(self.runtime.book.group_input_allowed(PARENT))
        self.backend.connected.assert_not_called()

    def test_close_denies_late_native_callbacks_even_before_transport_disconnect(self):
        self.runtime.start()
        self.assertTrue(self.runtime.input_ready())
        self.runtime.close()
        self.assertTrue(self.session.link_ready(PARENT))
        self.assertFalse(self.runtime.input_ready())

    def test_parent_transport_is_not_offered_as_an_outgoing_input_target(self):
        self.runtime.start()
        self.assertFalse(self.runtime.book.peers()[0]['send'])
        self.assertTrue(self.runtime.transport_book.peers()[0]['send'])

    def test_injector_rechecks_authority_for_every_native_call(self):
        self.runtime.start()
        injector = Mock()
        guarded = node_input.GuardedInjector(self.runtime, injector)
        guarded.inject_key('a', True)
        injector.inject_key.assert_called_once_with('a', True)
        self.permissions.clear()
        guarded.inject_key('a', False)
        injector.inject_key.assert_called_once()
        injector.release_all.assert_called_once()

    def test_focus_placement_rechecks_authority_before_native_cursor_movement(self):
        self.runtime.start()
        desktop = Mock()
        guarded = node_input.GuardedDesktop(self.runtime, desktop)
        guarded.set_cursor_position(10, 20)
        desktop.set_cursor_position.assert_called_once_with(10, 20)
        self.permissions.clear()
        guarded.set_cursor_position(30, 40)
        guarded.set_cursor_position_with_callback(30, 40, Mock())
        desktop.set_cursor_position.assert_called_once()
        desktop.set_cursor_position_with_callback.assert_not_called()

    def test_delayed_native_placement_rechecks_permission_when_callback_runs(self):
        self.runtime.start()
        desktop = Mock()
        guarded = node_input.GuardedDesktop(self.runtime, desktop)
        guarded.set_cursor_position_with_callback(10, 20, Mock(), place_if_current=lambda place: place())
        place_if_current = desktop.set_cursor_position_with_callback.call_args.kwargs['place_if_current']
        self.permissions.clear()
        place = Mock()
        place_if_current(place)
        place.assert_not_called()

    def test_failed_native_start_closes_partial_services_and_can_retry(self):
        self.backend.start.side_effect = RuntimeError('synthetic hook failure')
        with self.assertRaises(RuntimeError):
            self.runtime.start()
        self.backend.close.assert_called_once()
        self.assertIsNone(self.runtime.backend)
        self.backend.start.side_effect = None
        self.runtime.start()
        self.assertIs(self.runtime.backend, self.backend)

    def test_transport_metadata_does_not_refresh_engine_inside_peerbook_lock(self):
        self.session._change = Mock(side_effect=AssertionError('Store lock inversion'))
        self.session._writer = Mock(side_effect=lambda fn: fn(copy.deepcopy(self.saved)))
        self.runtime.save_transport_facts({'peers': [dict(self.saved['peers'][0],
            host='192.0.2.1', send=False, allow_drive=False)]})
        self.session._change.assert_not_called()
        written = self.session._writer.call_args.args[0](copy.deepcopy(self.saved))
        self.assertEqual(written['peers'][0]['host'], '192.0.2.1')
        self.assertTrue(written['peers'][0]['send'])
        self.assertTrue(written['peers'][0]['allow_drive'])


if __name__ == '__main__':
    unittest.main()
