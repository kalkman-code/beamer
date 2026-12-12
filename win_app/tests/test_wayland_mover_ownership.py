import queue
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import desktop_portal
import inject_portal


class MoverOwnershipTests(unittest.TestCase):
    def tearDown(self):
        desktop_portal.set_mover(None)

    def test_failed_clipboard_portal_does_not_remove_another_injectors_mover(self):
        moved = []
        desktop_portal.set_mover(lambda x, y: moved.append((x, y)))
        failed = SimpleNamespace(ready=threading.Event(), ei=None, portal=None,
                                 _mover=lambda x, y: None, _reset=lambda: None,
                                 _commands=queue.Queue())
        inject_portal.Remote._end(failed)
        desktop_portal.set_cursor_position(10, 20)
        self.assertEqual(moved, [(10, 20)])

    def test_stopping_the_owner_removes_its_mover(self):
        moved = []
        mover = lambda x, y: moved.append((x, y))
        desktop_portal.set_mover(mover)
        stopped = SimpleNamespace(ready=threading.Event(), ei=None, portal=None,
                                  _mover=mover, _reset=lambda: None, _commands=queue.Queue())
        inject_portal.Remote._end(stopped)
        desktop_portal.set_cursor_position(10, 20)
        self.assertEqual(moved, [])
