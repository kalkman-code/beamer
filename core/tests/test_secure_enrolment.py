from dataclasses import replace
import unittest
from unittest import mock

from core import easy_pair, pairing, protocol
from core.secure_desktop import SECURE_PORT
from core.secure_enrolment import DriverApproval, EnrolmentError, ServiceApproval
from core.secure_grants import Grant, Pair
from core.tests.responder_harness import B, C, TOKENS
from core.tests.test_secure_desktop import source


class MemoryStore:
    def __init__(self):
        self.saved, self.waiting = {}, {}

    def save(self, grant, *, waiting=False):
        (self.waiting if waiting else self.saved)[grant.pair] = grant

    def load(self, pair, *, waiting=False):
        return (self.waiting if waiting else self.saved).get(pair)

    def forget(self, pair):
        self.saved.pop(pair, None)
        self.forget_waiting(pair)

    def forget_waiting(self, pair):
        self.waiting.pop(pair, None)


def exchange(pc, driver):
    packets = []
    for _ in range(4):
        for sender, receiver in ((pc, driver), (driver, pc)):
            for packet in sender.messages():
                packets.append(packet)
                receiver.receive(packet)
    return packets


class EnrolmentTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.pair = Pair.at_pc(source(), protocol.id_text(B))
        self.store = MemoryStore()
        self.committed = []

    def start(self, other=None):
        pc = ServiceApproval(self.pair, clock=lambda: self.now)
        driver = DriverApproval(other or self.pair, clock=lambda: self.now)
        left, right = pc.offer(), driver.offer()
        pc.select(right)
        driver.select(left)
        return pc, driver

    def ready(self):
        pc, driver = self.start()
        exchange(pc, driver)
        self.assertEqual(pc.comparison, driver.comparison)
        self.assertIsNotNone(pc.comparison)
        pc.confirm(*pc.comparison)
        driver.confirm(*driver.comparison)
        exchange(pc, driver)
        self.assertTrue(pc.ready and driver.ready)
        return pc, driver

    def test_only_a_sealed_key_crosses_and_both_sides_consume_the_attempt(self):
        pc, driver = self.start()
        packets = exchange(pc, driver)
        self.assertRegex(pc.comparison[0], r"^\d{7}$")
        pc.confirm(*pc.comparison)
        driver.confirm(*driver.comparison)
        packets.extend(exchange(pc, driver))
        parcel = pc.issue()
        self.assertEqual(self.store.saved, {})
        receipt = driver.accept(parcel, self.store)
        self.assertEqual(self.committed, [])
        grant = self.store.load(self.pair, waiting=True)
        self.assertEqual(self.store.saved, {})
        for packet in packets + [parcel, receipt]:
            self.assertLessEqual(len(packet), pairing.MAX_DATAGRAM_BYTES)
            self.assertNotIn(grant.key, packet)
            self.assertNotIn(grant.token.encode(), packet)
            self.assertNotIn(TOKENS[B].encode(), packet)
        active = pc.finish(receipt, self.committed.append)
        self.assertEqual(self.committed, [grant])
        self.assertNotIn(grant.key, active)
        driver.complete(active, self.store)
        driver.abandon(self.store)
        self.assertEqual((self.store.saved, self.store.waiting), ({self.pair: grant}, {}))
        with self.assertRaises(EnrolmentError):
            driver.accept(parcel, self.store)
        with self.assertRaises(EnrolmentError):
            pc.finish(receipt, self.committed.append)
        self.assertEqual(len(self.committed), 1)
        self.assertFalse(pc.ready or driver.ready)

    def test_no_key_before_both_comparisons(self):
        for approved in (None, "pc", "driver"):
            pc, driver = self.start()
            exchange(pc, driver)
            if approved:
                side = pc if approved == "pc" else driver
                side.confirm(*side.comparison)
                exchange(pc, driver)
            with mock.patch.object(Grant, "issue") as issue:
                with self.assertRaises(EnrolmentError):
                    pc.issue()
                issue.assert_not_called()

    def test_wrong_digits_stale_click_or_cancellation_consumes_this_attempt(self):
        for action in ("wrong", "stale", "cancel"):
            pc, driver = self.start()
            exchange(pc, driver)
            digits, attempt = pc.comparison
            if action == "cancel":
                pc.cancel()
            else:
                with self.assertRaises(EnrolmentError):
                    pc.confirm("wrong" if action == "wrong" else digits,
                               "previous" if action == "stale" else attempt)
            with self.assertRaises(EnrolmentError):
                pc.confirm(digits, attempt)
            self.assertFalse(pc.ready)

    def test_pairing_platform_or_driver_substitution_cannot_reach_comparison(self):
        for other in (replace(self.pair, platform="linux"), replace(self.pair, driver=protocol.id_text(C)),
                      replace(self.pair, pairing_id=protocol.id_text(protocol.key_id(TOKENS[C])))):
            pc, driver = self.start(other)
            with self.assertRaises(EnrolmentError):
                exchange(pc, driver)
            self.assertIsNone(pc.comparison)
            self.assertIsNone(driver.comparison)

    def test_nearby_pairing_messages_cannot_approve_secure_input(self):
        pc = ServiceApproval(self.pair)
        ordinary = easy_pair.EasyPairWindow(self.pair.driver, B, "macos", SECURE_PORT)
        offer = pairing.decode(pc.offer())
        ordinary.select({"id": self.pair.pc, "name": self.pair.pc, "platform": "windows",
                         "nearby": offer["nearby"], "pair_modes": easy_pair.PAIR_MODES,
                         "port": SECURE_PORT, "reply_port": SECURE_PORT, "address": self.pair.pc})
        pc.select(pairing.encode({"type": offer["type"], "nearby": ordinary.window}))
        ordinary.receive(pairing.decode(pc.messages()[0]), self.pair.pc)
        with self.assertRaises(EnrolmentError):
            for message in ordinary.messages():
                pc.receive(pairing.encode(message))
        self.assertIsNone(pc.comparison)

    def test_bad_or_missing_offer_and_invalid_packets_abort(self):
        for offer in (None, b"", b"x" * 1025, pairing.encode({"type": "other"})):
            pc = ServiceApproval(self.pair)
            with self.assertRaises(EnrolmentError):
                pc.select(offer)
            self.assertFalse(pc.ready)
        pc, _ = self.start()
        with self.assertRaises(EnrolmentError):
            pc.receive(b'{"beamy":1,"type":"easy_commit","type":"easy_approve"}')

    def test_expiry_also_applies_to_the_sealed_key_and_receipt(self):
        for stage in ("issue", "store", "finish"):
            pc, driver = self.ready()
            if stage != "issue":
                parcel = pc.issue()
            if stage == "finish":
                receipt = driver.accept(parcel, self.store)
            self.now += easy_pair.WINDOW_SECONDS
            with self.assertRaises(EnrolmentError):
                if stage == "issue":
                    pc.issue()
                elif stage == "store":
                    driver.accept(parcel, self.store)
                else:
                    pc.finish(receipt, self.committed.append)
            self.assertFalse(pc.ready)
            self.assertEqual(self.committed, [])

    def test_repeated_issue_and_cross_attempt_packets_are_rejected(self):
        pc, driver = self.ready()
        parcel = pc.issue()
        with self.assertRaises(EnrolmentError):
            pc.issue()
        receipt = driver.accept(parcel, self.store)
        second_pc, second_driver = self.ready()
        second_pc.issue()
        with self.assertRaises(EnrolmentError):
            second_driver.accept(parcel, self.store)
        with self.assertRaises(EnrolmentError):
            second_pc.finish(receipt, self.committed.append)
        self.assertEqual(self.committed, [])

    def test_tampering_on_either_leg_and_missing_receipt_cannot_activate(self):
        for leg in ("parcel", "receipt", "lost"):
            pc, driver = self.ready()
            parcel = pc.issue()
            if leg == "parcel":
                with self.assertRaises(EnrolmentError):
                    driver.accept(parcel[:-1] + bytes([parcel[-1] ^ 1]), self.store)
                self.assertEqual(self.store.saved, {})
            else:
                receipt = driver.accept(parcel, self.store)
                with self.assertRaises(EnrolmentError):
                    pc.finish(None if leg == "lost" else bytes(len(receipt)), self.committed.append)
            self.assertEqual(self.committed, [])

    def test_failed_write_wrong_readback_or_expiry_during_write_gives_no_receipt(self):
        for mode in ("failed", "missing", "changed", "expired"):
            pc, driver = self.ready()
            store = mock.Mock()
            if mode == "failed":
                store.save.side_effect = OSError("synthetic")
            elif mode == "expired":
                def save(grant, *, waiting):
                    store.load.return_value = grant
                    self.now += easy_pair.WINDOW_SECONDS
                store.save.side_effect = save
            else:
                store.load.return_value = None if mode == "missing" else Grant.issue(self.pair)
            with self.assertRaises((OSError, EnrolmentError)):
                driver.accept(pc.issue(), store)
            self.assertFalse(driver.ready)
            self.assertEqual(self.committed, [])

    def test_without_the_final_answer_the_driver_keeps_only_what_it_had(self):
        for mode, old in [(mode, old) for mode in ("lost", "changed", "expired", "cancelled")
                          for old in (None, Grant.issue(self.pair))]:
            self.store.saved = {self.pair: old} if old else {}
            before = dict(self.store.saved)
            pc, driver = self.ready()
            active = pc.finish(driver.accept(pc.issue(), self.store), self.committed.append)
            self.assertEqual(self.store.saved, before)
            self.assertIsNotNone(self.store.load(self.pair, waiting=True))
            if mode == "expired":
                self.now += easy_pair.WINDOW_SECONDS
            if mode == "cancelled":
                driver.cancel()
            with self.subTest(mode=mode), self.assertRaises(EnrolmentError):
                driver.complete({"lost": None, "changed": bytes(len(active))}.get(mode, active), self.store)
            driver.abandon(self.store)
            self.assertEqual((self.store.saved, self.store.waiting), (before, {}))

    def test_renewing_replaces_the_old_key_only_with_the_confirmed_one(self):
        old = Grant.issue(self.pair)
        self.store.save(old)
        pc, driver = self.ready()
        active = pc.finish(driver.accept(pc.issue(), self.store), self.committed.append)
        self.assertEqual(self.store.load(self.pair), old)
        driver.complete(active, self.store)
        self.assertEqual(self.store.load(self.pair), self.committed[0])
        self.assertNotEqual(self.store.load(self.pair), old)

    def test_a_refused_replacement_leaves_the_old_key(self):
        old = Grant.issue(self.pair)
        self.store.save(old)
        pc, driver = self.ready()
        active = pc.finish(driver.accept(pc.issue(), self.store), self.committed.append)
        with mock.patch.object(self.store, "save", side_effect=OSError("synthetic")), self.assertRaises(OSError):
            driver.complete(active, self.store)
        driver.abandon(self.store)
        self.assertEqual((self.store.saved, self.store.waiting), ({self.pair: old}, {}))

    def test_abandoning_before_a_key_arrives_keeps_the_working_one(self):
        old = Grant.issue(self.pair)
        self.store.save(old)
        _, driver = self.ready()
        driver.abandon(self.store)
        self.assertEqual(self.store.load(self.pair), old)

    def test_failed_pc_commit_cannot_be_retried_with_the_same_receipt(self):
        pc, driver = self.ready()
        receipt = driver.accept(pc.issue(), self.store)
        with self.assertRaises(OSError):
            pc.finish(receipt, mock.Mock(side_effect=OSError("synthetic")))
        with self.assertRaises(EnrolmentError):
            pc.finish(receipt, self.committed.append)
        self.assertEqual(self.committed, [])


if __name__ == "__main__":
    unittest.main()
