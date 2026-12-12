"""The CPU, memory, startup and Windows wakeup budgets are pure data plus arithmetic.

These tests hold on any host. The ten-minute native measurements that fill the
budgets run through tools/tests/test_native_performance_budgets.py.
"""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from tools import measure_idle_resources as probe

TOOLS = Path(__file__).resolve().parents[2] / 'tools'
IDLE = json.loads((TOOLS / 'idle_resource_budgets.json').read_text())
WEIGHT = json.loads((TOOLS / 'weight_budgets.json').read_text())
MIB = 1 << 20


class IdleBudgetRatchetTests(unittest.TestCase):
    """Idle ceilings only ever go down."""

    def test_idle_budgets_are_not_loosened(self):
        ceilings = {'darwin/mac': 512 * MIB, 'linux/qt': 256 * MIB, 'win32/qt': 256 * MIB}
        self.assertEqual(set(IDLE), set(ceilings))
        for key, limits in IDLE.items():
            with self.subTest(key):
                self.assertLessEqual(limits['cpu_one_core_percent'], 0.5)
                self.assertLessEqual(limits['rss_max_bytes'], ceilings[key])
                self.assertLessEqual(limits['rss_growth_bytes'], 8 * MIB)
                self.assertGreaterEqual(limits['min_seconds'], 599)
                for name, value in limits.items():
                    if name.endswith(('_refreshes', '_fires')):
                        self.assertEqual(value, 0, name)

    def test_weight_budgets_are_not_loosened(self):
        wakeups = WEIGHT['win32/qt-wakeups']
        self.assertLessEqual(wakeups['cpu_one_core_percent'], 0.5)
        self.assertLessEqual(wakeups['rss_max_bytes'], 256 * MIB)
        self.assertGreaterEqual(wakeups['min_seconds'], 599)
        self.assertEqual(wakeups['window_refreshes'], 0)
        self.assertIn('native_timer_events_per_s', wakeups)
        ready = {'darwin/mac': 4, 'win32/qt': 4}
        for key, limits in WEIGHT['startup'].items():
            with self.subTest(key):
                self.assertLessEqual(limits.get('indicator_seconds', 0), 2)
                self.assertLessEqual(limits['ready_seconds'], ready[key])


class StartupBudgetTests(unittest.TestCase):
    def test_every_native_platform_has_a_startup_budget(self):
        self.assertEqual(set(WEIGHT['startup']), {'darwin/mac', 'win32/qt'})

    def test_startup_within_budget_passes(self):
        limits = WEIGHT['startup']['win32/qt']
        result = dict(indicator_seconds=limits['indicator_seconds'] / 2,
                      ready_seconds=limits['ready_seconds'] / 2)
        self.assertEqual(probe.startup_failures(result, limits), [])

    def test_each_startup_ceiling_is_enforced(self):
        for key, limits in WEIGHT['startup'].items():
            for field in limits:
                with self.subTest(key=key, field=field):
                    result = {name: 0.1 for name in limits}
                    result[field] = limits[field] + 0.001
                    failures = probe.startup_failures(result, limits)
                    self.assertEqual(len(failures), 1, failures)
                    self.assertIn(field, failures[0])

    def test_missing_or_invalid_startup_numbers_fail(self):
        limits = WEIGHT['startup']['darwin/mac']
        for bad in (None, float('nan'), -1, 'fast'):
            with self.subTest(bad=bad):
                self.assertTrue(probe.startup_failures(dict(ready_seconds=bad), limits))
        self.assertTrue(probe.startup_failures({}, limits))

    def test_incomplete_or_errored_startup_fails(self):
        limits = WEIGHT['startup']['darwin/mac']
        result = dict(ready_seconds=.1)
        self.assertTrue(probe.startup_failures(dict(result, complete=False), limits))
        self.assertTrue(probe.startup_failures(dict(result, errors=['boom']), limits))
        self.assertEqual(probe.startup_failures(dict(result, complete=True, errors=[]), limits), [])


class WakeupBudgetTests(unittest.TestCase):
    def row(self, **counts):
        base = dict(window_refreshes=0)
        base.update({name: 0 for name in WEIGHT['win32/qt-wakeups']
                     if name.endswith('_per_s')})
        base.update(counts)
        return dict(mode='hidden', settings_active=False, duration_seconds=600,
                    visibility_samples=[False], visibility_events=[],
                    cpu_one_core_percent=.01, rss_start_bytes=100, rss_end_bytes=100,
                    rss_max_bytes=100, counts=base)

    def failures(self, row):
        return probe.budget_failures(dict(platform='win32', backend='qt-wakeups', results=[row]), WEIGHT)

    def test_quiet_process_passes(self):
        self.assertEqual(self.failures(self.row()), [])

    def test_wakeup_rate_over_budget_fails(self):
        ceiling = WEIGHT['win32/qt-wakeups']['context_switches_per_s']
        failures = self.failures(self.row(context_switches_per_s=ceiling + 0.01))
        self.assertTrue(any('context_switches_per_s' in failure for failure in failures), failures)

    def test_missing_wakeup_measurement_fails(self):
        row = self.row()
        del row['counts']['context_switches_per_s']
        self.assertTrue(any('context_switches_per_s' in failure for failure in self.failures(row)))

    def test_wakeup_backend_is_windows_only(self):
        argv = ['probe', '--backend', 'qt-wakeups', '--output', 'unused.json']
        with patch.object(probe.sys, 'platform', 'darwin'), patch.object(probe.sys, 'argv', argv):
            with self.assertRaises(SystemExit) as raised:
                probe.main()
        self.assertEqual(raised.exception.code, 2)

    def test_thread_switch_parser_reads_the_wmi_table(self):
        def powershell(_command, stdout, **_options):
            self.assertIsNot(stdout, subprocess.PIPE, 'a pipe would start reader threads')
            stdout.write('11 500\n12 7\n\n')

        with patch.object(probe.subprocess, 'run', side_effect=powershell), \
                patch.object(probe.subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True):
            self.assertEqual(probe.thread_switches(99), {11: 500, 12: 7})


if __name__ == '__main__':
    unittest.main()
