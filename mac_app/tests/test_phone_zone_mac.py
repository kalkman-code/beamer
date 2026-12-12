"""Native Phone zone callback tests in a separate process."""

import json
import os
import tempfile
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import AppKit
import phone_zone_mac
from core import feature_flags, protocol
from phone_zone_mac import PhoneZoneTarget


PEER = bytes(range(1, 17))


class _UnorderedPhoneZoneTestPanel(phone_zone_mac._ChooserPanel):
    def makeKeyAndOrderFront_(self, sender):
        return None


class PhoneZoneNativeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(feature_flags, "PHONE_FEATURES", True))
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name).resolve() / "source.txt"
        self.path.write_text("local source", encoding="utf-8")
        self.offer = Mock(return_value=b"transfer-id")
        self.controller = SimpleNamespace(
            clock=lambda: 10.0,
            file_transfers=SimpleNamespace(offer=self.offer, snapshot=lambda: []),
            file_channel_caps=lambda _peer: frozenset(("files_v1", "files_v2")),
            _peers_up={},
            responder=SimpleNamespace(links=lambda: {PEER}),
            redirecting=False,
            receiving=False,
            owner=SimpleNamespace(away=False),
            crossing_paused=False,
            full_screen_app=None,
            home_hold=SimpleNamespace(blocks=lambda _now: False),
        )
        self.store = SimpleNamespace(current=lambda: {
            "mobile_ever_paired": True,
            "phone_zone": {"enabled": True, "screen_id": "primary", "position": "right", "size": "standard"},
            "peers": [{"id": protocol.id_text(PEER), "name": "Phone", "platform": "ios",
                       "port": 0, "in_use": True, "token": protocol.id_text(bytes(range(32)))}],
        })
        self.drag = SimpleNamespace(paths=["stale edge source"], handing_off=False, promises=[])
        self.target = PhoneZoneTarget.alloc().init()
        self.target.configure(self.controller, self.drag, self.store)
        self.target.panel = Mock()
        self.target.view = Mock()
        self.info = SimpleNamespace(draggingSequenceNumber=lambda: 42,
                                    draggingSourceOperationMask=lambda: AppKit.NSDragOperationCopy)
        self.paths_patch = patch.object(phone_zone_mac, "_local_file_paths", return_value=[str(self.path)])
        self.paths_read = self.paths_patch.start()

    def tearDown(self):
        self.paths_patch.stop()
        self.target.close()
        self.temp.cleanup()

    def test_enter_only_candidates_and_drop_re_reads_same_native_payload_before_offer(self):
        operation = self.target.drag_enter(self.info)
        self.assertEqual(operation, AppKit.NSDragOperationCopy)
        self.assertEqual(self.offer.call_count, 0)
        self.assertEqual(self.drag.paths, [])
        self.assertTrue(self.target.prepare_drop(self.info))
        self.assertTrue(self.target.perform_drop(self.info))
        self.offer.assert_called_once_with(PEER, (self.path,), regular_files_only=True)
        self.assertGreaterEqual(self.paths_read.call_count, 3)

    def test_chooser_uses_the_native_dialog_subrole_without_ordering_a_window(self):
        AppKit.NSApplication.sharedApplication()
        self.target.panel = None
        peer = dict(id=PEER, name="Synthetic phone", platform="ios", port=0,
                    connected=True, caps=["files_v1"], eligible=True)
        with patch.object(phone_zone_mac, "_ChooserPanel", _UnorderedPhoneZoneTestPanel):
            self.target._show_chooser([peer])
        panel = self.target.chooser
        panel.setReleasedWhenClosed_(False)
        try:
            self.assertFalse(panel.isVisible())
            self.assertEqual(panel.accessibilityRole(), AppKit.NSAccessibilityWindowRole)
            self.assertEqual(panel.accessibilitySubrole(), AppKit.NSAccessibilityDialogSubrole)
            self.assertEqual(len(self.target.chooser_rows), 1)
        finally:
            self.target._close_chooser()
            panel.close()

    def test_chooser_starts_at_first_row_and_keyboard_selection_reveals_it(self):
        AppKit.NSApplication.sharedApplication()
        self.target.panel = None
        peers = [dict(id=bytes([index + 1]) * 16, name=f"Synthetic phone {index}", platform="ios",
                      port=0, connected=True, caps=["files_v1"], eligible=True) for index in range(100)]
        self.target.peers = lambda: peers
        with patch.object(phone_zone_mac, "_ChooserPanel", _UnorderedPhoneZoneTestPanel):
            self.target._show_chooser(peers)
        panel = self.target.chooser
        panel.setReleasedWhenClosed_(False)
        try:
            first = self.target.chooser_rows[0][1]
            clip = first.enclosingScrollView().contentView()
            self.assertTrue(AppKit.NSContainsRect(clip.bounds(), first.convertRect_toView_(first.bounds(), clip)))
            last = self.target.chooser_rows[-1][1]
            last.scrollRectToVisible_(last.bounds())
            self.target.move_selection(1)
            self.assertEqual(self.target.selected_peer, peers[0]["id"])
            self.assertTrue(AppKit.NSContainsRect(clip.bounds(), first.convertRect_toView_(first.bounds(), clip)))
            last.scrollRectToVisible_(last.bounds())
            scrolled = tuple(clip.bounds().origin)
            self.target._refresh_chooser(peers)
            self.assertEqual(tuple(clip.bounds().origin), scrolled)
            self.assertFalse(panel.isVisible())
        finally:
            self.target._close_chooser()
            panel.close()

    def test_changed_payload_or_native_sequence_never_starts_an_offer(self):
        self.target.drag_enter(self.info)
        self.paths_read.return_value = [str(self.path), str(self.path)]
        self.assertFalse(self.target.perform_drop(self.info))
        self.offer.assert_not_called()

    def test_disallowed_remote_ownership_at_release_clears_candidate(self):
        self.target.drag_enter(self.info)
        self.controller.redirecting = True
        self.assertFalse(self.target.perform_drop(self.info))
        self.offer.assert_not_called()
        self.assertFalse(self.target.candidate)

    def test_disabling_zone_after_enter_blocks_release_without_waiting_for_timer(self):
        self.target.drag_enter(self.info)
        self.store.current = lambda: {
            "mobile_ever_paired": True,
            "phone_zone": {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"},
            "peers": [{"id": protocol.id_text(PEER), "name": "Phone", "platform": "ios",
                       "port": 0, "in_use": True, "token": protocol.id_text(bytes(range(32)))}],
        }
        self.assertFalse(self.target.perform_drop(self.info))
        self.offer.assert_not_called()

    def test_drop_without_copy_is_never_accepted(self):
        self.info.draggingSourceOperationMask = lambda: AppKit.NSDragOperationMove
        self.assertEqual(self.target.drag_enter(self.info), AppKit.NSDragOperationNone)
        self.assertFalse(self.target.prepare_drop(self.info))
        self.offer.assert_not_called()

    def test_invalid_regular_file_set_is_refused_as_a_whole(self):
        directory = Path(self.temp.name) / "folder"
        directory.mkdir()
        self.paths_read.return_value = [str(self.path), str(directory)]
        self.assertEqual(self.target.drag_enter(self.info), AppKit.NSDragOperationNone)
        self.offer.assert_not_called()

    def test_authenticated_old_phone_is_connected_but_has_no_file_capability(self):
        self.controller.file_channel_caps = lambda _peer: frozenset()
        self.controller.responder.links = lambda: {PEER}
        peer = self.target.peers()[0]
        self.assertTrue(peer["connected"])
        self.assertEqual(peer["caps"], [])


class PasteboardPayloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name).resolve() / "source.txt"
        self.path.write_text("source", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def read(self, item_types, urls):
        items = [SimpleNamespace(types=lambda values=types: values) for types in item_types]
        board = SimpleNamespace(
            pasteboardItems=lambda: items,
            readObjectsForClasses_options_=lambda _classes, _options: urls,
        )
        info = SimpleNamespace(draggingPasteboard=lambda: board)
        kit = SimpleNamespace(NSPasteboardTypeFileURL="public.file-url",
                              NSPasteboardURLReadingFileURLsOnlyKey="file-urls-only")
        foundation = SimpleNamespace(NSURL=object)
        with patch.object(phone_zone_mac, "AppKit", kit), patch.object(phone_zone_mac, "Foundation", foundation):
            return phone_zone_mac._local_file_paths(info)

    def url(self, path):
        return SimpleNamespace(isFileURL=lambda: True, path=lambda: str(path))

    def test_mixed_unsupported_item_rejects_the_whole_selection(self):
        self.assertIsNone(self.read([["public.file-url"], ["public.url"]], [self.url(self.path)]))

    def test_file_promise_and_symlink_are_rejected(self):
        self.assertIsNone(self.read([["public.file-url", "com.apple.filepromise"]], [self.url(self.path)]))
        link = Path(self.temp.name) / "linked.txt"
        link.symlink_to(self.path)
        self.assertIsNone(self.read([["public.file-url"]], [self.url(link)]))

    def test_all_regular_file_urls_are_retained_in_order(self):
        second = Path(self.temp.name) / "second.txt"
        second.write_text("second", encoding="utf-8")
        self.assertEqual(self.read([["public.file-url"], ["public.file-url"]],
                                   [self.url(self.path), self.url(second)]),
                         [str(self.path), str(second)])


class SyntheticPhoneChooserGeometryTests(unittest.TestCase):
    def test_corners_work_areas_counts_and_keyboard_without_captures(self):
        from mac_app.tests.render_gate5_phone import render

        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(os.environ.get("COMPLAYOUT2_OUT", temporary)) / "gate5-phone"
            render(destination, capture=False)
            rows = json.loads((destination / "phone-measurements.json").read_text())
            self.assertEqual(len(rows), 81)
            self.assertEqual(sum(row.get("synthetic", False) for row in rows), 64)
            actual = [row for row in rows if row.get("origin_source") == "zone-panel"]
            self.assertEqual(len(actual), 16)
            self.assertTrue(all(not row["window_visible"] and row["keyboard_selection"]
                                and row["send_stubbed"] and row["cancel"] for row in actual))
            self.assertFalse(list(destination.glob("*.png")))


if __name__ == "__main__":
    unittest.main()
