"""Wi-Fi pauses (AWDL) read from a link's input round trips: core/wifi_pauses.py and its link hook.

The AWDL-on figures come from a MacBook on 5 GHz Wi-Fi sending to a PC on Ethernet: Beamer's own minute line (818 samples, median 5.9 ms, 95th percentile 87.6 ms, largest
142.6 ms; and 83 samples, median 7.1 ms, 95th percentile 88.7 ms) and plain ping at 10 Hz (avg 10.6
ms, max 94.0 ms, 16.2 % over 20 ms, 9.5 % over 50 ms). AWDL off: avg 3.5 ms, max 8.9 ms.
The UDP traces are shared with test_audio_awdl_floor.
"""

import gzip
import json
import math
import unittest
from pathlib import Path

from core import wifi_pauses
from core.tests import made_up_time
from core.tests.responder_harness import wait_for
from core.tests.test_link import Side, machine_with_peer

FIXTURES = Path(__file__).resolve().parent / "fixtures"
MS = 0.001


def spread(low, high, count):
    """`count` values from `low` to `high` ms, evenly, in seconds."""
    if count == 1:
        return [low * MS]
    return [(low + (high - low) * index / (count - 1)) * MS for index in range(count)]


def interleave(*groups):
    """Mix groups the way AWDL mixes them in time: its visits come every 0.524 s, so each window
    holds its share of the slow trips."""
    out = []
    for group in groups:
        out.extend(group)
    step = 7  # coprime with the window sizes used here
    return [out[(index * step) % len(out)] for index in range(len(out))]


def beamer_awdl_window():
    """One 10 s window of today's Beamer minute (818 a minute is about 136 per 10 s), built so
    its median, 95th percentile and largest are the logged 5.9, 87.6 and 142.6 ms."""
    fast = spread(3.0, 5.9, 69) + spread(6.0, 9.0, 46)
    middle = spread(20, 32, 4) + [36 * MS, 40 * MS, 45 * MS]
    tail = [value * MS for value in (52, 58, 63, 68, 72, 77, 82, 87.6, 92, 98, 105, 115, 128, 142.6)]
    return interleave(fast, middle, tail)


def beamer_awdl_small_window():
    """The 83-sample minute: median 7.1 ms, 95th percentile 88.7 ms."""
    fast = spread(3.5, 7.1, 42) + spread(7.2, 12.0, 30)
    tail = [value * MS for value in (44, 51, 60, 70, 79, 84, 88.7, 93, 104, 112, 131)]
    return interleave(fast, tail)


def ping_awdl_on():
    """400 pings at 10 Hz: 65 over 20 ms (16.2 %), 38 over 50 ms (9.5 %), largest 94.0 ms."""
    return interleave(spread(1.8, 9.0, 335), spread(21, 49, 27), spread(51, 94.0, 38))


def ping_awdl_off():
    return interleave(spread(2.4, 4.0, 300), spread(4.1, 8.9, 100))


def trace_trips(name):
    """(arrival, one-way delay above the trace's fastest) for each packet of a UDP trace."""
    with gzip.open(FIXTURES / name) as handle:
        rows = json.load(handle)
    offset = min(at - sent for _seq, sent, at in rows)
    return sorted((at, at - sent - offset) for _seq, sent, at in rows)


def windows_of(trips, seconds=wifi_pauses.WINDOW_SECONDS):
    start = trips[0][0]
    out = {}
    for at, trip in trips:
        out.setdefault(int((at - start) // seconds), []).append(trip)
    return [out[key] for key in sorted(out)]


class Feed:
    """A watch fed one window every ten seconds, with a fixed answer about the route."""

    def __init__(self, radio=True):
        self.watch = wifi_pauses.Watch()
        self.radio = radio
        self.asked = 0
        self.now = 0.0
        self.changes = []

    def ask(self):
        self.asked += 1
        return self.radio

    def __call__(self, samples, seconds=wifi_pauses.WINDOW_SECONDS):
        self.now += seconds
        change = self.watch.window(self.now, list(samples), self.ask)
        self.changes.append(change)
        return change


@made_up_time.each_test
class MeasuredShapes(unittest.TestCase):
    def test_the_synthetic_windows_carry_the_logged_figures(self):
        count, median, p95, _share = wifi_pauses.figures(beamer_awdl_window())
        self.assertEqual(count, 136)
        self.assertAlmostEqual(median / MS, 5.9, places=6)
        self.assertAlmostEqual(p95 / MS, 87.6, places=6)
        self.assertAlmostEqual(max(beamer_awdl_window()) / MS, 142.6, places=6)
        count, median, p95, _share = wifi_pauses.figures(beamer_awdl_small_window())
        self.assertEqual((count, round(median / MS, 1), round(p95 / MS, 1)), (83, 7.1, 88.7))
        ping = ping_awdl_on()
        self.assertEqual(sum(trip > 20 * MS for trip in ping), 65)
        self.assertEqual(sum(trip > 50 * MS for trip in ping), 38)
        self.assertAlmostEqual(max(ping) / MS, 94.0)
        self.assertAlmostEqual(max(ping_awdl_off()) / MS, 8.9)

    def test_beamers_awdl_windows_have_the_shape(self):
        self.assertTrue(wifi_pauses.shaped(beamer_awdl_window()))
        self.assertTrue(wifi_pauses.shaped(beamer_awdl_small_window()))

    def test_awdl_off_a_slow_link_and_a_few_trips_do_not(self):
        self.assertFalse(wifi_pauses.shaped(ping_awdl_off()))
        self.assertFalse(wifi_pauses.shaped(spread(45, 95, 120)))     # uniformly slow: median 70 ms
        self.assertFalse(wifi_pauses.shaped(spread(25, 60, 120)))     # slow median, no fast core
        self.assertFalse(wifi_pauses.shaped(beamer_awdl_window()[:19]))
        mostly_slow = interleave(spread(3, 9, 50), spread(50, 100, 50))
        self.assertFalse(wifi_pauses.shaped(mostly_slow))             # half the trips slow: not a tail
        stalls = interleave(spread(3, 9, 120), spread(600, 1500, 12))
        self.assertFalse(wifi_pauses.shaped(stalls))                  # second-long stalls are not AWDL

    def test_one_stray_slow_trip_in_light_input_is_not_a_tail(self):
        # At 20 trips, 4% is a single retransmit.
        self.assertFalse(wifi_pauses.shaped([0.005] * 19 + [0.045]))
        self.assertFalse(wifi_pauses.shaped([0.005] * 24 + [0.045]))
        self.assertFalse(wifi_pauses.shaped([0.005] * 40 + [0.045, 0.060]))
        self.assertTrue(wifi_pauses.shaped([0.005] * 40 + [0.045, 0.060, 0.080]))


@made_up_time.each_test
class WatchFires(unittest.TestCase):
    def test_todays_beamer_figures_fire_after_three_windows(self):
        feed = Feed()
        self.assertEqual([feed(beamer_awdl_window()) for _ in range(3)], [None, None, "started"])
        self.assertTrue(feed.watch.active)
        self.assertEqual(feed.watch.hits, 3)

    def test_todays_ping_with_awdl_on_fires(self):
        feed = Feed()
        ping = ping_awdl_on()
        changes = [feed(ping[index::4]) for index in range(4)]   # 40 s of pings, 10 s each
        self.assertIn("started", changes)

    def test_the_awdlfloor_macbook_trace_fires(self):
        feed = Feed()
        windows = windows_of(trace_trips("udp-wifi-bursts.json.gz"))
        self.assertEqual(len(windows), 3)
        self.assertEqual([feed(window) for window in windows], [None, None, "started"])

    def test_the_awdlfloor_macbook_trace_fires_at_an_input_rate(self):
        feed = Feed()
        windows = windows_of(trace_trips("udp-wifi-bursts.json.gz"))
        self.assertEqual([feed(window[::7]) for window in windows], [None, None, "started"])

    def test_three_of_four_is_enough(self):
        feed = Feed()
        for window in (beamer_awdl_window(), ping_awdl_off(), beamer_awdl_window(), beamer_awdl_window()):
            feed(window)
        self.assertEqual(feed.changes[-1], "started")


@made_up_time.each_test
class WatchStaysSilent(unittest.TestCase):
    def test_awdl_off(self):
        feed = Feed()
        ping = ping_awdl_off()
        for _ in range(3):
            for index in range(4):
                feed(ping[index::4])
        self.assertFalse(feed.watch.active)
        self.assertEqual(set(feed.changes), {None})

    def test_the_awdlfloor_mini_trace(self):
        feed = Feed()
        trips = trace_trips("udp-quiet-link.json.gz")
        for window in windows_of(trips) * 3:
            feed(window)
        for window in windows_of(trips) * 3:
            feed(window[::7])
        self.assertEqual(set(feed.changes), {None})

    def test_ethernet_or_awdl_inactive(self):
        # The route answer is False both when the route is not Wi-Fi and when awdl0 is inactive
        # (mac_app hardware_mac.wifi_with_awdl_towards, tested there).
        feed = Feed(radio=False)
        for _ in range(6):
            feed(beamer_awdl_window())
        self.assertFalse(feed.watch.active)
        self.assertEqual(set(feed.changes), {None})
        self.assertEqual(feed.asked, 6)

    def test_an_unknown_route_is_not_wifi(self):
        feed = Feed(radio=None)
        for _ in range(6):
            feed(beamer_awdl_window())
        self.assertFalse(feed.watch.active)

    def test_a_uniformly_slow_link(self):
        feed = Feed()
        for _ in range(6):
            feed(interleave(spread(40, 110, 136)))
        self.assertFalse(feed.watch.active)

    def test_a_single_bad_window(self):
        feed = Feed()
        for window in (ping_awdl_off(), ping_awdl_off(), beamer_awdl_window(),
                       ping_awdl_off(), ping_awdl_off(), ping_awdl_off()):
            feed(window)
        self.assertFalse(feed.watch.active)

    def test_two_bad_windows_apart(self):
        feed = Feed()
        for window in (beamer_awdl_window(), ping_awdl_off(), ping_awdl_off(), beamer_awdl_window(),
                       ping_awdl_off(), ping_awdl_off(), beamer_awdl_window()):
            feed(window)
        self.assertFalse(feed.watch.active)

    def test_bad_windows_far_apart_in_time_are_not_sustained(self):
        # Fresh-context review: one-window bursts hours apart, idle between, once fired it.
        feed = Feed()
        for _ in range(3):
            feed(beamer_awdl_window())
            for _ in range(int(wifi_pauses.GAP_SECONDS // wifi_pauses.WINDOW_SECONDS) + 1):
                feed([])
        self.assertFalse(feed.watch.active)
        self.assertEqual(set(feed.changes), {None})

    def test_bad_windows_with_short_pauses_between_still_count(self):
        feed = Feed()
        for _ in range(3):
            feed(beamer_awdl_window())
            feed([])
        self.assertTrue(feed.watch.active)

    def test_the_route_is_not_asked_without_enough_input(self):
        feed = Feed()
        for _ in range(30):
            feed([])
            feed(beamer_awdl_window()[:wifi_pauses.MIN_SAMPLES - 1])
        self.assertEqual(feed.asked, 0)
        self.assertFalse(feed.watch.active)


@made_up_time.each_test
class WatchClears(unittest.TestCase):
    def fired(self):
        feed = Feed()
        for _ in range(3):
            feed(beamer_awdl_window())
        self.assertTrue(feed.watch.active)
        return feed

    def test_after_three_windows_without_the_pattern(self):
        feed = self.fired()
        self.assertEqual([feed(ping_awdl_off()) for _ in range(3)], [None, None, "cleared"])
        self.assertFalse(feed.watch.active)
        self.assertEqual(feed.watch.reason, "the pattern stopped")

    def test_a_returning_bad_window_restarts_the_count(self):
        feed = self.fired()
        for window in (ping_awdl_off(), ping_awdl_off(), beamer_awdl_window(), ping_awdl_off(), ping_awdl_off()):
            feed(window)
        self.assertTrue(feed.watch.active)
        self.assertEqual(feed(ping_awdl_off()), "cleared")

    def test_at_once_when_the_route_leaves_wifi(self):
        feed = self.fired()
        feed.radio = False
        self.assertEqual(feed(beamer_awdl_window()), "cleared")
        self.assertEqual(feed.watch.reason, "route not on Wi-Fi with AWDL active")

    def test_without_input_a_route_moved_to_ethernet_clears_it(self):
        feed = self.fired()
        self.assertIsNone(feed([]))
        feed.radio = False
        self.assertEqual(feed([]), "cleared")
        self.assertEqual(feed.watch.reason, "route not on Wi-Fi with AWDL active")

    def test_after_five_minutes_with_nothing_to_judge(self):
        feed = self.fired()
        changes = [feed([]) for _ in range(math.ceil(wifi_pauses.FORGET_SECONDS / wifi_pauses.WINDOW_SECONDS))]
        self.assertEqual(changes[-1], "cleared")
        self.assertEqual(changes.count("cleared"), 1)
        self.assertEqual(feed.watch.reason, "no input measured for five minutes")

    def test_a_cleared_watch_needs_three_fresh_windows_again(self):
        feed = self.fired()
        feed.radio = False
        feed(beamer_awdl_window())
        feed.radio = True
        self.assertEqual([feed(beamer_awdl_window()) for _ in range(3)], [None, None, "started"])


@made_up_time.each_test
class LiveLinkWatch(unittest.TestCase):
    """Through a real loopback link: `_serve` sets the watch up and its end clears it."""

    def test_the_socket_end_is_checked_and_closing_the_link_clears_the_hint(self):
        machine = machine_with_peer()
        self.addCleanup(machine.stop)
        side = Side(machine)
        asked = []
        link = side.link(wifi_check=lambda local: asked.append(local) or True)
        self.addCleanup(link.stop)
        began = link._clock()
        link.start()
        self.assertTrue(wait_for(lambda: side.ups), side.states)
        self.assertEqual(link._wifi_local, "127.0.0.1")
        self.assertGreaterEqual(link._wifi_window_at, began)
        link._wifi_watch.active = True
        self.assertTrue(link.wifi_pauses)
        with self.assertLogs("Beamer", "INFO") as logged:
            machine.stop()
            self.assertTrue(wait_for(lambda: not link.live(), 5.0))
            self.assertTrue(wait_for(lambda: not link._wifi_watch.active, 2.0))
        self.assertTrue(any("Wi-Fi pauses towards" in line and "cleared: the link closed" in line
                            for line in logged.output), logged.output)
        self.assertFalse(link.wifi_pauses)


@made_up_time.each_test
class LinkWatch(unittest.TestCase):
    """The link judges a window of its own round trips every ten seconds, from `_tick`."""

    def setUp(self):
        self.now = [100.0]
        self.side = Side(None)
        self.routes = []

    def make(self, answer=True, **kwargs):
        def check(host):
            self.routes.append(host)
            return answer
        link = self.side.link(clock=lambda: self.now[0], wifi_check=check, **kwargs)
        link.peer_name = "Far"
        link._live = True
        link._wifi_local = "192.0.2.5"
        link._logged_at = link._wifi_window_at = link._checked_at = 100.0
        return link

    def window(self, link, trips):
        start = self.now[0]
        for index, trip in enumerate(trips):
            link._samples.append((start + (index + 1) * 9.0 / len(trips), trip))
        self.now[0] = start + 10.0
        link._tick(self.now[0])

    def test_fires_and_clears_with_one_log_line_each(self):
        link = self.make()
        with self.assertLogs("Beamer", "INFO") as logged:
            for _ in range(3):
                self.window(link, beamer_awdl_window())
        self.assertTrue(link.wifi_pauses)
        started = [line for line in logged.output if "Wi-Fi pauses" in line]
        self.assertEqual(len(started), 1, started)
        for words in ("Wi-Fi pauses towards Far started", "3 of the last 3 windows", "136 samples",
                      "median 5.9 ms", "95th percentile 87.6 ms", "12% at 40 ms or more", "awdl0 active"):
            self.assertIn(words, started[0])
        self.assertEqual(self.routes, ["192.0.2.5"] * 3)
        with self.assertLogs("Beamer", "INFO") as logged:
            for _ in range(3):
                self.window(link, ping_awdl_off())
        cleared = [line for line in logged.output if "Wi-Fi pauses" in line]
        self.assertEqual(len(cleared), 1, cleared)
        self.assertIn("Wi-Fi pauses towards Far cleared: the pattern stopped", cleared[0])
        self.assertIn("median 3.5 ms", cleared[0])
        self.assertFalse(link.wifi_pauses)

    def test_a_link_that_is_down_shows_no_pauses_and_closing_clears_it(self):
        link = self.make()
        for _ in range(3):
            self.window(link, beamer_awdl_window())
        link._live = False
        self.assertFalse(link.wifi_pauses)
        with self.assertLogs("Beamer", "INFO") as logged:
            link._end_wifi_watch()
        self.assertIn("cleared: the link closed", logged.output[-1])
        link._live = True
        self.assertFalse(link.wifi_pauses)

    def test_ethernet_never_fires(self):
        link = self.make(answer=False)
        for _ in range(6):
            self.window(link, beamer_awdl_window())
        self.assertFalse(link.wifi_pauses)

    def test_an_idle_link_asks_nothing(self):
        link = self.make()
        for _ in range(60):
            self.now[0] += 1.0
            link._tick(self.now[0])
        self.assertEqual(self.routes, [])

    def test_a_raising_route_check_is_logged_not_fatal(self):
        link = self.side.link(clock=lambda: self.now[0], wifi_check=lambda local: 1 / 0)
        link.peer_name, link._live, link._wifi_local = "Far", True, "192.0.2.5"
        link._logged_at = link._wifi_window_at = link._checked_at = 100.0
        with self.assertLogs("Beamer", "ERROR"):
            self.window(link, beamer_awdl_window())
        self.assertFalse(link.wifi_pauses)

    def test_without_a_check_there_is_no_watch(self):
        link = self.side.link(clock=lambda: self.now[0])
        self.assertIsNone(link._wifi_watch)
        self.assertFalse(link.wifi_pauses)

    def test_judging_adds_no_wake_up_to_an_idle_link(self):
        plain = self.side.link(clock=lambda: self.now[0])
        watched = self.make()
        for link in (plain, watched):
            link._logged_at = link._checked_at = link._last_rx = link._last_tx = 100.0
            link._response_time_enabled = False
        self.assertEqual(plain._read_wait(100.5, False), watched._read_wait(100.5, False))


if __name__ == "__main__":
    unittest.main()
