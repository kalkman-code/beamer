import base64
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from core import link, node_receiver_runtime as node_mode, protocol, receiver
from core.tests import made_up_time
from core.tests.responder_harness import FakeClipboard, FakeDesktop, FakeInjector, free_port, wait_for
from core.tests.test_node_receiver_runtime import PARENT, CHILD, OTHER


@made_up_time.each_test
class NodeTransportTests(unittest.TestCase):
    def test_authenticated_parent_policy_and_pause_revoke_real_input_ownership(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / 'settings.json'
        token = base64.urlsafe_b64encode(b't' * 32).decode().rstrip('=')
        other_token = base64.urlsafe_b64encode(b'o' * 32).decode().rstrip('=')
        port = free_port()
        path.write_text(json.dumps({'machine_id': CHILD, 'name': 'Child', 'port': port,
            'peers': [{'id': PARENT, 'name': 'Parent', 'platform': 'macos', 'port': 24821,
                       'token': token, 'host': '127.0.0.1', 'allow_drive': True, 'send': True},
                      {'id': OTHER, 'name': 'Other', 'platform': 'macos', 'port': 24822,
                       'token': other_token, 'host': '127.0.0.1', 'allow_drive': True, 'send': True}]}))
        injector = FakeInjector()
        runtime = node_mode.NodeRuntime(path, platform='macos', app_version='test',
            parts=SimpleNamespace(injector=injector, desktop=FakeDesktop(), clipboard=FakeClipboard(),
                                  unlock=SimpleNamespace(is_locked=lambda: False)))
        runtime.enrol(PARENT, consent=True)
        runtime.start()
        self.addCleanup(runtime.stop)
        self.assertTrue(wait_for(lambda: runtime.server.listening))
        state = node_mode.ParentState(PARENT)
        peer_settings = {'peers': [{'id': CHILD, 'name': 'Child', 'platform': 'macos',
                                  'token': token, 'host': '127.0.0.1', 'port': port, 'send': True}]}
        book = receiver.PeerBook(lambda: peer_settings, lambda value: peer_settings.update(value))
        parent = link.OutboundLink(token, book,
            lambda: {'id': protocol.read_id(PARENT), 'name': 'Parent', 'platform': 'macos',
                     'app': 'test', 'caps': ['settings', 'text'], 'port': 24821},
            message=lambda active, message: state.receive(CHILD, message.get('data', {})))
        parent.start()
        self.addCleanup(parent.stop)
        self.assertTrue(wait_for(parent.live), str(getattr(parent, 'status', '')))
        self.assertTrue(wait_for(lambda: CHILD in state.nodes))
        self.assertTrue(parent.post(protocol.focus_v6(1, protocol.read_id(CHILD))))
        self.assertFalse(wait_for(lambda: runtime.server.owner is not None, 0.15))
        self.assertTrue(parent.post(protocol.settings_msg(state.policy(CHILD, ['input']))))
        self.assertTrue(wait_for(lambda: runtime.state()['revision'] == 1))
        self.assertTrue(parent.post(protocol.focus_v6(2, protocol.read_id(CHILD))))
        self.assertTrue(wait_for(lambda: runtime.server.owner == protocol.read_id(PARENT)))
        self.assertTrue(parent.send_input(protocol.key_msg('keydown', 'a')))
        self.assertTrue(wait_for(lambda: ('key', 'a', True) in injector.seen()))
        runtime.pause(True)
        self.assertTrue(wait_for(lambda: runtime.server.owner is None))
        self.assertTrue(wait_for(lambda: ('key', 'a', False) in injector.seen()))
        self.assertEqual(runtime.state()['policy'], {'capabilities': []})
        self.assertEqual(json.loads(path.read_text())['node_mode']['policy'], {'capabilities': ['input']})
        runtime.pause(False)
        other_settings = {'peers': [{**peer_settings['peers'][0], 'token': other_token}]}
        other_book = receiver.PeerBook(lambda: other_settings, lambda value: other_settings.update(value))
        other = link.OutboundLink(other_token, other_book,
            lambda: {'id': protocol.read_id(OTHER), 'name': 'Other', 'platform': 'macos',
                     'app': 'test', 'caps': ['settings'], 'port': 24822})
        other.start()
        self.addCleanup(other.stop)
        self.assertFalse(wait_for(other.live, 0.3))
        self.assertEqual(runtime.state()['revision'], 1)

    def test_clipboard_grant_requires_input_ownership_capability(self):
        parent = node_mode.ParentState(PARENT)
        parent.receive(CHILD, {node_mode.STATE: {'schema': 1, 'role': 'node', 'parent_id': PARENT,
            'generation': 1, 'revision': 0, 'consent': True, 'paused': False,
            'policy': {'capabilities': []}}})
        with self.assertRaises(ValueError):
            parent.policy(CHILD, ['clipboard'])


if __name__ == '__main__':
    unittest.main()
