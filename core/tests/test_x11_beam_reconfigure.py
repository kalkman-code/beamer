"""Exercise live X11 capture decisions with fake connections and no native imports."""

import logging
import threading
import time
from types import SimpleNamespace
from typing import Optional
import unittest

from core.tests.app_methods import load_methods


class X11BeamReconfigureTests(unittest.TestCase):
    def hooks(self):
        cls = load_methods('win_app/capture_x11.py', 'Hooks',
                           ('configure_beam_trigger', '_sync_beam_configuration', '_run'),
                           {'Optional': Optional, 'threading': threading, 'time': time,
                            'LOGGER': logging.getLogger(__name__), 'TICK_SECONDS': 0.01})
        hooks = cls()
        hooks._thread = SimpleNamespace(is_alive=lambda: True)
        hooks._beam_config_lock = threading.Lock()
        hooks._beam_pending = None
        hooks._route_raw_released = set()
        hooks._beam_trigger = None
        hooks._beam_controller = None
        hooks._route_down = set()
        hooks._route_cancel = None
        hooks._ready = threading.Event()
        hooks._stopping = threading.Event()
        hooks._failure = None
        hooks._read_devices = lambda: None
        hooks._watch = lambda connection: None
        hooks._sync_key_routes = lambda: None
        hooks._route_down = set()
        hooks._route_cancel = None
        hooks._sync_beam_pointer_grab = lambda: None
        hooks._sync_key_routes = lambda: None
        hooks._tick = lambda: None
        hooks._let_go = lambda: None
        hooks._release_played = lambda: None
        hooks._release_beam_pointer_grab = lambda: None
        hooks._grab_unseen, hooks._kept_keys, hooks._kept_buttons = {}, set(), set()
        return hooks

    def test_live_reconfiguration_runs_between_batches_on_capture_thread(self):
        hooks = self.hooks()
        calls = []
        old = SimpleNamespace(cancel=lambda reason: calls.append(('cancel', reason)))
        new = object()
        hooks._beam_trigger, hooks._beam_controller = 'button:back', old
        hooks._release_beam_pointer_grab = lambda: calls.append(('pointer-release',))
        polls = []

        def events(timeout):
            if not polls:
                polls.append(True)
                hooks.configure_beam_trigger('key:f13', new)
                self.assertEqual(hooks._beam_trigger, 'button:back')
                self.assertEqual(calls, [('configure', 'button:back')])
            else:
                self.assertEqual(hooks._beam_trigger, 'key:f13')
                self.assertIs(hooks._beam_controller, new)
                hooks._stopping.set()
            return ()

        connection = SimpleNamespace(
            configure_beam_trigger=lambda trigger: calls.append(('configure', trigger)),
            pointer_mapping=lambda: [], events=events,
            close=lambda: calls.append(('close',)))
        hooks._connect = lambda: connection
        hooks.on_failure = lambda error: self.fail(str(error))
        hooks._run()
        self.assertEqual(calls[:4], [('configure', 'button:back'), ('cancel', 'disabled'),
                                    ('pointer-release',), ('configure', 'key:f13')])
        self.assertEqual(calls[-1], ('close',))

    def test_live_grab_failure_reports_and_closes_connection(self):
        hooks = self.hooks()
        failure = RuntimeError('passive grab failed')
        reported, cleaned = [], []

        def configure(trigger):
            if trigger is not None:
                raise failure

        def events(timeout):
            hooks.configure_beam_trigger('button:back', object())
            return ()

        hooks._connect = lambda: SimpleNamespace(
            configure_beam_trigger=configure, pointer_mapping=lambda: [], events=events,
            close=lambda: cleaned.append('closed'))
        hooks.on_failure = reported.append
        with self.assertLogs(level='ERROR'):
            hooks._run()
        self.assertEqual(reported, [failure])
        self.assertEqual(cleaned, ['closed'])
        self.assertIs(hooks._failure, failure)
        self.assertTrue(hooks._stopping.is_set())


if __name__ == '__main__':
    unittest.main()
