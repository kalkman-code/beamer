import unittest

from core import reverse_input as ri
from core.tests import made_up_time


class _Clock:
    now = 100.0

    def __call__(self):
        return self.now


def _attach(service, name, on_stop=None):
    sent = []
    adapter = service.attach(
        name, bytes(16), peer_platform="android",
        local_caps=(ri.CAPABILITY,), peer_caps=(ri.CAPABILITY,),
        send=lambda m: sent.append(m) or True, on_stop=on_stop)
    return adapter


def _activate(adapter):
    geometry = dict(revision=1, display=0, width=100, height=100, rotation=0, insets=[0, 0, 0, 0])
    epoch = "a" * 32
    ready = ri.build_reverse_ready(epoch, ["pointer"], geometry)
    assert adapter.receive(ready)
    assert adapter.request_focus()
    assert adapter.receive(ri.build_reverse_accept(epoch, 1, 1))
    assert adapter.active
    assert adapter.send_point(0.5, 0.5) == 1


@made_up_time.each_test
class ReverseServiceWatchdog(unittest.TestCase):
    def test_raising_stop_callback_does_not_starve_other_watchdogs(self):
        clock = _Clock()
        service = ri.ReverseInputService(local_platform="macos", clock=clock)

        def boom(_reason):
            raise RuntimeError("callback failed")

        first = _attach(service, "one", on_stop=boom)
        second = _attach(service, "two")
        _activate(first)
        _activate(second)
        before = second.tick_count
        clock.now += 10  # ack/idle watchdog expiry on every adapter
        try:
            service.tick()
        except Exception:
            pass
        self.assertGreater(second.tick_count, before)
        # and the periodic ticker thread must survive a callback failure
        service2 = ri.ReverseInputService(local_platform="macos", clock=clock, tick_interval=0.005)
        a = _attach(service2, "x", on_stop=boom)
        _activate(a)
        service2.start()
        clock.now += 10
        import time
        time.sleep(0.2)
        alive = service2._ticker.is_alive()
        try:
            service2.close()
        except RuntimeError:
            pass
        self.assertTrue(alive)


if __name__ == "__main__":
    unittest.main()
