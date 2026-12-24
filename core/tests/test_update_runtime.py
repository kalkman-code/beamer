import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core.update_runtime import InstallJob
from core.tests import made_up_time


@made_up_time.each_test
class UpdateRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.queue = []
        self.events = []
        self.asset = SimpleNamespace(path='synthetic', version='1.6.0', sha256='a' * 64, cleanup=Mock())
        self.prepared = SimpleNamespace(launch=Mock(return_value=True), cleanup=Mock())
        self.prepare = Mock(return_value=self.prepared)
        self.quit = Mock()
        self.download = Mock(return_value=self.asset)
        self.job = InstallJob('1.6.0', 'darwin', prepare=self.prepare, download=self.download,
            dispatch=self.queue.append, changed=lambda state: self.events.append(state), quit=self.quit)

    def finish(self):
        self.job._worker.join(2)
        self.assertFalse(self.job._worker.is_alive())
        while self.queue:
            self.queue.pop(0)()

    def test_success_prepares_and_launches_off_thread_before_normal_quit(self):
        threads = []
        def launch():
            threads.append(threading.current_thread())
            return True
        self.prepared.launch.side_effect = launch
        self.assertTrue(self.job.start())
        self.finish()
        self.prepare.assert_called_once_with(self.asset)
        self.prepared.launch.assert_called_once()
        self.assertIsNot(threads[0], threading.current_thread())
        self.asset.cleanup.assert_called_once()
        self.prepared.cleanup.assert_not_called()
        self.quit.assert_called_once()
        self.assertEqual(self.events, ['downloading', 'verifying', 'installing'])
        self.assertFalse(self.job.running)

    def test_launch_failure_keeps_the_app_open_and_cleans_private_stage(self):
        error = OSError('synthetic launch refusal')
        self.prepared.launch.side_effect = error
        with self.assertLogs('core.update_runtime', level='ERROR') as logged:
            self.job.start()
            self.finish()
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [('core.update_runtime', 'ERROR', 'The requested update could not be prepared or started', (), OSError, error)])
        self.quit.assert_not_called()
        self.prepared.cleanup.assert_called_once()
        self.asset.cleanup.assert_called_once()
        self.assertEqual(self.events[-1], 'failed')
        self.assertFalse(self.job.running)

    def test_cancel_during_prepare_prevents_launch_and_quit(self):
        entered, release = threading.Event(), threading.Event()
        def prepare(_asset):
            entered.set()
            release.wait(2)
            return self.prepared
        self.prepare.side_effect = prepare
        self.job.start()
        self.assertTrue(entered.wait(1))
        self.job.cancel()
        release.set()
        self.finish()
        self.prepared.launch.assert_not_called()
        self.quit.assert_not_called()
        self.prepared.cleanup.assert_called_once()
        self.asset.cleanup.assert_called_once()

    def test_second_click_cannot_start_another_download(self):
        entered, release = threading.Event(), threading.Event()
        def download(*_args, **_kwargs):
            entered.set()
            release.wait(2)
            return self.asset
        self.download.side_effect = download
        self.job.start()
        self.assertTrue(entered.wait(1))
        self.assertFalse(self.job.start())
        release.set()
        self.finish()
        self.download.assert_called_once()

    def test_prepare_refusal_and_download_error_never_quit(self):
        self.prepare.return_value = None
        with self.assertLogs('core.update_runtime', level='ERROR') as logged:
            self.job.start()
            self.finish()
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], str(r.exc_info[1])) for r in logged.records],
                         [('core.update_runtime', 'ERROR', 'The requested update could not be prepared or started', (), OSError,
                           'This installation cannot be updated automatically')])
        traceback = logged.records[0].exc_info[2]
        while traceback.tb_next is not None:
            traceback = traceback.tb_next
        self.assertIs(traceback.tb_frame.f_code, InstallJob._run.__code__)
        self.quit.assert_not_called()
        self.assertEqual(self.events[-1], 'failed')
        self.asset.cleanup.assert_called_once()

    def test_helper_without_a_positive_ready_result_never_quits(self):
        self.prepared.launch.return_value = False
        with self.assertLogs('core.update_runtime', level='ERROR') as logged:
            self.job.start()
            self.finish()
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], str(r.exc_info[1])) for r in logged.records],
                         [('core.update_runtime', 'ERROR', 'The requested update could not be prepared or started', (), OSError,
                           'The verified update helper did not report readiness')])
        traceback = logged.records[0].exc_info[2]
        while traceback.tb_next is not None:
            traceback = traceback.tb_next
        self.assertIs(traceback.tb_frame.f_code, InstallJob._run.__code__)
        self.quit.assert_not_called()
        self.prepared.cleanup.assert_called_once()
        self.assertEqual(self.events[-1], 'failed')

    def test_cancel_before_queued_completion_never_calls_closed_ui(self):
        self.job.start()
        self.job._worker.join(2)
        self.assertFalse(self.job._worker.is_alive())
        self.job.cancel()
        self.finish()
        self.quit.assert_not_called()
        self.assertEqual(self.events, ['downloading'])

    def test_normal_quit_waits_for_prepare_cleanup_before_terminating(self):
        entered, release = threading.Event(), threading.Event()
        order = []
        def prepare(_asset):
            entered.set()
            release.wait(2)
            return self.prepared
        self.prepare.side_effect = prepare
        self.prepared.cleanup.side_effect = lambda: order.append('cleanup')
        final_quit = Mock(side_effect=lambda: order.append('quit'))
        self.job.start()
        self.assertTrue(entered.wait(1))
        self.assertTrue(self.job.defer_quit(final_quit))
        final_quit.assert_not_called()
        release.set()
        self.finish()
        self.prepared.launch.assert_not_called()
        self.assertEqual(order, ['cleanup', 'quit'])
        self.assertFalse(self.job.defer_quit(final_quit))

    def test_quit_during_helper_readiness_waits_for_worker_completion(self):
        entered, release = threading.Event(), threading.Event()
        def launch():
            entered.set()
            release.wait(2)
            return True
        self.prepared.launch.side_effect = launch
        final_quit = Mock()
        self.job.start()
        self.assertTrue(entered.wait(1))
        self.assertTrue(self.job.defer_quit(final_quit))
        final_quit.assert_not_called()
        release.set()
        self.finish()
        final_quit.assert_called_once()
        self.prepared.cleanup.assert_not_called()


if __name__ == '__main__':
    unittest.main()
