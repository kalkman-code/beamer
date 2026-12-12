"""Beam's review dialog opens on Linux X11, and says why when it cannot (beam-linux, 09-12-2026).

The cross-computer challenge on 12023 found "Review and enable selected draft" opened nothing on
Linux. The review is gated on the session being known unlocked. desktop_x11 asked
org.gnome.ScreenSaver first, and the D-Bus activation that outlived the 0.1 s wait skipped
org.freedesktop.ScreenSaver altogether. The resulting RunAbort was swallowed, so the click did
nothing. These run the real page, the real BeamRuntime and the real X11 backend's session check.
"""

import sys
import tempfile
import threading
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

import beam_native_win as native
import desktop_x11
from beam_page import BeamSettingsPage
from core.beam_runtime import BeamRuntime
from core.beam_store import BeamStore
import theme


OWNER = "AQEBAQEBAQEBAQEBAQEBAQ"


class BeamReviewDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = BeamStore(Path(self.temp.name) / "beam.json", OWNER)
        self.set_id = str(uuid.uuid4())
        self.store.create_set(self.set_id, "test", private=True)
        self.observed = False
        injector = NS(_lock=threading.RLock(), _buttons_down=set(), NAME_TO_CODE={}, KEYCODE_OFFSET=8,
                      _state=NS(mods_down=set(), chars_down={}, named_down=set()))
        desktop = NS(refresh_lock_state=lambda: self.observed)
        parts = NS(WAYLAND=False, desktop=desktop, injector=injector)

        def backend():
            made = native.X11Backend(NS(), parts, mock.Mock())
            made.platform = "linux"
            return made

        self.runtime = BeamRuntime(self.store, backend)
        self.addCleanup(self.runtime.journal.close)
        self.page = BeamSettingsPage(self.store, runtime=self.runtime, capture_available=False,
                                     capture_reason="Capture unavailable", preferences={},
                                     on_preferences=lambda _changes: True)
        self.addCleanup(self.page.close)
        self.page.sets.setCurrentIndex(self.page.sets.findData(self.set_id))
        self.action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.set_id, self.action_id, "circle",
            {"version": 1, "name": "New action", "steps": [{"kind": "beamer", "action": "show_action_list"}]},
            base_revision=0, base_collection_revision=self.store.collection_revision)
        self.page.refresh()
        row = next(index for index in range(self.page.drafts.count())
                   if self.page.drafts.item(index).data(Qt.ItemDataRole.UserRole) == draft_id)
        self.page.drafts.setCurrentRow(row)

    def press_review(self):
        """Press the page's own button; whatever modal opens is recorded and cancelled."""
        seen = []

        def close_modal():
            modal = QApplication.activeModalWidget()
            if modal is None:
                if len(seen) < 1 and not getattr(close_modal, "gave_up", False):
                    QTimer.singleShot(20, close_modal)
                return
            seen.append(modal.windowTitle())
            modal.reject()

        QTimer.singleShot(0, close_modal)
        QTimer.singleShot(2000, lambda: setattr(close_modal, "gave_up", True))
        self.page.approve_draft.click()
        return seen

    def test_review_dialog_opens_when_the_session_is_known_unlocked(self):
        self.assertTrue(self.page.approve_draft.isEnabled())
        with mock.patch("beam_page.QMessageBox.information") as told:
            seen = self.press_review()
        self.assertEqual(seen, ["Review and enable action"])
        told.assert_not_called()
        self.assertIsNone(self.store.get_action(self.set_id, self.action_id))

    def test_unknown_lock_state_says_why_instead_of_doing_nothing(self):
        self.observed = None
        with mock.patch("beam_page.QMessageBox.information") as told:
            self.page.approve_draft.click()
        told.assert_called_once()
        self.assertIn("could not confirm that this screen is unlocked", told.call_args.args[2])
        self.assertIsNone(QApplication.activeModalWidget())
        self.assertIsNone(self.store.get_action(self.set_id, self.action_id))


class FakeBus:
    def __init__(self, replies):
        self.replies, self.asked, self.closed = replies, [], False

    def send_and_get_reply(self, message, timeout):
        self.asked.append((message.service, message.header.flags, timeout))
        answer = self.replies[message.service]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self):
        self.closed = True


class LockStateQueryTests(unittest.TestCase):
    """desktop_x11.refresh_lock_state against a stand-in jeepney: no Linux session bus needed."""

    def query(self, replies):
        buses = []

        def open_bus(bus):
            buses.append(FakeBus(replies))
            return buses[-1]

        flags = types.SimpleNamespace(no_auto_start=2)
        error = object()
        jeepney = types.ModuleType("jeepney")
        jeepney.DBusAddress = lambda path, service, interface: service
        jeepney.MessageType = types.SimpleNamespace(error=error)
        jeepney.new_method_call = lambda service, method: types.SimpleNamespace(
            service=service, header=types.SimpleNamespace(flags=0))
        io, blocking = types.ModuleType("jeepney.io"), types.ModuleType("jeepney.io.blocking")
        blocking.open_dbus_connection = open_bus
        low = types.ModuleType("jeepney.low_level")
        low.MessageFlag = flags
        modules = {"jeepney": jeepney, "jeepney.io": io, "jeepney.io.blocking": blocking,
                   "jeepney.low_level": low}
        self.error = error
        with mock.patch.dict(sys.modules, modules), mock.patch.object(desktop_x11, "_lock_bus", None):
            result = desktop_x11.refresh_lock_state()
        return result, buses

    @staticmethod
    def reply(kind, *body):
        return types.SimpleNamespace(header=types.SimpleNamespace(message_type=kind), body=body)

    def test_a_stalled_gnome_query_still_asks_the_freedesktop_service(self):
        result, buses = self.query({"org.gnome.ScreenSaver": TimeoutError("activation outlived the wait"),
                                    "org.freedesktop.ScreenSaver": self.reply("method_return", False)})
        self.assertIs(result, False)
        asked = [service for bus in buses for service, _flags, _timeout in bus.asked]
        self.assertEqual(asked, ["org.gnome.ScreenSaver", "org.freedesktop.ScreenSaver"])

    def test_queries_never_start_a_service_and_absence_is_unknown(self):
        result, buses = self.query({"org.gnome.ScreenSaver": self.reply(None),
                                    "org.freedesktop.ScreenSaver": self.reply(None)})
        self.assertIsNone(result)
        for bus in buses:
            for _service, flags, _timeout in bus.asked:
                self.assertTrue(flags & 2, "a lock query must not activate a screen saver service")


if __name__ == "__main__":
    unittest.main()
