import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import tcc_guard  # noqa: F401
import kvm_bridge_app


class GroupRelinkTests(unittest.TestCase):
    def test_links_are_remade_once_when_groups_come_back(self):
        due = [True, False]
        outgoing, incoming = Mock(), Mock()
        app = SimpleNamespace(
            groups=SimpleNamespace(take_relink=lambda: due.pop(0)),
            controller=SimpleNamespace(
                _links_lock=threading.RLock(), links={'a': outgoing},
                responder=SimpleNamespace(_lock=threading.RLock(), _links={1: incoming})))
        for _ in range(2):
            kvm_bridge_app.TrayApp._relink_groups(app)
        outgoing.drop.assert_called_once()
        incoming.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
