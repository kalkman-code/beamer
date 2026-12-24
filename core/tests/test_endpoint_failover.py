"""Authenticated endpoint failover with encrypted handshakes and no network sockets."""

import errno
import unittest
from unittest import mock

from core import feature_flags, protocol
from core.link import LinkEnded
from core.tests.responder_harness import C, HERE
from core.tests.test_link import Side


class WelcomeSocket:
    def __init__(self, token, peer, platform="macos", corrupt=False):
        self.session = protocol.LinkSession(token, protocol.ROLE_RESPONDER)
        self.peer = peer
        self.platform = platform
        self.corrupt = corrupt
        self.buffer = bytearray()
        self.timeout = None

    def sendall(self, data):
        if self.session.peer_prefix is None:
            self.session.accept_preamble(data)
            self.buffer.extend(self.session.preamble())
        else:
            protocol.read_hello(self.session.open(data[4:]))
            frame = bytearray(self.session.seal(protocol.welcome_v6(
                self.peer, "Far", self.platform, "1.6.0", [], True)))
            if self.corrupt:
                frame[-1] ^= 1
            self.buffer.extend(frame)

    def recv(self, size):
        chunk = bytes(self.buffer[:size])
        del self.buffer[:size]
        return chunk

    def settimeout(self, timeout):
        self.timeout = timeout

    def gettimeout(self):
        return self.timeout

    def setsockopt(self, *_args):
        pass

    def getsockopt(self, *_args):
        return 524288

    def shutdown(self, *_args):
        pass

    def close(self):
        pass


class EndpointFailoverTests(unittest.TestCase):
    def setUp(self):
        self.flag = mock.patch.object(feature_flags, "MULTI_INTERFACE_FAILOVER_ENABLED", True, create=True)
        self.flag.start()
        self.addCleanup(self.flag.stop)
        self.now = 100.0
        self.side = Side(host_pinned=False)
        self.side.peer()["host"] = "192.0.2.1"
        self.routes = {}
        self.attempts = []
        self.served = []
        self.link = self.side.link(socket_factory=self.dial, clock=lambda: self.now)
        self.link._serve = self.serve
        self.addCleanup(self.link.stop)

    def dial(self, target, timeout):
        self.attempts.append(target)
        route = self.routes.get(target)
        if route is None:
            raise ConnectionRefusedError(errno.ECONNREFUSED, "synthetic refusal")
        return WelcomeSocket(self.link.token, **route)

    def serve(self, sock, fields):
        self.served.append((self.link._dialled_to, self.link._dialled_port))
        self.link._report(True, "connected", "connected")
        sock.close()

    def connect(self, host=None, *, direct=False):
        current = self.side.peer()
        host = current["host"] if host is None else host
        self.link._connect_endpoints(current, host, current["port"], direct)

    def learn(self, host, *, port=24820, platform="macos"):
        self.routes[(host, port)] = {"peer": HERE, "platform": platform}
        if port == 24820:
            self.connect(host, direct=True)
        else:
            self.connect(host)
        self.now += 1

    def test_saved_address_failure_reuses_authenticated_address_without_discovery(self):
        self.learn("192.0.2.1")
        self.learn("192.0.2.2")
        self.routes.pop(("192.0.2.2", 24820))
        self.attempts.clear()
        self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820), ("192.0.2.1", 24820)])
        self.assertEqual(self.served[-1], ("192.0.2.1", 24820))
        self.assertEqual(self.side.peer()["host"], "192.0.2.1")

    def test_disabled_flag_never_uses_previously_learned_address(self):
        self.learn("192.0.2.1")
        self.side.peer()["host"] = "192.0.2.2"
        feature_flags.MULTI_INTERFACE_FAILOVER_ENABLED = False
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_pinning_discards_alternates_even_after_it_is_turned_off(self):
        self.learn("192.0.2.1")
        self.side.peer().update(host="192.0.2.2", host_pinned=True)
        with self.assertRaises(LinkEnded):
            self.connect()
        self.side.peer()["host_pinned"] = False
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_changed_pair_identity_cannot_reuse_old_address(self):
        self.learn("192.0.2.1")
        self.side.peer().update(host="192.0.2.2", id=protocol.id_text(C))
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_stop_discards_addresses_before_a_restart(self):
        self.learn("192.0.2.1")
        self.link.stop()
        self.link._stop.clear()
        self.side.peer()["host"] = "192.0.2.2"
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_old_topology_expires_after_fifteen_minutes(self):
        self.learn("192.0.2.1")
        self.now += 901
        self.side.peer()["host"] = "192.0.2.2"
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_only_four_recent_authenticated_endpoints_are_retained(self):
        for host in ("192.0.2.1", "192.0.2.2", "192.0.2.3", "192.0.2.4", "192.0.2.5"):
            self.learn(host)
        self.routes.clear()
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.5", 24820), ("192.0.2.4", 24820),
                                        ("192.0.2.3", 24820), ("192.0.2.2", 24820)])

    def test_tampered_or_wrong_identity_welcome_never_teaches_an_address(self):
        for response in ({"peer": HERE, "corrupt": True}, {"peer": C}):
            with self.subTest(response=response):
                self.routes[("192.0.2.1", 24820)] = response
                self.side.peer()["host"] = "192.0.2.1"
                with self.assertRaises(LinkEnded):
                    self.connect()
                self.side.peer()["host"] = "192.0.2.2"
                self.attempts.clear()
                with self.assertRaises(LinkEnded):
                    self.connect()
                self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_current_address_identity_failure_does_not_fall_back(self):
        self.learn("192.0.2.1")
        self.side.peer()["host"] = "192.0.2.2"
        self.routes[("192.0.2.2", 24820)] = {"peer": C}
        self.attempts.clear()
        with self.assertRaises(LinkEnded) as raised:
            self.connect()
        self.assertEqual(raised.exception.kind, "different")
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_stale_cached_occupant_cannot_poison_the_pairing_or_hide_another_route(self):
        self.learn("192.0.2.1")
        self.learn("192.0.2.2")
        self.side.peer()["host"] = "192.0.2.3"
        self.routes[("192.0.2.2", 24820)] = {"peer": C}
        self.attempts.clear()
        self.connect()
        self.assertEqual(self.attempts, [("192.0.2.3", 24820), ("192.0.2.2", 24820),
                                        ("192.0.2.1", 24820)])
        self.assertEqual(self.side.peer()["id"], protocol.id_text(HERE))
        self.assertFalse(self.side.peer().get("dormant", False))

    def test_secure_endpoint_is_never_cached_or_retargeted(self):
        self.link.uses_secure_service = True
        self.side.peer()["platform"] = "windows"
        self.learn("192.0.2.1", port=24822, platform="windows")
        self.learn("192.0.2.2", platform="windows")
        self.routes.pop(("192.0.2.2", 24820))
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820), ("192.0.2.2", 24822)])

    def test_failed_discovery_address_does_not_launch_other_cached_attempts(self):
        self.learn("192.0.2.1")
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect("192.0.2.2", direct=True)
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_legacy_pin_provenance_never_uses_cached_addresses(self):
        self.learn("192.0.2.1")
        self.side.peer()["host"] = "192.0.2.2"
        self.side.peer().pop("host_pinned")
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_cached_windows_addresses_never_launch_secure_fallbacks(self):
        self.link.uses_secure_service = True
        self.side.peer()["platform"] = "windows"
        self.learn("192.0.2.1", platform="windows")
        self.learn("192.0.2.2", platform="windows")
        self.side.peer()["host"] = "192.0.2.3"
        self.routes.pop(("192.0.2.2", 24820))
        self.attempts.clear()
        self.connect()
        self.assertEqual(self.attempts, [("192.0.2.3", 24820), ("192.0.2.3", 24822),
                                        ("192.0.2.2", 24820), ("192.0.2.1", 24820)])

    def test_tunnel_authentication_does_not_teach_a_direct_endpoint(self):
        original = self.link._factory

        def blocked(target, timeout):
            if target[0] == "192.0.2.1":
                self.attempts.append(target)
                raise OSError(errno.EHOSTUNREACH, "synthetic blocked LAN")
            return original(target, timeout)

        self.link._factory = blocked
        self.link._tunnel = lambda: WelcomeSocket(self.link.token, HERE)
        self.connect()
        self.link._tunnel = None
        self.learn("192.0.2.2")
        self.routes.clear()
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])

    def test_removing_pairing_during_failed_primary_attempt_prevents_alternates(self):
        self.learn("192.0.2.1")
        self.side.peer()["host"] = "192.0.2.2"
        original = self.link._factory

        def removed(target, timeout):
            self.side.settings.data["peers"].clear()
            return original(target, timeout)

        self.link._factory = removed
        self.attempts.clear()
        with self.assertRaises(LinkEnded):
            self.connect()
        self.assertEqual(self.attempts, [("192.0.2.2", 24820)])


if __name__ == "__main__":
    unittest.main()
