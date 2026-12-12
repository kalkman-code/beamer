"""Crossing excluded apps typed but not saved (failed or invalid save) are not dropped by a profile switch
flush. Offscreen, no window built, one module per process."""

import unittest
from types import SimpleNamespace

try:
    import kvm_bridge_win as kvm
except ImportError:  # PySide6 is only in the Windows build venv
    kvm = None


class _Timer:
    def __init__(self):
        self.active = False

    def stop(self):
        self.active = False

    def isActive(self):
        return self.active


class _Stub:
    def __init__(self, persist_ok):
        self._config = SimpleNamespace(crossing_excluded_apps=["old.exe"])
        self._crossing_exclusions_timer = _Timer()
        self.crossing_exclusions = SimpleNamespace(text=lambda: "new.exe")
        self.persists = 0
        self.ok = persist_ok
        self.sender = SimpleNamespace(update_config=lambda config: None)

    def _persist(self):
        self.persists += 1
        return self.ok

    def _save_crossing_excluded_apps(self):
        return kvm.WindowsApplication._save_crossing_excluded_apps(self)


@unittest.skipIf(kvm is None, "PySide6 is not installed")
class ExclusionsFlushTests(unittest.TestCase):
    def test_failed_save_is_retried_by_flush(self):
        stub = _Stub(persist_ok=False)
        self.assertFalse(stub._save_crossing_excluded_apps())
        self.assertEqual(stub._config.crossing_excluded_apps, ["old.exe"])
        self.assertFalse(kvm.WindowsApplication._flush_crossing_exclusions(stub))
        self.assertEqual(stub.persists, 2)

    def test_flush_saves_when_the_retry_works(self):
        stub = _Stub(persist_ok=False)
        stub._save_crossing_excluded_apps()
        stub.ok = True
        self.assertTrue(kvm.WindowsApplication._flush_crossing_exclusions(stub))
        self.assertEqual(stub._config.crossing_excluded_apps, ["new.exe"])
        self.assertTrue(kvm.WindowsApplication._flush_crossing_exclusions(stub))
        self.assertEqual(stub.persists, 2)


if __name__ == "__main__":
    unittest.main()
