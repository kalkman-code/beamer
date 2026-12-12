"""Resource arithmetic is testable without importing either native GUI toolkit."""
import importlib
from types import SimpleNamespace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import measure_idle_resources as probe


class IdleResourceProbeTests(unittest.TestCase):
    def test_crash_gate_uses_worker_pid_and_classifies_unknown_reports_separately(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(dir=root / 'docs') as folder:
            folder = Path(folder)
            (folder / 'ours.ips').write_text('{"app_name":"Python"}\n{"pid":11}')
            (folder / 'other.ips').write_text('{"app_name":"maild"}\n{"pid":22}')
            (folder / 'unknown.ips').write_text('incomplete report')
            with patch.object(probe, 'diagnostic_reports_path', return_value=folder):
                result = probe.classify_crash_reports(['ours.ips', 'other.ips', 'unknown.ips'], {11})
            self.assertEqual(result, dict(owned=['ours.ips'], unrelated=['other.ips'],
                                          unknown=['unknown.ips']))
            (folder / 'child.ips').write_text('{"app_name":"Python"}\n{"pid":33,"parentPid":11}')
            with patch.object(probe, 'diagnostic_reports_path', return_value=folder):
                self.assertEqual(probe.classify_crash_reports(['child.ips'], set(), parent_pids={11}),
                                 dict(owned=['child.ips'], unrelated=[], unknown=[]))

    def test_crash_snapshot_ignores_in_progress_reports_and_other_files(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in ('complete.ips', '.in-progress.ips', 'unrelated.log'):
                (folder / name).write_text('synthetic')
            with patch.object(probe, 'diagnostic_reports_path', return_value=folder), \
                    patch.object(probe.sys, 'platform', 'darwin'):
                self.assertEqual(set(probe.crash_report_snapshot()), {'complete.ips'})

    def test_installed_measurement_includes_explicit_drop_helpers_and_lifetime_peak(self):
        process = dict(pid=11, path='C:/installed/Beamer.exe', started='123',
                       cpu_seconds=20, rss_bytes=100, lifetime_peak_rss_bytes=150)
        helper = dict(pid=12, path='C:/installed/BeamerDropHelper.exe', started='456',
                      cpu_seconds=3, rss_bytes=40, lifetime_peak_rss_bytes=70)
        with patch.object(probe, 'installed_sample', side_effect=[
                [process, helper], [dict(process, cpu_seconds=20.2), dict(helper, cpu_seconds=3.1)]]), \
                patch.object(probe.time, 'monotonic', side_effect=[0, 0, 5]), \
                patch.object(probe.time, 'sleep'):
            result = probe.measure_installed(SimpleNamespace(pid=[11, 12], seconds=5, sample_seconds=5))
        self.assertAlmostEqual(result['cpu_one_core_percent'], 6)
        self.assertEqual(result['rss_max_bytes'], 140)
        self.assertEqual(result['samples'][0]['processes'][1]['lifetime_peak_rss_bytes'], 70)

    def test_fixture_budget_rejects_an_inactive_shown_measurement(self):
        row = dict(mode='shown', settings_active=False, duration_seconds=600,
                   visibility_samples=[False], visibility_events=[],
                   cpu_one_core_percent=.01, rss_start_bytes=100, rss_end_bytes=100,
                   rss_max_bytes=100, counts={'window_refreshes': 0})
        limits = {'win32/qt': dict(min_seconds=599, cpu_one_core_percent=.5,
                                  rss_max_bytes=200, rss_growth_bytes=8, window_refreshes=0)}
        failures = probe.budget_failures(dict(platform='win32', backend='qt', results=[row]), limits)
        self.assertTrue(any('visibility' in failure for failure in failures), failures)

    def test_fixture_budget_requires_visibility_and_event_timer_measurements_per_platform(self):
        budget_path = Path(__file__).resolve().parents[2] / 'tools' / 'idle_resource_budgets.json'
        budgets = json.loads(budget_path.read_text())
        self.assertEqual(set(budgets), {'darwin/mac', 'win32/qt', 'linux/qt'})
        for key, event_counter in (('darwin/mac', 'status_timer_fires'),
                                   ('win32/qt', 'ui_timer_fires'), ('linux/qt', 'ui_timer_fires')):
            self.assertIn(event_counter, budgets[key])
            platform, backend = key.split('/')
            counters = {name: 0 for name in budgets[key]
                        if name not in {'min_seconds', 'cpu_one_core_percent', 'rss_max_bytes',
                                        'rss_growth_bytes'}}
            row = dict(mode='shown', settings_active=True, duration_seconds=600,
                       visibility_samples=[True], visibility_events=[],
                       cpu_one_core_percent=.01, rss_start_bytes=100, rss_end_bytes=100,
                       rss_max_bytes=100, counts=counters)
            report = dict(platform=platform, backend=backend, results=[row])
            self.assertEqual(probe.budget_failures(report, budgets), [])
            row['counts'][event_counter] = 1
            self.assertTrue(any(event_counter in failure
                                for failure in probe.budget_failures(report, budgets)))

    def test_fixture_budget_rejects_missing_visibility_measurement(self):
        row = dict(mode='shown', duration_seconds=600, cpu_one_core_percent=.01,
                   rss_start_bytes=100, rss_end_bytes=100, rss_max_bytes=100,
                   counts={'window_refreshes': 0, 'ui_timer_fires': 0})
        failures = probe.budget_failures(dict(platform='win32', backend='qt', results=[row]),
                                         {'win32/qt': dict(min_seconds=599, cpu_one_core_percent=.5,
                                                           rss_max_bytes=200, rss_growth_bytes=8,
                                                           window_refreshes=0, ui_timer_fires=0)})
        self.assertTrue(any('visibility' in failure for failure in failures), failures)

    def test_fixture_budget_rejects_visibility_drift_during_measurement(self):
        row = dict(mode='shown', settings_active=True, visibility_samples=[True, False, True],
                   visibility_events=['Hide', 'Show'], duration_seconds=600,
                   cpu_one_core_percent=.01, rss_start_bytes=100, rss_end_bytes=100,
                   rss_max_bytes=100, counts={'window_refreshes': 0, 'ui_timer_fires': 0})
        failures = probe.budget_failures(dict(platform='win32', backend='qt', results=[row]),
                                         {'win32/qt': dict(min_seconds=599, cpu_one_core_percent=.5,
                                                           rss_max_bytes=200, rss_growth_bytes=8,
                                                           window_refreshes=0, ui_timer_fires=0)})
        self.assertTrue(any('visibility' in failure for failure in failures), failures)

    def test_contextless_source_timer_callbacks_are_counted_during_measurement(self):
        root = Path(__file__).resolve().parents[2]
        counts = {'ui_timer_fires': 0}
        sources = {}
        measuring = [False]

        context = object()

        def original(*args):
            self.assertEqual(args[0], 1)
            if len(args) == 3:
                self.assertIs(args[1], context)
            return args[-1]()

        def schedule():
            tracked = probe.track_app_single_shot(original, root, counts, sources,
                                                  lambda: measuring[0])
            return tracked(1, lambda: 'fired')

        self.assertEqual(schedule(), 'fired')
        self.assertEqual(counts['ui_timer_fires'], 0)
        measuring[0] = True
        self.assertEqual(schedule(), 'fired')
        self.assertEqual(counts['ui_timer_fires'], 1)
        self.assertEqual(sum(sources.values()), 1)

        def schedule_with_context():
            tracked = probe.track_app_single_shot(original, root, counts, sources,
                                                  lambda: measuring[0])
            return tracked(1, context, lambda: 'context-fired')

        self.assertEqual(schedule_with_context(), 'context-fired')
        self.assertEqual(counts['ui_timer_fires'], 2)
        self.assertEqual(sum(sources.values()), 2)

    def test_fixture_budget_counters_cannot_override_resource_measurements(self):
        row = dict(mode='hidden', duration_seconds=600, cpu_one_core_percent=40,
                   rss_start_bytes=100, rss_end_bytes=100, rss_max_bytes=100,
                   counts={'cpu_one_core_percent': 0})
        with self.assertRaisesRegex(ValueError, 'counter'):
            probe.budget_failures(dict(platform='win32', backend='qt', results=[row]),
                                  {'win32/qt': dict(min_seconds=599, cpu_one_core_percent=.5)})

    @unittest.skipUnless(sys.platform == 'darwin', 'Mac diagnostic report location')
    def test_synthetic_home_cannot_hide_real_diagnostic_reports(self):
        import pwd
        with patch.object(Path, 'home', return_value=Path('/synthetic/home')):
            self.assertEqual(probe.diagnostic_reports_path(),
                             Path(pwd.getpwuid(os.getuid()).pw_dir) / 'Library/Logs/DiagnosticReports')

    def test_installed_measurement_uses_process_deltas_and_retains_samples(self):
        def row(pid, cpu, rss):
            return dict(pid=pid, path='C:/installed/Beamer.exe', started='123',
                        cpu_seconds=cpu, rss_bytes=rss)

        snapshots = [[row(11, 20, 100), row(12, 5, 40)],
                     [row(11, 20.2, 110), row(12, 5.05, 45)],
                     [row(11, 20.3, 105), row(12, 5.1, 40)]]
        args = SimpleNamespace(pid=[11, 12], seconds=10, sample_seconds=5)
        with patch.object(probe, 'installed_sample', side_effect=snapshots), \
                patch.object(probe.time, 'monotonic', side_effect=[0, 0, 5, 5, 10]), \
                patch.object(probe.time, 'sleep'):
            result = probe.measure_installed(args)
        self.assertAlmostEqual(result['cpu_one_core_percent'], 4)
        self.assertEqual(result['duration_seconds'], 10)
        self.assertEqual((result['rss_start_bytes'], result['rss_end_bytes'], result['rss_max_bytes']),
                         (140, 145, 155))
        self.assertEqual(len(result['samples']), 3)
        self.assertEqual(result['samples'][1]['processes'], snapshots[1])

    def test_installed_measurement_rejects_restarts_missing_pids_and_counter_resets(self):
        initial = dict(pid=11, path='C:/installed/Beamer.exe', started='123',
                       cpu_seconds=20, rss_bytes=100)
        for changed in ([], [{**initial, 'started': '456'}],
                        [{**initial, 'path': 'C:/other/Beamer.exe'}],
                        [{**initial, 'cpu_seconds': 1}]):
            with self.subTest(changed=changed), \
                    patch.object(probe, 'installed_sample', side_effect=[[initial], changed]), \
                    patch.object(probe.time, 'monotonic', side_effect=[0, 0, 5]), \
                    patch.object(probe.time, 'sleep'):
                with self.assertRaises(ValueError):
                    probe.measure_installed(SimpleNamespace(pid=[11], seconds=5, sample_seconds=5))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows process reader')
    def test_installed_reader_requests_only_explicit_pids_without_a_console(self):
        completed = subprocess.CompletedProcess([], 0, stdout='[{"pid":11}]')
        with patch.object(probe.subprocess, 'run', return_value=completed) as run:
            self.assertEqual(probe.installed_sample([11, 12]), [{'pid': 11}])
        command = run.call_args.args[0]
        self.assertIn('-NonInteractive', command)
        self.assertIn('Get-Process -Id 11,12', command[-1])
        self.assertIn('[System.Text.UTF8Encoding]::new($false)', command[-1])
        self.assertEqual(run.call_args.kwargs['encoding'], 'utf-8')
        self.assertTrue(run.call_args.kwargs['check'])
        self.assertTrue(run.call_args.kwargs['creationflags'])

    def test_installed_cli_rejects_unsafe_pid_and_synthetic_budget_combinations(self):
        for arguments in (['--backend', 'installed-win'],
                          ['--backend', 'installed-win', '--pid', '-1'],
                          ['--backend', 'installed-win', '--pid', '11', '--pid', '11'],
                          ['--backend', 'installed-win', '--pid', '11', '--budget', 'budgets.json'],
                          ['--backend', 'installed-win', '--pid', '11', '--worker'],
                          ['--backend', 'qt', '--pid', '11']):
            with self.subTest(arguments=arguments), \
                    patch.object(sys, 'argv', ['probe', '--output', 'unused.json', *arguments]), \
                    patch.object(sys, 'platform', 'win32'), patch.object(sys, 'stderr'), \
                    patch.object(probe, 'measure_installed') as measure:
                with self.assertRaises(SystemExit) as stopped:
                    probe.main()
                self.assertEqual(stopped.exception.code, 2)
                measure.assert_not_called()

    def test_importing_probe_does_not_import_native_gui(self):
        before = set(sys.modules)
        importlib.reload(probe)
        self.assertFalse({"AppKit", "Foundation", "Quartz", "PySide6"} & (set(sys.modules) - before))

    def test_reports_one_core_cpu_and_sampled_current_rss(self):
        with patch.object(probe.time, "monotonic", side_effect=[10, 10, 15, 20]), \
                patch.object(probe.time, "process_time", side_effect=[2, 2, 2.1, 2.25]), \
                patch.object(probe, "resident_bytes", side_effect=[100, 120, 90]):
            samples = probe.Samples()
            for _ in range(3):
                samples.take()
        result = samples.result({"window_refreshes": 0})
        self.assertEqual(result["duration_seconds"], 10)
        self.assertEqual(result["cpu_one_core_percent"], 2.5)
        self.assertEqual((result["rss_start_bytes"], result["rss_end_bytes"], result["rss_max_bytes"]),
                         (100, 90, 120))
        self.assertEqual(result["samples"][1]["elapsed_seconds"], 5)

    def test_counted_call_preserves_result_and_arguments(self):
        counts = {"refreshes": 0}
        counted = probe.count_call(counts, "refreshes", lambda value, *, extra: value + extra)
        self.assertEqual(counted(4, extra=3), 7)
        self.assertEqual(counts["refreshes"], 1)

    def test_backend_guard_raises_instead_of_starting_service(self):
        with self.assertRaisesRegex(RuntimeError, "must not start a backend"):
            probe.forbidden()

    def test_budget_rejects_cpu_memory_growth_and_idle_refresh_regressions(self):
        report = {'schema': 1, 'backend': 'mac', 'platform': 'darwin',
                  'results': [dict(mode='hidden', settings_active=False,
                                   visibility_samples=[False], visibility_events=[],
                                   duration_seconds=600, cpu_one_core_percent=.02,
                                   rss_start_bytes=400, rss_end_bytes=401, rss_max_bytes=402,
                                   counts={'window_refreshes': 0, 'status_timer_fires': 0})]}
        limits = {'darwin/mac': dict(min_seconds=599, cpu_one_core_percent=1,
                                    rss_max_bytes=512, rss_growth_bytes=8,
                                    window_refreshes=0, status_timer_fires=0)}
        self.assertEqual(probe.budget_failures(report, limits), [])
        row = report['results'][0]
        for field, bad in (('duration_seconds', 5), ('cpu_one_core_percent', 2),
                           ('rss_max_bytes', 513), ('rss_end_bytes', 409)):
            original = row[field]
            row[field] = bad
            self.assertTrue(probe.budget_failures(report, limits), field)
            row[field] = original
        row['counts']['status_timer_fires'] = 1
        self.assertTrue(probe.budget_failures(report, limits))

    def test_unknown_platform_does_not_inherit_an_unmeasured_budget(self):
        with self.assertRaisesRegex(ValueError, 'No measured budget'):
            probe.budget_failures({'backend': 'qt', 'platform': 'unknown', 'results': []}, {})
        with self.assertRaisesRegex(ValueError, 'No completed measurements'):
            probe.budget_failures({'backend': 'qt', 'platform': 'win32', 'results': []}, {'win32/qt': {}})

    def test_old_report_rewrites_are_distinct_from_new_crash_files(self):
        before = {'old-apple.ips': 1}
        self.assertEqual(probe.crash_report_changes(before, {'old-apple.ips': 2}),
                         {'new_files': [], 'rewritten_files': ['old-apple.ips']})
        changed = probe.crash_report_changes(before, {'old-apple.ips': 1, 'Python-new.ips': 3})
        self.assertEqual(changed['new_files'], ['Python-new.ips'])
        self.assertEqual(changed['rewritten_files'], [])

    def test_missing_or_malformed_worker_output_fails_and_retains_a_report(self):
        root = Path(__file__).resolve().parents[2]
        for malformed in (False, True):
            with self.subTest(malformed=malformed), tempfile.TemporaryDirectory(dir=root / 'docs') as folder:
                output = Path(folder) / 'report.json'

                def worker(command, **kwargs):
                    if malformed:
                        Path(command[command.index('--output') + 1]).write_text('{')
                    return 0, 123

                argv = ['probe', '--backend', 'qt', '--root', str(root), '--output', str(output),
                        '--mode', 'hidden', '--source-sha', 'synthetic-fixture']
                with patch.object(sys, 'argv', argv), patch.object(probe, 'run_worker', side_effect=worker), \
                        patch.object(probe, 'crash_report_snapshot', return_value={}):
                    with self.assertRaises(SystemExit) as stopped:
                        probe.main()
                self.assertEqual(stopped.exception.code, 1)
                self.assertTrue(json.loads(output.read_text())['worker_error'])
