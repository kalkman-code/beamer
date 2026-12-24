"""Portable connection advice and asymmetric links, without native input or user settings."""

import socket
import unittest
from unittest import mock

from core import portable_runtime, protocol
from core.tests import made_up_time
from core.tests.app_methods import load_methods
from core.tests.responder_harness import B, HERE, Machine, entry, wait_for
from core.tests.test_link import Side


@made_up_time.each_test
class PortableConnectionAdviceTests(unittest.TestCase):
    def test_portable_connection_explains_it_ask_and_separate_input_directions(self):
        app_type = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                                ("_check_firewall",), {
                                    "portable_runtime": portable_runtime,
                                    "tr": lambda value: value,
                                })
        app = app_type()
        app.firewall_note = mock.Mock()
        app.firewall_button = mock.Mock()
        app._run_firewall = mock.Mock(side_effect=AssertionError("Host firewall query attempted"))
        with mock.patch.object(portable_runtime, "enabled", return_value=True):
            app._check_firewall()
        advice = app.firewall_note.setText.call_args.args[0]
        self.assertIn("leaves Windows Firewall unchanged", advice)
        self.assertIn("Ask IT", advice)
        self.assertIn("this copy of Beamer.exe", advice)
        self.assertIn("TCP and UDP", advice)
        self.assertIn("outgoing connections", advice)
        self.assertIn("incoming TCP connections", advice)
        app._run_firewall.assert_not_called()
        app.firewall_button.hide.assert_called_once_with()


@made_up_time.each_test
class AsymmetricConnectionTests(unittest.TestCase):
    def machine(self, peers, own):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        machine = Machine(peers, own=own, listener=listener)
        self.addCleanup(machine.stop)
        machine.start()
        self.assertEqual(machine.responder._listener.getsockname()[0], "127.0.0.1")
        return machine

    def test_outgoing_control_survives_blocked_opposite_connection_without_reverse_input(self):
        # Both endpoints are real protocol responders; only the incoming-connect failure and
        # native desktop edges are synthetic. Never install a host firewall rule for this test.
        first = self.machine([entry(B, "Synthetic second")], own=HERE)
        second = self.machine([entry(HERE, "Synthetic first", token=first.settings.data["peers"][0]["token"])],
                              own=B)
        outgoing = Side(second, peer=B, own=HERE)
        outgoing.identity = lambda: {"id": HERE, "name": "Synthetic first", "platform": "windows",
                                     "app": "1.6.0", "caps": [], "port": first.port}
        incoming = Side(first, peer=HERE, own=B)
        incoming.identity = lambda: {"id": B, "name": "Synthetic second", "platform": "windows",
                                     "app": "1.6.0", "caps": [], "port": second.port}

        def blocked(*args, **kwargs):
            raise socket.timeout("Synthetic incoming connection blocked")

        forward = outgoing.link()
        reverse = incoming.link(socket_factory=blocked)
        self.addCleanup(forward.stop)
        self.addCleanup(reverse.stop)
        reverse.start()
        forward.start()
        self.assertTrue(wait_for(lambda: forward.live() and bool(incoming.states)))
        self.assertFalse(reverse.live())
        self.assertIn("did not answer in time", incoming.last_text())
        self.assertEqual(first.responder.links(), set())
        self.assertEqual(second.responder.links(), {HERE})

        self.assertTrue(forward.post(protocol.focus_v6(1, B, "left", .5, resistance_px=120, reach=[])))
        self.assertTrue(wait_for(lambda: any(msg["type"] == protocol.MSG_ACCEPT for msg in outgoing.messages)))
        self.assertTrue(forward.send_input(protocol.mousemove_msg(3, 4)))
        self.assertTrue(wait_for(lambda: ("move", 3, 4) in second.injected()))
        self.assertFalse(any(call[0] == "move" for call in first.injected()))


if __name__ == "__main__":
    unittest.main()
