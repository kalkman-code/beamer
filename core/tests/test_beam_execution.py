import tempfile
import datetime
import threading
import unittest
import uuid
import json
import os
from pathlib import Path
from unittest import mock

from core.beam_execution import BeamExecutionJournal, ExecutionStoreError


OWNER = 'AQEBAQEBAQEBAQEBAQEBAQ'
PEER = 'AgICAgICAgICAgICAgICAg'
RUN = '00000000-0000-4000-8000-000000000003'


def metadata():
    return {'set_id': '00000000-0000-4000-8000-000000000001',
            'action_id': '00000000-0000-4000-8000-000000000002',
            'content_hash': 'a' * 64, 'revision': 1, 'collection_revision': 1,
            'route_generation': 0, 'target_ids': [OWNER]}


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'execution.sqlite'
        self.now = 1_800_000_000.0
        self.journal = BeamExecutionJournal(self.path, OWNER, clock=lambda: self.now)
        self.addCleanup(self.journal.close)

    def test_completed_run_cannot_reserve_a_second_effect(self):
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'reserved')
        self.assertEqual(self.journal.finish_run(PEER, RUN, 'success'), 'success')
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'success')

    def reserve(self, run=RUN):
        self.assertEqual(self.journal.reserve_run(PEER, run, metadata()), 'reserved')

    def restart(self):
        self.journal.close()
        self.journal = BeamExecutionJournal(self.path, OWNER, clock=lambda: self.now)
        self.addCleanup(self.journal.close)

    def test_restart_never_resumes_an_unfinished_reservation(self):
        self.reserve()
        self.restart()
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'indeterminate')
        self.assertEqual(self.journal.audit_snapshot()[0]['status'], 'indeterminate')

    def test_step_is_reserved_before_effect_and_duplicate_never_reexecutes(self):
        self.reserve()
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 0, 'key'), 'reserved')
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 0, 'key'), 'indeterminate')
        self.assertEqual(self.journal.complete_step(PEER, RUN, 0, 'success'), 'success')
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 0, 'key'), 'success')
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 2, 'text'), 'reserved')
        self.restart()
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'indeterminate')

    def test_uncertain_step_cannot_be_finished_as_success(self):
        self.reserve()
        self.journal.reserve_step(PEER, RUN, 0, 'open_app')
        self.assertEqual(self.journal.finish_run(PEER, RUN, 'success'), 'indeterminate')

    def test_fatal_step_result_prevents_any_later_effect_or_final_success(self):
        for status in ('indeterminate', 'permission_denied', 'stale_action',
                       'unsupported_context', 'cancelled'):
            with self.subTest(status=status):
                run = str(uuid.uuid4())
                self.reserve(run)
                self.assertEqual(self.journal.reserve_step(PEER, run, 0, 'key'), 'reserved')
                self.assertEqual(self.journal.complete_step(PEER, run, 0, status), status)
                self.assertEqual(self.journal.reserve_step(PEER, run, 1, 'text'), status)
                self.assertEqual(self.journal.finish_run(PEER, run, 'success'), status)
                self.restart()
                self.assertEqual(self.journal.reserve_run(PEER, run, metadata()), status)

    def test_operational_failure_can_be_handled_by_a_following_result_branch(self):
        self.reserve()
        self.journal.reserve_step(PEER, RUN, 0, 'open_app')
        self.journal.complete_step(PEER, RUN, 0, 'failure')
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 1, 'if'), 'reserved')
        self.journal.complete_step(PEER, RUN, 1, 'success')
        self.assertEqual(self.journal.finish_run(PEER, RUN, 'success'), 'success')

    def test_cancel_before_reservation_prevents_a_later_effect(self):
        self.reserve()
        self.assertTrue(self.journal.cancel_run(PEER, RUN))
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 0, 'key'), 'cancelled')
        self.assertEqual(self.journal.finish_run(PEER, RUN, 'success'), 'cancelled')

    def test_cancel_during_uncertain_effect_stays_indeterminate(self):
        self.reserve()
        self.journal.reserve_step(PEER, RUN, 0, 'key')
        self.journal.cancel_run(PEER, RUN)
        self.assertEqual(self.journal.finish_run(PEER, RUN, 'cancelled'), 'indeterminate')

    def test_completed_effect_then_cancel_stops_later_steps(self):
        self.reserve()
        self.journal.reserve_step(PEER, RUN, 0, 'key')
        self.journal.complete_step(PEER, RUN, 0, 'success')
        self.journal.cancel_run(PEER, RUN)
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 1, 'text'), 'cancelled')
        self.assertEqual(self.journal.finish_run(PEER, RUN, 'success'), 'cancelled')

    def test_two_threads_cannot_both_reserve_the_same_run(self):
        outcomes = []
        barrier = threading.Barrier(3)
        def reserve():
            barrier.wait()
            outcomes.append(self.journal.reserve_run(PEER, RUN, metadata()))
        threads = [threading.Thread(target=reserve) for _ in range(2)]
        for thread in threads: thread.start()
        barrier.wait()
        for thread in threads: thread.join()
        self.assertCountEqual(outcomes, ['reserved', 'busy'])

    def test_cancel_racing_step_reservation_never_allows_the_next_effect(self):
        for _ in range(8):
            run = str(uuid.uuid4())
            self.reserve(run)
            barrier = threading.Barrier(3)
            outcomes = []
            def reserve():
                barrier.wait()
                outcomes.append(self.journal.reserve_step(PEER, run, 0, 'key'))
            def cancel():
                barrier.wait()
                self.journal.cancel_run(PEER, run)
            threads = [threading.Thread(target=reserve), threading.Thread(target=cancel)]
            for thread in threads: thread.start()
            barrier.wait()
            for thread in threads: thread.join()
            self.assertIn(outcomes[0], ('reserved', 'cancelled'))
            self.assertEqual(self.journal.reserve_step(PEER, run, 1, 'text'), 'cancelled')
            expected = 'indeterminate' if outcomes[0] == 'reserved' else 'cancelled'
            self.assertEqual(self.journal.finish_run(PEER, run, 'cancelled'), expected)

    def test_run_id_reuse_with_changed_content_is_denied(self):
        self.reserve()
        other = metadata(); other['content_hash'] = 'b' * 64
        self.assertEqual(self.journal.reserve_run(PEER, RUN, other), 'permission_denied')

    def test_audit_expires_without_reenabling_an_old_run(self):
        self.reserve()
        self.journal.finish_run(PEER, RUN, 'success')
        self.now += 7 * 24 * 60 * 60
        self.assertEqual(self.journal.audit_snapshot(), [])
        self.restart()
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'success')

    def test_ring_keeps_two_hundred_runs_without_evicting_receipts(self):
        self.reserve()
        self.journal.finish_run(PEER, RUN, 'success')
        for _ in range(200):
            run = str(uuid.uuid4())
            self.reserve(run)
            self.journal.finish_run(PEER, run, 'cancelled')
        rows = self.journal.audit_snapshot()
        self.assertEqual(len(rows), 200)
        self.assertNotIn(RUN, [row['run_id'] for row in rows])
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'success')

    def test_capacity_fails_closed_and_does_not_evict(self):
        with mock.patch('core.beam_execution.MAX_RECEIPTS', 1):
            self.reserve()
            self.journal.finish_run(PEER, RUN, 'success')
            with self.assertRaises(ExecutionStoreError):
                self.journal.reserve_run(PEER, str(uuid.uuid4()), metadata())
            self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'success')

    def test_only_allowlisted_safe_metadata_can_be_persisted(self):
        for key in ('text', 'key', 'url', 'path', 'title', 'label', 'trace'):
            unsafe = metadata(); unsafe[key] = 'private-payload-never-persist'
            with self.assertRaises(ExecutionStoreError):
                self.journal.reserve_run(PEER, RUN, unsafe)
        self.reserve()
        self.journal.reserve_step(PEER, RUN, 0, 'text')
        self.journal.complete_step(PEER, RUN, 0, 'success')
        self.journal.finish_run(PEER, RUN, 'success')
        row = self.journal.audit_snapshot()[0]
        self.assertEqual(row['steps'], [{'index': 0, 'kind': 'text', 'status': 'success'}])
        self.assertEqual(row['source_id'], PEER)
        self.assertIn('local_timestamp', row)
        self.assertIn('timezone', row)
        self.assertNotIn(b'private-payload-never-persist', self.path.read_bytes())

    def test_corruption_is_refused_without_resetting_receipts(self):
        self.journal.close()
        self.path.write_bytes(b'not a journal')
        with self.assertRaises(ExecutionStoreError):
            BeamExecutionJournal(self.path, OWNER)
        self.assertEqual(self.path.read_bytes(), b'not a journal')

    def test_another_live_instance_cannot_recover_active_work(self):
        self.reserve()
        with self.assertRaises(ExecutionStoreError):
            BeamExecutionJournal(self.path, OWNER)
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'busy')

    def test_storage_failure_never_authorises_effect(self):
        with mock.patch.object(self.journal, '_commit', side_effect=OSError('private path')):
            with self.assertRaisesRegex(ExecutionStoreError, '^Beam execution storage unavailable$'):
                self.journal.reserve_run(PEER, RUN, metadata())
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'reserved')

    def test_corrupt_audit_payload_is_never_returned(self):
        self.reserve()
        row = self.journal.audit_snapshot()[0]
        row['text'] = 'private content'
        self.journal._database.execute('UPDATE audit SET summary=?', (json.dumps(row),))
        with self.assertRaises(ExecutionStoreError):
            self.journal.audit_snapshot()

    def test_corrupt_receipt_metadata_is_refused_on_restart(self):
        self.reserve()
        bad = metadata(); bad['title'] = 'private title'
        self.journal._database.execute('UPDATE receipts SET metadata=?', (json.dumps(bad),))
        self.journal.close()
        with self.assertRaises(ExecutionStoreError):
            BeamExecutionJournal(self.path, OWNER)

    def test_missing_receipt_table_cannot_be_repaired_into_empty_history(self):
        self.reserve()
        self.journal.finish_run(PEER, RUN, 'success')
        self.journal._database.execute('DELETE FROM audit')
        self.journal._database.execute('DROP TABLE receipts')
        self.journal.close()
        with self.assertRaises(ExecutionStoreError):
            BeamExecutionJournal(self.path, OWNER)

    def test_deleted_journal_does_not_claim_a_durable_reservation(self):
        if os.name == 'nt':
            # Windows protects an open SQLite file against deletion before storage can disappear.
            with self.assertRaises(PermissionError):
                self.path.unlink()
            self.assertTrue(self.path.is_file())
            self.reserve()
            self.restart()
            self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'indeterminate')
        else:
            self.path.unlink()
            with self.assertRaises(ExecutionStoreError):
                self.journal.reserve_run(PEER, RUN, metadata())

    def test_deleted_database_after_close_cannot_reset_run_history(self):
        self.reserve()
        self.journal.finish_run(PEER, RUN, 'success')
        self.journal.close()
        self.path.unlink()
        with self.assertRaises(ExecutionStoreError):
            reopened = BeamExecutionJournal(self.path, OWNER)
            self.addCleanup(reopened.close)
        self.assertFalse(self.path.exists())

    def test_windows_timezone_name_does_not_make_generated_audit_invalid(self):
        class WindowsDateTime(datetime.datetime):
            @classmethod
            def fromtimestamp(cls, value, tz=None):
                return cls(2026, 10, 21, 12, 0,
                           tzinfo=datetime.timezone(datetime.timedelta(0), 'GMT Standard Time'))

            def astimezone(self, tz=None):
                return self

        with mock.patch('core.beam_execution.datetime.datetime', WindowsDateTime):
            self.reserve()
            self.assertEqual(self.journal.finish_run(PEER, RUN, 'success'), 'success')
            self.assertEqual(self.journal.audit_snapshot()[0]['timezone'], 'UTC+00:00')
        self.restart()
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'success')

    def test_failed_step_reservation_cannot_authorise_an_effect(self):
        self.reserve()
        with mock.patch.object(self.journal, '_commit', side_effect=OSError('private path')):
            with self.assertRaises(ExecutionStoreError):
                self.journal.reserve_step(PEER, RUN, 0, 'key')
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 0, 'key'), 'reserved')

    def test_invalid_step_and_result_payloads_are_refused(self):
        self.reserve()
        for index, kind in ((True, 'key'), (32, 'key'), (0, 'private step')):
            with self.assertRaises(ExecutionStoreError):
                self.journal.reserve_step(PEER, RUN, index, kind)
        with self.assertRaises(ExecutionStoreError):
            self.journal.finish_run(PEER, RUN, 'private error content')
