import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import disk_usage, protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, HERE, Initiator, Machine, entry, wait_for
from core.tests.test_link import Side, machine_with_peer


USAGE = {"total": 100_000_000_000, "used": 12_000_000_000, "free": 88_000_000_000}


@made_up_time.each_test
class DiskUsageTests(unittest.TestCase):
    def test_local_usage_reads_cache_without_starting_the_sampler(self):
        sampler = disk_usage.Sampler(collect=lambda _path: SimpleNamespace(**USAGE))
        with patch.object(disk_usage, "_sampler", sampler), \
             patch.object(threading.Thread, "start", side_effect=AssertionError("sampler started")):
            self.assertIsNone(disk_usage.local_usage())

    def test_sampler_finishes_each_refresh_and_waits_for_the_next_interval(self):
        now = [0.0]
        calls = []
        entered, release = threading.Event(), threading.Event()

        def collect(_path):
            calls.append(now[0])
            if len(calls) == 1:
                entered.set()
                release.wait(2)
            return SimpleNamespace(**USAGE)

        sampler = disk_usage.Sampler(collect=collect, clock=lambda: now[0])
        self.addCleanup(sampler.stop)
        self.assertIsNone(sampler.snapshot())
        self.assertTrue(entered.wait(1))
        self.assertIsNone(sampler.sample()[0])
        release.set()
        self.assertTrue(wait_for(lambda: sampler.sample()[0] == USAGE))
        first = sampler._thread
        self.assertTrue(wait_for(lambda: not first.is_alive()))
        sampler.snapshot()
        self.assertEqual(calls, [0.0])
        self.assertEqual(sampler.sample()[0], USAGE)
        now[0] += disk_usage.INTERVAL + 1
        sampler.snapshot()
        self.assertTrue(wait_for(lambda: len(calls) == 2))
        second = sampler._thread
        self.assertTrue(wait_for(lambda: not second.is_alive()))

    def test_retransmission_preserves_the_collected_samples_remaining_lifetime(self):
        now = [0.0]
        source = disk_usage.PeerUsage(clock=lambda: now[0])
        source.update(USAGE)
        now[0] = 89.0
        with patch('core.disk_usage._sampler', source):
            packet = disk_usage.attach(protocol.ping_msg())
        fields = protocol.read_ping(packet)
        self.assertEqual(fields['disk_usage_age_ms'], 89000)
        remote_now = [1.0]
        remote = disk_usage.PeerUsage(clock=lambda: remote_now[0])
        remote.update(fields['disk_usage'], age_ms=fields['disk_usage_age_ms'])
        self.assertEqual(remote.snapshot(), USAGE)
        remote_now[0] = 2.001
        self.assertIsNone(remote.snapshot())
        now[0] = 90.001
        with patch('core.disk_usage._sampler', source):
            self.assertNotIn('disk_usage', disk_usage.attach(protocol.ping_msg())['data'])

    def test_wire_is_bounded_and_contains_no_paths(self):
        self.assertEqual(disk_usage.validate(USAGE), USAGE)
        reserved = dict(USAGE, free=USAGE["free"] - 1_000_000)
        self.assertEqual(disk_usage.validate(reserved), reserved)
        for changes in ({"total": True}, {"used": -1}, {"free": 10**30},
                        {"total": 1}, {"free": float("nan")}, {"path": "/home/private"}):
            self.assertIsNone(disk_usage.validate(dict(USAGE, **changes)))
        message = protocol.ping_msg(probe=3, disk_usage=USAGE)
        self.assertEqual(protocol.read_ping(message)["disk_usage"], USAGE)
        message["data"]["disk_usage"]["total"] = True
        self.assertIsNone(protocol.read_ping(message))
        self.assertEqual(protocol.read_ping(protocol.ping_msg()), {})

    def test_handshake_extension_is_optional_and_does_not_spend_a_capability(self):
        args = (HERE, "Here", "windows", "1.6.0", ["cap%d" % i for i in range(16)])
        for build, read, extra in ((protocol.hello_v6, protocol.read_hello, 24820),
                                   (protocol.welcome_v6, protocol.read_welcome, True)):
            self.assertNotIn("disk_usage_v1", read(build(*args, extra)))
            fields = read(build(*args, extra, disk_usage_v1=True))
            self.assertTrue(fields["disk_usage_v1"])
            self.assertEqual(len(fields["caps"]), 16)

    def test_wire_age_is_bounded_and_legacy_samples_cannot_claim_freshness(self):
        for age in (True, -1, 90001, 1.5, float('nan'), 'now'):
            self.assertIsNone(protocol.read_ping(protocol.ping_msg(disk_usage=USAGE, disk_usage_age_ms=age)))
        self.assertIsNone(protocol.read_ping(protocol.ping_msg(disk_usage_age_ms=0)))
        legacy = protocol.read_ping(protocol.ping_msg(disk_usage=USAGE))
        self.assertEqual(legacy['disk_usage'], USAGE)
        remote = disk_usage.PeerUsage()
        remote.update(legacy['disk_usage'], age_ms=legacy.get('disk_usage_age_ms'))
        self.assertIsNone(remote.snapshot())

    def test_slow_collection_does_not_block_cached_reads_and_failures_expire(self):
        entered, release = threading.Event(), threading.Event()
        now = [1.0]
        def collect(path):
            entered.set()
            release.wait(2)
            return SimpleNamespace(**USAGE)
        sampler = disk_usage.Sampler(collect=collect, clock=lambda: now[0])
        self.addCleanup(release.set)
        self.addCleanup(sampler.stop)
        self.assertIsNone(sampler.snapshot())
        self.assertTrue(entered.wait(1))
        self.assertIsNone(sampler.snapshot())
        release.set()
        self.assertTrue(wait_for(lambda: sampler.snapshot() == USAGE))
        now[0] += disk_usage.MAX_AGE + 1
        self.assertIsNone(sampler.sample()[0])

    def test_readout_and_remote_freshness(self):
        self.assertEqual(disk_usage.describe(USAGE), "Home disk · 12.0 GB used · 88.0 GB free")
        self.assertEqual(disk_usage.describe(None), "Home disk usage unavailable")
        now = [1.0]
        remote = disk_usage.PeerUsage(clock=lambda: now[0])
        self.assertIsNone(remote.snapshot())
        remote.update(USAGE)
        self.assertEqual(remote.snapshot(), USAGE)
        now[0] += disk_usage.MAX_AGE + 1
        self.assertIsNone(remote.snapshot())

    def test_collection_failure_clears_a_previous_sample(self):
        called = threading.Event()
        def collect(path):
            called.set()
            raise OSError("volume unavailable")
        now = [0.0]
        sampler = disk_usage.Sampler(collect=collect, clock=lambda: now[0])
        self.addCleanup(sampler.stop)
        sampler.update(USAGE)
        now[0] += disk_usage.INTERVAL + 1
        sampler.snapshot()
        self.assertTrue(called.wait(1))
        self.assertTrue(wait_for(lambda: sampler.snapshot() is None))

    def test_active_input_cannot_starve_disk_refresh(self):
        now = 10.0
        link = Side(None).link(clock=lambda: now)
        link._disk_usage_enabled = True
        link._next_disk_usage_ping = now
        link._last_tx = now
        link._checked_at = now
        with patch.object(link, "_tick_ping") as ping:
            link._tick(now)
            ping.assert_called_once_with()

    @patch("core.disk_usage.local_sample", return_value=(USAGE, 0))
    def test_disk_telemetry_keeps_rtt_probes_working(self, _sample):
        machine = machine_with_peer(caps=list(CAPS) + ["ping_rtt"])
        self.addCleanup(machine.stop)
        side = Side(machine)
        identity = side.identity
        side.identity = lambda: identity(caps=list(CAPS) + ["ping_rtt"])
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: link.disk_usage == USAGE and link.response_time_ms is not None, 4))
        self.assertTrue(wait_for(lambda: machine.responder.disk_usage_of(B) == USAGE))

    @patch("core.disk_usage.local_sample", return_value=(USAGE, 0))
    def test_authenticated_one_way_link_exchanges_usage_without_rtt_capability(self, _sample):
        machine = machine_with_peer()
        self.addCleanup(machine.stop)
        side = Side(machine)
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: link.disk_usage == USAGE, 4))
        self.assertTrue(wait_for(lambda: machine.responder.disk_usage_of(B) == USAGE))
        self.assertEqual(link.last_sent_seq, 0)
        link.stop()
        self.assertIsNone(link.disk_usage)

    @patch("core.disk_usage.local_sample", return_value=(USAGE, 0))
    def test_legacy_and_phone_peers_do_not_receive_or_publish_disk_data(self, _sample):
        machine = Machine([entry(B, "Peer")]).start()
        self.addCleanup(machine.stop)
        for platform, opt_in in (("macos", False), ("ios", True)):
            peer = Initiator(machine)
            self.addCleanup(peer.close)
            hello = peer.hello(platform=platform)
            if opt_in:
                hello["data"]["disk_usage_v1"] = True
            welcome = peer.handshake(hello)
            self.assertNotIn("disk_usage_v1", welcome)
            peer.send(protocol.ping_msg(disk_usage=USAGE))
            self.assertIsNone(machine.responder.disk_usage_of(B))
            peer.close()


if __name__ == "__main__":
    unittest.main()
