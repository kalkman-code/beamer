"""Run the Files checks in a separate process because they import the Mac app."""

import tempfile
import threading
import unittest
import sys
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import bridge
import AppKit
import clipboard_mac
from core import protocol
from file_receive_prompt import make_prompt
from kvm_bridge_app import ControlWindow, TrayApp
from settings_store import SettingsError, SettingsStore, config_to_raw, editable_default_config, raw_from_settings


PEER = bytes(range(1, 17))


class FileRoutesTests(unittest.TestCase):
    def test_drop_notice_explains_progress_without_requiring_a_second_accept(self):
        controller = bridge.KVMController.__new__(bridge.KVMController)
        controller._name_of = lambda _peer: "Synthetic PC"
        controller._alert = Mock()
        controller._file_offered({"peer": PEER.hex(), "name": "Dropped.txt", "dropped": True})
        message = controller._alert.call_args[0][1]
        self.assertIn("Dropped.txt", message)
        self.assertIn("Synthetic PC", message)
        self.assertIn("check progress", message)
        self.assertNotIn("Accept it", message)

    def controller(self, outbound=True, incoming=True):
        controller = bridge.KVMController.__new__(bridge.KVMController)
        controller._file_links_lock = threading.RLock()
        controller._file_peer_caps = {}
        controller.logger = Mock()
        controller.file_transfers = Mock()
        self.link = Mock()
        self.link.live.return_value = outbound
        self.link.caps = frozenset(("files_v1",))
        self.link.post.return_value = True
        controller._peers_up = {protocol.id_text(PEER): self.link}
        controller.responder = Mock()
        controller.responder.caps_of.return_value = frozenset(("files_v1",)) if incoming else None
        controller.responder.send.return_value = True
        controller.book = SimpleNamespace(peers=lambda: [
            {"id": protocol.id_text(PEER), "in_use": True, "port": 0, "platform": "ios"}
        ])
        return controller

    def test_two_directional_links_register_once_and_one_loss_keeps_transfers_live(self):
        controller = self.controller()
        controller._refresh_file_peer(PEER)
        controller._refresh_file_peer(PEER)
        self.assertEqual(controller.file_transfers.peer_up.call_count, 1)
        self.link.live.return_value = False
        controller._refresh_file_peer(PEER)
        controller.file_transfers.peer_down.assert_not_called()
        controller.responder.caps_of.return_value = None
        controller._refresh_file_peer(PEER)
        controller.file_transfers.peer_down.assert_called_once_with(PEER)

    def test_sends_prefer_outbound_and_do_not_switch_after_queue_refusal(self):
        controller = self.controller()
        message = {"type": "file", "data": {"kind": "cancel", "id": "a" * 32}}
        self.assertTrue(controller._send_file(PEER, message))
        controller.responder.send.assert_not_called()
        self.link.post.return_value = False
        self.assertFalse(controller._send_file(PEER, message))
        controller.responder.send.assert_not_called()

    def test_file_capable_responder_is_selected_when_outbound_has_no_file_cap(self):
        controller = self.controller()
        self.link.caps = frozenset(("clipboard",))
        self.assertTrue(controller._send_file(PEER, {
            "type": "file", "data": {"kind": "cancel", "id": "a" * 32}}))
        self.link.post.assert_not_called()
        controller.responder.send.assert_called_once()

    def test_unpair_or_in_use_off_blocks_a_still_live_channel(self):
        controller = self.controller()
        for peers in ([{"id": protocol.id_text(PEER), "in_use": False}], []):
            controller.book.peers = lambda peers=peers: peers
            self.assertFalse(controller._send_file(PEER, {
                "type": "file", "data": {"kind": "cancel", "id": "a" * 32}}))
        self.link.post.assert_not_called()
        controller.responder.send.assert_not_called()

    def test_old_peer_is_never_offered_file_messages(self):
        controller = self.controller(incoming=False)
        self.link.caps = frozenset(("clipboard",))
        controller._refresh_file_peer(PEER)
        controller.file_transfers.peer_up.assert_not_called()
        self.assertFalse(controller._send_file(PEER, {"type": "file"}))
        self.link.post.assert_not_called()

    def test_group_file_channel_follows_reconciliation_without_losing_prior_consent(self):
        controller = self.controller()
        ready = [False]
        controller.book.peers = lambda: [{"id": protocol.id_text(PEER), "in_use": True,
            "group_id": "synthetic-group", "group_existing": True}]
        controller.book.group_payload_allowed = lambda *_: ready[0]
        controller._refresh_file_peer(PEER)
        controller.file_transfers.peer_up.assert_not_called()
        ready[0] = True
        controller._refresh_file_peer(PEER)
        controller.file_transfers.peer_up.assert_called_once()
        ready[0] = False
        controller._refresh_file_peer(PEER)
        controller.file_transfers.peer_down.assert_called_once_with(PEER)
        controller.file_transfers.forget_peer.assert_not_called()


class FileSettingsTests(unittest.TestCase):
    def test_receiving_defaults_on_and_explicit_off_survives_ordinary_config_saves(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / "settings.json")
            cfg = store.save(config_to_raw(editable_default_config()))
            self.assertTrue(store.current()["files_receive"])
            destination = str(Path(directory) / "received")
            store.set_files(files_receive=False, files_max_mib=23, files_destination=destination)
            store.save(config_to_raw(cfg))
            saved = SettingsStore(store.path).current()
            self.assertEqual((saved["files_receive"], saved["files_max_mib"], saved["files_destination"]),
                             (False, 23, destination))
            self.assertNotIn("files_receive", raw_from_settings(saved))

    def test_bad_limit_and_relative_destination_do_not_overwrite_saved_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / "settings.json")
            store.save(config_to_raw(editable_default_config()))
            for changes in ({"files_max_mib": True}, {"files_max_mib": 0},
                            {"files_max_mib": 65537}, {"files_destination": "relative"},
                            {"files_receive": "yes"}):
                with self.subTest(changes=changes), self.assertRaises(SettingsError):
                    store.set_files(**changes)
            self.assertTrue(store.current()["files_receive"])
            self.assertEqual(store.current()["files_max_mib"], 1024)

    def test_phone_zone_is_local_default_off_and_excluded_from_shared_config(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / "settings.json")
            cfg = store.save(config_to_raw(editable_default_config()))
            self.assertEqual(store.current()["phone_zone"], {
                "enabled": False, "screen_id": "primary", "position": "right", "size": "standard"
            })
            store.set_phone_zone({"enabled": True, "screen_id": "mac:display", "position": "bottom_left",
                                  "size": "large"})
            store.save(config_to_raw(cfg))
            saved = SettingsStore(store.path).current()
            self.assertEqual(saved["phone_zone"]["screen_id"], "mac:display")
            self.assertTrue(saved["phone_zone"]["enabled"])
            self.assertNotIn("phone_zone", raw_from_settings(saved))
            store.set_phone_zone({"enabled": True, "screen_id": "primary", "position": "centre",
                                  "size": "standard"})
            self.assertEqual(store.current()["phone_zone"]["position"], "right")


class FileActionsTests(unittest.TestCase):
    def test_receiving_off_prompt_has_all_three_choices(self):
        with patch("file_receive_prompt.AppKit") as kit:
            prompt = make_prompt("Synthetic PC", "Report.txt", "69 bytes")
        self.assertIs(prompt, kit.NSAlert.alloc.return_value.init.return_value)
        prompt.setMessageText_.assert_called_once_with("Synthetic PC wants to send Report.txt (69 bytes).")
        prompt.setInformativeText_.assert_called_once_with("Allow file transfers from Synthetic PC?")
        self.assertEqual([args[0] for args, _kwargs in prompt.addButtonWithTitle_.call_args_list],
                         ["Allow once", "Always allow", "Decline"])

    def test_only_always_allow_remembers_the_sending_computer(self):
        row = {"id": "offer", "peer": PEER.hex(), "name": "Report.txt", "total": 69}
        other = bytes(range(2, 18))
        settings = {"peers": [{"id": protocol.id_text(peer)} for peer in (PEER, other)]}
        for button, allowed in ((AppKit.NSAlertFirstButtonReturn, True),
                                (AppKit.NSAlertSecondButtonReturn, True),
                                (AppKit.NSAlertThirdButtonReturn, False)):
            with self.subTest(button=button):
                service = Mock()
                store = Mock()
                store.current.return_value = settings
                app = SimpleNamespace(settings_store=store, controller=Mock(file_transfers=service),
                                      control_window=Mock(), _file_receive_prompts=[], _file_receive_prompt_open=False)
                app._next_file_receive_prompt = MethodType(TrayApp._next_file_receive_prompt, app)
                app._answer_file_receive = MethodType(TrayApp._answer_file_receive, app)
                with patch("kvm_bridge_app.make_file_receive_prompt") as prompt, \
                     patch("setup_once_ui.show_alert") as show:
                    TrayApp._file_receive_prompt(app, row)
                    service.respond_to_offer.assert_not_called()
                    alert, decline, answer = show.call_args.args
                    self.assertIs(alert, prompt.return_value)
                    self.assertEqual(decline, AppKit.NSAlertThirdButtonReturn)
                    answer(button)
                    self.assertFalse(app._file_receive_prompt_open)
                service.respond_to_offer.assert_called_once_with("offer", allowed)
                if button == AppKit.NSAlertSecondButtonReturn:
                    store.set_files.assert_called_once_with(files_receive_peers=[PEER.hex()])
                else:
                    store.set_files.assert_not_called()

    def test_small_files_show_bytes_instead_of_zero_megabytes(self):
        for count, label in ((0, "0 bytes"), (1, "1 byte"), (1.9, "1 byte"), (2, "2 bytes")):
            self.assertEqual(ControlWindow._file_size(None, count), label)
        self.assertEqual(ControlWindow._file_size(None, 37), "37 bytes")
        self.assertEqual(ControlWindow._file_size(None, 999), "999 bytes")
        self.assertEqual(ControlWindow._file_size(None, 1000), "1.0 KB")
        self.assertEqual(ControlWindow._file_size(None, 1_500_000), "1.5 MB")
        self.assertEqual(ControlWindow._file_size(None, 1_000_000_000), "1.0 GB")

    def test_transfer_progress_uses_the_card_width_even_with_action_buttons(self):
        from mac_app.tests.design_offscreen import offscreen_control_window, settle
        window = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        window._select_page("transfers")
        pending = dict(id="offer", direction="receive", state="offered", name="Field notes.wav",
                       total=50_000_001, clipboard_over_limit=True, clipboard_limit=50_000_000)
        active = dict(id="active", direction="send", state="transferring", name="Project.zip",
                      total=1_400_000_000, done=612_000_000, speed=18_500_000)
        window.controller.file_transfers.snapshot = lambda: [active, pending]
        for width in (1024, 640, 1024):
            window.window.setFrame_display_(((100000, 100000), (width, 760)), False)
            window.windowDidResize_(None)
            window._refresh_files()
            settle(window.window)
            available = window.pages["transfers"].contentView().bounds().size.width
            title, detail, _ = window._files_row_views["offer"]
            bar = window._files_row_views["active"][2]
            with self.subTest(width=width):
                self.assertGreater(bar.bounds().size.width, available * 0.6)
                self.assertGreater(title.view.bounds().size.width, available * 0.6)
                self.assertGreater(detail.view.bounds().size.width, min(available * 0.6, 360))
                self.assertIn("50.0 MB", detail.text)
                self.assertFalse(window.window.isVisible())

    def test_clipboard_status_follows_the_receive_result(self):
        item = dict(id="x", direction="receive", state="offered", total=50_000_001,
                    clipboard_over_limit=True, clipboard_limit=50_000_000)
        detail = Mock()
        window = SimpleNamespace(
            controller=Mock(), _refresh_pinned_portal_settings=Mock(), _files_peer_choices=(),
            files_peer=Mock(), files_send_buttons=[], files_peer_note=Mock(), settings_store=Mock(),
            _files_prefs=(True, 1024, str(Path.home() / "Downloads" / "Beamer"), False, 50, ()),
            _file_actions=lambda record: (), _files_structure=(("x", None, ()),),
            _file_size=lambda size: ControlWindow._file_size(None, size),
            _files_row_views={"x": (Mock(), detail, Mock())})
        window.controller.cfg.hide_addresses = False
        window.controller.file_peers.return_value = ()
        window.controller.file_transfers.snapshot.return_value = [item]
        window.settings_store.current.return_value = {}
        ControlWindow._refresh_files(window)
        self.assertIn("Exceeds the 50.0 MB copy-paste limit", detail.set.call_args.args[0])
        self.assertIn("limit by 1 B.", detail.set.call_args.args[0])
        item["state"] = "complete"
        ControlWindow._refresh_files(window)
        self.assertNotIn("Exceeds", detail.set.call_args.args[0])
        self.assertNotIn("Ready to paste", detail.set.call_args.args[0])
        item["clipboard_populated"] = True
        ControlWindow._refresh_files(window)
        self.assertIn("Ready to paste", detail.set.call_args.args[0])

    def test_only_received_completed_files_offer_clipboard_and_reveal_actions(self):
        item = {"direction": "receive", "state": "complete", "path": "/synthetic/received"}
        self.assertEqual(ControlWindow._file_actions(None, item),
                         (("Show in folder", "show"), ("Copy files", "copy")))
        self.assertEqual(ControlWindow._file_actions(None, {**item, "direction": "send"}), ())
        self.assertEqual(ControlWindow._file_actions(None, {**item, "state": "transferring"}),
                         (("Cancel", "cancel"),))

    def test_receive_offers_need_accept_and_paused_transfers_have_resume(self):
        item = {"direction": "receive", "state": "awaiting_accept"}
        self.assertEqual(ControlWindow._file_actions(None, item), (("Decline", "cancel"),))
        self.assertEqual(ControlWindow._file_actions(None, {**item, "state": "offered"}),
                         (("Accept", "accept"), ("Decline", "decline")))
        self.assertEqual(ControlWindow._file_actions(None, {**item, "state": "offered",
                                                            "consent_required": True}), ())
        self.assertEqual(ControlWindow._file_actions(None, {**item, "state": "paused"}),
                         (("Resume", "resume"), ("Cancel", "cancel")))

    def test_invalid_incoming_and_staging_limits_use_mb_and_restore_saved_values(self):
        for method, field in ((ControlWindow.filesLimitChanged_, "files_limit"),
                              (ControlWindow.clipboardFilePasteLimitChanged_, "clipboard_file_paste_limit")):
            with self.subTest(field=field):
                window = ControlWindow.__new__(ControlWindow)
                setattr(window, field, SimpleNamespace(stringValue=lambda: "65537"))
                window.receive_feedback = Mock()
                window._save_files = Mock()
                window._refresh_files = Mock()
                window._files_prefs = object()
                method(window, None)
                window.receive_feedback.set.assert_called_once_with(
                    "Enter a whole number from 1 to 65,536 MB.", ink="fault")
                window._save_files.assert_not_called()
                window._refresh_files.assert_called_once_with()
                self.assertIsNone(window._files_prefs)

    def test_received_copy_distinguishes_a_missing_file_from_a_clipboard_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "received.txt"
            item = dict(id="file", state="complete", direction="receive", path=str(path))
            copy_paths = Mock(return_value=False)
            window = ControlWindow.__new__(ControlWindow)
            window.controller = SimpleNamespace(
                file_transfers=SimpleNamespace(snapshot=lambda: [item]),
                clipboard=SimpleNamespace(set_file_paths=copy_paths),
            )
            window.files_feedback = Mock()
            sender = SimpleNamespace(identifier=lambda: "file:copy")
            ControlWindow.fileTransferAction_(window, sender)
            window.files_feedback.set.assert_called_with("These files are no longer in the save folder.", ink="fault")
            path.touch()
            ControlWindow.fileTransferAction_(window, sender)
            window.files_feedback.set.assert_called_with("The received files could not be copied for paste.", ink="fault")
            copy_paths.return_value = True
            ControlWindow.fileTransferAction_(window, sender)
            window.files_feedback.set.assert_called_with("Files copied. Paste them in your file manager.")

    def test_paste_empty_clipboard_never_creates_an_offer(self):
        window = ControlWindow.__new__(ControlWindow)
        window.controller = SimpleNamespace(clipboard=SimpleNamespace(get_file_paths=lambda: []))
        window.files_feedback = Mock()
        window._send_file_paths = Mock()
        ControlWindow.pasteFiles_(window, None)
        window._send_file_paths.assert_not_called()
        self.assertIn("No local files", window.files_feedback.set.call_args[0][0])


class FilePasteboardTests(unittest.TestCase):
    def test_reads_file_urls_only_and_ignores_remote_urls(self):
        def item(url):
            return SimpleNamespace(types=lambda: ["public.file-url"], dataForType_=lambda kind: url)

        board = SimpleNamespace(changeCount=lambda: 1, types=lambda: ["public.file-url"],
                                pasteboardItems=lambda: [item(b"file:///synthetic/copied"),
                                                         item(b"https://example.com"),
                                                         item(b"file:///synthetic/copied")])
        kit = SimpleNamespace(NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board))
        with patch.object(clipboard_mac, "AppKit", kit):
            self.assertEqual(clipboard_mac.get_file_paths(), ["/synthetic/copied"])

    def test_copy_missing_file_preserves_the_existing_pasteboard(self):
        board = Mock()
        kit = SimpleNamespace(NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board))
        with tempfile.TemporaryDirectory() as directory, patch.object(clipboard_mac, "AppKit", kit):
            self.assertFalse(clipboard_mac.set_file_paths([str(Path(directory) / "missing")]))
        board.clearContents.assert_not_called()

    def test_copy_received_file_writes_native_file_urls(self):
        board = Mock()
        board.writeObjects_.return_value = True
        kit = SimpleNamespace(NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board),
                              NSURL=SimpleNamespace(fileURLWithPath_=lambda path: ("file-url", path)))
        with tempfile.TemporaryDirectory() as directory, patch.object(clipboard_mac, "AppKit", kit):
            path = Path(directory) / "received.txt"
            path.write_text("a synthetic file", encoding="utf-8")
            self.assertTrue(clipboard_mac.set_file_paths([str(path)]))
            board.writeObjects_.assert_called_once_with([("file-url", str(path))])
        board.clearContents.assert_called_once()


if __name__ == "__main__":
    unittest.main()
