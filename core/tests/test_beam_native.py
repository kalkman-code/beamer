"""Native policy exercised without importing a GUI or invoking an operating system API."""

import importlib
import tempfile
import threading
import unittest
from pathlib import Path

from core.beam_runner import FlowRunner
from core.return_edge import Rect


class Backend:
    platform = 'macos'
    def __init__(self):
        self.ready = True
        self.focus = 'com.example.Editor'
        self.physical = set()
        self.events = []
        self.map = {'display': Rect(0, 0, 800, 600)}
        self.after_press = None
    def session_ready(self): return self.ready
    def frontmost(self): return self.focus
    def physical_inputs(self): return self.physical
    def injected_inputs(self): return set()
    def displays(self): return self.map
    def pointer(self): return (20, 30)
    def resolve_app(self, identity): return identity
    def supports_key(self, key): return key != 'unsupported'
    def inject_key(self, key, down):
        self.events.append(('key', key, down))
        if down and self.after_press: self.after_press()
    def inject_text(self, text): self.events.append(('text', text))
    def inject_mouse_button(self, button, down): self.events.append(('button', button, down))
    def move(self, x, y): self.events.append(('move', x, y))
    def beamer(self, action): self.events.append(('beamer', action))
    def open_app(self, identity): self.events.append(('app', identity))
    def open_file(self, path): self.events.append(('file', str(path)))
    def open_url(self, url): self.events.append(('url', url))
    def local_file(self, path): return True
    def subscribe(self, changed): self.changed = changed; return lambda: None


def action(*steps):
    return {'version': 1, 'name': 'Test', 'steps': list(steps)}


class NativeTests(unittest.TestCase):
    def adapter(self, backend=None, **kwargs):
        native = importlib.import_module('core.beam_native')
        return native.NativeAdapter(backend or Backend(), {
            'editor': {'kind': 'app', 'identity': 'com.example.Editor', 'label': 'Editor'},
            'screen': {'kind': 'display', 'identity': 'display', 'label': 'Display'},
        }, 'beamer-owner', **kwargs)

    def test_primary_resolves_once_and_releases_in_reverse_order(self):
        backend = Backend()
        result = FlowRunner(self.adapter(backend)).run(action(
            {'kind': 'chord', 'key': 'z', 'modifiers': ['primary', 'shift'], 'app': 'editor'}))
        self.assertEqual(result.status, 'success')
        self.assertEqual(backend.events, [('key', 'cmd', True), ('key', 'shift', True),
            ('key', 'z', True), ('key', 'z', False), ('key', 'shift', False), ('key', 'cmd', False)])

    def test_missing_focus_does_not_choose_otherwise(self):
        backend = Backend(); backend.focus = None
        result = FlowRunner(self.adapter(backend)).run(action({'kind': 'if',
            'condition': {'kind': 'frontmost_app', 'is': 'editor'},
            'then': [{'kind': 'beamer', 'action': 'show_action_list'}],
            'else': [{'kind': 'beamer', 'action': 'pause_crossing_feedback'}]}))
        self.assertEqual(result.status, 'unsupported_context'); self.assertEqual(backend.events, [])

    def test_secure_session_and_physical_modifier_prevent_injection(self):
        for ready, held in ((False, set()), (None, set()), (True, {('key', 'shift')})):
            backend = Backend(); backend.ready = ready; backend.physical = held
            result = FlowRunner(self.adapter(backend)).run(action({'kind': 'key', 'key': 'z'}))
            self.assertIn(result.status, ('permission_denied', 'unsupported_context'))
            self.assertEqual(backend.events, [])

    def test_focus_change_during_chord_releases_only_attempted_flow_keys(self):
        backend = Backend()
        backend.after_press = lambda: setattr(backend, 'focus', 'com.example.Other')
        result = FlowRunner(self.adapter(backend)).run(action(
            {'kind': 'chord', 'key': 'z', 'modifiers': ['primary'], 'app': 'editor'}))
        self.assertEqual(result.status, 'unsupported_context')
        self.assertEqual(backend.events, [('key', 'cmd', True), ('key', 'cmd', False)])

    def test_topology_change_and_out_of_bounds_click_never_move(self):
        backend = Backend(); adapter = self.adapter(backend)
        backend.map = {'display': Rect(0, 0, 400, 300)}
        result = FlowRunner(adapter).run(action({'kind': 'click', 'display': 'screen',
            'x': 500, 'y': 20, 'button': 'left', 'app': 'editor'}))
        self.assertEqual(result.status, 'unsupported_context'); self.assertEqual(backend.events, [])

    def test_target_native_scaling_is_explicit_and_anchor_is_not_rescaled(self):
        backend = Backend()
        backend.logical_point = lambda display, x, y: (x * 2, y * 2)
        result = FlowRunner(self.adapter(backend)).run(action({'kind': 'move', 'display': 'screen',
            'x': 100, 'y': 50, 'app': 'editor'}))
        self.assertEqual(result.status, 'success')
        self.assertEqual(backend.events, [('move', 200, 100)])

    def test_native_key_support_is_preflighted_before_earlier_effect(self):
        backend = Backend(); backend.supports_key = lambda key: key != 'f24'
        from core.beam_runner import RunAbort
        with self.assertRaises(RunAbort):
            self.adapter(backend).preflight(action({'kind': 'open_app', 'binding': 'editor'},
                                                  {'kind': 'key', 'key': 'f24'}))
        self.assertEqual(backend.events, [])

    def test_unavailable_required_input_app_is_preflighted_before_earlier_effect(self):
        backend = Backend(); backend.resolve_app = lambda identity: None
        from core.beam_runner import RunAbort
        with self.assertRaises(RunAbort):
            self.adapter(backend).preflight(action({'kind': 'beamer', 'action': 'show_action_list'},
                                                  {'kind': 'key', 'key': 'z', 'app': 'editor'}))
        self.assertEqual(backend.events, [])

    def test_timed_out_native_request_cannot_execute_from_a_late_ui_callback(self):
        from core.beam_native import native_completion
        from core.beam_runner import RunAbort
        cancelled = threading.Event(); pending = []; effects = []
        def submit(complete):
            pending.append(lambda: effects.append('opened') if not cancelled.is_set() else None)
        with self.assertRaises(RunAbort) as caught:
            native_completion(submit, cancelled, timeout=.01)
        self.assertEqual(caught.exception.status, 'indeterminate')
        pending[0]()
        self.assertEqual(effects, [])

    def test_local_app_paths_allow_exact_native_identities_but_not_network_or_runners(self):
        from core.beam_store import _check_bindings, StoreError
        for identity in ('/opt/apps/editor', 'C:\\Apps\\Editor.exe', 'com.example.Editor'):
            self.assertEqual(_check_bindings({'editor': {'kind': 'app', 'identity': identity,
                'label': 'Editor'}})['editor']['identity'], identity)
        for identity in ('\\\\server\\share\\Editor.exe', 'C:\\..\\Editor.exe', '/opt/apps/pwsh'):
            with self.assertRaises(StoreError):
                _check_bindings({'editor': {'kind': 'app', 'identity': identity, 'label': 'Editor'}})

    def test_url_revalidated_even_for_direct_adapter_use(self):
        from core.beam_runner import RunAbort
        backend = Backend(); adapter = self.adapter(backend)
        for url in ('file:///tmp/test', 'https://example.com\\@bad', 'javascript:alert(1)'):
            with self.assertRaises(RunAbort):
                adapter.execute({'kind': 'open_url', 'url': url}, threading.Event())
        self.assertEqual(backend.events, [])

    def test_file_symlink_to_script_and_executable_magic_are_refused(self):
        native = importlib.import_module('core.beam_native')
        from core.beam_runner import RunAbort
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'run.sh'; script.write_text('#!/bin/sh\necho bad\n')
            alias = root / 'report.txt'; alias.symlink_to(script)
            binary = root / 'picture.pdf'; binary.write_bytes(b'\x7fELF' + b'\0' * 64)
            for path in (alias, binary):
                with self.assertRaises(RunAbort): native.safe_file(str(path), lambda _: True)

    def test_local_time_midnight_window_uses_one_local_clock_value(self):
        import datetime
        adapter = self.adapter(local_now=lambda: datetime.datetime(2026, 10, 21, 23, 30).astimezone())
        self.assertTrue(adapter.evaluate({'kind': 'local_time', 'is': 1380, 'end': 60, 'spans_midnight': True}))
        self.assertFalse(adapter.evaluate({'kind': 'local_time', 'is': 540, 'end': 1020, 'spans_midnight': False}))

    def test_unavailable_later_predicate_is_preflighted_before_first_effect(self):
        backend = Backend(); backend.focus = None
        adapter = self.adapter(backend)
        body = action({'kind': 'beamer', 'action': 'show_action_list'}, {'kind': 'if',
            'condition': {'kind': 'frontmost_app', 'is': 'editor'}, 'then': [], 'else': []})
        from core.beam_runner import RunAbort
        with self.assertRaises(RunAbort): adapter.preflight(body)
        self.assertEqual(backend.events, [])

    def test_cleanup_preserves_same_key_now_held_by_physical_intervention(self):
        backend = Backend()
        backend.physically_held = lambda kind, key: (kind, key) in backend.physical
        adapter = self.adapter(backend)
        backend.after_press = lambda: backend.physical.add(('key', 'cmd'))
        FlowRunner(adapter).run(action({'kind': 'chord', 'key': 'z', 'modifiers': ['primary']}))
        self.assertNotIn(('key', 'cmd', False), backend.events)
        self.assertEqual(backend.events, [('key', 'cmd', True)])


if __name__ == '__main__': unittest.main()
