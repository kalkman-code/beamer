"""A notice counter that cannot be written must not raise out of a Qt slot. Offscreen, no window built."""

import unittest
from unittest import mock

try:
    import kvm_bridge_win as kvm
except ImportError:  # PySide6 is only in the Windows build venv
    kvm = None


class _Stub:
    config_path = "unused"

    def __init__(self):
        self.alerts = []

    def _play_shake_animation(self):
        pass

    def _on_alert(self, *args):
        self.alerts.append(args)

    def _label_of(self, peer):
        return "peer"


@unittest.skipIf(kvm is None, "PySide6 is not installed")
class NoticeCounterSaveFailureTests(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.object(kvm.app_config, "load_settings", return_value={}),
                        mock.patch.object(kvm.app_config, "write_settings", side_effect=OSError("locked")),
                        mock.patch.object(kvm.LOGGER, "exception")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_shake_notice_survives_a_failed_counter_save(self):
        stub = _Stub()
        try:
            kvm.WindowsApplication._on_shake(stub, b"peer")
        except OSError as exc:
            self.fail(f"OSError escaped the slot: {exc}")
        self.assertEqual(len(stub.alerts), 1)

    def test_escape_home_notice_survives_a_failed_counter_save(self):
        stub = _Stub()
        try:
            kvm.WindowsApplication._on_escape_home(stub, b"peer")
        except OSError as exc:
            self.fail(f"OSError escaped the slot: {exc}")
        self.assertEqual(len(stub.alerts), 1)

    def test_fourth_shake_notice_stays_quiet(self):
        stub = _Stub()
        with mock.patch.object(kvm.app_config, "load_settings", return_value={"shake_notices": 3}):
            kvm.WindowsApplication._on_shake(stub, b"peer")
        self.assertEqual(stub.alerts, [])


if __name__ == "__main__":
    unittest.main()
