"""Qt object-lifetime defects. Offscreen, one module per process."""

import sys
import unittest
from types import SimpleNamespace
from unittest import mock

try:
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QWidget
    import kvm_bridge_win as kvm
    import phone_zone_qt
except ImportError:  # PySide6 is only in the Windows build venv
    kvm = None
sys.path.append(__file__.rsplit("win_app", 1)[0].rstrip("/\\"))


class _Window(QWidget):
    def __init__(self):
        super().__init__()
        self._phone_zone_session_ids = {}
        self._phone_zone_session_screen_refs = {}
        self._phone_zone_offer = lambda *a, **k: None
        self._phone_zone_peers = lambda *a, **k: []
        self._phone_zone_capacity = lambda *a, **k: 1


@unittest.skipIf(kvm is None, "PySide6 is not installed")
class PhoneZoneTeardownTests(unittest.TestCase):
    def test_disabling_phone_zone_deletes_its_drop_target(self):
        app = QApplication.instance() or QApplication([])
        window = _Window()
        zone = phone_zone_qt.PhoneZoneQt(window)
        stub = SimpleNamespace(desktop_context=None, phone_zone=zone, file_drag=SimpleNamespace(phone_zone=zone),
                               config_path="unused", _mobile_services_retry=False)
        with mock.patch.object(kvm.mobile_access, "paired", return_value=False), \
                mock.patch.object(kvm.app_config, "load_settings", return_value={}):
            kvm.WindowsApplication._sync_mobile_services(stub)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual([], window.findChildren(QWidget, "phone_zone_drop_target"))
        window.deleteLater()


if __name__ == "__main__":
    unittest.main()
