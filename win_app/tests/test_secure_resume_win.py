"""A PC driving a locked Windows PC keeps the input there through its desktop switches: a link the
Windows PC closed resumes, a closed secure-desktop link is redialled at once, and a further failure
brings the input home (GitHub #65)."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sender
from core import owner, protocol
from core.tests.app_methods import load_methods

PAIRING = protocol.id_text(bytes(range(101, 133)))
PEER = bytes(range(1, 17))


class FakeLink:
    peer_name = ""

    def __init__(self, key, book, identity, **callbacks):
        self.token = key
        self.platform = "windows"
        self.kind = "connected"
        self._secure_endpoint = False
        self.refreshed = 0
        self.peer_id = protocol.id_text(PEER)

    def start(self):
        pass

    def stop(self, wait=True):
        pass

    def entry(self):
        return {"platform": self.platform}

    def refresh(self):
        self.refreshed += 1


class LinkSetResumeTests(unittest.TestCase):
    def setUp(self):
        self.told = []
        self.failed = []
        self.sender = SimpleNamespace(
            _book=SimpleNamespace(peers=lambda: []), _identity=None, _hardware=None, _peers={},
            beam_endpoint=None, announce=lambda who: [], on_status=lambda *args: None,
            on_link=lambda who, up, accepts=False, **kw: self.told.append((who, up, kw.get("resume", False))),
            resume_failed=lambda who: self.failed.append(who),
        )
        self.links = sender.LinkSet(self.sender, is_local=lambda host: False, link_class=FakeLink)
        self.links.sync([{"token": PAIRING, "host": "192.0.2.10"}])
        self.link = self.links._links[PAIRING]

    def down(self, kind):
        self.link.kind = kind
        self.links._state(self.link, False, f"Office PC: {kind}")

    def test_a_windows_pc_closing_the_link_resumes_and_a_secure_close_redials_now(self):
        for secure in (False, True):
            with self.subTest(secure=secure):
                self.told.clear()
                self.links._up(self.link, {"id": PEER, "accepts": True})
                self.link._secure_endpoint = secure
                self.down("closed")
                self.assertEqual(self.told[-1], (PEER, False, True))
                # The ordinary listener's close falls back to the secure port by itself.
                self.assertEqual(self.link.refreshed, 1 if secure else 0)
        self.assertEqual(self.failed, [])

    def test_other_ends_and_other_platforms_do_not_resume(self):
        for platform, kind in (("windows", "stopped"), ("macos", "closed"), ("linux", "closed")):
            with self.subTest(platform=platform, kind=kind):
                self.links._up(self.link, {"id": PEER, "accepts": True})
                self.link.platform = platform
                self.link._secure_endpoint = True
                self.down(kind)
                self.assertEqual(self.told[-1], (PEER, False, False))
        self.assertEqual(self.link.refreshed, 0)

    def test_a_further_close_while_waiting_dials_again_shortly(self):
        self.sender.resuming = lambda who: who == PEER
        self.links._up(self.link, {"id": PEER, "accepts": True})
        self.down("closed")
        timers = []

        class Now:
            def __init__(self, seconds, call):
                timers.append(seconds)
                self.call = call
                self.daemon = False

            def start(self):
                self.call()

        with mock.patch.object(sender.threading, "Timer", Now):
            self.down("closed")
        self.assertEqual(timers, [owner.RESUME_REDIAL])
        self.assertEqual(self.link.refreshed, 1)
        self.assertEqual(self.failed, [])

    def test_a_further_failure_tells_the_owner_nothing_came_back(self):
        self.links._up(self.link, {"id": PEER, "accepts": True})
        self.down("closed")
        self.down("refused")
        self.assertEqual(self.failed, [])  # nothing is waited on: a dial failure is no news
        self.sender.resuming = lambda who: who == PEER
        self.down("refused")
        self.assertEqual(self.failed, [PEER])

    def test_a_closed_windows_link_is_ending_until_it_reports(self):
        self.links._up(self.link, {"id": PEER, "accepts": True})
        self.link.peer_platform = "windows"
        self.link.live = lambda: False
        self.assertTrue(self.links.ending(PEER))
        self.link.peer_platform = "macos"
        self.assertFalse(self.links.ending(PEER))
        self.link.peer_platform = "windows"
        self.down("closed")
        self.assertFalse(self.links.ending(PEER))


class ClosingLinkRaceTests(unittest.TestCase):
    """Between a link closing and its own report, input and failed sends must not send the input
    home as a lost link: the report decides whether it is a desktop switch."""

    def sender(self, ending):
        cls = load_methods("win_app/sender.py", "LinkSender", ["_live", "_ending", "_send_failed"], {})
        instance = cls()
        instance._owner = owner.Owner(b"A" * 16, lambda: 1000.0)
        instance._owner.link_up(PEER, True)
        instance._owner.go(PEER)
        instance._owner.accept(PEER, {"route": instance._owner.route})
        instance.closed = []
        instance.links = SimpleNamespace(live=lambda peer: False, ending=lambda peer: ending,
                                         close=lambda peer: instance.closed.append(peer))
        instance._forget_held = lambda peer: None
        instance._feed = lambda call: call(instance._owner)
        return instance

    def test_a_closing_windows_link_leaves_the_decision_to_its_report(self):
        instance = self.sender(ending=True)
        self.assertTrue(instance._live())
        instance._send_failed(PEER)
        self.assertEqual((instance.closed, instance._owner.on), ([], PEER))

    def test_any_other_failed_send_still_brings_the_input_home(self):
        instance = self.sender(ending=False)
        self.assertFalse(instance._live())
        instance._send_failed(PEER)
        self.assertEqual((instance.closed, instance._owner.on), ([PEER], None))


class LiveWhileResumingTests(unittest.TestCase):
    def test_input_is_still_taken_while_the_owner_waits_for_the_link(self):
        cls = load_methods("win_app/sender.py", "LinkSender", ["_live", "_ending"], {})
        instance = cls()
        clock = lambda: 1000.0
        instance._owner = owner.Owner(b"A" * 16, clock)
        instance.links = SimpleNamespace(live=lambda peer: False)
        self.assertTrue(instance._live())
        instance._owner.link_up(PEER, True)
        instance._owner.go(PEER)
        instance._owner.accept(PEER, {"route": instance._owner.route})
        instance._owner.link_down(PEER, resume=True)
        self.assertTrue(instance._live())
        instance._owner.resume_failed(PEER)
        self.assertTrue(instance._live())  # home again
        instance._owner.link_up(PEER, True)
        instance._owner.go(PEER)
        self.assertFalse(instance._live())


if __name__ == "__main__":
    unittest.main()
