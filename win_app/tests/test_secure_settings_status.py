
import contextlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core import protocol
import secure_settings

ONE, TWO = protocol.id_text(bytes(range(16))), protocol.id_text(bytes(range(16, 32)))


class ApprovedStatusTests(unittest.TestCase):
    def status(self, saved, *, scheme=2, reapprove=None, missing=False):
        values = {"ApprovedPeers": (saved, 7), "KeyScheme": (scheme, 4), "ReapprovePeers": (reapprove, 7)}

        def query(_key, name):
            if values.get(name, (None,))[0] is None:
                raise FileNotFoundError()
            return values[name]

        winreg = types.SimpleNamespace(HKEY_LOCAL_MACHINE=0, KEY_READ=1, KEY_WOW64_64KEY=2, REG_MULTI_SZ=7, REG_DWORD=4,
                                       OpenKey=lambda *_args: contextlib.nullcontext(),
                                       QueryValueEx=query)
        def open_service(*_args):
            if missing:
                raise type("ServiceError", (Exception,), {"winerror": 1060})()
            return 2

        service = types.SimpleNamespace(SC_MANAGER_CONNECT=1, SERVICE_QUERY_STATUS=4, SERVICE_RUNNING=4,
                                        OpenSCManager=lambda *_args: 1, OpenService=open_service,
                                        QueryServiceStatus=lambda _service: (0, 4),
                                        CloseServiceHandle=lambda _handle: None)
        with patch.dict(sys.modules, winreg=winreg, win32service=service), \
                patch.object(secure_settings.sys, "platform", "win32"), \
                patch.object(secure_settings, "manager_path", return_value=Path(__file__) / "closed to ordinary users"):
            return secure_settings.status()

    def test_a_list_saved_one_computer_to_a_line(self):
        self.assertEqual(self.status([ONE, TWO]).approved, (ONE, TWO))

    def test_lists_damaged_by_earlier_releases_are_read(self):
        self.assertEqual(self.status([f"{ONE} {TWO}"]).approved, (ONE, TWO))
        self.assertEqual(self.status([""]), secure_settings.Status(installed=True, running=True))

    def test_an_older_service_is_marked_and_retired_approvals_are_listed(self):
        for scheme in (None, 1):
            self.assertTrue(self.status([ONE], scheme=scheme).outdated)
        status = self.status(None, reapprove=[ONE, TWO])
        self.assertEqual((status.approved, status.reapprove, status.outdated), ((), (ONE, TWO), False))

    def test_an_ordinary_user_who_cannot_open_the_folder_sees_the_installed_service(self):
        self.assertTrue(self.status([]).installed)
        self.assertEqual(self.status([], missing=True), secure_settings.Status())

    def test_anything_else_is_still_refused(self):
        self.assertTrue(self.status(["not-an-id"]).error)
        self.assertTrue(self.status(ONE).error)


if __name__ == "__main__":
    unittest.main()
