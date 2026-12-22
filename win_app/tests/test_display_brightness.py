"""WMI brightness policy with inert monitor objects; never changes a display."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import display_brightness as brightness


class _FakeComError(Exception):
    pass


class DisplayBrightnessTests(unittest.TestCase):
    def setUp(self):
        for name in ("_WARNED_UNAVAILABLE", "_WMI_UNSUPPORTED"):
            patcher = patch.object(brightness, name, False)
            patcher.start()
            self.addCleanup(patcher.stop)

    def monitor(self, name, current=40, levels=(100, 0, 60, 20, 40), status=0):
        screen = SimpleNamespace(InstanceName=name, CurrentBrightness=current, Level=levels)
        parameters = SimpleNamespace()
        method = Mock(InstanceName=name)
        method.Methods_.return_value.InParameters.SpawnInstance_.return_value = parameters
        method.ExecMethod_.return_value.ReturnValue = status
        return screen, method, parameters

    def dispatch(self, screens, methods):
        service = Mock()
        service.ExecQuery.side_effect = [screens, methods]
        dispatch = Mock()
        dispatch.return_value.ConnectServer.return_value = service
        return dispatch

    def test_adjusts_matching_monitors_by_supported_levels(self):
        first, first_method, first_params = self.monitor("internal")
        second, second_method, second_params = self.monitor("second", current=20)
        orphan, _, _ = self.monitor("no-controller")
        self.assertTrue(brightness.adjust(2, self.dispatch([first, second, orphan], [first_method, second_method])))
        self.assertEqual((first_params.Brightness, second_params.Brightness), (100, 60))
        self.assertEqual(first_params.Timeout, 0)
        first_method.ExecMethod_.assert_called_once_with("WmiSetBrightness", first_params)

    def test_lowering_clamps_to_lowest_level(self):
        screen, method, params = self.monitor("internal")
        self.assertTrue(brightness.adjust(-20, self.dispatch([screen], [method])))
        self.assertEqual(params.Brightness, 0)

    def test_no_compatible_monitor_reports_unavailable(self):
        screen, _, _ = self.monitor("orphan")
        with patch.object(brightness, "_WARNED_UNAVAILABLE", False):
            self.assertFalse(brightness.adjust(1, self.dispatch([screen], [])))
            self.assertTrue(brightness._WARNED_UNAVAILABLE)

    def test_controller_error_or_empty_levels_fails_without_raising(self):
        for levels, status in (((0, 40, 100), 5), ((), 0)):
            with self.subTest(levels=levels, status=status):
                screen, method, _ = self.monitor("internal", levels=levels, status=status)
                with self.assertLogs(brightness.LOGGER, level="ERROR") as logged:
                    self.assertFalse(brightness.adjust(1, self.dispatch([screen], [method])))
                self.assertEqual(len(logged.records), 1)
                self.assertEqual(logged.records[0].getMessage(), "Windows display brightness failed")
                if status:
                    self.assertIs(logged.records[0].exc_info[0], OSError)
                    self.assertEqual(str(logged.records[0].exc_info[1]), "WmiSetBrightness returned 5")
                else:
                    self.assertIs(logged.records[0].exc_info[0], IndexError)
                    self.assertEqual(str(logged.records[0].exc_info[1]), "list index out of range")

    def test_com_is_released_after_native_service_failure(self):
        com = SimpleNamespace(CoInitialize=Mock(), CoUninitialize=Mock())
        failure = OSError("service absent")
        client = SimpleNamespace(Dispatch=Mock(side_effect=failure))
        with patch.dict("sys.modules", {"pythoncom": com, "win32com": SimpleNamespace(client=client), "win32com.client": client}):
            with self.assertLogs(brightness.LOGGER, level="ERROR") as logged:
                self.assertFalse(brightness.adjust(1))
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(logged.records[0].getMessage(), "Windows display brightness failed")
        self.assertIs(logged.records[0].exc_info[1], failure)
        com.CoInitialize.assert_called_once()
        com.CoUninitialize.assert_called_once()

    def test_wmi_not_supported_probes_once_caches_unsupported_and_logs_one_info(self):
        error = _FakeComError(-2147217396, "OLE error 0x8004100c", None, None)

        class LazyGetItemResult:
            def __getitem__(self, _index):
                raise error

        class LazyIterResult:
            def __iter__(self):
                raise error

        for label, lazy_factory in (("getitem", LazyGetItemResult), ("iter", LazyIterResult)):
            with self.subTest(lazy=label):
                brightness._WARNED_UNAVAILABLE = False
                brightness._WMI_UNSUPPORTED = False
                screen, method, _ = self.monitor("internal")
                dispatch = self.dispatch([screen], lazy_factory())
                with self.assertLogs(brightness.LOGGER, level="INFO") as logged:
                    self.assertFalse(brightness.adjust(1, dispatch))
                    self.assertFalse(brightness.adjust(1, dispatch))
                self.assertTrue(brightness._WMI_UNSUPPORTED)
                self.assertEqual(dispatch.call_count, 1)
                self.assertEqual(len(logged.records), 1)
                self.assertEqual(logged.records[0].levelname, "INFO")
                self.assertIsNone(logged.records[0].exc_info)
                method.ExecMethod_.assert_not_called()

    def test_unexpected_com_error_logs_error_and_leaves_supported_displays_working(self):
        error = _FakeComError(-2147217407, "OLE error 0x80041001", None, None)

        class LazyErrorResult:
            def __getitem__(self, _index):
                raise error

        screen, method, params = self.monitor("internal")
        with self.assertLogs(brightness.LOGGER, level="ERROR") as logged:
            self.assertFalse(brightness.adjust(1, self.dispatch([screen], LazyErrorResult())))
        self.assertFalse(brightness._WMI_UNSUPPORTED)
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(logged.records[0].levelname, "ERROR")
        self.assertEqual(logged.records[0].getMessage(), "Windows display brightness failed")
        self.assertIs(logged.records[0].exc_info[1], error)
        method.ExecMethod_.assert_not_called()

        self.assertTrue(brightness.adjust(1, self.dispatch([screen], [method])))
        self.assertEqual(params.Brightness, 60)
        method.ExecMethod_.assert_called_once_with("WmiSetBrightness", params)
