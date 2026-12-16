"""Qt application transport methods exercised without importing Qt."""

import ast
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

from core import feature_flags, protocol
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class AppTransport(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[2] / 'win_app/kvm_bridge_win.py'
        tree = ast.parse(path.read_text())
        owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'WindowsApplication')
        methods = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in
                   ('send_desktop_action', '_receive_desktop_action', '_desktop_peer_allowed', '_beam_input_fenced')]
        ns = {'protocol': protocol, 'feature_flags': feature_flags, 'platform_parts': NS(WAYLAND=False)}
        exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), 'exec'), ns)
        self.methods = ns
        self.peer = bytes(range(16))
        self.entry = dict(id=protocol.id_text(self.peer), in_use=True, send=True, allow_drive=True, port=24800)
        self.calls = []
        self.queued = []
        self.session = object()
        cap = protocol.DESKTOP_ACTION_CAPABILITY
        self.app = NS(book=NS(peers=lambda: [self.entry]),
                      beam_endpoint=NS(runtime=NS(input_fenced=False)),
                      sender=NS(links=NS(up=lambda _: True, caps=lambda _: {cap}),
                                send_to=lambda peer, msg: self.calls.append((peer, msg)) or True),
                      server=NS(caps_of=lambda _: {cap}, send=lambda *_: False,
                                desktop_action_session=lambda _: self.session),
                      local_actions=NS(command=lambda *args, **kw: self.queued.append((args, kw)) or True))
        for name in ('send_desktop_action', '_receive_desktop_action', '_desktop_peer_allowed', '_beam_input_fenced'):
            if name in ns:
                setattr(self.app, name, lambda *a, _name=name, **k: ns[_name](self.app, *a, **k))

    def test_sends_symbolic_action_on_capable_live_link(self):
        self.assertIn('send_desktop_action', self.methods)
        self.assertTrue(self.app.send_desktop_action(protocol.id_text(self.peer), 'desktop', 2))
        self.assertEqual(self.calls, [(self.peer, protocol.desktop_action_msg('desktop', 2))])
        self.entry['in_use'] = False
        self.assertFalse(self.app.send_desktop_action(protocol.id_text(self.peer), 'next'))
        self.assertEqual(len(self.calls), 1)

    def test_reconnecting_the_same_peer_does_not_reauthorise_a_queued_command(self):
        link = NS(desktop_action_session=lambda: self.session)
        self.app.sender.links._link = lambda _: link
        for outbound in (False, True):
            with self.subTest(outbound=outbound):
                self.assertTrue(self.app._receive_desktop_action(
                    self.peer, protocol.desktop_action_msg('next'), outbound=outbound))
                guard = self.queued[-1][1]['allowed']
                self.assertTrue(guard())
                self.session = object()
                self.assertFalse(guard())

    def test_received_command_keeps_fresh_permission_guard(self):
        self.assertIn('_receive_desktop_action', self.methods)
        self.assertTrue(self.app._receive_desktop_action(self.peer, protocol.desktop_action_msg('next')))
        guard = self.queued[0][1]['allowed']
        self.assertTrue(guard())
        self.app.beam_endpoint.runtime.input_fenced = True
        self.assertFalse(guard())
        self.assertFalse(self.app._receive_desktop_action(self.peer, protocol.desktop_action_msg('next')))
        self.app.beam_endpoint.runtime.input_fenced = False
        self.entry['allow_drive'] = False
        self.assertFalse(guard())
        self.assertFalse(self.app._receive_desktop_action(self.peer, protocol.desktop_action_msg('next')))


if __name__ == '__main__':
    unittest.main()
