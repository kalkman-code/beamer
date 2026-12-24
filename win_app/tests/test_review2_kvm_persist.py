"""A save that fails keeps the edit pending: a profile switch then refuses rather than dropping it, and
the retry still sees the shared and design changes. Offscreen, no window built, one module per process."""

import unittest
from types import SimpleNamespace
from unittest import mock

try:
    import kvm_bridge_win as kvm
except ImportError:  # PySide6 is only in the Windows build venv
    kvm = None


class _Stub:
    """Just what _persist and _flush_profile_edits read, so the save path runs without a window."""

    def __init__(self):
        self._config = SimpleNamespace(same_on_both=False, auth_token="t", design_set_at=0,
                                       same_set_at=0, machine_id="m")
        self.config_path = "unused"
        self._save_pending = True
        self._same_seen = None
        self._design_seen = {"glow": "old"}
        self.design = {"glow": "new"}
        self._page = "design"
        self._refresh_close_footer = lambda: None

    def _same_fields(self):
        return {}

    def _design_fields(self):
        return dict(self.design)


@unittest.skipIf(kvm is None, "PySide6 is not installed")
class FailedSaveStaysPendingTests(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.object(kvm.app_config, "learned_fields", return_value={"auth_token": "t"}),
                        mock.patch.object(kvm.app_config, "LINK_WRITTEN", ()),
                        mock.patch.object(kvm, "save_config", side_effect=OSError("locked")),
                        mock.patch.object(kvm.LOGGER, "exception")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _fail_once(self, stub):
        stub._persist = lambda: kvm.WindowsApplication._persist(stub)
        return stub._persist()

    def test_profile_switch_does_not_drop_an_unsaved_edit(self):
        stub = _Stub()
        self.assertFalse(self._fail_once(stub))
        self.assertTrue(stub._save_pending)
        self.assertFalse(kvm.WindowsApplication._flush_profile_edits(stub))

    def test_design_change_is_still_seen_on_retry(self):
        stub = _Stub()
        self._fail_once(stub)
        self.assertEqual(stub._design_seen, {"glow": "old"})


if __name__ == "__main__":
    unittest.main()
