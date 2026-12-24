"""A short network blip while input is on a peer must not wedge the sender (all-platforms-74).

Seen on a Linux X11 pair, 09-12-2026: B's link dropped for 2-3 s and came back, but input never
resumed on B. When the link came back, A's GUI thread wanted the sender's lock (update_config from
peers-changed). The tick thread already held that lock while it asked the X11 clipboard for its
change stamp, and it waited up to 2 s for the GUI thread to answer. The link's reader queued on the
same lock to handle the new link's first message, so B timed the new link out, and the whole thing
repeated until the link was given up.

This runs the production X11 clipboard calls (_on_gui, change_stamp) and the sender's
_note_clipboard against a stand-in GUI thread that processes queued calls as Qt's would, and acts
out the blip: the link returns, the GUI thread takes the sender's lock, the tick and the reader use
it too. No Qt, no sockets.
"""

import ast
import logging
import queue
import threading
import time
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace

from core.tests import made_up_time
from core.tests.test_crossing_follow_adapters import extract


ROOT = Path(__file__).resolve().parents[2]
LOGGER = logging.getLogger("core.tests.blip")


def x11_functions(namespace):
    path = ROOT / "win_app" / "clipboard_x11.py"
    wanted = {"_Job", "_on_gui", "_stamp", "_connect", "change_stamp", "_on_data_changed"}
    body = [node for node in ast.parse(path.read_text(encoding="utf-8")).body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in wanted]
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


class GuiThread:
    """A Qt-like GUI thread: runs queued jobs in order, as _Runner._execute does, plus events."""

    def __init__(self):
        self.inbox = queue.Queue()
        self.thread = threading.Thread(target=self._loop, name="fake-gui", daemon=True)
        self.thread.start()

    def _loop(self):
        while True:
            item = self.inbox.get()
            if item is None:
                return
            if callable(item):
                item()
                continue
            job = item
            try:
                if not job.cancelled:
                    job.result = job.fn(*job.args)
            finally:
                job.done.set()

    def post(self, item):
        self.inbox.put(item)

    def stop(self):
        self.inbox.put(None)
        self.thread.join(5)


@made_up_time.each_test
class LinkBlipClipboardTests(unittest.TestCase):
    def setUp(self):
        self.gui = GuiThread()
        self.addCleanup(self.gui.stop)
        gui_ident = self.gui.thread.ident
        signal = SimpleNamespace(connect=lambda handler: None)
        clipboard = SimpleNamespace(dataChanged=signal, ownsClipboard=lambda: False)
        self.app = SimpleNamespace(thread=lambda: gui_ident)
        runner = SimpleNamespace(run=SimpleNamespace(emit=self.gui.post))
        self.x11 = x11_functions({
            "LOGGER": LOGGER, "threading": threading, "TIMEOUT_SECONDS": 2.0,
            "QGuiApplication": SimpleNamespace(instance=lambda: self.app, clipboard=lambda: clipboard),
            "QThread": SimpleNamespace(currentThread=threading.get_ident),
            "_runner_for": lambda app: runner,
            "_connected_to": None, "_change_counter": 0, "_synced_counter": None,
            "_received_file_stamp": None, "_received_file_paths": (),
        })
        module = SimpleNamespace(change_stamp=self.x11["change_stamp"])
        methods = extract("win_app/sender.py", "LinkSender", ("_note_clipboard", "_clipboard_stamp_now"),
                          {"LOGGER": LOGGER})
        self.changed = []
        self.sender = SimpleNamespace(
            _lock=threading.RLock(), _clipboard_stamp=None, _clipboard_module=lambda: module,
            _clipboard_channel=SimpleNamespace(forget=lambda: None),
            _owner=SimpleNamespace(away=True, clipboard_changed=lambda: self.changed.append(1)))
        for name, method in methods.items():
            setattr(self.sender, name, MethodType(method, self.sender))

    def on_gui(self, fn):
        done = threading.Event()
        self.gui.post(lambda: (fn(), done.set()))
        self.assertTrue(done.wait(5))

    def test_stamp_off_the_gui_thread_never_waits_for_it(self):
        # The first ask off the GUI thread queues the dataChanged connection and says "unknown".
        self.assertIsNone(self.x11["change_stamp"]())
        self.on_gui(lambda: None)
        self.assertIs(self.x11["_connected_to"], self.app)
        self.assertEqual(self.x11["change_stamp"](), 0)
        # A copy on this PC moves the stamp, read off the GUI thread without a hop.
        self.on_gui(self.x11["_on_data_changed"])
        blocked = threading.Event()
        self.gui.post(blocked.wait)  # a GUI thread that cannot answer
        try:
            began = time.monotonic()
            self.assertEqual(self.x11["change_stamp"](), 1)
            self.assertLess(time.monotonic() - began, 0.1)
        finally:
            blocked.set()

    def test_blip_reconnect_does_not_wedge_the_link_reader(self):
        sender = self.sender
        self.on_gui(lambda: self.x11["change_stamp"]())  # watched from start-up, on the GUI thread
        link_back = threading.Event()
        gui_took_lock = threading.Event()
        reader_done = []
        stop = threading.Event()

        def peers_changed():  # the GUI thread's update_config after the link returns
            with sender._lock:
                gui_took_lock.set()

        def tick_worker():  # the sender's tick at its away cadence, under the lock as in tick()
            while not stop.is_set():
                with sender._lock:
                    if link_back.is_set() and not gui_took_lock.is_set():
                        self.gui.post(peers_changed)
                        time.sleep(0.05)  # the GUI thread is now queued on this lock
                    if sender._owner.away:
                        sender._note_clipboard()
                stop.wait(0.1)

        def reader():  # the new link's first message (accept), handled under the lock
            link_back.wait(5)
            began = time.monotonic()
            time.sleep(0.02)
            with sender._lock:
                sender._note_clipboard()
            reader_done.append(time.monotonic() - began)

        ticking = threading.Thread(target=tick_worker, daemon=True)
        reading = threading.Thread(target=reader, daemon=True)
        ticking.start(); reading.start()
        self.addCleanup(stop.set)
        time.sleep(0.3)  # input is on the peer; the link drops ...
        time.sleep(0.2)
        with self.assertNoLogs(LOGGER, level="WARNING"):
            link_back.set()  # ... and comes back
            reading.join(5)
            self.assertTrue(gui_took_lock.wait(1.0), "the GUI thread stayed wedged on the sender's lock")
        stop.set(); ticking.join(5)
        self.assertTrue(reader_done, "the link reader never handled the new link's message")
        self.assertLess(reader_done[0], 1.0, "input would not resume within a second of the link returning")


if __name__ == "__main__":
    unittest.main()
