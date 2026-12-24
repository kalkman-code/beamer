"""Real screen-view service and Mac composition, with native dependencies replaced before loading."""

import ast
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from core import picture_in_picture as pip
from core.tests import waiting


class Timer:
    def __init__(self, callback, interval):
        self.callback, self.interval = callback, interval
        self.running = False
        self.starts = 0
        self.mutations = []

    def is_alive(self):
        return self.running

    def start(self):
        self.running = True
        self.starts += 1
        self.mutations.append(threading.get_ident())

    def stop(self):
        self.running = False
        self.mutations.append(threading.get_ident())

    def fire(self):
        if self.running:
            self.callback(self)


class Capture:
    def __init__(self):
        self.approve = None
        self.stops = 0

    def request(self, name, callback):
        self.approve = callback

    def stop(self):
        self.stops += 1


class Window:
    def __init__(self, on_close=None):
        self.on_close = on_close
        self.closed = False
        self.shown = False

    def set_close_callback(self, callback):
        self.on_close = callback

    def pixel_size(self):
        return 640, 360

    def show(self):
        self.shown = True

    def close(self):
        if not self.closed:
            self.closed = True
            if self.on_close is not None:
                self.on_close()

    def set_status(self, status):
        self.status = status

    def set_frame(self, frame):
        self.frame = frame

    def show_failure(self, message, retry):
        self.status = message
        self.retry = retry


class MacScreenViewLifecycle(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.pending = []
        self.capture = Capture()
        self.sent = []
        self.main_thread = threading.get_ident()
        source = Path(__file__).resolve().parents[1] / 'screen_view_feature.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        node = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == 'ScreenViewFeature')
        # The feature runs its tick on AppTimer, the app's rumps Timer subclass.
        namespace = dict(rumps=SimpleNamespace(Timer=Timer), AppTimer=Timer,
            AppHelper=SimpleNamespace(callAfter=lambda call, *args: self.pending.append((call, args))),
            pip=SimpleNamespace(Service=lambda capture, on_state, *, approvals:
                                pip.Service(capture, on_state, clock=lambda: self.now, approvals=approvals),
                                TERMINAL=pip.TERMINAL, terminal_message=pip.terminal_message),
            _Capture=lambda _namer: self.capture, ScreenViewWindow=Window, tr=lambda text: text)
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), namespace)
        self.controller = SimpleNamespace(links={'existing': SimpleNamespace()})
        self.feature = namespace['ScreenViewFeature'](self.controller)
        self.addCleanup(self.feature.close)
        self.peer = 7
        self.key = object()
        self.assertTrue(self.feature.service.attach(self.key, self.peer, 'Synthetic computer',
            {pip.CAPABILITY}, lambda message: self.sent.append(message) or True))

    def flush(self):
        for _ in range(100):
            if not self.pending:
                return
            call, args = self.pending.pop(0)
            call(*args)
        self.fail('Main-thread delivery did not settle')

    def source_request(self):
        self.assertTrue(self.feature.service.handle(self.key,
            dict(type=pip.MESSAGE, action='request', request='1' * 32)))

    def test_idle_constructor_and_attached_link_do_not_start_timer(self):
        self.flush()
        self.assertFalse(self.feature.timer.is_alive(), 'An idle screen-view feature must not poll')
        self.assertEqual(self.feature.timer.starts, 0)
        self.assertIs(self.controller.links['existing']._screen_view_service, self.feature.service)

    def test_viewer_waiting_starts_and_cancel_stops_timer(self):
        self.feature.toggle(self.peer)
        self.flush()
        self.assertTrue(self.feature.timer.is_alive())
        request, window = self.feature.windows[self.peer]
        self.assertTrue(window.shown)
        self.assertTrue(self.feature.service.current(self.peer, request))
        self.feature.toggle(self.peer)
        self.flush()
        self.assertFalse(self.feature.timer.is_alive())
        self.assertTrue(window.closed)
        self.assertFalse(self.feature.windows)

    def test_viewer_expiry_stops_timer_and_can_retry_in_the_same_window(self):
        self.feature.toggle(self.peer)
        self.flush()
        request, window = self.feature.windows[self.peer]
        self.now = pip.PENDING_TIMEOUT + 1
        self.feature.timer.fire()
        self.flush()
        self.assertFalse(self.feature.timer.is_alive())
        self.assertFalse(window.closed)
        window.retry()
        self.flush()
        new_request, same_window = self.feature.windows[self.peer]
        self.assertIs(same_window, window)
        self.assertNotEqual(new_request, request)
        self.assertTrue(self.feature.timer.is_alive())

    def test_one_viewer_cancel_keeps_other_viewer_deadlines_running(self):
        other = 8
        self.assertTrue(self.feature.service.attach(object(), other, 'Second synthetic computer',
            {pip.CAPABILITY}, lambda message: True))
        self.feature.toggle(self.peer)
        self.feature.toggle(other)
        self.flush()
        self.assertEqual(self.feature.timer.starts, 1)
        self.feature.toggle(self.peer)
        self.flush()
        self.assertTrue(self.feature.timer.is_alive())
        self.assertTrue(self.feature.service.viewing(other))
        self.feature.toggle(other)
        self.flush()
        self.assertFalse(self.feature.timer.is_alive())

    def test_source_waiting_starts_timer_without_a_viewer_window_and_expires(self):
        self.source_request()
        self.flush()
        self.assertFalse(self.feature.windows)
        self.assertTrue(self.feature.timer.is_alive())
        self.now = pip.PENDING_TIMEOUT + 1
        self.feature.timer.fire()
        self.flush()
        self.assertFalse(self.feature.timer.is_alive())
        self.assertFalse(self.feature.service.consent_pending.is_set())
        self.assertGreater(self.capture.stops, 0)

    def test_source_live_detach_stops_timer_and_capture(self):
        self.source_request()
        self.flush()
        self.capture.approve(True)
        self.flush()
        self.assertTrue(self.feature.timer.is_alive())
        self.feature.service.detach(self.key)
        self.flush()
        self.assertFalse(self.feature.timer.is_alive())
        self.assertGreater(self.capture.stops, 0)

    def test_worker_state_changes_only_mutate_timer_after_main_thread_delivery(self):
        before = list(self.feature.timer.mutations)
        accepted = []
        worker = threading.Thread(target=lambda: accepted.append(self.feature.service.handle(self.key,
            dict(type=pip.MESSAGE, action='request', request='1' * 32))))
        worker.start()
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertEqual(accepted, [True])
        self.assertEqual(self.feature.timer.mutations, before)
        self.flush()
        self.assertTrue(self.feature.timer.is_alive())
        self.assertTrue(all(thread == self.main_thread for thread in self.feature.timer.mutations))

    def test_close_fences_queued_state_and_prevents_restart(self):
        self.feature.toggle(self.peer)
        window = self.feature.windows[self.peer][1]
        self.feature.close()
        starts = self.feature.timer.starts
        self.flush()
        self.assertFalse(self.feature.timer.is_alive())
        self.assertEqual(self.feature.timer.starts, starts)
        self.assertTrue(window.closed)
        self.assertFalse(self.feature.windows)
        self.feature.toggle(self.peer)
        self.flush()
        self.assertFalse(self.feature.timer.is_alive())


if __name__ == '__main__':
    unittest.main()
