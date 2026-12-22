"""Windows 10 / Windows 11 asymmetric crossing diagnostics, LinkSet wake-up, and loopback repro."""

import logging
import os
import socket
import sys
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
_WIN_TESTS = os.path.dirname(os.path.abspath(__file__))
if _WIN_TESTS not in sys.path:
    sys.path.insert(0, _WIN_TESTS)
_WIN_APP = os.path.dirname(_WIN_TESTS)
if _WIN_APP not in sys.path:
    sys.path.insert(0, _WIN_APP)

from core import link as link_module
from core import owner as owner_module
from core import protocol, receiver
from core.tests import responder_harness as harness
from core.tests.responder_harness import B, HERE, Machine, entry, wait_for
from links_rig import Rig, edge_zone, make_config
import sender


class FakeTrackedLink:
    """Minimal OutboundLink double to verify LinkSet.sync target-change wake-ups."""

    def __init__(self, book, token, identity, *, state, up, message, **kwargs):
        self.token = token
        self.peer_id = ""
        self.status = ""
        self.kind = "timeout"
        self._live = False
        self.started = 0
        self.stopped = 0
        self.refreshed = 0
        self._state = state
        self._up = up
        self._message = message

    def start(self):
        self.started += 1

    def stop(self, wait=True):
        self.stopped += 1

    def live(self):
        return self._live

    def refresh(self):
        self.refreshed += 1


class LinkSetWakeupTests(unittest.TestCase):
    def test_sync_refreshes_non_live_link_when_target_changes_and_skips_live_or_unchanged(self):
        rig = Rig(up=())
        link_set = sender.LinkSet(rig.sender, is_local=lambda _host: False, link_class=FakeTrackedLink)
        peer_entry = entry(B, "Win11", host="192.0.2.10", port=24820, send=True, host_pinned=False)
        link_set.sync([peer_entry])
        link_set.start()
        tracked = link_set._links[peer_entry["token"]]
        self.assertEqual(tracked.started, 1)
        self.assertEqual(tracked.refreshed, 0)

        # Identical sync must not wake the link unnecessarily.
        link_set.sync([dict(peer_entry)])
        self.assertEqual(tracked.refreshed, 0)

        # Updating host/port (e.g. learned from inbound connection) wakes a non-live link immediately.
        updated = dict(peer_entry, host="192.0.2.11", port=24821)
        link_set.sync([updated])
        self.assertEqual(tracked.refreshed, 1)

        # Clearing dormant or toggling send on a non-live link also wakes it immediately.
        dormant_entry = dict(updated, dormant=True)
        link_set.sync([dormant_entry])
        self.assertEqual(tracked.refreshed, 2)
        link_set.sync([dict(updated, dormant=False)])
        self.assertEqual(tracked.refreshed, 3)

        # A live link is not woken when its entry metadata changes.
        tracked._live = True
        link_set.sync([dict(updated, port=24822)])
        self.assertEqual(tracked.refreshed, 3)


class BlockedEdgeDiagnosticsTests(unittest.TestCase):
    def test_offline_edge_push_logs_reason_and_link_kind_even_without_alert_callback(self):
        rig = Rig(up=())
        rig.sender.on_alert = None
        rig.links.kind = lambda _key: "timeout"

        with self.assertLogs("sender", level="INFO") as logs:
            rig.push(4)

        messages = [record.getMessage() for record in logs.records if record.levelno == logging.INFO]
        self.assertIn("crossing start method=edge edge=left", messages)
        self.assertIn("crossing result=refused reason=offline link=timeout", messages)
        joined = "\n".join(messages)
        for secret in ("Mac", protocol.id_text(B), protocol.id_text(HERE)):
            self.assertNotIn(secret, joined)

    def test_receive_disabled_edge_push_logs_reason_receive(self):
        rig = Rig(up=())
        rig.bring_up(B, accepts=False)

        with self.assertLogs("sender", level="INFO") as logs:
            rig.push(4)

        messages = [record.getMessage() for record in logs.records if record.levelno == logging.INFO]
        self.assertIn("crossing start method=edge edge=left", messages)
        self.assertIn("crossing result=refused reason=receive", messages)

    def test_explain_edge_tolerates_missing_peer_entry_without_raising(self):
        rig = Rig(up=())
        rig.sender._peers.clear()
        with self.assertLogs("sender", level="INFO") as logs:
            rig.push(4)
        messages = [record.getMessage() for record in logs.records if record.levelno == logging.INFO]
        self.assertIn("crossing start method=edge edge=left", messages)
        self.assertIn("crossing result=refused reason=disabled", messages)

    def test_shortcut_unreachable_logs_link_kind_when_link_is_down(self):
        rig = Rig(up=())
        rig.links.kind = lambda _key: "refused"
        with self.assertLogs("sender", level="INFO") as logs:
            rig.sender._unreachable(owner_module.Unreachable(B, "unreachable"))
        messages = [record.getMessage() for record in logs.records if record.levelno == logging.INFO]
        self.assertIn("crossing result=refused reason=unreachable link=refused", messages)


class LoopbackAsymmetricCrossingTests(unittest.TestCase):
    """End-to-end loopback Win10 <-> Win11 pairs using real LinkResponder, LinkSender, and OutboundLink."""

    def _start_machine(self, peers, zones, own, name, *, away=False):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        machine = Machine(peers, zones=zones, own=own, name=name, away=away, listener=listener)
        self.addCleanup(machine.stop)
        machine.start()
        return machine

    def _make_sender(self, machine, own, name, *, link_class=None):
        def make_links(owner_sender, is_local=sender.is_this_machine):
            return sender.LinkSet(owner_sender, is_local=lambda _h: False, link_class=link_class)

        desktop = harness.FakeDesktop(cursor=(0, 500))
        alerts = []
        link_sender = sender.LinkSender(
            machine.book,
            lambda: {
                "id": own,
                "name": name,
                "platform": "windows",
                "app": "1.6.4",
                "caps": list(harness.CAPS),
                "port": machine.port,
            },
            zones=lambda: machine.settings.data["zones"],
            desktop=desktop,
            clipboard=harness.FakeClipboard("clip"),
            links=make_links,
            is_local=lambda _h: False,
        )
        link_sender.on_alert = lambda title, message: alerts.append(message)
        link_sender.driven = lambda: machine.responder.driven
        link_sender.send_peer_home = lambda: machine.responder.return_home()
        link_sender.start(make_config(machine_id=protocol.id_text(own), name=name))
        self.addCleanup(link_sender.stop)
        return link_sender, desktop, alerts

    def test_win11_crosses_into_win10_while_win10_to_win11_is_blocked_by_winsock_timeout(self):
        token = harness.TOKENS[B]
        win10_entry_for_win11 = entry(HERE, "Win11-Synthetic", token=token, host="127.0.0.1", port=24820,
                                      side="left", host_pinned=True)
        win11_entry_for_win10 = entry(B, "Win10-Synthetic", token=token, host="127.0.0.1", port=24820,
                                      side="left", host_pinned=True)
        win10 = self._start_machine([win10_entry_for_win11], [edge_zone(HERE)], own=B, name="Win10-Synthetic")
        win11 = self._start_machine([win11_entry_for_win10], [edge_zone(B)], own=HERE, name="Win11-Synthetic")

        # Point each peer's entry at the other's real loopback port.
        win11.settings.data["peers"][0]["port"] = win10.port
        win10.settings.data["peers"][0]["port"] = win11.port

        class BlockedWinsockLink(link_module.OutboundLink):
            def __init__(self, *args, **kwargs):
                def timeout_socket(*_a, **_kw):
                    exc = OSError("synthetic firewall drop")
                    exc.winerror = 10060
                    raise exc
                kwargs["socket_factory"] = timeout_socket
                kwargs["reconnect_seconds"] = 0.05
                super().__init__(*args, **kwargs)

        with self.assertLogs(level="INFO") as logs:
            win11_sender, _win11_desktop, _ = self._make_sender(win11, HERE, "Win11-Synthetic")
            win10_sender, _win10_desktop, win10_alerts = self._make_sender(
                win10, B, "Win10-Synthetic", link_class=BlockedWinsockLink
            )

            # Win11 connects to Win10; Win10 cannot connect to Win11.
            self.assertTrue(wait_for(lambda: win11_sender.links.up(B), timeout=4.0))
            self.assertTrue(wait_for(lambda: win10_sender.links.kind(token) == "timeout", timeout=4.0))
            self.assertFalse(win10_sender.links.up(HERE))

            # Win11 pushes across its edge into Win10 and injects movement.
            for _ in range(4):
                win11_sender.on_motion(-20, 0)
            self.assertTrue(wait_for(lambda: win11_sender.redirecting and win10.responder.driven, timeout=3.0))
            win11_sender.on_motion(5, 3)
            self.assertTrue(wait_for(lambda: ("move", 5, 3) in win10.injected(), timeout=3.0))

            # Return Win11 home so Win10 tries to cross back.
            win11_sender.set_redirecting(False)
            self.assertTrue(wait_for(lambda: not win11_sender.redirecting and not win10.responder.driven, timeout=3.0))

            # Win10 pushes against its edge toward Win11: blocked with clear offline/timeout diagnosis.
            for _ in range(4):
                win10_sender.on_motion(-20, 0)
            self.assertFalse(win10_sender.redirecting)
            self.assertTrue(win10_alerts)

        info_lines = [record.getMessage() for record in logs.records if record.levelno == logging.INFO]
        self.assertIn("outbound link state=up accepts=true", info_lines)
        self.assertIn("inbound link state=up allow_drive=true", info_lines)
        self.assertIn("crossing focus result=accepted edge=right", info_lines)
        self.assertIn("outbound link state=down kind=timeout", info_lines)
        self.assertIn("crossing start method=edge edge=left", info_lines)
        self.assertIn("crossing result=refused reason=offline link=timeout", info_lines)

    def test_inbound_link_teaches_reachable_port_and_sync_wakes_sleeping_outbound_link(self):
        token = harness.TOKENS[B]
        # Reserve an unused port so Win10's initial outbound dial fails immediately, then sleeps on a long backoff.
        unused = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        unused.bind(("127.0.0.1", 0))
        stale_port = unused.getsockname()[1]
        unused.close()

        win10_entry = entry(HERE, "Win11-Synthetic", token=token, host="127.0.0.1", port=stale_port,
                            side="left", host_pinned=False)
        win11_entry = entry(B, "Win10-Synthetic", token=token, host="127.0.0.1", port=24820,
                            side="left", host_pinned=False)
        win10 = self._start_machine([win10_entry], [edge_zone(HERE)], own=B, name="Win10-Synthetic")
        win11 = self._start_machine([win11_entry], [edge_zone(B)], own=HERE, name="Win11-Synthetic")
        win11.settings.data["peers"][0]["port"] = win10.port

        class SlowBackoffLink(link_module.OutboundLink):
            def __init__(self, *args, **kwargs):
                def fast_refuse_on_stale(address, timeout=None):
                    if address[1] == stale_port:
                        exc = OSError("synthetic stale port refused")
                        exc.winerror = 10061
                        raise exc
                    return socket.create_connection(address, timeout=timeout)
                kwargs["socket_factory"] = fast_refuse_on_stale
                kwargs["reconnect_seconds"] = 30.0
                super().__init__(*args, **kwargs)

        win10_sender, _win10_desktop, _ = self._make_sender(
            win10, B, "Win10-Synthetic", link_class=SlowBackoffLink
        )
        # Wait until Win10 fails on the stale port and goes into the 30 s backoff sleep.
        self.assertTrue(wait_for(lambda: win10_sender.links.kind(token) == "refused", timeout=3.0))
        self.assertFalse(win10_sender.links.up(HERE))

        # Now Win11 connects inbound to Win10; PeerBook.admit learns Win11's real port.
        # Refreshing Win10's sender (as the app does on link_callback) wakes the sleeping OutboundLink.
        start = time.monotonic()
        win11_sender, _win11_desktop, _ = self._make_sender(win11, HERE, "Win11-Synthetic")
        self.assertTrue(wait_for(lambda: win11_sender.links.up(B), timeout=3.0))
        self.assertTrue(wait_for(lambda: win10.settings.data["peers"][0]["port"] == win11.port, timeout=3.0))

        win10_sender.refresh()
        self.assertTrue(wait_for(lambda: win10_sender.links.up(HERE), timeout=3.0))
        self.assertLess(time.monotonic() - start, 5.0)

        # Win10 can now cross into Win11!
        for _ in range(4):
            win10_sender.on_motion(-20, 0)
        self.assertTrue(wait_for(lambda: win10_sender.redirecting and win11.responder.driven, timeout=3.0))

    def test_win11_receive_disabled_blocks_win10_while_win11_still_crosses_into_win10(self):
        token = harness.TOKENS[B]
        win10_entry = entry(HERE, "Win11-Synthetic", token=token, host="127.0.0.1", port=24820,
                            side="left", host_pinned=True, allow_drive=True)
        win11_entry = entry(B, "Win10-Synthetic", token=token, host="127.0.0.1", port=24820,
                            side="left", host_pinned=True, allow_drive=False)
        win10 = self._start_machine([win10_entry], [edge_zone(HERE)], own=B, name="Win10-Synthetic")
        win11 = self._start_machine([win11_entry], [edge_zone(B)], own=HERE, name="Win11-Synthetic")
        win11.settings.data["peers"][0]["port"] = win10.port
        win10.settings.data["peers"][0]["port"] = win11.port

        with self.assertLogs(level="INFO") as logs:
            win11_sender, _, _ = self._make_sender(win11, HERE, "Win11-Synthetic")
            win10_sender, _, win10_alerts = self._make_sender(win10, B, "Win10-Synthetic")

            self.assertTrue(wait_for(lambda: win11_sender.links.up(B) and win10_sender.links.up(HERE), timeout=4.0))

            # Win11 crosses into Win10 cleanly.
            for _ in range(4):
                win11_sender.on_motion(-20, 0)
            self.assertTrue(wait_for(lambda: win11_sender.redirecting and win10.responder.driven, timeout=3.0))
            win11_sender.set_redirecting(False)
            self.assertTrue(wait_for(lambda: not win11_sender.redirecting and not win10.responder.driven, timeout=3.0))

            # Win10 pushes across its edge toward Win11: link is up, but Win11 refuses input.
            for _ in range(4):
                win10_sender.on_motion(-20, 0)
            self.assertFalse(win10_sender.redirecting)
            self.assertTrue(win10_alerts)

        info_lines = [record.getMessage() for record in logs.records if record.levelno == logging.INFO]
        self.assertIn("inbound link state=up allow_drive=false", info_lines)
        self.assertIn("outbound link state=up accepts=false", info_lines)
        self.assertIn("crossing start method=edge edge=left", info_lines)
        self.assertIn("crossing result=refused reason=receive", info_lines)


if __name__ == "__main__":
    unittest.main()
