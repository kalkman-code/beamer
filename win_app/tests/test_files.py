"""Run on Windows/Linux with Qt offscreen; never import this module in the Mac sandbox."""

import logging
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtWidgets import QApplication

import app_config
from core import alpha, clipboard as clipboard_module, protocol, quit_reason, receiver
from core.tests.app_methods import load_methods
from core.tests.responder_harness import Settings, entry, token
from files_view import FilesPage, TransferRow, byte_count, copy_local_files, local_clipboard_paths, make_receive_prompt


class Service:
    def __init__(self):
        self.items = []
        self.calls = []

    def snapshot(self):
        return list(self.items)

    def offer(self, peer, paths, *, regular_files_only=False):
        self.calls.append(("offer", peer, paths, regular_files_only))
        return "transfer"

    def accept(self, ident):
        self.calls.append(("accept", ident))

    def cancel(self, ident):
        self.calls.append(("cancel", ident))

    def resume(self, ident):
        self.calls.append(("resume", ident))


class FilesConfigTests(unittest.TestCase):
    def test_decimal_transfer_sizes(self):
        for size, label in ((999, "999 B"), (1000, "1.0 KB"), (1_000_000, "1.0 MB"),
                            (1_500_000_000, "1.5 GB"), (1_000_000_000_000, "1.0 TB")):
            self.assertEqual(byte_count(size), label)

    def test_receiving_defaults_on_and_explicit_off_round_trips(self):
        config = app_config.default_config()
        self.assertTrue(config.files_receive)
        self.assertEqual(config.files_max_mib, 1024)
        config.files_receive = False
        config.files_max_mib = 4096
        config.files_destination = str(Path.home() / "Received")
        config.files_receive_peers = [(b"p" * 16).hex()]
        restored = app_config.config_from_dict(app_config.config_to_dict(config))
        older = app_config.config_to_dict(config)
        del older["files_receive"]
        self.assertTrue(app_config.config_from_dict(older).files_receive)
        for field in ("files_receive", "files_receive_peers", "files_max_mib", "files_destination"):
            self.assertEqual(getattr(restored, field), getattr(config, field))
            self.assertIn(field, app_config.KEPT_FIELDS)

    def test_receive_prompt_uses_plain_text_and_defaults_to_decline(self):
        application = QApplication.instance() or QApplication([])
        prompt, once, always = make_receive_prompt(None, "Synthetic Mac", "Report & notes.txt", 69)
        self.assertEqual(prompt.text(), "Synthetic Mac wants to send Report & notes.txt (69 B).")
        self.assertEqual(prompt.informativeText(), "Allow file transfers from Synthetic Mac?")
        self.assertEqual(prompt.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual([once.text(), always.text(), prompt.escapeButton().text()],
                         ["Allow once", "Always allow", "Decline"])
        self.assertIs(prompt.defaultButton(), prompt.escapeButton())

    def test_rejects_unbounded_limits_and_relative_destination(self):
        for key, value in (("files_max_mib", 0), ("files_max_mib", True),
                           ("files_max_mib", 65537), ("files_destination", "../elsewhere"),
                           ("files_receive", "yes")):
            with self.subTest(key=key, value=value):
                config = app_config.default_config()
                setattr(config, key, value)
                with self.assertRaises(app_config.ConfigError):
                    app_config.validate_config(config)


class FilesCallbacksTests(unittest.TestCase):
    def test_group_file_activation_tracks_checkpoint_without_restarting_identity_or_forgetting(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
            ["_files_link", "_files_peers_changed"], {"protocol": protocol,
                "ConfigError": app_config.ConfigError, "LOGGER": logging.getLogger("test_files")})
        app = cls()
        peer, ready, calls = b"p" * 16, [False], []
        app._closing = False
        app._files_link_lock = threading.RLock()
        app._files_allowed_peers, app._files_peer_caps = set(), {}
        app.groups = SimpleNamespace(connection=lambda *_args, **_kwargs: self.fail("Identity restarted"))
        app.files = SimpleNamespace(peer_up=lambda *args: calls.append(("up", *args)),
            peer_down=lambda *args: calls.append(("down", *args)),
            forget_peer=lambda *_: self.fail("Transient reconciliation forgot the transfer"))
        app.bridge = SimpleNamespace(peers_changed=SimpleNamespace(emit=lambda: None))
        app.book = SimpleNamespace(peers=lambda: [{"id": protocol.id_text(peer), "in_use": True,
            "group_id": "synthetic-group", "group_existing": True}], group_payload_allowed=lambda *_: ready[0])
        app._file_peer_caps = lambda: {peer: {"files_v1"}}
        app._files_link(peer, True, update_group=False)
        self.assertEqual([], calls)
        ready[0] = True
        app._files_link(peer, True, update_group=False)
        self.assertEqual(("up", peer, {"files_v1"}), calls[-1])
        ready[0] = False
        app._files_link(peer, True, update_group=False)
        self.assertEqual(("down", peer), calls[-1])

    def test_drop_notice_explains_progress_without_requiring_a_second_accept(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_file_offered"], {"tr": lambda s: s, "core_alpha": alpha})
        app = cls()
        app.bridge = SimpleNamespace(alert=Mock())
        app._label_of = lambda _peer: "Synthetic Mac"
        app._file_offered({"peer": (b"p" * 16).hex(), "name": "Dropped.txt", "dropped": True})
        message = app.bridge.alert.emit.call_args[0][1]
        self.assertIn("Dropped.txt", message)
        self.assertIn("Synthetic Mac", message)
        self.assertIn("check progress", message)
        self.assertNotIn("Accept it", message)

    def test_sender_requires_local_and_remote_capability(self):
        cls = load_methods("win_app/sender.py", "LinkSender", ["on_message"], {"protocol": protocol, "clipboard_module": clipboard_module, "Optional": __import__("typing").Optional, "time": __import__("time")})
        message = {"type": protocol.MSG_FILE, "data": {"op": "offer"}}
        peer = b"p" * 16
        config = app_config.default_config()
        config.machine_id = protocol.id_text(b"l" * 16)
        settings = Settings([entry(peer, "Peer", token=token(1))], own=protocol.read_id(config.machine_id))
        for own, remote, allowed in (((), (), False), (("files_v1",), (), False),
                                      ((), ("files_v1",), False), (("files_v1",), ("files_v1",), True)):
            with self.subTest(own=own, remote=remote):
                sender = cls()
                sender._book = receiver.PeerBook(settings.load, settings.save)
                sender._config = config
                received = []
                sender.file_callback = lambda *args: received.append(args)
                sender.links = SimpleNamespace(caps=lambda _peer: remote)
                sender._identity = lambda: {"id": protocol.read_id(config.machine_id), "caps": own}
                sender._call = lambda callback, *args: callback(*args)
                sender.on_message(peer, message)
                self.assertEqual(received, [(peer, message)] if allowed else [])

    def test_one_dropped_link_keeps_transfers_on_other_link(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_files_link"],
                           {"ConfigError": app_config.ConfigError, "LOGGER": logging.getLogger("test_files"),
                            "protocol": protocol})
        app = cls()
        app._closing = False
        app._files_link_lock = threading.RLock()
        calls = []
        app.files = SimpleNamespace(peer_up=lambda *args: calls.append(("up", *args)),
                                    peer_down=lambda *args: calls.append(("down", *args)))
        app.bridge = SimpleNamespace(peers_changed=SimpleNamespace(emit=lambda: None))
        peer = b"p" * 16
        app._files_allowed_peers = {peer}
        app._files_peer_caps = {peer: frozenset({"files_v1"})}
        app.book = SimpleNamespace(peers=lambda: [])
        app._files_peers_changed = lambda peers: None
        app._file_peer_caps = lambda: {peer: {"files_v1"}}
        app._files_link(peer, False)
        self.assertEqual(calls, [])
        app._file_peer_caps = lambda: {}
        app._files_link(peer, False)
        self.assertEqual(calls[-1], ("down", peer))
        app._file_peer_caps = lambda: {peer: {"files_v1"}}
        app._files_link(peer, True)
        self.assertEqual(calls[-1], ("up", peer, {"files_v1"}))
        app._file_peer_caps = lambda: {peer: {"files_v1", "files_v2"}}
        app._files_link(peer, True)
        self.assertEqual(calls[-1], ("up", peer, {"files_v1", "files_v2"}))

    def test_file_capabilities_and_send_use_the_same_allowed_live_route(self):
        methods = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                               ["_file_peer_caps", "_send_file_to"], {"protocol": protocol})
        peer = b"p" * 16
        outgoing_calls, incoming_calls = [], []
        app = methods()
        app.book = SimpleNamespace(peers=lambda: [{"id": protocol.id_text(peer), "in_use": True}])
        app.sender = SimpleNamespace(
            peers_up=lambda: {peer},
            links=SimpleNamespace(caps=lambda _peer: frozenset({"files_v1", "desktop_only"})),
            send_to=lambda *args: outgoing_calls.append(args) or True,
        )
        app.server = SimpleNamespace(
            links=lambda: {peer}, caps_of=lambda _peer: frozenset({"files_v1", "phone_only"}),
            send=lambda *args: incoming_calls.append(args) or True,
        )
        message = {"type": "file"}
        self.assertEqual(app._file_peer_caps()[peer], frozenset({"files_v1", "desktop_only"}))
        self.assertTrue(app._send_file_to(peer, message))
        self.assertEqual(outgoing_calls, [(peer, message)])
        self.assertEqual(incoming_calls, [])

        app.book = SimpleNamespace(peers=lambda: [{"id": protocol.id_text(peer), "in_use": False}])
        self.assertFalse(app._send_file_to(peer, message))
        self.assertEqual(len(outgoing_calls), 1)

    def test_inbound_phone_route_sends_without_allowing_input(self):
        methods = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                               ["_file_peer_caps", "_send_file_to"], {"protocol": protocol})
        peer = b"i" * 16
        sent = []
        app = methods()
        app.book = SimpleNamespace(peers=lambda: [{"id": protocol.id_text(peer), "in_use": True,
                                                   "platform": "ios", "port": 0}])
        app.sender = SimpleNamespace(peers_up=lambda: set(), links=SimpleNamespace(caps=lambda _peer: ()),
                                     send_to=lambda *args: self.fail("wrong route"))
        app.server = SimpleNamespace(links=lambda: {peer}, caps_of=lambda _peer: frozenset({"files_v1"}),
                                      send=lambda *args: sent.append(args) or True)
        message = {"type": "file"}
        self.assertTrue(app._send_file_to(peer, message))
        self.assertEqual(sent, [(peer, message)])

    def test_phone_zone_gates_ownership_and_hands_off_only_when_clear(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_phone_zone_allowed"], {})
        app = cls()
        app._closing = False
        app.sender = SimpleNamespace(redirecting=False, owner=None, edges_held=False,
                                     crossing_paused=False, full_screen_app=False)
        app.server = SimpleNamespace(owner=None)
        app.file_drag = SimpleNamespace(handing_off=False, native_running=threading.Event())
        self.assertTrue(app._phone_zone_allowed())
        for owner, field, value in (("sender", "owner", object()), ("server", "owner", object()),
                                    ("sender", "edges_held", True),
                                    ("sender", "crossing_paused", True),
                                    ("sender", "full_screen_app", True),
                                    ("file_drag", "handing_off", True)):
            with self.subTest(owner=owner, field=field):
                target = getattr(app, owner)
                previous = getattr(target, field)
                setattr(target, field, value)
                self.assertFalse(app._phone_zone_allowed())
                setattr(target, field, previous)
        app.file_drag.native_running.set()
        self.assertFalse(app._phone_zone_allowed())
        app.file_drag.native_running.clear()
        app._closing = True
        self.assertFalse(app._phone_zone_allowed())

    def test_phone_zone_capacity_counts_only_nonterminal_transfers(self):
        from core.file_transfer import TERMINAL
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                           ["_phone_zone_capacity"], {"TERMINAL": TERMINAL})
        app = cls()
        app.files = SimpleNamespace(snapshot=lambda: [{"state": "complete"}, {"state": "offered"},
                                                        {"state": "failed"}, {"state": "transferring"}])
        self.assertTrue(app._phone_zone_capacity())
        app.files = SimpleNamespace(snapshot=lambda: [{"state": "offered"}] * 4)
        self.assertFalse(app._phone_zone_capacity())

    def test_phone_zone_offer_rechecks_file_capability_at_release(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_phone_zone_offer"], {})
        peer = b"p" * 16
        app = cls()
        app._mobile_unlocked = lambda: True
        app._phone_zone_allowed = lambda: True
        app._phone_zone_peers = lambda: [{"id": peer, "port": 0, "platform": "ios", "connected": True,
                                         "caps": {"files_v1"}}]
        received = []
        app._file_peer_caps = lambda: {peer: frozenset({"files_v1"})}
        app.files = SimpleNamespace(offer=lambda *args, **kwargs: received.append((args, kwargs)) or "id")
        self.assertEqual(app._phone_zone_offer(peer, ["file.txt"]), "id")
        self.assertEqual(received, [((peer, ["file.txt"]), {"regular_files_only": True})])
        app._file_peer_caps = lambda: {}
        with self.assertRaises(RuntimeError):
            app._phone_zone_offer(peer, ["file.txt"])

    def test_unpair_or_disable_forgets_even_offline_transfers(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_files_peers_changed"], {"protocol": protocol})
        app = cls()
        removed, disabled, retained = (bytes([value]) * 16 for value in (1, 2, 3))
        app._files_link_lock = threading.RLock()
        app._files_allowed_peers = {removed, disabled, retained}
        app._files_peer_caps = {retained: frozenset({"files_v1"})}
        forgotten = []
        app.files = SimpleNamespace(forget_peer=forgotten.append)
        app._files_peers_changed([{"id": protocol.id_text(disabled), "in_use": False},
                                  {"id": protocol.id_text(retained)}])
        self.assertEqual(set(forgotten), {removed, disabled})
        self.assertEqual(app._files_allowed_peers, {retained})

    def test_successful_policy_save_revokes_but_failed_save_does_not(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_save_files_setting"], {})
        app = cls()
        app._config = SimpleNamespace(files_receive=True, files_receive_peers=[(b"p" * 16).hex()])
        changed = []
        app.files = SimpleNamespace(settings_changed=lambda: changed.append(True))
        app._persist = lambda: True
        self.assertTrue(app._save_files_setting("files_receive", False))
        self.assertEqual(app._config.files_receive_peers, [])
        self.assertEqual(changed, [True])
        app._persist = lambda: False
        self.assertFalse(app._save_files_setting("files_receive", True))
        self.assertFalse(app._config.files_receive)
        self.assertEqual(changed, [True])

    def test_sandbox_needs_explicit_destination(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_files_settings"], {"default_config": app_config.default_config})
        app = cls()
        app._config = app_config.default_config()
        app._config.files_receive = True
        app._files_sandboxed = True
        app._files_default_destination = str(Path.home() / "Downloads" / "Beamer")
        self.assertFalse(app._files_settings()["files_receive_available"])
        app._config.files_destination = str(Path.home() / "Chosen")
        self.assertTrue(app._files_settings()["files_receive_available"])

    def test_quit_closes_file_service_once_before_network_shutdown(self):
        calls = []
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["quit"], {
            "platform_parts": SimpleNamespace(injector=SimpleNamespace()),
            "QApplication": SimpleNamespace(quit=lambda: calls.append("quit")),
            "quit_reason": quit_reason,
            "LOGGER": logging.getLogger("test_files"),
        })
        app = cls()
        app._closing = False
        app.research_timer = None
        app.research = None
        app.portal_feature = SimpleNamespace(close=lambda: calls.append("portal"))
        app.screen_view_feature = SimpleNamespace(close=lambda: calls.append("screen view"))
        app.tray_response_counter = SimpleNamespace(set_enabled=lambda enabled: None)
        app._receive_awake = SimpleNamespace(close=lambda: calls.append("receive awake"))
        app.tray_response_counter = SimpleNamespace(
            set_enabled=lambda enabled: calls.append(("tray response", enabled)))
        app.home_pill = SimpleNamespace(shutdown=lambda: calls.append("home pill"))
        app.identify_screens = SimpleNamespace(stop=lambda: calls.append("identify"))
        app.headless_timer = SimpleNamespace(stop=lambda: calls.append("headless timer"))
        app.same_undo_timer = SimpleNamespace(stop=lambda: calls.append("same undo timer"))
        app._headless_coordinator = None
        app.input_controller_timer = SimpleNamespace(stop=lambda: calls.append("input timer"))
        app.refresh_timer = SimpleNamespace(stop=lambda: calls.append("timer"))
        app.files = SimpleNamespace(close=lambda: calls.append("files"))
        app.update_checker = SimpleNamespace(stop=lambda: calls.append("updates"))
        app.pairing = None
        app.file_drag = None
        app.audio_service = None
        app._beam_capture = None
        app.app_beam_feature = None
        app._app_beam_session_safety = None
        app.beam_endpoint = None
        app.server = SimpleNamespace(stop=lambda: calls.append("server"))
        app._stop_sending = lambda: calls.append("sender")
        app._hide_crossing = lambda: None
        app.tray = SimpleNamespace(hide=lambda: None)
        app.quit()
        app.quit()
        self.assertEqual(calls.count(("tray response", False)), 1)
        self.assertEqual(calls.count("files"), 1)
        self.assertEqual(calls.count("same undo timer"), 1)
        self.assertEqual(calls.count("home pill"), 1)
        self.assertLess(calls.index(("tray response", False)), calls.index("server"))
        self.assertLess(calls.index("files"), calls.index("server"))
        self.assertLess(calls.index("files"), calls.index("sender"))


class FilesViewTests(unittest.TestCase):
    def test_peer_label_cache_keeps_only_current_peers_and_transfer_history(self):
        old = "01" * 16
        self.page.refresh([(old, "Original name")])
        self.service.items = [{"id": "history", "peer": old, "direction": "send",
                               "state": "complete", "name": "synthetic.txt", "total": 1, "done": 1}]
        for index in range(2, 258):
            current = f"{index:032x}"
            self.page.refresh([(current, f"Peer {index}")])
            self.assertEqual(set(self.page._peer_labels), {old, current})
            self.assertIn("Original name", self.page._rows["history"].name.text())
        self.service.items = []
        self.page.refresh([(current, "Current name")])
        self.assertEqual(self.page._peer_labels, {current: "Current name"})
        self.page.refresh([])
        self.assertEqual(self.page._peer_labels, {})

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.service = Service()
        self.saved = []
        self.page = FilesPage(self.service, app_config.default_config(),
                              lambda *args: self.saved.append(args) or True,
                              str(Path.home() / "Downloads" / "Beamer"))
        self.clipboard = QApplication.clipboard()
        self.clipboard.clear()

    def tearDown(self):
        self.page.deleteLater()
        self.clipboard.clear()
        self.app.processEvents()

    def test_peer_label_churn_keeps_only_live_peers_and_retained_transfers(self):
        self.service.items = [dict(id='held', name='Held file', peer='held-peer',
            direction='send', state='complete', total=1, done=1)]
        self.page.refresh([('held-peer', 'Held peer')])
        for index in range(100):
            self.page.refresh([(str(index), f'Peer {index}')])
        self.assertEqual(self.page._peer_labels, {'held-peer': 'Held peer', '99': 'Peer 99'})
        self.assertEqual(self.page._rows['held'].item['peer_name'], 'Held peer')
        self.service.items = []
        self.page.refresh([])
        self.assertEqual(self.page._peer_labels, {})

    def test_paste_sends_only_local_file_urls_after_deliberate_click(self):
        mime = QMimeData()
        local = str(Path.home() / "example.txt")
        mime.setUrls([QUrl.fromLocalFile(local), QUrl("https://example.com/private"), QUrl.fromLocalFile(local)])
        self.clipboard.setMimeData(mime)
        peer = b"p" * 16
        self.page.refresh([(peer.hex(), "Other desktop")])
        self.assertEqual(self.service.calls, [])
        self.assertTrue(self.page.paste.isEnabled())
        self.page.paste.click()
        self.assertEqual(len(self.service.calls), 1)
        action, target, paths, regular_only = self.service.calls[0]
        self.assertEqual((action, target), ("offer", peer))
        self.assertFalse(regular_only)
        self.assertEqual([Path(path) for path in paths], [Path(local)])

    def test_copy_for_paste_uses_local_urls_and_copy_effect(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "example.txt"
            path.write_text("received", encoding="utf-8")
            row = TransferRow(self.service)
            self.clipboard.setText("Keep this until I choose Copy")
            item = {"id": "one", "name": path.name, "direction": "receive", "state": "complete",
                    "total": 8, "done": 8, "path": str(path)}
            row.refresh(item)
            self.assertEqual(self.clipboard.text(), "Keep this until I choose Copy")
            self.assertFalse(row.copy.isHidden())
            row.copy.click()
            self.assertEqual([Path(value) for value in local_clipboard_paths(self.clipboard)], [path])
            self.assertEqual(bytes(self.clipboard.mimeData().data("x-special/gnome-copied-files")).split(b"\n")[0], b"copy")
            self.assertEqual(bytes(self.clipboard.mimeData().data('application/x-qt-windows-mime;value="Preferred DropEffect"')), b"\x01\x00\x00\x00")
            row.deleteLater()

    def test_offer_waits_for_acceptance_and_never_opens_a_file(self):
        with patch("files_view.QDesktopServices.openUrl") as opened:
            self.service.items = [{"id": "one", "name": "Folder", "direction": "receive",
                                   "state": "awaiting_accept", "total": 1024, "done": 0}]
            self.page.refresh([])
            row = self.page._rows["one"]
            self.assertEqual(self.service.calls, [])
            self.assertTrue(row.accept.isHidden())
            self.assertFalse(row.accept.isEnabled())
            row.accept.click()
            self.assertEqual(self.service.calls, [])
            self.assertIn("Preparing offer", row.status.text())
            self.assertEqual(row.cancel.text(), "Decline")
            self.assertFalse(row.cancel.isHidden())
            self.assertTrue(row.copy.isHidden())
            row.refresh({**self.service.items[0], "state": "offered"})
            self.assertFalse(row.accept.isHidden())
            self.assertTrue(row.accept.isEnabled())
            row.accept.click()
            self.assertEqual(self.service.calls, [("accept", "one")])
            row.refresh({**self.service.items[0], "state": "paused", "done": 512})
            self.assertEqual(row.progress.value(), 500)
            row.resume.click()
            row.cancel.click()
            self.assertEqual(self.service.calls[-2:], [("resume", "one"), ("cancel", "one")])
            opened.assert_not_called()

    def test_newest_transfer_sits_first_so_a_waiting_accept_is_in_view(self):
        old = [{"id": f"old{index}", "name": "Old", "direction": "send", "state": "cancelled",
                "total": 1, "done": 0} for index in range(6)]
        self.service.items = old
        self.page.refresh([])
        self.service.items = old + [{"id": "new", "name": "Shot.png", "direction": "receive",
                                     "state": "offered", "total": 1, "done": 0}]
        self.page.refresh([])
        body = self.page.transfers.body
        self.assertIs(body.itemAt(body.indexOf(self.page.empty) + 1).widget(), self.page._rows["new"])

    def test_pending_accept_precedes_settings_and_newer_history(self):
        pending = {"id": "pending", "name": "Dropped.txt", "direction": "receive",
                   "state": "offered", "total": 1, "done": 0}
        self.service.items = [pending, {**pending, "id": "newer", "state": "complete"}]
        self.page.refresh([])
        self.assertIs(self.page.layout().itemAt(0).widget(), self.page.transfers)
        body = self.page.transfers.body
        self.assertIs(body.itemAt(body.indexOf(self.page.empty) + 1).widget(), self.page._rows["pending"])
        self.assertFalse(self.page._rows["pending"].accept.isHidden())
        self.assertEqual([], self.service.calls)
        self.service.items[0] = {**pending, "state": "complete"}
        self.page.refresh([])
        self.assertIs(body.itemAt(body.indexOf(self.page.empty) + 1).widget(), self.page._rows["newer"])

    def test_clipboard_status_follows_the_receive_result(self):
        row = TransferRow(self.service)
        self.addCleanup(row.deleteLater)
        item = dict(id="x", direction="receive", state="offered", total=50_000_001,
                    clipboard_over_limit=True, clipboard_limit=50_000_000)
        row.refresh(item)
        self.assertIn("Exceeds the 50.0 MB copy-paste limit", row.status.text())
        self.assertIn("limit by 1 B.", row.status.text())
        row.refresh(dict(item, state="complete"))
        self.assertNotIn("Exceeds", row.status.text())
        self.assertNotIn("Ready to paste", row.status.text())
        row.refresh(dict(item, state="complete", clipboard_populated=True))
        self.assertIn("Ready to paste", row.status.text())

    def test_copy_prefers_received_children_to_enclosing_transfer_folder(self):
        with TemporaryDirectory() as folder:
            first, second = Path(folder) / "one.txt", Path(folder) / "two.txt"
            first.write_text("one", encoding="utf-8")
            second.write_text("two", encoding="utf-8")
            row = TransferRow(self.service)
            row.refresh({"id": "two", "state": "complete", "direction": "receive", "path": folder,
                         "paths": [str(first), str(second)]})
            row.copy.click()
            self.assertEqual([Path(value) for value in local_clipboard_paths(self.clipboard)], [first, second])
            row.deleteLater()

    def test_disconnected_peer_disables_every_send_action(self):
        self.page.refresh([])
        self.assertFalse(self.page.send_files.isEnabled())
        self.assertFalse(self.page.send_folder.isEnabled())
        self.assertFalse(self.page.paste.isEnabled())

    def test_phone_target_sends_regular_files_only_and_disables_folder_choice(self):
        peer = b"p" * 16
        page = FilesPage(self.service, app_config.default_config(), lambda *args: True,
                         str(Path.home() / "Downloads" / "Beamer"),
                         regular_files_only=lambda value: value == peer.hex())
        page.refresh([(peer.hex(), "Phone · Connected")])
        self.assertFalse(page.send_folder.isEnabled())
        page.offer(["one.txt"])
        self.assertEqual(self.service.calls, [("offer", peer, ["one.txt"], True)])
        page.deleteLater()

    def test_preparing_transfer_can_be_cancelled_and_announces_progress(self):
        row = TransferRow(self.service)
        row.refresh({"id": "preparing", "name": "Folder", "direction": "send",
                     "state": "preparing", "total": 0, "done": 0})
        self.assertFalse(row.cancel.isHidden())
        self.assertFalse(row.progress.isHidden())
        self.assertEqual(row.progress.maximum(), 0)
        self.assertEqual(row.progress.accessibleName(), "File transfer progress")
        self.assertIn("Preparing", row.progress.accessibleDescription())
        row.cancel.click()
        self.assertEqual(self.service.calls[-1], ("cancel", "preparing"))
        row.refresh({**row.item, "state": "transferring", "done": 512, "total": 1024})
        self.assertEqual(row.progress.maximum(), 1000)
        self.assertEqual(row.progress.value(), 500)
        row.deleteLater()

    def test_transfer_error_explains_recovery_and_keeps_detail_plain(self):
        row = TransferRow(self.service)
        row.refresh({"id": "error", "name": "<b>Folder</b>", "direction": "receive",
                     "state": "error", "error": "<i>Permission denied</i>"})
        self.assertIn("Check the connection and destination folder", row.status.text())
        self.assertIn("<i>Permission denied</i>", row.status.text())
        self.assertEqual(row.status.textFormat(), Qt.TextFormat.PlainText)
        self.assertTrue(row.progress.isHidden())
        self.assertTrue(row.accept.isHidden())
        row.deleteLater()

    def test_flatpak_requires_destination_chooser(self):
        page = FilesPage(self.service, app_config.default_config(), lambda *_: True,
                         str(Path.home() / "Downloads" / "Beamer"), sandboxed=True)
        self.assertFalse(page.receive.isEnabled())
        chosen = str(Path.home() / "Granted")
        with patch.object(page, "_choose_paths", return_value=[chosen]):
            page.choose_receive_folder()
        self.assertTrue(page.receive.isEnabled())
        self.assertEqual(page.destination, chosen)
        page.deleteLater()


if __name__ == "__main__":
    unittest.main()
