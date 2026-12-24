import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import kvm_bridge_win


class GroupRelinkTests(unittest.TestCase):
    def test_links_are_remade_once_when_groups_come_back(self):
        due = [True, False]
        outgoing, incoming = Mock(), Mock()
        app = SimpleNamespace(
            groups=SimpleNamespace(take_relink=lambda: due.pop(0)),
            sender=SimpleNamespace(links=SimpleNamespace(key_route_links=lambda: (outgoing,))),
            server=SimpleNamespace(_lock=threading.RLock(), _links={1: incoming}))
        for _ in range(2):
            kvm_bridge_win.WindowsApplication._relink_groups(app)
        outgoing.drop.assert_called_once()
        incoming.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
