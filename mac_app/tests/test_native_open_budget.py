import subprocess
import sys
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for entry in (str(ROOT), str(ROOT / "mac_app"), str(Path(__file__).resolve().parent)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

if not __package__:
    import tcc_guard  # noqa: F401
    import automation_guard  # noqa: F401

import AppKit
import objc

AppKit.NSApplication.sharedApplication()

import desktop_context_mac as context
from bridge_fakes import FakeClock, FakeQuartz, make_config, quiet_logger, stop_controller
from test_bridge import FakeLink, bring_up, make_controller
from wake import WakingController
from core.tests import waiting


class CountingTapQuartz(FakeQuartz):
    kCGSessionEventTap = kCGAnnotatedSessionEventTap = 1
    kCGTailAppendEventTap = 1
    kCGEventTapOptionDefault = 0
    kCGEventTapOptionListenOnly = 1
    kCFRunLoopCommonModes = "common"

    def __init__(self, *, source=True):
        self.source = source
        self.taps = set()
        self.sources = set()
        self.opened = 0

    @staticmethod
    def CGEventMaskBit(kind):
        return 1 << kind

    def CGEventTapCreate(self, *_args):
        self.opened += 1
        self.taps.add(self.opened)
        return self.opened

    def CFMachPortCreateRunLoopSource(self, _allocator, tap, _order):
        return ("source", tap) if self.source else None

    def CFMachPortInvalidate(self, tap):
        self.taps.remove(tap)

    def CFRunLoopGetCurrent(self):
        return "loop"

    def CFRunLoopAddSource(self, _loop, source, _mode):
        self.sources.add(source)

    def CFRunLoopRemoveSource(self, _loop, source, _mode):
        self.sources.remove(source)

    def CFRunLoopRun(self):
        pass


class EventTapReleaseTests(unittest.TestCase):
    def controller(self, quartz):
        controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        controller.quartz = quartz
        controller._return_local = mock.Mock()
        controller.logger = mock.Mock()
        return controller

    def test_every_ended_capture_gives_back_its_taps(self):
        for source in (True, False):
            with self.subTest(source=source):
                quartz = CountingTapQuartz(source=source)
                controller = self.controller(quartz)
                for _ in range(12):
                    controller._input_thread_entry()
                    self.assertFalse(controller.input_ready)
                self.assertGreaterEqual(quartz.opened, 12)
                self.assertEqual(quartz.taps, set())
                self.assertEqual(quartz.sources, set())

    def test_repeated_capture_retries_keep_no_finished_threads(self):
        controller = self.controller(CountingTapQuartz())
        before = len(controller.threads)
        for _ in range(12):
            self.assertTrue(controller.start_input_capture())
            for thread in tuple(controller.threads[before:]):
                thread.join(waiting.HANG_SECONDS)
        self.assertLessEqual(len(controller.threads), before + 2)


class PermissionProbeBudgetTests(unittest.TestCase):
    def probes(self, page):
        from test_window_geometry import offscreen_control_window
        import kvm_bridge_app

        with ExitStack() as stack:
            with objc.autorelease_pool():
                control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
                control._permission_probe_fn = None
                control.page = page
                now = [1000.0]
                started = []

                class InlineThread:
                    def __init__(self, *, target, name, daemon):
                        self.key = name

                    def start(self):
                        started.append(self.key)
                        control._fresh_probe_inflight.discard("input_monitoring")
                        control._fresh_probe_results["input_monitoring"] = now[0], False

                with mock.patch.object(control.window, "isVisible", return_value=True), \
                        mock.patch.object(kvm_bridge_app.time, "monotonic", side_effect=lambda: now[0]), \
                        mock.patch.object(kvm_bridge_app.threading, "Thread", InlineThread):
                    for _ in range(600):
                        control._fresh_probe_state("input_monitoring", "denied")
                        now[0] += 1
                return len(started)

    def test_ten_minutes_on_another_page_start_few_probes(self):
        self.assertLessEqual(self.probes("design"), 21)

    def test_the_permissions_page_still_notices_a_grant_within_two_seconds(self):
        self.assertGreaterEqual(self.probes("readiness"), 299)

    def test_coming_to_the_front_checks_again_at_once_on_any_page(self):
        from test_window_geometry import offscreen_control_window
        import kvm_bridge_app

        with ExitStack() as stack:
            with objc.autorelease_pool():
                control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
                control._permission_probe_fn = None
                control.page = "design"
                service = mock.Mock()
                control._fresh_probe_results["input_monitoring"] = kvm_bridge_app.time.monotonic(), False
                with mock.patch.object(control.window, "isVisible", return_value=True), \
                        mock.patch.object(control, "refresh"), \
                        mock.patch.object(control.controller, "audio_service", service, create=True), \
                        mock.patch.object(kvm_bridge_app.threading, "Thread") as thread:
                    control._fresh_probe_state("input_monitoring", "denied")
                    thread.assert_not_called()
                    control.recheck_permissions()
                    service.recheck_permissions.assert_called_once_with()
                    self.assertIs(control._fresh_probe_state("input_monitoring", "denied"), False)
                    thread.assert_called_once()

    def test_audio_checks_use_the_background_rate_away_from_the_permissions_page(self):
        from test_window_geometry import offscreen_control_window

        with ExitStack() as stack:
            with objc.autorelease_pool():
                control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
                adapter = mock.Mock(supported=True)
                with mock.patch.object(control.controller, "audio_service",
                                       SimpleNamespace(adapter=adapter), create=True):
                    for page, options in (("design", dict(background=True)), ("readiness", {})):
                        control.page = page
                        control._audio_permission_state("system_audio")
                        control._audio_permission_state("microphone")
                        self.assertEqual(adapter.system_audio_permission.call_args.kwargs, options)
                        self.assertEqual(adapter.mic_permission_status.call_args.kwargs, options)


class AwdlRelowerBudgetTests(unittest.TestCase):
    def setUp(self):
        import awdl_mac

        self.now = 1000.0
        self.up = lambda: True
        self.launches = []
        self.controller = awdl_mac.AwdlController(
            enabled=True, platform="darwin", runner=self._run, clock=lambda: self.now, logger=mock.Mock(),
            awdl_exists_check=lambda: True, awdl_active_check=lambda: self.up(),
            wifi_check=lambda _address: True, euid=lambda: 501)
        self.addCleanup(self.controller.stop)
        patcher = mock.patch.object(self.controller, "_ensure_watcher_thread")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.controller.on_link_up("peer", "192.0.2.1")

    def _run(self, command, **_options):
        self.launches.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    def poll(self, times):
        for _ in range(times):
            self.now += 1.5
            self.controller.poll_once()

    def test_an_interface_that_never_stays_down_backs_off(self):
        self.poll(400)
        self.assertLessEqual(len(self.launches), 30)

    def test_quick_relowering_returns_once_the_interface_stays_down(self):
        self.poll(400)
        self.up = lambda: False
        self.poll(21)
        self.up = lambda: True
        self.launches.clear()
        self.poll(5)
        self.assertEqual(len(self.launches), 5)


class DesktopVolumeTests(unittest.TestCase):
    def test_volume_reads_start_no_process(self):
        values = {"dOut": 7, "vmvc": .376, "mute": 1}

        def read(device, selector, _scope, _kind):
            self.assertEqual(device, 1 if selector == "dOut" else 7)
            return values[selector]

        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started a process")), \
                mock.patch.object(context, "_audio_property", side_effect=read):
            for _ in range(60):
                self.assertEqual(context._MacNative().audio(), {"volume": .38, "muted": True})
            values["vmvc"] = None
            self.assertIsNone(context._MacNative().audio())
            values["dOut"] = 0
            self.assertIsNone(context._MacNative().audio())


class AddressLookupBudgetTests(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.answer = "00:00:5E:00:53:07"
        self.clock = FakeClock()
        self.controller = WakingController(
            make_config(), mac_lookup=lambda host: self.asked.append(host) or self.answer,
            logger=quiet_logger(), quartz=FakeQuartz, clock=self.clock, link_factory=FakeLink)
        self.addCleanup(stop_controller, self.controller)

    def reconnect(self, times, seconds=2):
        for _ in range(times):
            bring_up(self.controller)
            for thread in threading.enumerate():
                if thread.name == "Beamer-learn-mac":
                    thread.join(waiting.HANG_SECONDS)
            self.clock.value += seconds

    def test_a_flapping_link_looks_up_its_address_once_a_minute(self):
        self.reconnect(90)
        self.assertEqual(len(self.asked), 3)

    def test_an_unanswered_lookup_or_a_new_host_is_tried_at_once(self):
        self.answer = None
        self.reconnect(3)
        self.assertEqual(len(self.asked), 3)
        self.answer = "00:00:5E:00:53:07"
        self.reconnect(3)
        self.assertEqual(len(self.asked), 4)
        with self.controller.book.lock:
            self.controller.book.data["peers"][0]["host"] = "192.0.2.99"
        self.reconnect(1)
        self.assertEqual(self.asked[-1], "192.0.2.99")
        self.assertEqual(len(self.asked), 5)


if __name__ == "__main__":
    unittest.main()
