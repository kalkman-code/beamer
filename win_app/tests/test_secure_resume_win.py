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

    def test_link_set_keeps_ending_true_while_reporting_a_resumable_down(self):
        observed = []

        def on_link(who, up, accepts=False, **kw):
            self.told.append((who, up, kw.get("resume", False)))
            if not up:
                observed.append(self.links.ending(who))

        self.sender.on_link = on_link
        self.links._up(self.link, {"id": PEER, "accepts": True})
        self.link.live = lambda: False
        self.down("closed")
        self.assertEqual(observed, [True])
        self.assertFalse(self.links.ending(PEER))

    def test_secure_reports_whether_active_link_is_on_secure_endpoint(self):
        self.assertFalse(self.links.secure(PEER))
        self.links._up(self.link, {"id": PEER, "accepts": True})
        self.assertFalse(self.links.secure(PEER))
        self.link._secure_endpoint = True
        self.assertTrue(self.links.secure(PEER))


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

    def test_a_failed_send_while_resuming_does_not_drop_the_pointer_home(self):
        instance = self.sender(ending=False)
        instance._owner.link_down(PEER, resume=True)
        self.assertEqual(instance._owner.resuming, PEER)
        self.assertTrue(instance._live())
        instance._send_failed(PEER)
        self.assertEqual((instance.closed, instance._owner.on, instance._owner.resuming), ([], PEER, PEER))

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

    def test_forget_held_discards_stale_outbound_messages_for_peer_only(self):
        import queue
        import threading
        cls = load_methods("win_app/sender.py", "LinkSender", ["_forget_held"],
                           {"collections": __import__("collections"), "owner_module": owner})
        instance = cls()
        other = bytes(range(17, 33))
        instance._outbound = queue.Queue()
        instance._outbound.put(owner.Send(PEER, protocol.mousemove_msg(3, 4)))
        instance._outbound.put(owner.SendClipboard(PEER))
        instance._outbound.put(owner.Send(other, protocol.mousemove_msg(1, 2)))
        instance._keyboard_sync = SimpleNamespace(forget=lambda peer: None)
        instance._clip_lock = threading.Lock()
        instance._clip_wait = {PEER: []}
        instance._clipboard_channel = SimpleNamespace(forget=lambda peer: None)
        instance._sent_names = {(PEER, "a"): "a", (other, "b"): "b"}
        instance._forget_held(PEER)
        self.assertEqual(instance._outbound.qsize(), 1)
        self.assertEqual(instance._outbound.unfinished_tasks, 1)
        kept = instance._outbound.get_nowait()
        self.assertEqual(kept.peer, other)
        instance._outbound.task_done()
        self.assertEqual(instance._outbound.unfinished_tasks, 0)
        self.assertEqual(instance._sent_names, {(other, "b"): "b"})


class WinToWinSecureProofTests(unittest.TestCase):

    def service_and_link(self, payload):
        from functools import partial
        from core.secure_grants import Grant, Pair, ServiceGrantPolicy, approve
        from core.secure_link import ServiceKeyLink
        from core.tests.test_secure_enrolment import MemoryStore

        driver = protocol.id_text(self.DRIVER_ID)
        self.grant = Grant.issue(Pair.at_pc(self.target_settings, driver))
        self.keys = MemoryStore()
        self.keys.save(self.grant)
        approved = approve(None, self.target_settings, payload["source_settings"], payload["name"], self.grant)
        policy = ServiceGrantPolicy(approved, lambda: self.target_settings, app_version="test")
        return policy, partial(ServiceKeyLink, service_keys=self.keys)

    def setUp(self):
        import errno
        import socket
        import threading
        from core import link as link_module, receiver, secure_desktop
        from core.tests.responder_harness import (
            B as DRIVER_ID, C as UNAPPROVED_ID, HERE as TARGET_ID, TOKENS,
            FakeClipboard, FakeDesktop, FakeInjector, Initiator, entry, silent_close, wait_for,
        )

        self.errno = errno
        self.socket = socket
        self.threading = threading
        self.link_module = link_module
        self.receiver = receiver
        self.secure_desktop = secure_desktop
        self.wait_for = wait_for
        self.Initiator = Initiator
        self.silent_close = silent_close
        self.DRIVER_ID = DRIVER_ID
        self.UNAPPROVED_ID = UNAPPROVED_ID
        self.TARGET_ID = TARGET_ID

        self.normal_available = threading.Event()
        self.normal_available.set()
        self.secure_available = threading.Event()

        self.target_settings = {
            "machine_id": protocol.id_text(TARGET_ID),
            "name": "Target PC",
            "pointer_speed": 0.5,
            "peers": [entry(DRIVER_ID, "Driver PC", platform="windows", in_use=True, side="left")],
            "zones": [],
        }
        self.normal_injector = FakeInjector()
        self.normal_desktop = FakeDesktop()
        self.normal_clipboard = FakeClipboard()
        self.normal_book = receiver.PeerBook(lambda: self.target_settings, lambda value: self.target_settings.update(value))
        self.normal = receiver.LinkResponder(
            self.normal_book,
            lambda: {"id": TARGET_ID, "name": "Target PC", "platform": "windows", "app": "1.6.4", "caps": []},
            status_callback=lambda *_: None,
            injector=self.normal_injector,
            desktop=self.normal_desktop,
            clipboard=self.normal_clipboard,
            available=self.normal_available.is_set,
        )
        self.normal.start(0)
        self.addCleanup(self.normal.stop)
        self.assertTrue(wait_for(lambda: self.normal.listening_port is not None))

        grant_payload = {
            "machine_id": protocol.id_text(TARGET_ID),
            "name": "Target PC",
            "source_settings": os.path.abspath("synthetic-win-to-win.json"),
            "peers": [{
                "id": protocol.id_text(DRIVER_ID),
                "token": TOKENS[DRIVER_ID],
                "platform": "windows",
                "in_use": True,
                "allow_drive": True,
            }],
        }
        self.policy, link_type = self.service_and_link(grant_payload)
        self.secure_injector = FakeInjector()
        self.secure_desktop_obj = FakeDesktop()
        self.enterContext(mock.patch.object(secure_desktop, "_remote_source", return_value=True))
        self.secure = secure_desktop.create_receiver(
            self.policy,
            injector=self.secure_injector,
            desktop=self.secure_desktop_obj,
            available=self.secure_available.is_set,
            status_callback=lambda *_: None,
        )
        self.secure.start(0)
        self.addCleanup(self.secure.stop)
        self.assertTrue(wait_for(lambda: self.secure.listening_port is not None))

        self.driver_settings = {
            "machine_id": protocol.id_text(DRIVER_ID),
            "name": "Driver PC",
            "peers": [{
                "id": protocol.id_text(TARGET_ID),
                "name": "Target PC",
                "platform": "windows",
                "token": TOKENS[DRIVER_ID],
                "host": "127.0.0.1",
                "port": 24820,
                "send": True,
                "in_use": True,
                "allow_drive": True,
                "linked": True,
                "side": "right",
            }],
            "zones": [],
        }
        self.driver_book = receiver.PeerBook(lambda: self.driver_settings, lambda value: self.driver_settings.update(value))
        self.driver_desktop = FakeDesktop()
        self.driver_clipboard = FakeClipboard("driver clipboard")
        self.redirect_events = []

        def dial(target, timeout):
            if target[1] == 24820:
                port = self.normal.listening_port
            elif target[1] == 24822:
                port = self.secure.listening_port
            else:
                raise ConnectionRefusedError(errno.ECONNREFUSED, "unexpected port")
            return socket.create_connection(("127.0.0.1", port), timeout=timeout)

        def make_link(token, book, identity, **callbacks):
            return link_type(
                token, book, identity, socket_factory=dial, reconnect_seconds=2.0, **callbacks
            )

        self.driver = sender.LinkSender(
            self.driver_book,
            lambda: {"id": DRIVER_ID, "name": "Driver PC", "platform": "windows", "app": "1.6.4", "caps": [], "port": 24820},
            desktop=self.driver_desktop,
            clipboard=self.driver_clipboard,
            clipboard_settings=lambda: {"send_enabled": True, "receive_enabled": True},
            redirect_callback=lambda on: self.redirect_events.append(on),
        )
        import app_config
        self.driver.links = sender.LinkSet(self.driver, is_local=lambda _host: False, link_class=make_link)
        self.driver.start(app_config.Config(
            host="127.0.0.1", port=24820, auth_token="",
            machine_id=protocol.id_text(DRIVER_ID), name="Driver PC",
        ))
        self.addCleanup(self.driver.stop)

    def _drive_target(self):
        self.assertTrue(self.wait_for(lambda: self.driver.links.live(self.TARGET_ID)))
        self.assertTrue(self.driver.set_redirecting(True, peer=self.TARGET_ID))
        self.assertTrue(self.wait_for(lambda: self.normal.owner == self.DRIVER_ID and self.driver.owner == self.TARGET_ID))

    def test_win_to_win_uac_keeps_pointer_across_active_motion_and_returns_to_default(self):
        self._drive_target()
        self.redirect_events.clear()

        # Drive normally on Default desktop.
        self.driver.on_motion(10, 0)
        self.assertTrue(self.wait_for(lambda: ("move", 10, 0) in self.normal_injector.seen()))

        # Switch to Winlogon (UAC opens) while the driver keeps moving the mouse.
        self.driver_clipboard.copy("must not block or leak to uac")
        self.secure_available.set()
        self.normal_available.clear()
        for _ in range(5):
            self.assertTrue(self.driver.on_pointer_move())
            self.driver.on_motion(4, 0)

        # Driver must fail over to port 24822 and keep ownership without ever coming home.
        secure_reads = []
        read = self.driver_clipboard.get_contents

        def observe_read():
            if self.driver.links.secure(self.TARGET_ID):
                secure_reads.append(True)
            return read()

        with mock.patch.object(self.driver_clipboard, "get_contents", side_effect=observe_read):
            self.assertTrue(self.wait_for(lambda: self.secure.owner == self.DRIVER_ID, 5))
            self.assertTrue(self.driver.links.secure(self.TARGET_ID))
            self.assertEqual(self.driver.owner, self.TARGET_ID)
            self.assertNotIn(False, self.redirect_events)

            # Pointer moves at configured speed (0.5) and Alt+Y consent inject on UAC.
            before = len(self.secure_injector.seen())
            self.driver.on_motion(20, 0)
            self.driver.on_key("alt", True, 0x12)
            self.driver.on_key("y", True, 0x59, "y")
            self.driver.on_key("y", False, 0x59, "y")
            self.driver.on_key("alt", False, 0x12)
            self.assertTrue(self.wait_for(lambda: ("move", 10, 0) in self.secure_injector.seen()[before:]))
            self.assertTrue(self.wait_for(lambda: ("key", "y", False) in self.secure_injector.seen()[before:]))
            self.assertEqual(secure_reads, [])

        # UAC closes (Winlogon -> Default) while idle: peers_changed closes secure link and
        # driver redials ordinary port 24820 immediately without dropping the pointer home.
        self.normal_available.set()
        self.secure_available.clear()
        self.secure.peers_changed()
        self.assertTrue(self.wait_for(lambda: self.normal.owner == self.DRIVER_ID and not self.driver.links.secure(self.TARGET_ID), 5))
        self.assertEqual(self.driver.owner, self.TARGET_ID)
        self.assertNotIn(False, self.redirect_events)

        before_normal = len(self.normal_injector.seen())
        self.driver.on_motion(7, -3)
        self.assertTrue(self.wait_for(lambda: ("move", 7, -3) in self.normal_injector.seen()[before_normal:]))

    def test_win_to_win_uac_return_edge_crosses_home_cleanly(self):
        self._drive_target()
        self.secure_available.set()
        self.normal_available.clear()
        self.driver.on_motion(4, 0)
        self.assertTrue(self.wait_for(lambda: self.secure.owner == self.DRIVER_ID, 5))

        # Clear arrival grace, then push through the left return edge while UAC is open.
        self.secure_desktop_obj.cursor = (20, 540)
        self.driver.on_motion(40, 0)
        self.assertTrue(self.wait_for(lambda: ("move", 20, 0) in self.secure_injector.seen()))
        self.secure_desktop_obj.cursor = (0, 540)
        for _ in range(4):
            self.driver.on_motion(-80, 0)
        self.assertTrue(self.wait_for(lambda: self.driver.owner is None and self.secure.owner is None, 5))

    def test_win_to_win_sign_in_and_unapproved_windows_peer_refusal(self):
        # Target starts on Winlogon (sign-in screen): normal desktop unavailable, secure available.
        self.normal_available.clear()
        self.secure_available.set()
        self.driver.on_motion(2, 0)

        # Unapproved Windows peer is refused silently on the secure port.
        unapproved = self.Initiator(SimpleNamespace(port=self.secure.listening_port), self.UNAPPROVED_ID)
        self.addCleanup(unapproved.close)
        self.assertTrue(self.silent_close(unapproved.sock))

        # Approved Windows driver fails over to port 24822, takes focus and types credentials.
        self.assertTrue(self.wait_for(lambda: self.driver.links.live(self.TARGET_ID) and self.driver.links.secure(self.TARGET_ID), 5))
        self.assertTrue(self.driver.set_redirecting(True, peer=self.TARGET_ID))
        self.assertTrue(self.wait_for(lambda: self.secure.owner == self.DRIVER_ID, 5))
        self.redirect_events.clear()
        for key in ("a", "b", "enter"):
            self.driver.on_key(key, True, None, key if len(key) == 1 else None)
            self.driver.on_key(key, False, None, key if len(key) == 1 else None)
        self.assertTrue(self.wait_for(lambda: ("key", "enter", False) in self.secure_injector.seen()))

        # Sign-in succeeds (Winlogon -> Default): pointer stays on Target PC without dropping home.
        self.normal_available.set()
        self.secure_available.clear()
        self.secure.peers_changed()
        self.assertTrue(self.wait_for(lambda: self.normal.owner == self.DRIVER_ID and not self.driver.links.secure(self.TARGET_ID), 5))
        self.assertEqual(self.driver.owner, self.TARGET_ID)
        self.assertNotIn(False, self.redirect_events)

    def test_switch_uses_separate_keys_and_does_not_save_the_service_key_to_either_book(self):
        self._drive_target()
        link = self.driver.links._link(self.TARGET_ID)
        ordinary = link.key_id
        service = protocol.key_id(self.grant.token)
        self.assertNotEqual(ordinary, service)
        self.assertEqual(link._session.key_id, ordinary)
        self.secure_available.set()
        self.normal_available.clear()
        self.driver.on_motion(4, 0)
        self.assertTrue(self.wait_for(lambda: self.secure.owner == self.DRIVER_ID, 5))
        self.assertEqual(link._session.key_id, service)
        self.normal_available.set()
        self.secure_available.clear()
        self.secure.peers_changed()
        self.assertTrue(self.wait_for(lambda: self.normal.owner == self.DRIVER_ID, 5))
        self.assertEqual(link._session.key_id, ordinary)
        for settings in (self.driver_settings, self.target_settings):
            self.assertNotIn(self.grant.token, repr(settings))
            self.assertEqual(protocol.key_id(settings["peers"][0]["token"]), ordinary)


if __name__ == "__main__":
    unittest.main()
