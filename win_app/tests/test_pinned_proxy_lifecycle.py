"""XWayland helper transport ownership with inert process pipes."""
import subprocess
import unittest
from unittest.mock import Mock, patch

import pinned_portal_x11 as portal


class PinnedProxyLifecycleTests(unittest.TestCase):
    def proxy(self):
        support, policy = Mock(), Mock()
        process = Mock()
        process.stdin.fileno.return_value = 7
        process.stdout.fileno.return_value = 8
        process.poll.return_value = None
        proxy = portal.PinnedPortalProxy(policy, lambda: {}, Mock(), environ={}, on_support=support)
        proxy._process = process
        proxy.supported = True
        proxy._pending.extend(b"incomplete")
        self.addCleanup(proxy.close)
        return proxy, process, support

    def test_partial_command_write_revokes_support_and_closes_owned_process(self):
        proxy, process, support = self.proxy()
        with patch.object(portal.os, "write", return_value=1):
            proxy._send("configure", rect=[0, 0, 200, 80])
        self.assertTrue(proxy._failed)
        self.assertFalse(proxy.supported)
        self.assertEqual(proxy._pending, b"")
        self.assertIsNone(proxy._process)
        proxy.policy.invalidate.assert_called_once()
        process.stdin.close.assert_called_once()
        process.terminate.assert_called_once()
        process.stdout.close.assert_called_once()
        support.assert_called_once_with(False)

    def test_oversize_or_malformed_response_closes_transport_without_handling_message(self):
        for raw in (b"x" * (portal.MAX_MESSAGE + 1), b"invalid JSON\n"):
            proxy, process, _ = self.proxy()
            proxy._pending.clear()
            with self.subTest(size=len(raw)), \
                    patch.object(portal.select, "select", return_value=([process.stdout], [], [])), \
                    patch.object(portal.os, "read", return_value=raw), patch.object(proxy, "handle") as handle:
                proxy.poll()
            self.assertTrue(proxy._failed)
            self.assertEqual(proxy._pending, b"")
            handle.assert_not_called()
            process.stdout.close.assert_called_once()

    def test_unresponsive_helper_is_killed_and_handles_close_even_after_second_timeout(self):
        proxy, process, _ = self.proxy()
        process.wait.side_effect = [subprocess.TimeoutExpired("inert-helper", .25),
                                    subprocess.TimeoutExpired("inert-helper", .25)]
        proxy.close()
        proxy.close()
        self.assertTrue(proxy._closed)
        self.assertIsNone(proxy._process)
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        process.stdin.close.assert_called_once()
        process.stdout.close.assert_called_once()

    def test_stale_session_or_generation_cannot_approve_placement(self):
        proxy, _, support = self.proxy()
        proxy.generation = 3
        proxy._expected, proxy._screen = [0, 0, 200, 80], [0, 0, 1920, 1080]
        for session, generation in (("other-session", 3), (proxy.session, 2), (proxy.session, True)):
            proxy.handle({"op": "placed", "session": session, "generation": generation,
                          "ok": True, "rect": proxy._expected, "screen": proxy._screen})
        support.assert_not_called()
        proxy.handle({"op": "placed", "session": proxy.session, "generation": 3,
                      "ok": False, "rect": proxy._expected, "screen": proxy._screen})
        self.assertFalse(proxy.supported)
        support.assert_called_once_with(False)
