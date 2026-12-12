import unittest

from core import virtual_desktops
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class ShellTargetTests(unittest.TestCase):
    def target(self):
        return dict(platform='mac', app='com.apple.Terminal', pid=42, started='123',
                    window='7', session='synthetic-session', title='Work shell')

    def row(self):
        return dict(id='shell', display='screen', enabled=True, action='shell', shape='hotkey',
                    hotkey='ctrl+f8', shell=self.target())

    def test_shell_window_survives_normalisation_and_rejects_remote_or_incomplete_targets(self):
        row = self.row()
        self.assertEqual(virtual_desktops.normalise({'actions': [row]})['actions'], [row])
        for changed in ({'peer': '19' * 16}, {'shell': {'platform': 'mac'}},
                        {'shell': {**self.target(), 'command': 'pwd'}}):
            candidate = {**row, **changed}
            self.assertEqual(virtual_desktops.normalise({'actions': [candidate]})['actions'], [])

    def test_shell_issue_uses_window_capability_without_an_os_chord(self):
        from core.return_edge import Rect
        row = self.row()
        engine = virtual_desktops.Engine({'actions': [row]})
        decision = engine.trigger(row, {'screen': Rect(0, 0, 1000, 1000)}, (500, 500),
                                  supported=('shell',), permission=True, locked=False)
        self.assertEqual(decision.kind, 'switch')
        self.assertIsNone(decision.chord)
        self.assertEqual(engine.complete(decision.request_id, 'observed').kind, 'observed')

    def test_stale_and_wrong_window_targets_never_activate(self):
        from core import shell_targets
        target = self.target()
        calls = []
        self.assertEqual(shell_targets.activate(target, [target], lambda row: calls.append(row) or True,
                                               lambda row: True), 'observed')
        self.assertEqual(len(calls), 1)
        for key, value in (('pid', 43), ('started', '124'), ('window', '8'), ('session', 'old')):
            stale = {**target, key: value}
            self.assertEqual(shell_targets.activate(stale, [target], lambda row: calls.append(row),
                                                   lambda row: True), 'failed_unknown')
        self.assertEqual(len(calls), 1)
        self.assertEqual(shell_targets.activate(target, [target], lambda row: True,
                                               lambda row: False), 'queued')

    def test_reused_pid_and_window_do_not_replace_a_saved_target_in_the_menu(self):
        from core import shell_targets
        previous = self.target()
        replacement = {**previous, 'started': 'new-process', 'title': 'Other terminal'}
        targets, choices = shell_targets.choices([replacement], [self.row()])
        self.assertEqual(len(targets), 2)
        self.assertEqual(len(choices), 2)
        self.assertNotEqual(shell_targets.option(previous), shell_targets.option(replacement))
        self.assertFalse(next(available for key, _title, available in choices
                              if key == shell_targets.option(previous)))

    def test_runtime_targets_shell_without_pointer_placement_or_chord_injection(self):
        from types import SimpleNamespace
        from core import local_actions
        from core.return_edge import Rect
        calls, positions = [], []
        backend = SimpleNamespace(displays=lambda: {'screen': Rect(0, 0, 1000, 1000)},
                                  pointer=lambda: (500, 500), place=positions.append,
                                  state=lambda: dict(locked=False, permission=True, supported=('shell',)),
                                  feedback=lambda _: None,
                                  switch=lambda decision: calls.append(decision.action['shell']) or 'observed')
        runtime = local_actions.Runtime(backend, {'actions': [self.row()]})
        self.assertTrue(runtime.queue_hotkey('ctrl+f8'))
        runtime.tick()
        self.assertEqual(calls, [self.target()])
        self.assertEqual(positions, [])

    def test_queued_shell_survives_expected_focus_change_and_keeps_retreat_guard(self):
        from core.return_edge import Rect
        row = {**self.row(), 'shape': 'edge', 'edge': 'left', 'span': [0, 1]}
        engine = virtual_desktops.Engine({'actions': [row]})
        displays = {'screen': Rect(0, 0, 1000, 1000)}
        state = dict(supported=('shell',), topology=1, permission=True, locked=False)
        decision = engine.trigger(row, displays, (0, 500), app='old', window=1, **state)
        engine.complete(decision.request_id, 'queued')
        interim = engine.feed(displays, (0, 500), 0, 0, app='com.apple.Terminal', window=42, **state)
        self.assertTrue(engine.request_active(decision.request_id))
        self.assertNotEqual(interim.kind, 'failed_unknown')
        self.assertEqual(engine.complete(decision.request_id, 'observed').kind, 'observed')
        repeated = engine.feed(displays, (0, 500), -200, 0, app='com.apple.Terminal', window=42, **state)
        self.assertEqual(repeated.kind, 'pass')
        self.assertTrue(repeated.suppress_all)
        engine.feed(displays, (0, 500), 13, 0, app='com.apple.Terminal', window=42, **state)
        self.assertIsNone(engine._guard)

    def test_platform_pollers_finish_only_after_exact_native_observation(self):
        import ast
        import time
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock
        root = Path(__file__).resolve().parents[2]
        cases = [('mac_app/local_actions_mac.py', '_shell_completion', 'shell_windows_mac'),
                 ('win_app/virtual_desktop_actions.py', 'poll', 'shell_windows')]
        for filename, method, native in cases:
            with self.subTest(platform=filename):
                tree = ast.parse((root / filename).read_text())
                owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Backend')
                node = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == method)
                runtime = SimpleNamespace(request_active=lambda _: True, complete=mock.Mock())
                observed = mock.Mock(return_value=False)
                namespace = {native: SimpleNamespace(observed=observed), 'time': time,
                             'AppHelper': SimpleNamespace(callLater=mock.Mock())}
                exec(compile(ast.Module(body=[node], type_ignores=[]), filename, 'exec'), namespace)
                backend = SimpleNamespace(controller=SimpleNamespace(local_actions=runtime), runtime=runtime,
                                          _shell_completion=mock.Mock(),
                                          shell_pending=(7, self.target(), time.monotonic() + 1),
                                          parts=SimpleNamespace(desktop=SimpleNamespace()), lock_checked_at=time.monotonic(),
                                          pending=None)
                args = (7, self.target(), time.monotonic() + 1) if method == '_shell_completion' else ()
                namespace[method](backend, *args)
                runtime.complete.assert_not_called()
                observed.return_value = True
                namespace[method](backend, *args)
                runtime.complete.assert_called_once_with(7, 'observed')


if __name__ == '__main__':
    unittest.main()
