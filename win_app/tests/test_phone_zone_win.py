"""Windows Qt adapter checks for Phone zones."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import weakref
from unittest import mock

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication
import shiboken6

from phone_zone_qt import PhoneZoneQt, RecipientChooser, describe_displays, local_regular_paths
import theme


class Rect:
    def __init__(self, x, y, width, height):
        self.values = (x, y, width, height)

    def x(self):
        return self.values[0]

    def y(self):
        return self.values[1]

    def width(self):
        return self.values[2]

    def height(self):
        return self.values[3]


class Screen:
    def __init__(self, serial, name, rect):
        self.serial = serial
        self.screen_name = name
        self.rect = rect

    def manufacturer(self):
        return "Beamer"

    def model(self):
        return "Display"

    def serialNumber(self):
        return self.serial

    def name(self):
        return self.screen_name

    def availableGeometry(self):
        return self.rect


class MimeData:
    def __init__(self, urls):
        self._urls = urls

    def urls(self):
        return self._urls


class PhoneZoneQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def test_screen_identity_hashes_compact_hardware_tuple_and_keeps_primary_alias(self):
        primary = Screen("serial-1", "Panel", Rect(-1600, 40, 1600, 900))
        secondary = Screen("serial-2", "Desk", Rect(0, 40, 1920, 1080))
        rows = describe_displays([primary, secondary], primary, {})
        expected = "qt:" + hashlib.sha256(
            json.dumps(["Beamer", "Display", "serial-1"], ensure_ascii=False,
                       separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(rows[0]["id"], "primary")
        self.assertEqual(rows[0]["hardware_id"], expected)
        self.assertEqual(rows[0]["rect"], (-1600, 40, 1600, 900))
        self.assertEqual(rows[1]["id"].startswith("qt:"), True)

    def test_unidentified_display_gets_a_session_identity(self):
        screen = Screen("", "Panel", Rect(0, 0, 1280, 720))
        session_ids = {}
        first = describe_displays([screen], screen, session_ids)
        second = describe_displays([screen], screen, session_ids)
        self.assertEqual(first, second)
        self.assertEqual(first[0]["name"], 'Primary screen')
        self.assertTrue(first[0]["hardware_id"].startswith("session:"))

    def test_local_regular_files_are_whole_selection_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            regular = root / "file.txt"
            regular.write_text("contents")
            folder = root / "folder"
            folder.mkdir()
            mime = MimeData([QUrl.fromLocalFile(str(regular))])
            self.assertEqual(local_regular_paths(mime), [str(regular)])
            self.assertEqual(local_regular_paths(MimeData([QUrl.fromLocalFile(str(regular)),
                                                           QUrl.fromLocalFile(str(folder))])), [])
            self.assertEqual(local_regular_paths(MimeData([QUrl("https://example.test/file.txt")])), [])
            link = root / "link.txt"
            try:
                link.symlink_to(regular)
            except OSError:
                self.skipTest("The test filesystem does not allow a local symlink")
            self.assertEqual(local_regular_paths(MimeData([QUrl.fromLocalFile(str(link))])), [])

    def test_chooser_disables_send_and_keeps_offline_status_after_disconnect(self):
        class Adapter:
            def handle(self, _decision):
                pass

        peer_id = b"p" * 16
        peer = {"id": peer_id, "name": "Pocket", "platform": "ios", "connected": True,
                "eligible": True, "state": "Connected"}
        chooser = RecipientChooser(Adapter(), {"peers": [peer]})
        chooser.rows.setCurrentRow(0)
        self.assertTrue(chooser.send.isEnabled())
        self.assertEqual(chooser.rows.item(0).text(), "Pocket · iPhone · Connected")
        chooser.refresh_peers([{**peer, "platform": "android", "connected": False,
                                "eligible": False, "state": "Offline"}])
        self.assertFalse(chooser.send.isEnabled())
        self.assertEqual(chooser.rows.item(0).text(), "Pocket · Android · Offline")
        chooser.close()

    def test_native_drop_gate_requires_the_locally_enabled_zone(self):
        app = SimpleNamespace(phone_zone_config=lambda: {"enabled": False},
                              _mobile_unlocked=lambda: True,
                              _phone_zone_allowed=lambda explain=False: True)
        adapter = SimpleNamespace(app=app)
        self.assertFalse(PhoneZoneQt.allowed(adapter))
        app.phone_zone_config = lambda: {"enabled": True}
        self.assertTrue(PhoneZoneQt.allowed(adapter))

    def test_chooser_drops_item_wrappers_before_native_teardown(self):
        from PySide6.QtCore import QCoreApplication, QEvent, Qt

        peers = [{"id": bytes([number]) * 16, "name": f"Phone {number}",
                  "platform": "android", "connected": number == 0, "eligible": number == 0}
                 for number in range(12)]
        chooser = RecipientChooser(SimpleNamespace(), {"peers": peers})
        rows = chooser.rows
        references = []
        try:
            for index, peer in enumerate(peers):
                item = rows.item(index)
                references.append(weakref.ref(item))
                self.assertEqual(item.data(Qt.ItemDataRole.UserRole), peer["id"])
                self.assertEqual(bool(item.flags() & Qt.ItemFlag.ItemIsEnabled), peer["eligible"])
            del item
            self.assertTrue(all(reference() is None for reference in references),
                            "Item wrappers must not survive into Qt's native list destruction")
        finally:
            chooser.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(shiboken6.isValid(chooser))
        self.assertFalse(shiboken6.isValid(rows))

    def test_chooser_show_and_teardown_keeps_application_screen_valid(self):
        from PySide6.QtCore import QCoreApplication, QEvent

        screen = self.app.primaryScreen()
        chooser = RecipientChooser(SimpleNamespace(), {"peers": []})
        try:
            chooser.show()
            self.app.processEvents()
        finally:
            chooser.close()
            chooser.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(shiboken6.isValid(chooser))
        self.assertTrue(shiboken6.isValid(screen))

    def test_chooser_uses_assigned_screen_when_geometry_is_on_another(self):
        from PySide6.QtGui import QShowEvent

        screens = self.app.screens()
        if len(screens) < 2:
            if os.environ.get('BEAMER_REQUIRE_SCREENEDGE'):
                self.fail('SCREENEDGE requires two offscreen displays')
            self.skipTest('requires two displays')
        chooser = RecipientChooser(SimpleNamespace(), {'peers': []})
        chooser.setGeometry(screens[0].geometry().x() + 50, 50, 350, 200)
        chooser.setScreen(screens[1])
        self.assertTrue(screens[0].geometry().contains(chooser.geometry().center()))
        try:
            chooser.showEvent(QShowEvent())
            self.assertGreaterEqual(chooser.x(), screens[1].availableGeometry().left())
        finally:
            shiboken6.delete(chooser)
        self.assertTrue(all(shiboken6.isValid(screen) for screen in screens))


if __name__ == "__main__":
    unittest.main()
