"""Slow native fixture gates; run explicitly, one module per process.

python -m unittest tools.tests.test_native_performance_budgets
Uses synthetic profiles, offscreen rendering and fake input destinations only.
The idle and Windows wakeup tests each require ten minutes; they do not touch installed Beamer.
Startup runs the committed startup probes and compares them with tools/weight_budgets.json.
"""
import json
import os
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import unittest

from tools.measure_idle_resources import (crash_report_snapshot, crash_report_changes, classify_crash_reports,
                                          startup_failures)
from tools.startup_probe import instructions_retired


ROOT = Path(__file__).resolve().parents[2]
BUDGETS = ROOT / 'tools' / 'weight_budgets.json'


def stop_process_tree(process):
    """Stop only the probe this test started, and the workers it spawned."""
    if sys.platform == 'win32':
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_while_progressing(command, **options):
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          start_new_session=True, **options) as process:
        retired = 0
        while True:
            try:
                stdout, stderr = process.communicate(timeout=120)
                break
            except subprocess.TimeoutExpired:
                previous, retired = retired, instructions_retired(process.pid)
                if retired - previous < 100_000_000:
                    stop_process_tree(process)
                    stdout, stderr = process.communicate()
                    break
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


class ProbeRunner(unittest.TestCase):
    def run_probe(self, script, *arguments):
        with tempfile.TemporaryDirectory(prefix='native-budget-') as folder:
            output = Path(folder) / 'result.json'
            before = crash_report_snapshot()
            process = subprocess.Popen([sys.executable, str(ROOT / 'tools' / script),
                                         *arguments, '--output', str(output)],
                                        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, start_new_session=True)
            timed_out = False
            try:
                try:
                    stdout, stderr = process.communicate(timeout=690)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    stop_process_tree(process)
                    stdout, stderr = process.communicate(timeout=10)
            finally:
                changes = crash_report_changes(before, crash_report_snapshot())
                crashes = classify_crash_reports(changes['new_files'], {process.pid}, parent_pids={process.pid})
                self.assertFalse(crashes['owned'], crashes)
            self.assertFalse(timed_out, 'Budget probe exceeded 690 seconds; its process group was stopped')
            self.assertEqual(process.returncode, 0, stdout + stderr)
            report = json.loads(output.read_text())
            self.assertFalse(report.get('worker_error'))
            self.assertFalse(report.get('budget_failures'))
            return report

    def idle(self, mode, backend=None, budget='idle_resource_budgets.json'):
        report = self.run_probe('measure_idle_resources.py', '--backend',
                                backend or ('mac' if sys.platform == 'darwin' else 'qt'), '--mode', mode,
                                '--seconds', '600', '--budget', str(ROOT / 'tools' / budget))
        self.assertEqual([row['mode'] for row in report['results']], [mode])
        return report


@unittest.skipUnless(sys.platform in ('darwin', 'linux'), 'PERF4 Mac and Linux executors')
class NativePerformanceBudgets(ProbeRunner):
    def test_hidden_idle_budget(self):
        self.idle('hidden')

    def test_shown_idle_budget(self):
        self.idle('shown')

    def test_completed_paint_budget(self):
        report = self.run_probe('measure_delivery.py',
                                'mac-frames' if sys.platform == 'darwin' else 'qt-frames')
        self.assertIsNone(report['displayed_fps'])
        self.assertGreaterEqual(report['result']['frames'], 120)

    def test_encrypted_crossing_acknowledgement_budget(self):
        report = self.run_probe('measure_delivery.py', 'loopback')
        self.assertEqual(len(report['acknowledgement_ms']), 200)


class WeightBudgets(ProbeRunner):
    """WEIGHT171: startup everywhere, and the Windows idle and wakeup budgets."""

    def startup_runs(self, runs=3, *, mac_launch=False):
        results = []
        with tempfile.TemporaryDirectory(prefix='native-bytecode-') as bytecode:
            for _ in range(runs):
                with tempfile.TemporaryDirectory(prefix='native-startup-') as folder:
                    folder = Path(folder)
                    before = crash_report_snapshot()
                    if sys.platform == 'darwin':
                        home = folder / 'home'
                        (home / 'Library/Application Support').mkdir(parents=True)
                        (home / 'tmp').mkdir()
                        environment = {**os.environ, 'HOME': str(home), 'CFFIXED_USER_HOME': str(home),
                                       'TMPDIR': str(home / 'tmp'), 'PYTHONHOME': sys.base_prefix,
                                       'PYTHONPATH': sysconfig.get_paths()['purelib'],
                                       'PYTHONPYCACHEPREFIX': bytecode}
                        environment.pop('PYTHONDONTWRITEBYTECODE', None)
                        (folder / 'out').mkdir()
                        command = [sys.executable, str(ROOT / 'tools/startup_probe.py'), '--child', '--source',
                                   str(ROOT), '--output', str(folder / 'out'), '--timing-only']
                        if mac_launch:
                            command.append('--launch-test')
                    else:
                        environment = None
                        command = [sys.executable, str(ROOT / 'tools/startup_qt_probe.py'),
                                   '--output', str(folder / 'out'), '--timing-only']
                    if sys.platform == 'darwin':
                        completed = run_while_progressing(command, cwd=folder, env=environment)
                    else:
                        completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                                                   text=True, timeout=120)
                    crashes = classify_crash_reports(
                        crash_report_changes(before, crash_report_snapshot())['new_files'], set(),
                        parent_pids={os.getpid()})
                    self.assertFalse(crashes['owned'], crashes)
                    self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                    results.append(json.loads((folder / 'out' / 'result.json').read_text()))
        return results

    def assert_startup_work(self):
        limit = json.loads(BUDGETS.read_text())['darwin/mac-startup-work']['instructions']
        results = self.startup_runs(mac_launch=True)
        for result in results:
            print('MAC_STARTUP_WORK=' + json.dumps({name: result[name] for name in (
                'instructions', 'pages_built', 'subprocesses', 'main_thread_sleeps', 'ready_seconds')}), flush=True)
        for result in results:
            self.assertTrue(result['window_visible'] and result['foreground_unchanged'], result)
            self.assertEqual(result['pages_built'], ['readiness'])
            self.assertEqual(result['subprocesses'], [])
            self.assertEqual(result['main_thread_sleeps'], [])
        for result in results[1:]:
            self.assertLessEqual(result['instructions'], limit)

    def test_startup_budget(self):
        if sys.platform == 'darwin':
            self.assert_startup_work()
            return
        key = f"{sys.platform}/qt"
        limits = json.loads(BUDGETS.read_text())['startup'].get(key)
        if limits is None:
            self.skipTest(f'No measured startup budget for {key}')
        results = self.startup_runs()
        # The median of three runs: one slow start on a busy host is not a regression.
        median = {field: statistics.median(run[field] for run in results) for field in limits}
        self.assertEqual(startup_failures(median, limits), [], results)

    @unittest.skipUnless(sys.platform == 'win32', 'The wakeup counters read Windows thread tables')
    def test_windows_hidden_idle_budget(self):
        self.idle('hidden')

    @unittest.skipUnless(sys.platform == 'win32', 'The wakeup counters read Windows thread tables')
    def test_windows_shown_idle_budget(self):
        self.idle('shown')

    @unittest.skipUnless(sys.platform == 'win32', 'The wakeup counters read Windows thread tables')
    def test_windows_wakeup_budget(self):
        try:
            self.idle('hidden', backend='qt-wakeups', budget='weight_budgets.json')
        except AssertionError as failure:
            # The real drop helper needs the interactive desktop; an SSH session has none.
            if 'No interactive shell' in str(failure) or 'real drop helper' in str(failure):
                self.skipTest('Run in the interactive desktop session: the drop helper needs its shell')
            raise


if __name__ == '__main__':
    unittest.main()
