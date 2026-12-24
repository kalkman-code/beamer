import socket
import threading
import unittest
from unittest import mock

from core import protocol, secure_approval as approval
from core.secure_grants import Grant, Pair
from core.tests.responder_harness import B, Machine, entry, wait_for
from core.tests.test_secure_desktop import source
from core.tests.test_secure_enrolment import MemoryStore


class ApprovalTransportTests(unittest.TestCase):
    def setUp(self):
        self.pair = Pair.at_pc(source(), protocol.id_text(B))
        self.store = MemoryStore()
        self.committed = []
        self.enterContext(mock.patch.object(approval, "RETRY_SECONDS", 0.05))

    def pc(self, commit=None, **options):
        side = approval.ServiceSide(self.pair, commit or self.committed.append, port=0,
                                    remote=options.pop("remote", lambda host: True), **options)
        self.addCleanup(side.join, 5)
        self.addCleanup(side.cancel)
        side.start()
        return side

    def driver(self, port, **options):
        side = approval.DriverSide(options.pop("pair", self.pair), "127.0.0.1", options.pop("store", self.store),
                                   port=port, **options)
        self.addCleanup(side.join, 5)
        self.addCleanup(side.cancel)
        side.start()
        return side

    def compared(self, **options):
        pc = self.pc(**options)
        driver = self.driver(pc.port)
        for side in (pc, driver):
            self.assertTrue(wait_for(lambda: side.view().state == approval.COMPARE))
        self.assertEqual(pc.view().digits, driver.view().digits)
        self.assertRegex(pc.view().digits, r"^\d{7}$")
        return pc, driver

    def ended(self, side, state):
        self.assertTrue(side.join(5))
        self.assertEqual(side.view().state, state, side.view())

    def test_both_answers_are_needed_and_then_both_ends_hold_one_key(self):
        for first in (0, 1):
            self.committed.clear()
            sides = self.compared()
            sides[first].approve(sides[first].view())
            self.assertFalse(sides[first].join(0.4))
            self.assertEqual(self.committed, [])
            self.assertEqual(sides[first].view().state, approval.CONFIRMED)
            sides[1 - first].approve(sides[1 - first].view())
            for side in sides:
                self.ended(side, approval.DONE)
            self.assertEqual(self.committed, [self.store.load(self.pair)])

    def test_cancelling_on_either_side_leaves_no_key_anywhere(self):
        for which in (0, 1):
            sides = self.compared()
            sides[which].cancel()
            self.ended(sides[which], approval.FAILED)
            self.assertEqual(sides[which].view().reason, approval.CANCELLED)
            self.ended(sides[1 - which], approval.FAILED)
            self.assertEqual((self.committed, self.store.saved), ([], {}))

    def test_an_answer_for_other_digits_approves_nothing(self):
        pc, driver = self.compared()
        shown = pc.view()
        pc.approve(approval.View(approval.COMPARE, "0000000", shown.attempt))
        pc.approve(approval.View(approval.WAITING))
        self.assertEqual(pc.view(), shown)
        driver.approve(driver.view())
        self.assertFalse(pc.join(0.4))
        self.assertEqual(self.committed, [])

    def test_a_program_on_the_same_computer_gets_no_offer_and_does_not_use_up_the_attempt(self):
        answers = iter((False, None))
        pc = self.pc(remote=lambda host: next(answers, True))
        for _ in range(2):
            with socket.create_connection(("127.0.0.1", pc.port), 2) as sock:
                sock.settimeout(2)
                self.assertEqual(sock.recv(64), b"")
        driver = self.driver(pc.port)
        self.assertTrue(wait_for(lambda: driver.view().state == approval.COMPARE))

    def test_the_real_source_check_refuses_loopback(self):
        pc = self.pc(remote=approval._remote_source)
        with socket.create_connection(("127.0.0.1", pc.port), 2) as sock:
            sock.settimeout(2)
            self.assertEqual(sock.recv(64), b"")
        self.assertEqual(pc.view().state, approval.WAITING)

    def test_a_stranger_who_finishes_the_exchange_only_changes_the_digits(self):
        pc = self.pc()
        stranger = self.driver(pc.port, store=MemoryStore())
        self.assertTrue(wait_for(lambda: stranger.view().state == approval.COMPARE))
        real = self.driver(pc.port, listen_seconds=0.5)
        self.ended(real, approval.FAILED)
        self.assertEqual(real.view().digits, "")
        self.assertEqual(self.store.saved, {})

    def test_another_pairing_ends_the_attempt_before_any_digits(self):
        settings = source()
        settings["peers"][0]["token"] = protocol.id_text(bytes(range(32)))
        pc = self.pc()
        driver = self.driver(pc.port, pair=Pair.at_pc(settings, protocol.id_text(B)))
        self.ended(pc, approval.FAILED)
        self.ended(driver, approval.FAILED)
        self.assertEqual((pc.view().digits, driver.view().digits), ("", ""))

    def lossy(self, dropped):
        original = approval._Wire.send

        def send(wire, kind, data):
            if kind == dropped:
                raise ConnectionResetError()
            original(wire, kind, data)
        return mock.patch.object(approval._Wire, "send", send)

    def test_a_lost_key_receipt_or_answer_never_leaves_the_driver_thinking_it_is_approved(self):
        for dropped, saved in ((approval._GRANT, 0), (approval._RECEIPT, 0), (approval._ACTIVE, 1)):
            self.committed.clear()
            with self.lossy(dropped), self.subTest(dropped=dropped):
                pc, driver = self.compared()
                pc.approve(pc.view())
                driver.approve(driver.view())
                self.ended(driver, approval.FAILED)
                self.assertTrue(pc.join(5))
                self.assertEqual(self.store.saved, {})
                self.assertEqual(len(self.committed), saved)

    def test_renewing_keeps_the_working_key_until_the_pc_answers(self):
        for dropped in (approval._GRANT, approval._RECEIPT, approval._ACTIVE):
            old = Grant.issue(self.pair)
            self.store.save(old)
            with self.lossy(dropped), self.subTest(dropped=dropped):
                pc, driver = self.compared()
                pc.approve(pc.view())
                driver.approve(driver.view())
                self.ended(driver, approval.FAILED)
                self.assertTrue(pc.join(5))
                self.assertEqual((self.store.saved, self.store.waiting), ({self.pair: old}, {}))

    def test_a_failed_save_on_either_side_is_not_an_approval(self):
        def refuse(_grant):
            raise PermissionError("synthetic")

        pc, driver = self.compared(commit=refuse)
        pc.approve(pc.view())
        driver.approve(driver.view())
        self.ended(pc, approval.FAILED)
        self.ended(driver, approval.FAILED)
        self.assertEqual(self.store.saved, {})
        with mock.patch.object(self.store, "save", side_effect=OSError("synthetic")):
            pc, driver = self.compared()
            pc.approve(pc.view())
            driver.approve(driver.view())
            self.ended(driver, approval.FAILED)
            self.assertEqual(driver.view().reason, approval.STORE)
            self.ended(pc, approval.FAILED)
        self.assertEqual(self.committed, [])

    def test_the_minute_running_out_ends_both_sides(self):
        with mock.patch("core.easy_pair.WINDOW_SECONDS", 0.6):
            pc, driver = self.compared()
            self.ended(pc, approval.FAILED)
            self.ended(driver, approval.FAILED)
        self.assertEqual((self.committed, self.store.saved), ([], {}))

    def test_either_order_of_starting_works(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        driver = self.driver(port)
        self.assertFalse(driver.join(0.3))
        self.assertEqual(driver.view().state, approval.WAITING)
        pc = approval.ServiceSide(self.pair, self.committed.append, port=port, remote=lambda host: True)
        self.addCleanup(pc.join, 5)
        self.addCleanup(pc.cancel)
        pc.start()
        self.assertTrue(wait_for(lambda: driver.view().state == approval.COMPARE))

    def test_an_earlier_version_on_the_other_computer_is_never_sent_anything(self):
        old = Machine([entry(B, "Driver")]).start()
        self.addCleanup(old.stop)
        sent = []
        original = approval._Wire.send
        with mock.patch.object(approval._Wire, "send", lambda *a: (sent.append(a), original(*a))), \
                mock.patch.object(approval, "OFFER_SECONDS", 0.2):
            driver = self.driver(old.port, listen_seconds=1)
            self.ended(driver, approval.FAILED)
        self.assertEqual(driver.view().reason, approval.UNAVAILABLE)
        self.assertEqual((sent, self.store.saved), ([], {}))

    def test_an_earlier_version_dialling_in_gets_no_answer_and_the_wait_goes_on(self):
        pc = self.pc()
        with socket.create_connection(("127.0.0.1", pc.port), 2) as sock:
            sock.sendall(protocol.LinkSession(entry(B, "Driver")["token"], protocol.ROLE_INITIATOR).preamble())
            sock.settimeout(5)
            data = b""
            try:
                while chunk := sock.recv(256):
                    data += chunk
            except ConnectionResetError:
                pass
        self.assertNotIn(b"BEAMY", data)
        self.assertEqual(pc.view().state, approval.WAITING)

    def test_only_one_approval_can_listen(self):
        pc = self.pc()
        with self.assertRaises(OSError):
            approval.ServiceSide(self.pair, self.committed.append, port=pc.port)

    def test_no_key_reaches_a_view_or_a_thread_name(self):
        pc, driver = self.compared()
        pc.approve(pc.view())
        driver.approve(driver.view())
        self.ended(driver, approval.DONE)
        self.ended(pc, approval.DONE)
        token = self.store.load(self.pair).token
        for text in (repr(pc.view()), repr(driver.view()), repr(vars(pc)), repr(vars(driver)),
                     repr(threading.enumerate())):
            self.assertNotIn(token, text)


if __name__ == "__main__":
    unittest.main()
