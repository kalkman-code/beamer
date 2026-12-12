"""Ledger coverage, ownership and restoration without native audio or media."""

from array import array
import base64
import gc
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import patch
import zlib

from pause_ledger import PauseLedger


def rows(result):
    decoded = []
    for stream in result['streams']:
        columns = []
        for encoded in stream['columns']:
            column = array('q')
            column.frombytes(zlib.decompress(base64.b64decode(encoded)))
            columns.append(column)
        decoded.extend((stream['thread'], tuple(row)) for row in zip(*columns))
    return decoded


class PauseLedgerTests(unittest.TestCase):
    def ledger(self, **kwargs):
        ledger = PauseLedger(collect=False, **kwargs)
        self.addCleanup(ledger.report)
        return ledger

    def test_native_timing_is_labelled_as_aggregate_not_python_stage_events(self):
        ledger = self.ledger()
        metrics = dict(sent=123, max_capture_to_send_ns=9_000_000, max_inter_send_ns=11_000_000)
        ledger.native_senders.append(SimpleNamespace(native_metrics=metrics))
        result = ledger.report()
        self.assertEqual(result['sender_stage_mode'], 'native_aggregate')
        self.assertEqual(result['native_sender_timing'], [metrics])

    def test_overflow_never_overwrites_uncollected_records(self):
        ledger = self.ledger(capacity=2)
        ledger.emit(14, 40, 900)
        ledger.emit(14, 41, 901)
        ledger.emit(14, 42, 902)
        result = ledger.report()
        self.assertEqual(result['lost'], 1)
        self.assertEqual(result['retained'], 2)
        self.assertEqual([row[4] for _, row in rows(result)], [40, 41])

    def test_drain_preserves_wraparound_sequence_and_counts_archive_overflow(self):
        ledger = self.ledger(capacity=3, limit=5)
        for seq in range(3):
            ledger.emit(14, seq)
        ledger.drain()
        for seq in range(3, 6):
            ledger.emit(14, seq)
        ledger.drain()
        result = ledger.report()
        self.assertEqual([row[4] for _, row in rows(result)], list(range(5)))
        self.assertEqual(result['lost'], 1)
        self.assertEqual(result['retained'], 5)

    def test_complete_sender_sequence_survives_many_ring_turns(self):
        ledger = self.ledger(capacity=128, limit=62_000)
        for seq in range(61_000):
            ledger.emit(14, seq, seq * 10_000_000)
            if seq % 64 == 63:
                ledger.drain()
        result = ledger.report()
        self.assertEqual(result['lost'], 0)
        sequences = [row[4] for _, row in rows(result) if row[0] == 14]
        self.assertEqual(sequences, list(range(61_000)))

    def test_real_sender_records_capture_encode_and_send_without_changing_frames(self):
        from core import audio_service
        original_sender = audio_service.SendStream
        class Codec:
            def encode(self, pcm):
                return b'opus'
            def close(self):
                pass
        class Capture:
            reads = 0
            def read_frame(self, timeout):
                self.reads += 1
                if self.reads == 3:
                    worker.stop.set()
                return self.reads * 10_000_000, bytes(1920)
            def close(self):
                pass
        sent = []
        class Channel:
            def send(self, sock, seq, sample, captured, payload):
                sent.append((seq, sample, captured, payload))
            def revoke(self):
                pass
        ledger = self.ledger(capacity=128)
        ledger.install()
        with patch('core.audio_runtime.Opus', Codec), patch('core.audio_runtime.sys.platform', 'linux'):
            worker = audio_service.SendStream(Channel(), SimpleNamespace(close=lambda: None),
                                              Capture(), self.fail, start=False)
            self.addCleanup(worker.close)
            worker._run(self.fail)
        result = ledger.report()
        self.assertIs(audio_service.SendStream, original_sender)
        events = rows(result)
        self.assertEqual(sent, [(0, 0, 10_000_000, b'opus'),
                                (1, 480, 20_000_000, b'opus')])
        self.assertEqual([row[4] for _, row in events if row[0] == 14], [0, 1])
        self.assertEqual([row[4] for _, row in events if row[0] == 15], [0, 1])
        self.assertEqual(sum(row[0] == 12 for _, row in events), 2)
        self.assertEqual(sum(row[0] == 10 for _, row in events), 3)

    def test_collector_drains_before_shutdown_and_joins_without_losing_events(self):
        ledger = PauseLedger(capacity=64)
        self.addCleanup(ledger.report)
        ledger.emit(14, 17)
        until = time.monotonic() + 1
        while not ledger.rings[0].read and time.monotonic() < until:
            threading.Event().wait(.01)
        self.assertGreater(ledger.rings[0].read, 0)
        result = ledger.report()
        self.assertFalse(ledger.collector.is_alive())
        self.assertEqual([row[4] for _, row in rows(result) if row[0] == 14], [17])
        self.assertEqual(result['lost'], 0)

    def test_report_refuses_to_freeze_a_live_owned_producer(self):
        ledger = self.ledger(capacity=64)
        stop = threading.Event()
        ready = threading.Event()
        def producer():
            ledger.emit(14, 19)
            ready.set()
            stop.wait(1)
        thread = threading.Thread(target=producer, name='owned-ledger-producer')
        ledger.own_thread(thread)
        thread.start()
        try:
            self.assertTrue(ready.wait(1))
            with self.assertRaisesRegex(RuntimeError, 'producers must stop'):
                ledger.report()
            self.assertFalse(ledger.closed)
        finally:
            stop.set()
            thread.join(1)
        result = ledger.report()
        self.assertEqual([row[4] for _, row in rows(result) if row[0] == 14], [19])

    def test_gc_callbacks_record_real_collection_and_restore_other_callbacks(self):
        observed = []
        def other(phase, info):
            observed.append(phase)
        gc.callbacks.append(other)
        self.addCleanup(lambda: gc.callbacks.remove(other))
        ledger = self.ledger(capacity=64)
        gc.collect(2)
        result = ledger.report()
        gc_events = [row for _, row in rows(result) if row[0] in (4, 5)]
        self.assertEqual([row[0] for row in gc_events[-2:]], [4, 5])
        self.assertEqual([row[4] for row in gc_events[-2:]], [2, 2])
        self.assertGreaterEqual(gc_events[-1][2], gc_events[-2][2])
        self.assertNotIn(ledger.callback, gc.callbacks)
        self.assertIn(other, gc.callbacks)
        self.assertIn('stop', observed)

    def test_lock_events_identify_owner_and_recursive_depth_across_real_threads(self):
        ledger = self.ledger(capacity=64)
        lock = ledger.TimedLock(threading.RLock(), ledger)
        waiting = threading.Event()
        acquired = threading.Event()
        owner = threading.get_ident()
        emit = ledger.emit
        def emitted(code, a=0, b=0, c=0):
            emit(code, a, b, c)
            if code == 1 and threading.get_ident() != owner:
                waiting.set()
        ledger.emit = emitted
        def contender():
            ledger.register()
            with lock:
                acquired.set()
        with lock:
            with lock:
                thread = threading.Thread(target=contender, name='ledger-contender')
                thread.start()
                self.assertTrue(waiting.wait(1))
                self.assertFalse(acquired.is_set())
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(acquired.is_set())
        result = ledger.report()
        events = rows(result)
        owner_acquires = [row for identity, row in events
                          if identity['ident'] == owner and row[0] == 2]
        self.assertEqual([row[6] for row in owner_acquires], [1, 2])
        child = [(identity, row) for identity, row in events
                 if identity['name'] == 'ledger-contender']
        child_entry = next(row for _, row in child if row[0] == 1)
        child_acquire = next(row for _, row in child if row[0] == 2)
        self.assertEqual(child_entry[5], owner)
        self.assertEqual(child_acquire[5], child[0][0]['ident'])
        owner_release = max(row[2] for identity, row in events
                            if identity['ident'] == owner and row[0] == 3)
        self.assertGreaterEqual(child_acquire[2], owner_release)

    def test_raw_lock_and_existing_wrapper_reuse_one_recursive_owner(self):
        ledger = self.ledger(capacity=64)
        raw = threading.RLock()
        lock = ledger.wrap_lock(raw)
        self.assertIs(ledger.wrap_lock(raw), lock)
        self.assertIs(ledger.wrap_lock(lock), lock)
        self.assertIs(lock.lock, raw)
        with lock:
            with ledger.wrap_lock(raw):
                self.assertEqual(lock.depth, 2)
        result = ledger.report()
        acquired = [row for _, row in rows(result) if row[0] == 2]
        self.assertEqual([row[4] for row in acquired], [lock.identity, lock.identity])
        self.assertEqual([row[6] for row in acquired], [1, 2])

    def test_cold_lock_registration_precedes_collection_inside_wrapper_allocation(self):
        ledger = self.ledger(capacity=64)
        parent = ledger.TimedLock
        failures = []
        case = self
        class CollectingLock(parent):
            def __init__(self, raw, active):
                case.assertIsNotNone(getattr(active.local, 'ring', None))
                gc.collect(0)
                super().__init__(raw, active)
        ledger.TimedLock = CollectingLock
        def construct():
            try:
                ledger.wrap_lock(threading.RLock())
            except BaseException as error:
                failures.append(error)
        thread = threading.Thread(target=construct, daemon=True, name='cold-ledger-lock')
        thread.start()
        thread.join(1)
        self.assertFalse(thread.is_alive(), 'GC callback must not re-enter the registration lock')
        self.assertEqual(failures, [])

    def test_release_return_does_not_erase_a_new_owner_after_physical_handoff(self):
        ledger = self.ledger(capacity=128)
        raw = threading.RLock()
        owner = threading.get_ident()
        entered, acquired, release = threading.Event(), threading.Event(), threading.Event()
        class HandoffLock:
            def acquire(self, *args, **kwargs):
                return raw.acquire(*args, **kwargs)
            def release(self):
                raw.release()
                if threading.get_ident() == owner:
                    acquired.wait(1)
        lock = ledger.wrap_lock(HandoffLock())
        emit = ledger.emit
        def emitted(code, a=0, b=0, c=0):
            emit(code, a, b, c)
            if code == 1 and threading.get_ident() != owner:
                entered.set()
        ledger.emit = emitted
        def contender():
            with lock:
                acquired.set()
                release.wait(1)
        lock.acquire()
        thread = threading.Thread(target=contender, name='handoff-ledger-owner')
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            lock.release()
            self.assertTrue(acquired.is_set())
            self.assertEqual(lock.owner, thread.ident)
            self.assertEqual(lock.depth, 1)
        finally:
            release.set()
            thread.join(1)
        self.assertFalse(thread.is_alive())
        events = rows(ledger.report())
        self.assertEqual(sum(row[0] == 8 for _, row in events), 2)

    def test_session_control_owner_is_visible_to_channel_waiter_and_aliases_restore(self):
        from core import protocol
        from core.tests.test_audio_security import AudioSecurityTests
        original_init = protocol.LinkSession.__init__
        ledger = self.ledger(capacity=256)
        ledger.install()
        session, _, channel, _ = AudioSecurityTests().channels()
        lock = session._media_lock
        self.assertIs(channel._lock, lock)
        self.assertIs(ledger.wrap_lock(lock.lock), lock)
        raw = lock.lock
        owner = threading.get_ident()
        entered = threading.Event()
        acquired = threading.Event()
        emit = ledger.emit
        def emitted(code, a=0, b=0, c=0):
            emit(code, a, b, c)
            if code == 1 and a == lock.identity and threading.get_ident() != owner:
                entered.set()
        ledger.emit = emitted
        def channel_read():
            channel.live()
            acquired.set()
        with session._media_lock:
            channel.live()
            self.assertEqual(lock.depth, 1)
            thread = threading.Thread(target=channel_read, name='channel-ledger-waiter')
            thread.start()
            self.assertTrue(entered.wait(1))
            self.assertFalse(acquired.is_set())
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(acquired.is_set())
        result = ledger.report()
        events = rows(result)
        child = [(identity, row) for identity, row in events
                 if identity['name'] == 'channel-ledger-waiter']
        waiting = next(row for _, row in child if row[0] == 1)
        held = next(row for _, row in child if row[0] == 2)
        self.assertEqual(waiting[4], lock.identity)
        self.assertEqual(waiting[5], owner)
        self.assertEqual(held[4], lock.identity)
        self.assertEqual(held[5], child[0][0]['ident'])
        self.assertIs(session._media_lock, raw)
        self.assertIs(channel._lock, raw)
        self.assertIs(protocol.LinkSession.__init__, original_init)

    def test_real_playback_records_owner_admission_clock_without_shifting_deadline(self):
        from core import audio_service
        from core.tests.test_audio_runtime import SyntheticMixer
        written = []
        class Player:
            def write_frame(self, pcm, deadline):
                written.append(deadline)
                return True
            def close(self):
                pass
        class Channel:
            def receive(self, sock):
                raise BlockingIOError()
            def revoke(self):
                pass
        ledger = self.ledger(capacity=128)
        ledger.install()
        with patch('core.audio_runtime.AudioMixer', SyntheticMixer):
            hub = audio_service.PlaybackHub(Player(), self.fail, start=False)
        self.addCleanup(hub.close)
        hub.add('source', Channel(), SimpleNamespace(close=lambda: None))
        began = 9.95
        for seq in range(4):
            hub.mixer.push('source', (seq, seq * 480, seq * 10_000_000, b'opus'),
                           began + seq * .01)
        with patch('core.audio_runtime.time.monotonic', return_value=10.0), \
                patch('core.audio_runtime.time.monotonic_ns', return_value=10_000_000_000), \
                patch('core.audio_runtime._mac_audio_wait', side_effect=lambda stop: stop.wait), \
                patch.object(hub.stop, 'wait', side_effect=(False, True)):
            hub._run()
        result = ledger.report()
        admission = next(row for _, row in rows(result) if row[0] == 26)
        self.assertEqual(written, [admission[4]])
        self.assertEqual(admission[5], round(hub.pre_admission_clock * 1e9))
        self.assertGreaterEqual(admission[1], admission[5])
        self.assertGreater(admission[4], admission[5])

    def test_restores_patches_and_report_is_idempotent_after_exception(self):
        ledger = self.ledger(capacity=8)
        original = lambda: 'original'
        target = SimpleNamespace(method=original)
        ledger.patch(target, 'method', lambda: 'patched')
        try:
            self.assertEqual(target.method(), 'patched')
            raise ValueError('synthetic')
        except ValueError:
            result = ledger.report()
        self.assertIs(target.method, original)
        self.assertIs(ledger.report(), result)
        self.assertFalse(ledger.collector.is_alive())

    def test_clock_schema_retains_both_native_and_monotonic_domains(self):
        ledger = self.ledger(capacity=8)
        ledger.emit(26, 123)
        result = ledger.report()
        row = rows(result)[0][1]
        self.assertEqual(result['columns'], ('event', 'mono_ns', 'qpc_ns', 'thread_cpu_ns',
                                             'arg0', 'arg1', 'arg2'))
        self.assertEqual(result['element_type'], 'signed int64')
        self.assertGreaterEqual(row[1], result['origin_mono_ns'])
        self.assertGreaterEqual(row[2], result['origin_qpc_ns'])
        self.assertGreater(row[3], 0)
        self.assertEqual(row[4], 123)


if __name__ == '__main__':
    unittest.main()
