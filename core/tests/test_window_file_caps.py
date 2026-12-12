"""Display refresh reuses watched peers; transfer actions validate the current peer book."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from core import protocol
from core.tests.app_methods import load_methods


class WindowFileCapsTests(unittest.TestCase):
    def setUp(self):
        self.peer = bytes(range(16))
        self.entry = {"id": protocol.id_text(self.peer), "in_use": True}
        self.window = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                                   ["_file_peer_caps"], {"protocol": protocol})()
        self.window.book = SimpleNamespace(peers=Mock(return_value=[self.entry]))
        self.window.sender = SimpleNamespace(peers_up=lambda: [self.peer],
                                             links=SimpleNamespace(caps=lambda _: {"files_v1"}))
        self.window.server = SimpleNamespace(links=lambda: [], caps_of=lambda _: set())

    def test_display_snapshot_avoids_read_and_retains_capabilities(self):
        self.assertEqual(self.window._file_peer_caps(peers=[self.entry]), {self.peer: {"files_v1"}})
        self.window.book.peers.assert_not_called()
        self.assertEqual(self.window._file_peer_caps(peers=[]), {})

    def test_actions_still_read_current_peer_admission(self):
        self.assertIn(self.peer, self.window._file_peer_caps())
        self.window.book.peers.return_value = []
        self.assertEqual(self.window._file_peer_caps(), {})
        self.assertEqual(self.window.book.peers.call_count, 2)

    def test_snapshot_filters_disabled_peers_and_uses_incoming_files_channel(self):
        self.assertEqual(self.window._file_peer_caps(peers=[{**self.entry, "in_use": False}]), {})
        self.window.sender.links.caps = lambda _: {"audio_v1"}
        self.window.server.links = lambda: [self.peer]
        self.window.server.caps_of = lambda _: {"files_v1", "files_v2"}
        self.assertEqual(self.window._file_peer_caps(peers=[self.entry]),
                         {self.peer: {"files_v1", "files_v2"}})


if __name__ == "__main__":
    unittest.main()
