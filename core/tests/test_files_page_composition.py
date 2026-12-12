"""Compose the real Qt Files page method with inert widgets, without importing Qt."""

from types import SimpleNamespace
import unittest
from unittest import mock

from core.tests.app_methods import load_methods


class Layout:
    def __init__(self):
        self.items = []

    def addWidget(self, widget):
        self.items.append(widget)

    def insertWidget(self, index, widget):
        self.items.insert(index, widget)


class FilesPageCompositionTests(unittest.TestCase):
    def test_transfers_precede_clipboard_privacy_in_the_composed_page(self):
        privacy = object()
        inner = Layout()
        inner.items = ["transfers", "send", "receive"]
        page = SimpleNamespace(layout=lambda: inner)
        owner = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_files_page"], {
            "Config": object,
            "clipboard_view": SimpleNamespace(ClipboardPrivacy=lambda *_: privacy),
            "files_view": SimpleNamespace(FilesPage=lambda *_, **__: page),
        })()
        owner.files = object()
        owner._save_files_setting = lambda *_: True
        owner._files_default_destination = "/synthetic/received"
        owner._files_sandboxed = False
        owner._files_phone_target = lambda _: False
        owner._mobile_unlocked = lambda: False
        owner._pair_mobile = lambda: None
        owner._pinned_portal_state = lambda: {}
        owner._set_pinned_portal = lambda **_: True
        pinned = object()
        outer = Layout()
        with mock.patch.dict('sys.modules', {'pinned_portal_settings': SimpleNamespace(
                PinnedPortalSettings=lambda *_: pinned)}):
            owner._files_page(outer, object())
        composed = []
        for widget in outer.items:
            composed.extend(inner.items if widget is page else [widget])
        self.assertEqual(["transfers", privacy, "send", "receive", pinned], composed)
        self.assertIs(owner.clipboard_privacy, privacy)
