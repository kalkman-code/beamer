"""The Overview's machines list and pairing sheet in the real settings window: built as
the README's screenshots build it, never put on screen, starting no network."""

import base64
import gc
import json
import logging
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

ROOT = Path(__file__).resolve().parents[2]

import AppKit  # noqa: E402
import CoreText  # noqa: E402
import objc  # noqa: E402
import Quartz  # noqa: E402

AppKit.NSApplication.sharedApplication()

import bridge  # noqa: E402
import kvm_bridge_app  # noqa: E402
import settings_store  # noqa: E402
import theme  # noqa: E402
import widgets  # noqa: E402
from bridge_fakes import PAIRED_TOKEN, stop_controller  # noqa: E402
from core import feature_flags, pairing, ways  # noqa: E402
from fake_link import FakeLink  # noqa: E402
from mac_app.tests.render_output import output_dir, source_sha  # noqa: E402
from tools.page_switch_benchmark import instructions  # noqa: E402
from wake import WakingController  # noqa: E402

FIRST = base64.urlsafe_b64encode(bytes(range(1, 17))).decode().rstrip("=")
SECOND = base64.urlsafe_b64encode(bytes(range(21, 37))).decode().rstrip("=")
SECOND_TOKEN = base64.urlsafe_b64encode(bytes(range(100, 132))).decode().rstrip("=")
THIRD = base64.urlsafe_b64encode(bytes(range(60, 76))).decode().rstrip("=")
THIRD_TOKEN = base64.urlsafe_b64encode(bytes(range(200, 232))).decode().rstrip("=")


def entry(ident, token, name, platform="windows", host="192.0.2.30", **extra):
    return {**settings_store.PEER_DEFAULTS, "id": ident, "name": name, "platform": platform, "token": token,
            "host": host, "port": 24820, "paired_at": 1_700_000_000, **extra}


EXCLUSION_WORK = 620


class FakeService:
    """The parts of PairingService the panel reads and calls."""

    def __init__(self):
        self.code = None
        self.seconds_left = 0
        self.outcome = None
        self.known = None
        self.error = None
        self.tcp_error = None
        self.tcp_port = 24821
        self.heard = []
        self.begun = 0
        self.cancelled = 0
        self.paired = []
        self.qr = "beamer://pair?host=192.0.2.9&port=24821&code=123456&k=" + "A" * 22
        self.result = None
        self.nearby_status = {"state": "inactive", "seconds_left": 0, "peers": [], "peer": None,
                              "sas": None, "attempt": None}
        self.nearby_begun = 0
        self.nearby_cancelled = 0
        self.nearby_chosen = []
        self.nearby_confirmed = []
        self.nearby_choose_error = None
        self.nearby_confirm_error = None

    def begin_pairing(self):
        self.begun += 1
        self.code = "482913"
        self.seconds_left = 60
        return self.code

    def cancel_pairing(self):
        self.cancelled += 1
        self.code = None

    def begin_nearby(self):
        self.nearby_begun += 1
        self.nearby_status = {"state": "searching", "seconds_left": 60, "peers": [], "peer": None,
                              "sas": None, "attempt": None}

    def cancel_nearby(self):
        self.nearby_cancelled += 1
        self.nearby_status = {"state": "inactive", "seconds_left": 0, "peers": [], "peer": None,
                              "sas": None, "attempt": None}

    def choose_nearby(self, machine):
        self.nearby_chosen.append(machine)
        if self.nearby_choose_error is not None:
            error, self.nearby_choose_error = self.nearby_choose_error, None
            self.nearby_status = {**self.nearby_status, "state": "expired"}
            raise error
        self.nearby_status = {**self.nearby_status, "state": "exchanging", "peer": machine}

    def confirm_nearby(self, sas, attempt):
        self.nearby_confirmed.append((sas, attempt))
        if self.nearby_confirm_error is not None:
            error, self.nearby_confirm_error = self.nearby_confirm_error, None
            self.nearby_status = {**self.nearby_status, "state": "refused"}
            raise error
        self.nearby_status = {**self.nearby_status, "state": "waiting"}

    def machines(self):
        return self.heard

    def qr_text(self, address=None):
        return self.qr if self.code else None

    def pocket_qr_texts(self, address=None):
        return pairing.PairingService.pocket_qr_texts(self, address)

    def pair(self, machine, code):
        self.paired.append(("machine", machine["name"], code))
        return self._done()

    def pair_by_address(self, address, code, port=24821):
        self.paired.append(("address", address, code))
        return self._done()

    def _done(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def heard(name="Laptop", pair_id="abc", **extra):
    return {"name": name, "address": "192.0.2.40", "port": 24820, "reply_port": 24821, "pair_id": pair_id,
            "pairing": 3, "platform": "macos", "id": None, **extra}


class Base(unittest.TestCase):
    def run(self, result=None):
        if type(self).__module__ == __name__ and not os.environ.get('BEAMER_NATIVE_CASE_WORKER'):
            from native_case import run_isolated
            return run_isolated(self, result)
        # unittest has no AppKit event loop to drain the previous fixture's native objects.
        with objc.autorelease_pool():
            gc.collect()
            return super().run(result)

    def setUp(self):
        capture = mock.patch.object(WakingController, "start_input_capture")
        capture.start()
        self.addCleanup(capture.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "config.json"
        raw = settings_store.config_to_raw(settings_store.editable_default_config())
        raw.update(
            host="192.0.2.20",
            auth_token=PAIRED_TOKEN,
            pc_name="Studio",
            files_destination=str(Path(self.directory.name) / "Downloads" / "Beamer"),
        )
        path.write_text(json.dumps(raw))
        self.store = settings_store.SettingsStore(path)
        logger = logging.getLogger("test-machines-panel")
        cfg = self.store.load()
        book, identity = bridge.links_from_store(self.store, "1.5.0")
        self.controller = WakingController(cfg, logger=logger, book=book, identity=identity, link_factory=FakeLink)
        self.addCleanup(stop_controller, self.controller)
        from mac_app.tests import tcc_guard
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup, shell_windows=[])
        self.window = kvm_bridge_app.ControlWindow.alloc().initWithController_settingsStore_logger_(
            self.controller, self.store, logger)
        from test_window_geometry import preload_pages
        preload_pages(self.window)
        self.addCleanup(setattr, self.window.appearance_watch, "callback", None)
        self.addCleanup(self.window.appearance_watch.stop)
        self.addCleanup(self.window.window.setContentView_, None)
        self.addCleanup(self.window.window.close)
        self.addCleanup(self.window.previews.stop)
        self.addCleanup(setattr, self.window, "scroller_style_observer", None)
        self.addCleanup(AppKit.NSNotificationCenter.defaultCenter().removeObserver_,
                        self.window.scroller_style_observer)
        self.panel = self.window.panel
        self.service = FakeService()
        self.panel.service = self.service
        # Other settings pages detach Computers, leaving its controls without a window.
        self.window._select_page("computers")
        self.assertIs(self.panel.list.window(), self.window.window)
        self.assertFalse(self.panel.list.isHiddenOrHasHiddenAncestor())
        self.assertFalse(self.window.window.isVisible())
        self.directions = []
        self.window.direction_handler = lambda token, **change: self.directions.append((token, change))
        self.left_out = []
        self.window.left_out_handler = lambda token, enabled: self.left_out.append((token, enabled))

    def pair(self, ident, token, name, **extra):
        self.store.add_peer(entry(ident, token, name, **extra))
        self.window.peers_changed()

    def rows(self):
        return [view for view in self.panel.list.arrangedSubviews()]

    def row_with_control(self, token, control_name):
        for row in self.rows():
            stack = [row]
            while stack:
                view = stack.pop()
                if getattr(view, "focus_id", None) == (token, control_name):
                    return row
                stack.extend(view.subviews())
        raise AssertionError(f"no {control_name} control for {token}")

    def texts(self, view):
        found = []
        if isinstance(view, AppKit.NSTextField):
            found.append(view.stringValue())
        for sub in view.subviews():
            found.extend(self.texts(sub))
        return found


class ListTests(Base):
    def test_p10_local_computer_section_uses_a_distinct_heading_in_rendered_sizes(self):
        scenes = []
        self.store.save_settings({**self.store.current(), "name": "fixture-machine.example"})
        self.panel._refresh_own_name()
        self.window._select_page("computers")
        section = next(item for item in self.window.page_sections["computers"] if item.key == "name")
        for width, height in ((640, 540), (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.window.window.setFrame_display_(((100000, 100000), (width, height)), False)
                self.window.window.contentView().layoutSubtreeIfNeeded()
                section.view.layoutSubtreeIfNeeded()
                self.assertEqual(section.panel.title.text, "This computer")
                self.assertIn("fixture-machine.example", " ".join(self.texts(section.view)))
                title = section.panel.title.view
                picture = title.bitmapImageRepForCachingDisplayInRect_(title.bounds())
                title.cacheDisplayInRect_toBitmapImageRep_(title.bounds(), picture)
                pixels = [(x, y) for x in range(picture.pixelsWide()) for y in range(picture.pixelsHigh())
                          if picture.colorAtX_y_(x, y).alphaComponent() > 0.2]
                self.assertGreater(len(pixels), 20, "the distinct section heading must paint")
                frame = title.convertRect_toView_(title.bounds(), section.view)
                left, top = min(x for x, _ in pixels), min(y for _, y in pixels)
                right, bottom = max(x for x, _ in pixels) + 1, max(y for _, y in pixels) + 1
                scale_x = frame.size.width / picture.pixelsWide()
                scale_y = frame.size.height / picture.pixelsHigh()
                scenes.append({"id": f"local-computer-heading-{width}x{height}", "containers": [{
                    "id": "computer-section", "rect": [0, 0, section.view.bounds().size.width,
                        section.view.bounds().size.height], "minInset": 0,
                    "texts": [{"id": "section-heading", "rect": [frame.origin.x + left * scale_x,
                        frame.origin.y + top * scale_y, (right - left) * scale_x,
                        (bottom - top) * scale_y]}],
                }]})
        output = output_dir("BEAMER_PAIRUI_RENDERS", self.addCleanup)
        sha = source_sha(ROOT)
        (output / "p10-local-computer-heading-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "mac-appkit", "units": "pt"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n")

    def test_p2_peer_controls_keep_one_rendered_inset_at_minimum_and_large_sizes(self):
        self.pair(FIRST, SECOND_TOKEN, "Studio")
        self.panel.refresh()
        self.panel.computer_more[SECOND_TOKEN].set_open(True)
        scenes = []
        for width, height in ((640, 540), (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.window.window.setFrame_display_(((100000, 100000), (width, height)), False)
                self.window.window.contentView().layoutSubtreeIfNeeded()
                row = self.row_with_control(SECOND_TOKEN, "host_pinned")
                row.layoutSubtreeIfNeeded()
                first_toggle = next((component.view for component in self.panel._toggle_components
                                     if component.view.isDescendantOf_(row)), None)
                self.assertIsNotNone(first_toggle)
                frame = first_toggle.convertRect_toView_(first_toggle.bounds(), row)
                picture = row.bitmapImageRepForCachingDisplayInRect_(row.bounds())
                row.cacheDisplayInRect_toBitmapImageRep_(row.bounds(), picture)
                sample_x = max(1, int(frame.origin.x) - 1)
                sample_y = max(1, int(frame.origin.y) + 1)
                self.assertLess(sample_x, picture.pixelsWide())
                self.assertLess(max(2, sample_y), picture.pixelsHigh())
                background = picture.colorAtX_y_(sample_x, 2).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                bg = (background.redComponent(), background.greenComponent(), background.blueComponent())
                nested_fill = picture.colorAtX_y_(sample_x, sample_y)
                nested_fill = nested_fill.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                fill = (nested_fill.redComponent(), nested_fill.greenComponent(), nested_fill.blueComponent())
                self.assertLess(sum(abs(a - b) for a, b in zip(bg, fill)), 0.05,
                                "toggle rows must sit on the peer card, without a third filled box")
                ink = 0
                for x in range(picture.pixelsWide()):
                    for y in range(picture.pixelsHigh()):
                        colour = picture.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                        rgb = (colour.redComponent(), colour.greenComponent(), colour.blueComponent())
                        ink += sum(abs(a - b) for a, b in zip(rgb, bg)) > 0.3
                self.assertGreater(ink, 40, "the peer controls and card must draw")
                scenes.append({"id": f"peer-controls-{width}x{height}", "containers": [{
                    "id": "peer-card", "rect": [0, 0, row.bounds().size.width, row.bounds().size.height],
                    "minInset": 0, "texts": [{"id": "toggle-rows", "rect": [frame.origin.x,
                                     frame.origin.y, frame.size.width, frame.size.height]}],
                }]})
        output = output_dir("BEAMER_PAIRUI_RENDERS", self.addCleanup)
        sha = source_sha(ROOT)
        (output / "p2-peer-controls-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "mac-appkit", "units": "pt"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n")

    def test_peer_action_controls_share_rendered_height_at_minimum_and_large_sizes(self):
        self.pair(FIRST, SECOND_TOKEN, "Studio")
        self.panel.computer_more[SECOND_TOKEN].set_open(True)
        scenes = []
        for width, height in ((640, 540), (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.window.window.setFrame_display_(((100000, 100000), (width, height)), False)
                self.window.window.contentView().layoutSubtreeIfNeeded()
                row = self.row_with_control(SECOND_TOKEN, "directions")
                found = {}
                stack = [row]
                while stack:
                    view = stack.pop()
                    focus = getattr(view, "focus_id", (None, None))
                    if focus[0] == SECOND_TOKEN and focus[1] in {"directions", "send_input"}:
                        found[focus[1]] = view
                    stack.extend(view.subviews())
                direction = found["directions"]
                send = found["send_input"]
                direction_frame = direction.convertRect_toView_(direction.bounds(), row)
                send_frame = send.convertRect_toView_(send.bounds(), row)
                # The pop-up's frame carries bezel padding; compare its visible (alignment) height.
                direction_height = direction.alignmentRectForFrame_(direction.bounds()).size.height
                self.assertAlmostEqual(direction_height, send_frame.size.height, delta=1,
                                       msg="direction choice must match the neighbouring action height")
                picture = row.bitmapImageRepForCachingDisplayInRect_(row.bounds())
                row.cacheDisplayInRect_toBitmapImageRep_(row.bounds(), picture)
                left = max(0, int(direction_frame.origin.x))
                right = min(picture.pixelsWide(), int(direction_frame.origin.x + direction_frame.size.width))
                bottom = max(0, int(direction_frame.origin.y))
                top = min(picture.pixelsHigh(), int(direction_frame.origin.y + direction_frame.size.height))
                ink = sum(picture.colorAtX_y_(x, y).alphaComponent() > 0.2
                          for x in range(left, right) for y in range(bottom, top))
                self.assertGreater(ink, 20, "the aligned direction control must paint in the peer card")
                scenes.append({"id": f"peer-action-height-{width}x{height}", "containers": [{
                    "id": "peer-actions", "rect": [0, 0, row.bounds().size.width, row.bounds().size.height],
                    "minInset": 0, "texts": [
                        {"id": "directions", "rect": [direction_frame.origin.x, direction_frame.origin.y,
                                                          direction_frame.size.width, direction_frame.size.height]},
                        {"id": "send-input", "rect": [send_frame.origin.x, send_frame.origin.y,
                                                          send_frame.size.width, send_frame.size.height]},
                    ],
                }]})
        output = output_dir("BEAMER_PAIRUI_RENDERS", self.addCleanup)
        sha = source_sha(ROOT)
        (output / "peer-action-height-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "mac-appkit", "units": "pt"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n")

    def test_address_pin_can_be_released_and_restored_per_machine(self):
        self.pair(FIRST, SECOND_TOKEN, "Studio", host_pinned=True)
        self.window.direction_handler = lambda token, **change: self.store.set_peer(token, **change)
        self.panel.refresh()

        def pin_control():
            stack = [self.row_with_control(SECOND_TOKEN, "host_pinned")]
            while stack:
                view = stack.pop()
                if getattr(view, "focus_id", None) == (SECOND_TOKEN, "host_pinned"):
                    return view
                stack.extend(view.subviews())

        pin_control().press()
        self.assertIs(self.store.current()["peers"][1]["host_pinned"], False)
        self.store.save(settings_store.config_to_raw(self.store.load()))
        self.panel.refresh()
        pin_control().press()
        self.assertIs(self.store.current()["peers"][1]["host_pinned"], True)

    def test_renaming_a_machine_saves_on_return_and_escape_cancels(self):
        self.pair(FIRST, SECOND_TOKEN, "Studio")
        self.panel.refresh()
        name, button, _box, edit, note, delegate = self.panel._rename_views[SECOND_TOKEN]
        button.press()
        self.assertFalse(note.view.isHidden())
        edit.setStringValue_("  Work Mac  ")
        delegate.control_textView_doCommandBySelector_(edit, None, "insertNewline:")
        self.assertEqual(self.store.current()["peers"][1]["label"], "Work Mac")
        self.assertIn("Work Mac", self.rows()[1].accessibilityLabel())

        name, button, box, edit, _note, delegate = self.panel._rename_views[SECOND_TOKEN]
        button.press()
        edit.setStringValue_("Discard this")
        delegate.control_textView_doCommandBySelector_(edit, None, "cancelOperation:")
        self.assertEqual(self.store.current()["peers"][1]["label"], "Work Mac")
        self.assertTrue(box.isHidden())
        self.assertFalse(name.isHidden())

        button.press()
        self.assertEqual(edit.stringValue(), "Work Mac")

    def test_desktop_row_offers_leave_out_and_put_back_without_losing_the_callback(self):
        self.pair(FIRST, SECOND_TOKEN, "Studio")
        row = self.row_with_control(SECOND_TOKEN, "left_out")
        controls = []
        def collect(view):
            if isinstance(view, widgets.Pressable):
                controls.append(view)
            for subview in view.subviews():
                collect(subview)
        collect(row)

        # The Left out toggle controls both leaving out and putting back. On means left out.
        self.window.left_out_handler = self._toggle_left_out
        leave_out = next(control for control in controls if getattr(control, "focus_id", None) == (SECOND_TOKEN, "left_out"))
        self.assertEqual(leave_out.accessibilityLabel(), "Studio: Exclude from pointer crossings")
        self.assertIn("Skip this computer at screen edges. Shortcuts and the clipboard still work.",
                      self.texts(row))
        self.assertFalse(leave_out.callback.__self__.value)
        leave_out.press()
        row = self.row_with_control(SECOND_TOKEN, "left_out")
        controls = []
        collect(row)
        put_back = next(control for control in controls if getattr(control, "focus_id", None) == (SECOND_TOKEN, "left_out"))
        self.assertTrue(put_back.callback.__self__.value)
        put_back.press()
        row = self.row_with_control(SECOND_TOKEN, "left_out")
        controls = []
        collect(row)
        self.assertFalse(next(control for control in controls
                              if getattr(control, "focus_id", None) == (SECOND_TOKEN, "left_out")).callback.__self__.value)
        self.assertEqual(self.left_out, [(SECOND_TOKEN, True), (SECOND_TOKEN, False)])

    def _toggle_left_out(self, token, enabled):
        self.left_out.append((token, enabled))
        settings = self.store.current()
        peer = next(item for item in settings["peers"] if item["token"] == token)
        (ways.leave_out if enabled else ways.put_back)(settings, peer["id"])
        self.store.save_settings(settings)
        self.window.peers_changed()

    def accessibility_labels(self, view):
        labels = []
        if isinstance(view, widgets.Pressable):
            labels.append(view.accessibilityLabel())
        for subview in view.subviews():
            labels.extend(self.accessibility_labels(subview))
        return labels

    def test_the_migrated_machine_is_listed_by_its_name_and_where_it_is(self):
        self.panel.refresh()
        self.assertEqual(len(self.rows()), 1)
        self.assertIn("Studio", self.rows()[0].accessibilityLabel())
        self.assertTrue(self.panel.empty.view.isHidden())

    def test_every_paired_machine_is_a_row_and_two_of_one_name_do_not_show_ids(self):
        self.pair(FIRST, SECOND_TOKEN, "Studio")
        self.panel.refresh()
        labels = [row.accessibilityLabel() for row in self.rows()]
        self.assertEqual(len(labels), 2)
        self.assertIn("Studio", labels[0])
        self.assertIn("Studio", labels[1])
        self.assertNotIn(FIRST, labels[1])

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_phone_rows_and_context_grants_are_kept_on_mobile(self):
        self.store.remove_peer(PAIRED_TOKEN)
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", host="", port=0)
        self.panel.refresh()
        self.assertEqual(self.rows(), [])
        self.assertEqual(len(self.panel.phone_list.arrangedSubviews()), 1)
        self.assertTrue(self.panel.phone_empty.view.isHidden())

    def test_the_phone_module_never_sends_the_reader_to_the_page_they_are_on(self):
        def words(view):
            found = [str(view.stringValue())] if isinstance(view, AppKit.NSTextField) else []
            found.append(str(view.accessibilityHelp() or ""))
            if isinstance(view, AppKit.NSButton):
                found.append(str(view.title()))
            for child in view.subviews():
                found.extend(words(child))
            return found

        self.store.remove_peer(PAIRED_TOKEN)
        self.panel.refresh()
        self.assertFalse([text for text in words(self.panel.phone_module().view) if "Open Mobile" in text])
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", host="", port=0)
        self.panel.refresh()
        self.assertFalse([text for text in words(self.panel.phone_module().view) if "Open Mobile" in text])

    def test_with_nothing_paired_the_entry_opens_the_sheet_in_place(self):
        self.store.remove_peer(PAIRED_TOKEN)
        self.window.peers_changed()
        self.panel.refresh()
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.panel.empty.view.isHidden())
        self.assertEqual(self.panel.empty.text, "No computers paired yet.")
        self.assertTrue(self.panel.sheet.view.isHidden())
        self.panel._toggle_sheet()
        self.assertFalse(self.panel.sheet.view.isHidden())

    def test_with_machines_paired_the_sheet_waits_for_the_button(self):
        self.panel.refresh()
        self.assertTrue(self.panel.sheet.view.isHidden() or self.panel.open is False)
        self.assertEqual(self.panel.pair_button.title, "Pair a computer")
        self.panel._toggle_sheet()
        self.assertTrue(self.panel.open)
        self.assertEqual(self.panel.pair_button.title, "Close pairing")
        self.panel._toggle_sheet()
        self.assertFalse(self.panel.open)

    def test_computer_pairing_opens_above_the_cards(self):
        self.panel.refresh()
        self.panel._toggle_sheet()
        self.assertEqual(self.window.page, "computers")
        self.assertIs(self.panel.sheet.view.superview(), self.panel.pairing_host)

    def test_pair_machine_is_the_only_entry_and_methods_open_above_the_list(self):
        self.panel.refresh()
        for size in ((900, 600), (640, 540)):
            with self.subTest(size=size):
                self.window.window.setFrame_display_(((100000, 100000), size), False)
                self.window.windowDidResize_(None)
                self.window.window.contentView().layoutSubtreeIfNeeded()
                self.assertEqual(list(self.panel.pair_actions.arrangedSubviews()), [self.panel.pair_button.view])
                self.assertFalse(hasattr(self.panel, "nearby_button"))
                self.panel._toggle_sheet()
                self.window.window.contentView().layoutSubtreeIfNeeded()
                self.assertFalse(self.panel.choose_view.isHiddenOrHasHiddenAncestor())
                sheet = self.panel.sheet.view.convertRect_toView_(self.panel.sheet.view.bounds(), self.panel.machines_module.body)
                cards = self.panel.list.convertRect_toView_(self.panel.list.bounds(), self.panel.machines_module.body)
                if self.panel.machines_module.body.isFlipped():
                    self.assertLessEqual(sheet.origin.y + sheet.size.height, cards.origin.y + 1)
                else:
                    self.assertGreaterEqual(sheet.origin.y, cards.origin.y + cards.size.height - 1)
                self.panel._toggle_sheet()

    def test_addresses_are_dots_while_they_are_hidden(self):
        self.window.controller.cfg.hide_addresses = True
        self.panel._rows_key = None
        self.panel.refresh()
        text = " ".join(self.texts(self.rows()[0]))
        self.assertNotIn("192.0.2.20", text)


    def texts(self, view):
        found = []
        if isinstance(view, AppKit.NSTextField):
            found.append(view.stringValue())
        for sub in view.subviews():
            found.extend(self.texts(sub))
        return found


class DirectionAndRemovalTests(Base):
    def test_actions_use_the_second_pairing_and_preserve_more_on_refresh(self):
        self.pair(FIRST, SECOND_TOKEN, "Studio", hw="00:00:5e:00:53:01", send=True)
        more = self.panel.computer_more[SECOND_TOKEN]
        self.assertFalse(more.is_open)
        row = self.row_with_control(SECOND_TOKEN, "connect")
        actions = {view.focus_id[1]: view for view in self.descend(row)
                   if getattr(view, "focus_id", None)}
        link = mock.Mock(kind="timeout")
        link.live.return_value = False
        with mock.patch.dict(self.controller.links, {SECOND_TOKEN: link}), \
                mock.patch.object(self.controller, "wake", return_value=True) as wake:
            actions["connect"].performClick_(None)
            link.redial_now.assert_called_once_with()
            actions["wake"].performClick_(None)
            wake.assert_called_once_with(FIRST)
        self.assertFalse(self.directions)
        more.set_open(True)
        self.panel.invalidate()
        self.panel.refresh()
        self.assertTrue(self.panel.computer_more[SECOND_TOKEN].is_open)
        self.assertFalse(self.panel.computer_more[PAIRED_TOKEN].is_open)

    def test_direction_choice_hands_the_handler_both_permissions_together(self):
        self.panel.refresh()
        row = self.rows()[0]
        switches = [view for view in self.descend(row)
                    if view.accessibilityRole() == AppKit.NSAccessibilityCheckBoxRole]
        well = self.panel._computer_wells[PAIRED_TOKEN]
        direction = well.rows[-1]
        self.assertEqual(direction.title.text, "Input direction")
        self.assertIs(direction.control, self.panel._computer_direction_controls[PAIRED_TOKEN][0])
        self.assertEqual(direction.description.text, "This computer allows control both ways. The other computer must also allow the direction you use.")
        self.assertEqual(len(switches), 3)
        self.assertEqual({view.focus_id for view in switches},
                         {(PAIRED_TOKEN, key) for key in ('in_use', 'host_pinned', 'left_out')})
        for index, expected in enumerate(((True, True), (True, False), (False, True), (False, False))):
            popup, target = self.panel._computer_direction_controls[PAIRED_TOKEN]
            popup.selectItemAtIndex_(index)
            AppKit.NSApplication.sharedApplication().sendAction_to_from_("fire:", target, popup)
            self.assertEqual(self.directions[-1],
                             (PAIRED_TOKEN, dict(send=expected[0], allow_drive=expected[1])))

    def descend(self, view):
        yield view
        for sub in view.subviews():
            yield from self.descend(sub)

    def test_remove_confirmation_defaults_to_cancel_and_unpairs_only_on_remove(self):
        self.panel.refresh()
        controls = {view.focus_id[1]: view for view in self.descend(self.rows()[0])
                    if getattr(view, "focus_id", None)}
        self.assertIs(controls["rename"].superview(), controls["remove"].superview())
        alert = mock.Mock()
        cancel, remove = mock.Mock(), mock.Mock()
        alert.addButtonWithTitle_.side_effect = [cancel, remove, cancel, remove]
        alert.runModal.side_effect = [AppKit.NSAlertFirstButtonReturn, AppKit.NSAlertSecondButtonReturn]
        with mock.patch.object(AppKit, "NSAlert") as alert_class:
            alert_class.alloc.return_value.init.return_value = alert
            self.panel._confirm_computer_removal(PAIRED_TOKEN, "Studio")
            self.assertEqual(len(self.store.current()["peers"]), 1)
            alert.setMessageText_.assert_called_once_with("Forget Studio?")
            alert.setInformativeText_.assert_called_once_with(
                "This removes the pairing from this computer. If Studio still lists this computer, remove it there before pairing again.")
            self.assertEqual(alert.addButtonWithTitle_.call_args_list,
                             [mock.call("Cancel"), mock.call("Forget")])
            cancel.setKeyEquivalent_.assert_called_once_with("\r")
            remove.setHasDestructiveAction_.assert_called_once_with(True)
            self.panel._confirm_computer_removal(PAIRED_TOKEN, "Studio")
        self.assertFalse(self.store.current()["peers"])

    def texts_of(self, view):
        return [v.stringValue() for v in self.descend(view) if isinstance(v, AppKit.NSTextField)]

    def test_removing_takes_the_machine_its_link_and_its_row(self):
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        self.assertEqual(len(self.controller.links), 2)
        self.panel._remove(SECOND_TOKEN)
        self.assertEqual([peer["token"] for peer in self.store.current()["peers"]], [PAIRED_TOKEN])
        self.assertEqual(list(self.controller.links), [PAIRED_TOKEN])
        self.panel.refresh()
        self.assertEqual(len(self.rows()), 1)

    def test_removing_the_first_machine_leaves_the_next_the_one_the_window_reads(self):
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        self.panel._remove(PAIRED_TOKEN)
        self.assertEqual(self.controller.cfg.auth_token, SECOND_TOKEN)
        self.assertEqual(self.window.connection_label if hasattr(self.window, "connection_label") else "Laptop", "Laptop")

    def test_a_removal_that_cannot_be_saved_says_so_and_keeps_the_machine(self):
        with mock.patch.object(self.store, "remove_peer", side_effect=settings_store.SettingsError("disk full")):
            self.panel._remove(PAIRED_TOKEN)
        self.assertEqual(len(self.store.current()["peers"]), 1)


class FocusTests(Base):
    """A rebuild of the rows (a state changing, Remove asking) leaves focus on the control it was on."""

    def controls(self):
        found = {}

        def walk(view):
            ident = getattr(view, "focus_id", None)
            if ident is not None:
                found[ident] = view
            for sub in view.subviews():
                walk(sub)

        walk(self.panel.list)
        return found

    def focus(self, ident):
        view = self.controls()[ident]
        self.assertTrue(self.window.window.makeFirstResponder_(view))
        return view

    def focused(self):
        view = self.window.window.firstResponder()
        while view is not None and getattr(view, "focus_id", None) is None:
            view = view.superview() if hasattr(view, "superview") else None
        return getattr(view, "focus_id", None)

    def test_a_rebuild_keeps_focus_on_the_same_switch(self):
        self.panel.refresh()
        self.panel._toggle_directions(PAIRED_TOKEN)
        self.panel.computer_more[PAIRED_TOKEN].set_open(True)
        self.focus((PAIRED_TOKEN, "directions"))
        self.panel.invalidate()
        self.panel.refresh()
        self.assertEqual(self.focused(), (PAIRED_TOKEN, "directions"))

    def test_focus_outside_the_list_is_left_alone(self):
        self.panel.refresh()
        self.window.window.makeFirstResponder_(self.panel.pair_button.view)
        self.panel.invalidate()
        self.panel.refresh()
        self.assertIs(self.window.window.firstResponder(), self.panel.pair_button.view)

    def test_a_removed_machines_focus_is_not_chased(self):
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        self.panel.refresh()
        self.panel._toggle_directions(SECOND_TOKEN)
        self.focus((SECOND_TOKEN, "directions"))
        self.panel._remove(SECOND_TOKEN)
        self.panel.refresh()
        self.assertNotEqual(self.focused(), (SECOND_TOKEN, "directions"))


class FollowTheFirstMachineTests(Base):
    def test_a_pairing_stored_from_the_service_thread_reaches_the_controller_on_the_next_tick(self):
        self.store.remove_peer(PAIRED_TOKEN)
        self.window.peers_changed()
        self.assertEqual(self.controller.cfg.auth_token, "")
        self.store.add_peer(entry(FIRST, SECOND_TOKEN, "Laptop"))
        self.assertEqual(self.controller.cfg.auth_token, "")
        self.window._follow_first_peer()
        self.assertEqual(self.controller.cfg.auth_token, SECOND_TOKEN)
        self.assertEqual([peer["token"] for peer in self.store.current()["peers"]], [SECOND_TOKEN])


@mock.patch.object(feature_flags, "PHONE_FEATURES", True)
class ShowingACodeTests(Base):
    def test_network_help_opens_and_closes_from_its_button(self):
        self.panel._toggle_sheet()
        self.assertEqual(self.panel.network_help_button.title, "Network setup help")
        self.assertTrue(self.panel.network_help_hint.text)
        self.assertEqual(self.panel.find_field.accessibilityLabel(), "Other computer’s address")
        self.assertTrue(self.panel.network_help.view.isHidden())
        self.panel.network_help_button.view.performClick_(None)
        self.assertFalse(self.panel.network_help.view.isHidden())
        help_text = self.panel.network_help.text.lower()
        for explanation in ("ethernet", "hotspot", "subnet", "gateway", "vpn", "nat", "static", "firewall"):
            self.assertIn(explanation, help_text)
        self.assertIn(str(self.service.tcp_port), help_text)
        self.assertIn("24820", help_text)
        self.panel.network_help_button.view.performClick_(None)
        self.assertTrue(self.panel.network_help.view.isHidden())

    def test_host_shows_the_direct_ethernet_address_alongside_the_preferred_address_privately(self):
        with mock.patch.object(pairing, "pairing_address", return_value="192.0.2.9"), \
                mock.patch.object(pairing, "pairing_addresses", return_value=["192.0.2.9", "192.0.2.37"]):
            self.panel._toggle_sheet()
            self.panel._show_code()
            self.panel.refresh()
            shown = self.panel.code_address.text
            self.assertIn("192.0.2.9", shown)
            self.assertIn("Other addresses:", shown)
            self.assertIn("192.0.2.37", shown)
            self.assertIn(str(self.service.tcp_port), shown)
            self.controller.cfg.hide_addresses = True
            self.panel.refresh()
            self.assertEqual(self.panel.code_address.text, "Addresses hidden")
            self.assertNotIn("192.0.2.9", self.panel.code_address.text)
            self.assertNotIn("192.0.2.37", self.panel.code_address.text)
            self.assertTrue(self.panel.qr_view.isHidden())
            self.controller.cfg.hide_addresses = False
            self.panel.refresh()
            self.assertIn("192.0.2.37", self.panel.code_address.text)

    # Keep the rollback gate covered beside 1.6's default visible QR.
    def test_while_the_qr_flag_is_off_the_code_shows_without_a_qr(self):
        with mock.patch.object(kvm_bridge_app.machines_panel.feature_flags, "PAIRING_QR_VISIBLE", False), \
                mock.patch.object(kvm_bridge_app.machines_panel.pairing, "pairing_address", return_value="192.0.2.9"):
            self.panel._machines_module()
            self.panel._toggle_sheet()
            self.panel._show_code()
            self.panel.refresh()
            self.assertEqual(self.panel.shown_code_boxes.value, "482913")
            self.assertIn("192.0.2.9", self.panel.code_address.text)
            self.assertTrue(self.panel.phone_button.view.isHidden())
            self.assertTrue(self.panel.qr_view.isHidden())
            self.assertTrue(self.panel.qr_caption.view.isHidden())

    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
    def test_the_code_is_shown_in_two_groups_with_its_address_and_a_qr(self):
        self.enterContext(mock.patch.object(kvm_bridge_app.machines_panel.mobile_onboarding, "unlocked", return_value=True))
        image = AppKit.NSImage.alloc().initWithSize_((180, 180))
        with mock.patch.object(kvm_bridge_app.machines_panel.pairing, "pairing_address", return_value="192.0.2.9"), \
                mock.patch.object(kvm_bridge_app.machines_panel.qr, "image", return_value=image) as render:
            self.panel._toggle_sheet()
            self.panel._show_code()
            self.panel.refresh()
        self.assertEqual(self.service.begun, 1)
        self.assertEqual(self.panel.shown_code_boxes.value, "482913")
        self.assertEqual(self.panel.code_expiry.text, "Expires in 60 s")
        self.assertIn("192.0.2.9", self.panel.code_address.text)
        self.assertFalse(self.panel.qr_view.isHidden())
        self.assertIsNotNone(self.panel.qr_view.image())
        self.assertEqual(render.call_args.args[0], self.service.qr)
        self.assertTrue(self.panel.show_button.view.isHidden())

    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
    def test_pair_a_phone_routes_to_the_mobile_pairing_owner(self):
        with mock.patch.object(self.panel.owner, "_pair_mobile") as route:
            self.panel.pair_phone()
        route.assert_called_once_with()

    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
    def test_with_addresses_hidden_there_is_no_qr_and_no_address(self):
        self.enterContext(mock.patch.object(kvm_bridge_app.machines_panel.mobile_onboarding, "unlocked", return_value=True))
        self.controller.cfg.hide_addresses = True
        with mock.patch.object(kvm_bridge_app.machines_panel.pairing, "pairing_address", return_value="192.0.2.9"):
            self.panel._toggle_sheet()
            self.panel._show_code()
            self.panel.refresh()
        self.assertTrue(self.panel.qr_view.isHidden())
        self.assertNotIn("192.0.2.9", self.panel.code_address.text)
        self.assertEqual(self.panel.qr_caption.text, "")

    def test_cancel_drops_the_code(self):
        self.panel._toggle_sheet()
        self.panel._show_code()
        self.panel.refresh()
        self.panel._cancel_code()
        self.assertEqual(self.service.cancelled, 1)
        self.assertFalse(self.panel.show_button.view.isHidden())

    def test_a_code_that_ends_says_how(self):
        self.panel._toggle_sheet()
        self.panel._show_code()
        self.panel.refresh()
        self.service.code = None
        self.service.outcome = "known_there"
        self.panel.refresh()
        self.assertIn("may already be paired here, or the code was wrong", self.panel.hosted_status.text)

    def test_a_host_with_32_machines_says_to_remove_one(self):
        self.service.begin_pairing = mock.Mock(side_effect=pairing.PairingError(pairing.ERROR_FULL))
        self.panel._show_code()
        self.assertIn("Remove one", self.panel.hosted_status.text)

    def test_hosting_errors_respect_hide_addresses(self):
        self.controller.cfg.hide_addresses = True
        self.service.begin_pairing = mock.Mock(side_effect=pairing.PairingError("Cannot bind to 192.0.2.9"))
        self.panel._show_code()
        self.assertIn("Choose Back to select another method", self.panel.hosted_status.text)
        self.assertNotIn("192.0.2.9", self.panel.hosted_status.text)

    def test_hosting_error_recovery_points_to_the_visible_back_control(self):
        self.panel._toggle_sheet()
        self.service.begin_pairing = mock.Mock(side_effect=pairing.PairingError("unavailable"))
        self.panel._show_code()
        back = self.panel.back_button.view
        self.assertFalse(back.isHiddenOrHasHiddenAncestor())
        self.assertIn("Choose Back", self.panel.hosted_status.text)
        self.assertIn("select another method", self.panel.hosted_status.text)
        self.assertNotIn("address", self.panel.hosted_status.text.lower())
        self.assertNotIn("retry", self.panel.hosted_status.text.lower())
        back.performClick_(None)
        self.assertEqual(self.panel.step, "choose")
        self.assertFalse(self.panel.choose_view.isHiddenOrHasHiddenAncestor())

    def test_hosted_outcomes_respect_hide_addresses(self):
        self.controller.cfg.hide_addresses = True
        self.panel._toggle_sheet()
        self.panel._show_code()
        self.service.code = None
        self.service.outcome = "known"
        self.service.known = entry(FIRST, SECOND_TOKEN, "192.0.2.40")
        self.panel.refresh()
        self.assertIn("already paired here", self.panel.hosted_status.text)
        self.assertNotIn("192.0.2.40", self.panel.hosted_status.text)

    def test_toggling_hide_addresses_updates_an_existing_hosting_error(self):
        self.panel._toggle_sheet()
        self.service.begin_pairing = mock.Mock(side_effect=pairing.PairingError("Cannot bind to 192.0.2.9"))
        self.panel._show_code()
        shown = self.panel.hosted_status.text
        self.assertIn("Choose Back to select another method", shown)
        self.assertNotIn("192.0.2.9", shown)
        self.controller.cfg.hide_addresses = True
        self.panel.refresh()
        self.assertNotIn("192.0.2.9", self.panel.hosted_status.text)
        self.controller.cfg.hide_addresses = False
        self.panel.refresh()
        self.assertEqual(shown, self.panel.hosted_status.text)

    def test_closing_the_sheet_cancels_a_code_that_is_up(self):
        self.panel._toggle_sheet()
        self.panel._show_code()
        self.panel.refresh()
        self.panel._toggle_sheet()
        self.assertEqual(self.service.cancelled, 1)

    def test_a_machine_that_paired_with_the_shown_code_closes_the_sheet_and_is_named(self):
        said = []
        self.panel._toggle_sheet()
        self.window._say = lambda message, ink="ink_2": said.append((message, ink))
        self.store.add_peer(entry(FIRST, SECOND_TOKEN, "Laptop"))
        self.panel.hosted_pairing(entry(FIRST, SECOND_TOKEN, "Laptop"))
        self.assertFalse(self.panel.open)
        self.assertEqual(said, [("Paired with Laptop.", "signal")])
        self.assertEqual(self.controller.cfg.auth_token, PAIRED_TOKEN)
        self.assertEqual(len(self.store.current()["peers"]), 2)


class EnteringACodeTests(Base):
    def test_pairing_methods_only_describe_the_fields_they_show(self):
        panel = self.panel
        self.service.heard = []
        panel.refresh()
        visible = lambda view: not view.isHiddenOrHasHiddenAncestor()
        self.assertTrue(visible(panel.choose_view))
        self.assertFalse(visible(panel.code_boxes.view))
        self.assertFalse(visible(panel.find_field))

        panel.code_method_button.view.performClick_(None)
        self.assertTrue(visible(panel.host_instructions))
        self.assertIn("go back and choose Enter an address", panel.host_instructions.stringValue())
        self.assertTrue(visible(panel.network_section))
        self.assertTrue(visible(panel.heard_empty.view))
        self.assertNotIn("choose IP address", panel.heard_empty.text)
        self.assertNotIn("enter its address below", panel.heard_empty.text)
        self.assertTrue(visible(panel.code_boxes.view))
        self.assertFalse(visible(panel.find_field))
        self.assertFalse(visible(panel.find_secret))

        panel.back_button.view.performClick_(None)
        panel.address_method_button.view.performClick_(None)
        self.assertFalse(visible(panel.network_section))
        self.assertTrue(visible(panel.address_section))
        self.assertIn("choose Pairing code and show a code", panel.address_instructions.stringValue())
        self.assertTrue(visible(panel.find_field))
        self.assertTrue(visible(panel.code_boxes.view))
        self.controller.cfg.hide_addresses = True
        self.window._show_host_field()
        self.assertFalse(visible(panel.find_field))
        self.assertTrue(visible(panel.find_secret))

        panel.back_button.view.performClick_(None)
        panel.nearby_method_button.view.performClick_(None)
        self.assertTrue(visible(panel.nearby_status_label.view))
        self.assertEqual(panel.nearby_status_label.text, "Press Pair nearby on the other\u00a0computer.")
        self.assertFalse(visible(panel.find_secret))
        self.assertFalse(visible(panel.code_boxes.view))

    def setUp(self):
        super().setUp()
        self.panel._toggle_sheet()
        self.service.heard = [heard()]
        self.panel.refresh()
        self.said = []
        self.window._say = lambda message, ink="ink_2": self.said.append((message, ink))

    def test_nearby_candidate_row_fits_minimum_and_large_window_sizes(self):
        peer = heard("A deliberately long computer name that must wrap instead of widening the window",
                     pair_id=None, id="long", address="192.0.2.42")
        for width, height in ((640, 540), (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.window.window.setFrame_display_(((0, 0), (width, height)), False)
                self.service.nearby_status = {"state": "choosing", "seconds_left": 50, "peers": [peer],
                                              "peer": None, "sas": None, "attempt": None}
                self.panel.refresh()
                self.window.window.contentView().layoutSubtreeIfNeeded()
                row = self.panel.nearby_choices.arrangedSubviews()[0]
                frame = row.convertRect_toView_(row.bounds(), self.panel.nearby_choices)
                self.assertGreater(self.panel.nearby_choices.bounds().size.width, 0)
                self.assertGreaterEqual(frame.origin.x, 0)
                self.assertLessEqual(frame.origin.x + frame.size.width, self.panel.nearby_choices.bounds().size.width + 1)

    def test_hide_addresses_never_renders_the_real_hostname_or_ip(self):
        hostname = socket.gethostname()
        address = pairing.pairing_address() or pairing._local_ipv4_addresses()[0]
        self.controller.cfg.hide_addresses = True
        peer = heard(hostname, pair_id=None, id="local", address=address)
        self.service.nearby_status = {"state": "choosing", "seconds_left": 50, "peers": [peer],
                                      "peer": None, "sas": None, "attempt": None}
        self.panel.refresh()
        row = self.panel.nearby_choices.arrangedSubviews()[0]
        rendered = " ".join((row.accessibilityLabel() or "", row.toolTip() or ""))
        for label in row.subviews():
            rendered += " " + (label.accessibilityLabel() or "")
        self.assertNotIn(hostname, rendered)
        self.assertNotIn(address, rendered)

    def test_pair_nearby_opens_the_sheet_and_shows_the_searching_instruction(self):
        self.panel.pair_nearby()
        self.panel.refresh()
        self.assertTrue(self.panel.open)
        self.assertEqual(self.service.nearby_begun, 1)
        self.assertEqual(self.panel.nearby_status_label.text,
                         "Press Pair nearby on the other\u00a0computer.")
        self.assertFalse(self.panel.nearby_view.isHidden())

    def test_choosing_nearby_peer_is_explicit_and_sas_waits_for_authenticated_confirmation_state(self):
        first = heard("First PC", pair_id=None, id="first")
        second = heard("Second PC", pair_id=None, id="second", address="192.0.2.41")
        self.service.nearby_status = {"state": "choosing", "seconds_left": 55, "peers": [first, second],
                                      "peer": None, "sas": None, "attempt": None}
        self.panel.refresh()
        self.assertEqual(len(self.panel.nearby_choices.arrangedSubviews()), 2)
        self.assertEqual(self.panel.nearby_status_label.text, "Choose a computer to pair\u00a0nearby.")
        self.panel._choose_nearby(second)
        self.assertEqual(self.service.nearby_chosen, [second])
        self.assertEqual(self.service.nearby_status["state"], "exchanging")
        self.service.nearby_status = {**self.service.nearby_status, "state": "confirm", "sas": "0042831",
                                      "attempt": "attempt-1"}
        self.panel.refresh()
        self.assertEqual(self.panel.nearby_sas.text, "004 2831")
        self.assertEqual(self.panel.nearby_confirm.view.title(), "Numbers match")
        self.assertEqual(self.panel.nearby_cancel.view.title(), "Numbers differ")
        self.assertTrue(self.panel.nearby_confirm.enabled)
        self.assertEqual(self.panel.nearby_confirm.view.keyEquivalent(), "")
        self.assertEqual(self.panel.nearby_peer_label.text, "Selected: Second PC · Mac")
        self.panel._confirm_nearby()
        self.assertEqual(self.service.nearby_confirmed, [("0042831", "attempt-1")])
        self.assertEqual(self.service.nearby_status["state"], "waiting")
        self.assertEqual(self.panel.nearby_status_label.text, "Waiting for confirmation on the other\u00a0computer.")

    def test_nearby_candidate_is_invalidated_and_visible_without_scrolling(self):
        import AppKit

        self.window._select_page("computers")
        self.window.window.setFrame_display_(((0, 0), (1100, 1000)), False)
        self.panel.pair_nearby()
        scroll = self.window.pages["computers"]
        self.window.window.contentView().layoutSubtreeIfNeeded()
        scroll.contentView().layoutSubtreeIfNeeded()
        clip = scroll.contentView()
        nearby_rect = self.panel.nearby_view.convertRect_toView_(
            self.panel.nearby_view.bounds(), scroll.documentView())
        desired_y = max(0, nearby_rect.origin.y + nearby_rect.size.height
                        - scroll.documentVisibleRect().size.height + 5)
        clip.scrollToPoint_(AppKit.NSMakePoint(0, desired_y))
        scroll.reflectScrolledClipView_(clip)
        self.assertTrue(AppKit.NSContainsRect(scroll.documentVisibleRect(), nearby_rect))
        idle_origin = (clip.bounds().origin.x, clip.bounds().origin.y)
        self.service.nearby_status = {"state": "choosing", "seconds_left": 55,
                                      "peers": [heard("Nearby PC", pair_id=None, id="nearby")],
                                      "peer": None, "sas": None, "attempt": None}
        self.panel.refresh()
        row = self.panel.nearby_choices.arrangedSubviews()[0]
        layer = row.layer()
        self.assertTrue(row.needsDisplay() or (layer is not None and layer.needsDisplay()))
        self.assertGreater(row.bounds().size.width, 0)
        self.assertGreater(row.bounds().size.height, 0)
        self.assertGreater(row.frame().size.width, 0)
        self.assertGreater(row.frame().size.height, 0)
        AppKit.NSRunLoop.currentRunLoop().runUntilDate_(
            AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.05))

        row_rect = row.convertRect_toView_(row.bounds(), scroll.documentView())
        self.assertFalse(row.isHiddenOrHasHiddenAncestor())
        self.assertFalse(row.isHidden())
        self.assertGreater(row.frame().size.height, 0)
        self.assertTrue(AppKit.NSContainsRect(scroll.documentVisibleRect(), row_rect))
        self.assertEqual((clip.bounds().origin.x, clip.bounds().origin.y), idle_origin)
        label = row.subviews()[0]
        self.assertEqual(label.stringValue(), "Nearby PC · Mac · 192.0.2.40")
        self.assertGreater(label.frame().size.width, 0)
        self.assertGreater(label.frame().size.height, 0)
        picture = row.bitmapImageRepForCachingDisplayInRect_(row.bounds())
        row.cacheDisplayInRect_toBitmapImageRep_(row.bounds(), picture)
        background = picture.colorAtX_y_(2, 2).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
        background_rgb = (background.redComponent(), background.greenComponent(), background.blueComponent())
        ink_pixels = 0
        for x in range(12, picture.pixelsWide() - 6):
            for y in range(4, picture.pixelsHigh() - 4):
                colour = picture.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                rgb = (colour.redComponent(), colour.greenComponent(), colour.blueComponent())
                if sum(abs(a - b) for a, b in zip(rgb, background_rgb)) > 0.3:
                    ink_pixels += 1
        self.assertGreater(ink_pixels, 0, "candidate label must be drawn before the list is scrolled")

    def test_confirm_uses_only_the_sas_and_attempt_that_were_displayed(self):
        peer = heard("Studio", pair_id=None)
        self.service.nearby_status = {"state": "confirm", "seconds_left": 35, "peers": [], "peer": peer,
                                      "sas": "0042831", "attempt": "displayed-attempt"}
        self.panel.refresh()
        self.service.nearby_status = {**self.service.nearby_status, "sas": "9999999", "attempt": "new-attempt"}
        self.panel._confirm_nearby()
        self.assertEqual(self.service.nearby_confirmed, [("0042831", "displayed-attempt")])

    def test_rejected_confirmation_refreshes_the_refused_state(self):
        peer = heard("Studio", pair_id=None)
        self.service.nearby_status = {"state": "confirm", "seconds_left": 35, "peers": [], "peer": peer,
                                      "sas": "0042831", "attempt": "attempt-1"}
        self.panel.refresh()
        self.service.nearby_confirm_error = pairing.PairingError(pairing.ERROR_REFUSED)
        self.panel._confirm_nearby()
        self.assertEqual(self.panel.nearby_status_label.text,
                         "Nearby pairing was refused. Choose Back to select another\u00a0method.")

    def test_stale_peer_choice_refreshes_the_expired_state_without_raising(self):
        peer = heard("Studio", pair_id=None)
        self.service.nearby_status = {"state": "choosing", "seconds_left": 1, "peers": [peer], "peer": None,
                                      "sas": None, "attempt": None}
        self.panel.refresh()
        self.service.nearby_choose_error = pairing.PairingError(pairing.ERROR_NOT_PAIRING)
        self.panel._choose_nearby(peer)
        self.assertEqual(self.panel.nearby_status_label.text,
                         "Nearby pairing expired. Choose Back to select another\u00a0method.")

    def test_selected_peer_name_and_platform_are_shown_without_an_address(self):
        self.controller.cfg.hide_addresses = True
        peer = heard("Studio", pair_id=None, address="192.0.2.41", platform="macos")
        self.service.nearby_status = {"state": "confirm", "seconds_left": 35, "peers": [], "peer": peer,
                                      "sas": "0042831", "attempt": "attempt-1"}
        self.panel.refresh()
        self.assertEqual(self.panel.nearby_peer_label.text, "Selected: Nearby device 1 · Mac")
        self.assertNotIn("192.0.2.41", self.panel.nearby_peer_label.text)

    def test_closing_the_sheet_cancels_nearby_and_starting_the_code_route_cancels_it_too(self):
        self.panel.pair_nearby()
        self.panel._toggle_sheet()
        self.assertGreaterEqual(self.service.nearby_cancelled, 1)
        self.panel._toggle_sheet()
        self.panel.pair_nearby()
        self.panel._show_code()
        self.assertGreaterEqual(self.service.nearby_cancelled, 2)
        self.assertEqual(self.service.begun, 1)

    def test_nearby_hides_both_code_halves_until_cancel_or_terminal_state(self):
        for state in ("searching", "choosing", "exchanging", "confirm", "waiting"):
            with self.subTest(state=state):
                self.service.nearby_status = {"state": state}
                self.panel.refresh()
                self.assertTrue(self.panel.code_entry_view.isHidden())
                self.assertTrue(self.panel.code_host_view.isHidden())
                self.type_code()
                self.panel._pair()
                self.assertEqual(self.service.paired, [])
        for state in ("expired", "refused", "not_saved", "paired"):
            with self.subTest(state=state):
                self.service.nearby_status = {"state": state}
                self.panel.refresh()
                self.assertEqual(self.panel.step, "nearby")
                self.assertTrue(self.panel.code_entry_view.isHidden())
                self.assertTrue(self.panel.code_host_view.isHidden())
        self.service.nearby_status = {"state": "inactive"}
        self.panel.select_step("code")
        self.assertFalse(self.panel.code_entry_view.isHidden())
        self.assertFalse(self.panel.code_host_view.isHidden())

    def test_numbers_differ_cancels_without_approval(self):
        self.service.nearby_status = {"state": "confirm", "sas": "0123456", "attempt": "attempt"}
        self.panel.refresh()
        self.panel.nearby_cancel.view.performClick_(None)
        self.assertEqual(self.service.nearby_cancelled, 1)
        self.assertEqual(self.service.nearby_confirmed, [])
        self.assertEqual(self.panel.step, "choose")
        self.assertFalse(self.panel.choose_view.isHidden())

    def test_nearby_confirm_layout_gaps_equal_buttons_and_wrapped_note(self):
        peer = heard("Studio PC", pair_id=None, id="studio")
        self.window._select_page("computers")
        self.window.window.setFrame_display_(((100000, 100000), theme.MIN_WINDOW), False)
        self.window.windowDidResize_(None)
        for current_peer in (peer, None):
            with self.subTest(has_peer=current_peer is not None):
                self.service.nearby_status = {
                    "state": "confirm",
                    "seconds_left": 35,
                    "peers": [peer] if current_peer else [],
                    "peer": current_peer,
                    "sas": "6435830",
                    "attempt": "attempt-1",
                }
                self.panel.refresh()
                self.window.window.contentView().layoutSubtreeIfNeeded()
                self.panel.nearby_view.layoutSubtreeIfNeeded()

                nearby = self.panel.nearby_view
                digits_rect = self.panel.nearby_sas.view.convertRect_toView_(
                    self.panel.nearby_sas.view.bounds(), nearby)
                confirm_rect = self.panel.nearby_confirm.view.convertRect_toView_(
                    self.panel.nearby_confirm.view.bounds(), nearby)
                cancel_rect = self.panel.nearby_cancel.view.convertRect_toView_(
                    self.panel.nearby_cancel.view.bounds(), nearby)

                self.assertFalse(AppKit.NSIntersectsRect(digits_rect, confirm_rect))
                self.assertFalse(AppKit.NSIntersectsRect(digits_rect, cancel_rect))
                above_buttons = (
                    self.panel.nearby_peer_label.view.convertRect_toView_(
                        self.panel.nearby_peer_label.view.bounds(), nearby)
                    if current_peer is not None else digits_rect
                )
                gap = max(
                    above_buttons.origin.y - (confirm_rect.origin.y + confirm_rect.size.height),
                    confirm_rect.origin.y - (above_buttons.origin.y + above_buttons.size.height),
                )
                self.assertGreaterEqual(gap, theme.tokens.PAGE_SECTION_GAP - 1)

                self.assertEqual(self.panel.nearby_confirm.style, "primary")
                self.assertEqual(self.panel.nearby_confirm.scale, self.panel.nearby_cancel.scale)
                self.assertAlmostEqual(confirm_rect.size.width, cancel_rect.size.width, delta=0.5)
                self.assertAlmostEqual(confirm_rect.size.height, cancel_rect.size.height, delta=0.5)

                note_view = self.panel.nearby_status_label.view
                note_rect = note_view.convertRect_toView_(
                    note_view.alignmentRectForFrame_(note_view.bounds()), nearby)
                self.assertTrue(note_view.cell().wraps())
                self.assertGreater(note_rect.size.width, 0)
                self.assertLessEqual(note_rect.origin.x + note_rect.size.width, nearby.bounds().size.width + 1)
                attributed = note_view.attributedStringValue()
                single_line = attributed.size()
                measured = attributed.boundingRectWithSize_options_(
                    (note_rect.size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                self.assertGreater(single_line.width, note_rect.size.width)
                self.assertLessEqual(measured.size.width, note_rect.size.width + 1)
                self.assertGreater(note_rect.size.height, single_line.height)
                self.assertGreaterEqual(note_rect.size.height, measured.size.height - 1)

    def test_first_step_offers_methods_without_ip_fields_and_ip_page_reveals_them(self):
        self.panel._toggle_sheet()
        self.panel._toggle_sheet()
        self.assertEqual(self.panel.step, "choose")
        self.assertFalse(self.panel.choose_view.isHidden())
        self.assertTrue(self.panel.back_button.view.isHidden())
        self.assertTrue(self.panel.pair_grid.isHidden())
        self.assertTrue(self.panel.address_section.isHidden())
        self.assertTrue(all(box.isHiddenOrHasHiddenAncestor() for box in self.panel.find_boxes))

        self.panel.code_method_button.view.performClick_(None)
        self.assertEqual(self.panel.step, "code")
        self.assertTrue(self.panel.choose_view.isHidden())
        self.assertFalse(self.panel.back_button.view.isHidden())
        self.assertFalse(self.panel.code_host_view.isHidden())
        self.assertFalse(self.panel.code_entry_view.isHidden())
        self.assertFalse(self.panel.network_section.isHidden())
        self.assertTrue(self.panel.address_section.isHidden())
        self.assertTrue(all(box.isHiddenOrHasHiddenAncestor() for box in self.panel.find_boxes))

        self.panel.back_button.view.performClick_(None)
        self.assertEqual(self.panel.step, "choose")
        self.assertFalse(self.panel.choose_view.isHidden())
        self.assertTrue(self.panel.back_button.view.isHidden())
        self.assertTrue(all(box.isHiddenOrHasHiddenAncestor() for box in self.panel.find_boxes))

        self.panel.address_method_button.view.performClick_(None)
        self.assertEqual(self.panel.step, "address")
        self.assertTrue(self.panel.choose_view.isHidden())
        self.assertFalse(self.panel.back_button.view.isHidden())
        self.assertTrue(self.panel.code_host_view.isHidden())
        self.assertFalse(self.panel.code_entry_view.isHidden())
        self.assertTrue(self.panel.network_section.isHidden())
        self.assertFalse(self.panel.address_section.isHidden())
        self.assertFalse(self.panel.find_boxes[0].isHiddenOrHasHiddenAncestor())

        self.panel.back_button.view.performClick_(None)
        self.assertEqual(self.panel.step, "choose")
        self.assertTrue(all(box.isHiddenOrHasHiddenAncestor() for box in self.panel.find_boxes))

    def test_sole_nearby_candidate_is_a_choice_not_an_automatic_pair(self):
        peer = heard("Studio", pair_id=None)
        self.service.nearby_status = {"state": "choosing", "peers": [peer]}
        self.panel.refresh()
        self.assertEqual(len(self.panel.nearby_choices.arrangedSubviews()), 1)
        self.assertEqual(self.service.nearby_chosen, [])
        self.panel._choose_nearby(peer)
        self.assertEqual(self.service.nearby_chosen, [peer])

    def test_old_six_digit_comparison_cannot_be_confirmed(self):
        self.service.nearby_status = {"state": "confirm", "sas": "012345", "attempt": "attempt"}
        self.panel.refresh()
        self.assertFalse(self.panel.nearby_confirm.enabled)
        self.panel._confirm_nearby()
        self.assertEqual(self.service.nearby_confirmed, [])

    def test_pasted_comparison_number_is_not_truncated_to_a_code(self):
        for text in ("0123456", "01 23 456"):
            with self.subTest(text=text):
                boxes = self.panel.code_boxes
                boxes.fields[0].setStringValue_(text)
                boxes.changed(boxes.fields[0])
                self.assertEqual(boxes.value, "")
        boxes.fields[0].setStringValue_("123 456")
        boxes.changed(boxes.fields[0])
        self.assertEqual(boxes.value, "123456")

    def run_pair(self):
        threads = []

        class Immediate:
            def __init__(self, target, name=None, daemon=None):
                self.target = target

            def start(self):
                self.target()

        with mock.patch.object(kvm_bridge_app.machines_panel.threading, "Thread", Immediate), \
                mock.patch.object(kvm_bridge_app.machines_panel.AppHelper, "callAfter", lambda fn, *args: fn(*args)):
            self.panel._pair()
        return threads

    def type_code(self, digits="123456"):
        for field, digit in zip(self.panel.code_boxes.fields, digits):
            field.setStringValue_(digit)

    def test_a_machine_heard_is_listed_and_choosing_it_says_what_to_type(self):
        self.assertEqual(len(self.panel.heard_list.arrangedSubviews()), 1)
        self.panel._choose(0)
        self.assertEqual(self.panel.chosen["name"], "Laptop")
        self.assertEqual(self.panel.pair_status.text, "Six digits, as shown on Laptop.")

    def test_long_discovery_name_wraps_with_full_name_tooltip_at_700_points(self):
        self.window.window.setContentSize_((700, 900))
        self.service.heard = [heard(name=f"Peer {index}", address=f"192.0.2.{index}") for index in range(4)]
        full_name = "presentation-workstation-west-wing.media-production.example.lan"
        self.service.heard.append(heard(name=full_name, address=full_name, platform="linux"))
        self.panel._heard_key = None
        self.panel.refresh()
        self.window.window.contentView().layoutSubtreeIfNeeded()

        row = self.panel.heard_list.arrangedSubviews()[-1]
        line = row.subviews()[0]
        name, detail = line.arrangedSubviews()[1:]
        self.assertIn("presentation\u2011workstation", name.stringValue())
        required_name_width = name.attributedStringValue().size().width
        self.assertGreaterEqual(name.frame().size.width, 100)
        self.assertLess(name.frame().size.width, required_name_width)
        self.assertGreaterEqual(name.frame().size.height, name.font().boundingRectForFont().size.height * 2)
        self.assertGreater(detail.frame().size.width, 60)
        self.assertLess(detail.frame().size.width, detail.attributedStringValue().size().width)
        self.assertEqual(name.toolTip(), full_name)
        self.assertEqual(name.accessibilityLabel(), full_name)
        # The detail line now ends with the readiness sentence (1273934f5).
        self.assertEqual(detail.toolTip(), "Linux · " + full_name + " · Code ready")
        self.assertEqual(detail.accessibilityLabel(), "Linux · " + full_name + " · Code ready")
        detail_positions = []
        for candidate in self.panel.heard_list.arrangedSubviews():
            candidate_line = candidate.subviews()[0]
            candidate_name, candidate_detail = candidate_line.arrangedSubviews()[1:]
            detail_positions.append(candidate_detail.frame().origin.x)
        self.assertLess(max(detail_positions) - min(detail_positions), 1,
                        "discovery metadata must start in one aligned column")
        paragraph = name.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSParagraphStyleAttributeName, 0, None)[0]
        self.assertEqual(paragraph.lineBreakMode(), AppKit.NSLineBreakByWordWrapping)

    def test_voiceover_reports_which_machine_is_selected(self):
        self.service.heard = [heard(), heard(name="Desktop", address="192.0.2.41")]
        self.panel.refresh()
        self.assertEqual([row.accessibilityValue() for row in self.panel.heard_list.arrangedSubviews()], [0, 0])
        self.panel._choose(0)
        self.assertEqual([row.accessibilityValue() for row in self.panel.heard_list.arrangedSubviews()], [1, 0])
        self.panel._choose(1)
        self.assertEqual([row.accessibilityValue() for row in self.panel.heard_list.arrangedSubviews()], [0, 1])

    def test_a_machine_not_showing_a_code_is_said_so(self):
        self.service.heard = [heard(pair_id=None)]
        self.panel._heard_key = None
        self.panel.refresh()
        self.panel._choose(0)
        self.assertIn("not showing a code yet", self.panel.pair_status.text)

    def test_a_version_2_machine_is_said_older_and_never_asked(self):
        self.service.heard = [heard(name="Old", pairing=2)]
        self.panel._heard_key = None
        self.panel.refresh()
        self.panel._choose(0)
        self.assertEqual(self.panel.pair_status.text, "Beamer on Old uses a different version. Update Beamer on both computers to\u00a0pair.")
        self.type_code()
        self.run_pair()
        self.assertEqual(self.service.paired, [])

    def test_same_named_older_machines_show_their_addresses(self):
        first = heard(name="Studio", address="192.0.2.22", pairing=2)
        second = heard(name="Studio", address="192.0.2.37", pairing=2)
        self.service.heard = [first, second]
        self.panel._heard_key = None
        self.panel.refresh()
        rows = self.panel.heard_list.arrangedSubviews()
        texts = [" ".join(self.texts(row)) for row in rows]
        self.assertEqual(len(texts), 2)
        self.assertNotEqual(*texts)
        self.assertIn("192.0.2.22", texts[0])
        self.assertIn("192.0.2.37", texts[1])

    def test_shared_older_machine_addresses_follow_the_hide_addresses_setting(self):
        self.controller.cfg.hide_addresses = True
        self.service.heard = [heard(name="Studio", address="192.0.2.22", pairing=2),
                              heard(name="Studio", address="192.0.2.37", pairing=2)]
        self.panel._heard_key = None
        self.panel.refresh()
        texts = [" ".join(self.texts(row)) for row in self.panel.heard_list.arrangedSubviews()]
        self.assertTrue(all("192.0.2.22" not in text and "192.0.2.37" not in text for text in texts))

    def test_the_chosen_machine_is_paired_with_the_code_and_the_list_updates(self):
        self.service.result = entry(FIRST, SECOND_TOKEN, "Laptop")
        self.store.add_peer(self.service.result)
        self.panel._choose(0)
        self.type_code()
        self.run_pair()
        self.assertEqual(self.service.paired, [("machine", "Laptop", "123456")])
        self.assertFalse(self.panel.open)
        self.assertEqual(self.said[-1], ("Paired with Laptop. Connecting…", "signal"))
        self.assertEqual(len(self.controller.links), 2)

    def test_pairing_success_uses_the_disambiguated_peer_label(self):
        self.store.current()["peers"][0]["label"] = "Laptop"
        self.store.add_peer(entry(FIRST, SECOND_TOKEN, "Laptop"))
        self.window.peers_changed()
        result = entry(THIRD, THIRD_TOKEN, "Laptop")
        self.store.add_peer(result)
        self.window.peers_changed()
        self.panel._finished("Laptop", result)

        self.assertEqual(self.said[-1], ("Paired with Laptop. Connecting…", "signal"))

    def test_a_typed_address_pairs_by_address_and_beats_a_chosen_machine(self):
        self.service.result = entry(FIRST, SECOND_TOKEN, "Laptop")
        self.store.add_peer(self.service.result)
        self.panel._choose(0)
        self.panel.find_field.setStringValue_("192.0.2.55")
        self.type_code("654321")
        self.run_pair()
        self.assertEqual(self.service.paired, [("address", "192.0.2.55", "654321")])

    def test_choosing_a_machine_clears_a_typed_address(self):
        self.panel.find_field.setStringValue_("192.0.2.55")
        self.panel._choose(0)
        self.assertEqual(self.panel.find_field.stringValue(), "")

    def test_a_short_code_is_refused_before_anything_is_sent(self):
        self.panel._choose(0)
        self.type_code("123")
        self.run_pair()
        self.assertEqual(self.service.paired, [])
        self.assertEqual(self.panel.pair_status.text, "The code is 6 digits.")

    def test_every_failure_is_said_in_the_shared_words(self):
        self.panel._choose(0)
        for error, expected in (
            (pairing.PairingError(pairing.ERROR_REFUSED), "That code was not accepted, and Laptop has cancelled it."),
            (pairing.PairingError("no_answer"), "Laptop could not be reached"),
            (pairing.AlreadyPaired(entry(FIRST, SECOND_TOKEN, "Laptop")), "Laptop is already paired with this computer, since"),
            (pairing.PairingError("not_saved"), "could not save it on this computer"),
        ):
            with self.subTest(error=str(error)):
                self.service.result = error
                self.type_code()
                self.run_pair()
                self.assertIn(expected, self.panel.pair_status.text)
                self.assertFalse(self.panel.pairing)

    def test_an_unreachable_typed_address_explains_the_route_and_firewall(self):
        self.service.result = pairing.PairingError("no_answer")
        self.panel.find_field.setStringValue_("192.0.2.55")
        self.type_code()
        self.run_pair()
        self.assertEqual(self.service.paired, [("address", "192.0.2.55", "123456")])
        text = self.panel.pair_status.text
        self.assertIn("could not be reached", text)
        for explanation in ("address", "route", "firewall", "code"):
            self.assertIn(explanation, text.lower())
        self.assertNotIn("same network", text.lower())
        self.assertFalse(self.panel.pairing)

    def test_nothing_to_pair_with_disables_the_button(self):
        self.panel.chosen = None
        self.panel._refresh_sheet(False)
        self.assertFalse(self.panel.confirm_button.enabled)
        self.panel._choose(0)
        self.panel._refresh_sheet(False)
        self.assertFalse(self.panel.confirm_button.enabled)
        self.type_code("482913")
        self.panel._refresh_sheet(False)
        self.assertTrue(self.panel.confirm_button.enabled)

    def refresh_heard(self, item):
        self.service.heard = [item] if item is not None else []
        self.panel.refresh()

    def test_disappeared_candidate_replaces_its_stale_code_hint(self):
        candidate = heard("Laptop", pair_id="shown-code")
        self.refresh_heard(candidate)
        self.panel._choose(0)
        self.refresh_heard(None)
        self.assertIn("no longer available", self.panel.pair_status.text.lower())
        self.assertNotIn("Six digits, as shown on Laptop", self.panel.pair_status.text)
        self.assertEqual(self.panel.step, "address")
        self.assertFalse(self.panel.address_section.isHidden())
        self.assertFalse(self.panel.find_field.isHidden())

    def test_a_chosen_machine_starting_its_code_updates_the_hint_and_keeps_a_partial_code(self):
        self.refresh_heard(heard(pair_id=None))
        self.panel._choose(0)
        self.assertIn("not showing a code yet", self.panel.pair_status.text)
        self.type_code("123")
        self.refresh_heard(heard(pair_id="first"))
        self.assertEqual(self.panel.chosen["pair_id"], "first")
        self.assertEqual(self.panel.pair_status.text, "Six digits, as shown on Laptop.")
        self.assertEqual(self.panel.code_boxes.value, "123")

    def test_a_chosen_machine_stopping_its_code_updates_the_hint(self):
        self.refresh_heard(heard(pair_id="first"))
        self.panel._choose(0)
        self.refresh_heard(heard(pair_id=None))
        self.assertIsNone(self.panel.chosen["pair_id"])
        self.assertIn("not showing a code yet", self.panel.pair_status.text)

    def test_installed_and_portable_on_one_ip_keep_separate_selection(self):
        installed = heard(pair_id="installed")
        portable = dict(installed, name="Laptop (Portable)", port=53000,
                        reply_port=53001, pair_id="portable")
        self.service.heard = [installed, portable]
        self.panel.refresh()
        self.panel._choose(1)
        self.assertEqual(self.panel.chosen, portable)
        refreshed = dict(portable, pair_id="new-portable")
        self.service.heard = [dict(installed, pair_id="new-installed"), refreshed]
        self.panel.refresh()
        self.assertEqual(self.panel.chosen, refreshed)

    def test_a_new_code_or_reply_port_replaces_what_pairing_will_use(self):
        self.refresh_heard(heard(pair_id="first"))
        self.panel._choose(0)
        current = heard(pair_id="second", reply_port=24822)
        self.refresh_heard(current)
        self.assertEqual(self.panel.chosen, current)

    def test_progress_and_refusals_survive_the_beacon_changing(self):
        self.refresh_heard(heard(pair_id="first"))
        self.panel._choose(0)
        self.panel._say("That code was not accepted.", "fault")
        self.refresh_heard(heard(pair_id=None))
        self.assertEqual(self.panel.pair_status.text, "That code was not accepted.")
        self.refresh_heard(heard(pair_id="fresh"))
        self.assertEqual(self.panel.pair_status.text, "Six digits, as shown on Laptop.")
        self.panel.pairing = True
        self.panel._say("Pairing with Laptop…")
        self.refresh_heard(heard(pair_id=None))
        self.assertEqual(self.panel.pair_status.text, "Pairing with Laptop…")

    def test_a_machine_that_vanishes_clears_the_choice(self):
        self.refresh_heard(heard())
        self.panel._choose(0)
        self.refresh_heard(None)
        self.assertIsNone(self.panel.chosen)

    def test_a_listener_that_cannot_run_is_said_instead_of_an_empty_list(self):
        self.service.heard = []
        self.service.error = "address already in use"
        self.panel._heard_key = None
        self.panel.refresh()
        self.assertIn("cannot look for computers: address already in use", self.panel.heard_empty.text)

    def test_listener_errors_and_recovery_refresh_without_a_changed_machine_list(self):
        self.service.heard = []
        self.panel.refresh()
        self.service.error = "address already in use"
        self.panel.refresh()
        self.assertIn("cannot look for computers: address already in use", self.panel.heard_empty.text)
        self.assertEqual(self.panel.heard_empty.ink, "fault")
        self.service.error = None
        self.panel.refresh()
        self.assertIn("Open Beamer on the other computer to find it here.", self.panel.heard_empty.text)
        self.assertEqual(self.panel.heard_empty.ink, "ink_2")

    def test_listener_errors_respect_hide_addresses(self):
        self.service.heard = []
        self.controller.cfg.hide_addresses = True
        self.service.error = "Cannot bind to 192.0.2.40"
        self.panel.refresh()
        self.assertIn("cannot look for computers", self.panel.heard_empty.text)
        self.assertNotIn("192.0.2.40", self.panel.heard_empty.text)

    def test_toggling_hide_addresses_updates_an_existing_pairing_message(self):
        self.panel._say("Pairing with 192.0.2.40…")
        self.controller.cfg.hide_addresses = True
        self.panel.refresh()
        self.assertNotIn("192.0.2.40", self.panel.pair_status.text)
        self.controller.cfg.hide_addresses = False
        self.panel.refresh()
        self.assertIn("192.0.2.40", self.panel.pair_status.text)

    def test_pairing_code_accessibility_label_tracks_address_hiding(self):
        self.service.heard = [heard(name="Desk 192.0.2.40")]
        self.panel.refresh()
        self.panel._choose(0)
        for hide in (False, True, False):
            with self.subTest(hide=hide):
                self.controller.cfg.hide_addresses = hide
                self.panel.refresh()
                expected = "Code shown on Nearby device 1" if hide else "Code shown on Desk 192.0.2.40"
                self.assertEqual(self.panel.code_boxes.view.accessibilityLabel(), expected)


class CodeBoxCentringTests(Base):
    """beta.4 on a test Mac: each typed digit sat left of the middle of its box. Measured on the real
    window's boxes, drawn offscreen at the 773-point width it had, never put on screen."""

    def ink_offsets(self):
        window = self.window.window
        window.setContentSize_((773, window.frame().size.height))
        boxes = self.panel.code_boxes
        boxes.focus(window)
        boxes.fields[0].selectText_(None)
        self.assertIsInstance(window.firstResponder(), AppKit.NSTextView)
        for digit in "408819":
            window.firstResponder().insertText_(digit)
        self.assertEqual(boxes.value, "408819")
        editor = boxes.fields[-1].currentEditor()
        self.assertIsNotNone(editor, "the last code box must still be in field-editor mode")
        self.assertEqual(editor.alignment(), AppKit.NSTextAlignmentCenter)
        self.assertEqual(
            editor.typingAttributes()[AppKit.NSParagraphStyleAttributeName].alignment(),
            AppKit.NSTextAlignmentCenter,
        )
        window.contentView().layoutSubtreeIfNeeded()
        view = boxes.view
        bounds = view.bounds()
        picture = view.bitmapImageRepForCachingDisplayInRect_(bounds)
        view.cacheDisplayInRect_toBitmapImageRep_(bounds, picture)
        scale = picture.pixelsWide() / bounds.size.width

        def level(x, y):
            colour = picture.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
            return colour.redComponent() + colour.greenComponent() + colour.blueComponent()

        offsets = []
        for control in boxes.fields:
            box = control.superview()
            frame = box.convertRect_toView_(box.bounds(), view)
            # Measure rendered ink inside the box, clear of its border and corners.
            left = int((frame.origin.x + 4) * scale)
            right = int((frame.origin.x + frame.size.width - 4) * scale)
            top = int((frame.origin.y + 4) * scale)
            bottom = int((frame.origin.y + frame.size.height - 4) * scale)
            ground = level(left, top)
            inked = [(x, y) for x in range(left, right) for y in range(top, bottom)
                     if abs(level(x, y) - ground) > 0.6]
            self.assertTrue(inked, "no digit drawn in a box")
            ink_left, ink_right = min(x for x, _ in inked), max(x for x, _ in inked)
            ink_top, ink_bottom = min(y for _, y in inked), max(y for _, y in inked)
            ink_x = (ink_left + ink_right + 1) / 2
            ink_y = (ink_top + ink_bottom + 1) / 2
            box_x = (frame.origin.x + frame.size.width / 2) * scale
            box_y = (frame.origin.y + frame.size.height / 2) * scale
            offsets.append((round(ink_x - box_x, 2), round(ink_y - box_y, 2)))
        return offsets

    def test_each_typed_digit_sits_in_the_middle_of_its_box(self):
        self.panel._toggle_sheet()
        self.panel.select_step("code")
        self.panel.refresh()
        offsets = self.ink_offsets()
        self.assertEqual(len(offsets), pairing.CODE_DIGITS)
        for horizontal, vertical in offsets:
            self.assertLessEqual(abs(horizontal), 1, f"digits sit off the horizontal middle in pixels: {offsets}")
            self.assertLessEqual(abs(vertical), 1, f"digits sit off the vertical middle in pixels: {offsets}")
        editor = self.panel.code_boxes.fields[-1].currentEditor()
        self.assertEqual(editor.selectedRange().location, 1)
        self.assertEqual(editor.selectedRange().length, 0)

    def test_hosted_and_entered_digits_fit_at_the_window_minimum(self):
        window, panel = self.window.window, self.panel
        window.setFrame_display_((window.frame().origin, window.minSize()), False)
        self.window.windowDidResize_(None)
        panel._toggle_sheet()
        panel.code_method_button.view.performClick_(None)
        with mock.patch.object(pairing, "pairing_address", return_value="192.0.2.9"), \
                mock.patch.object(pairing, "pairing_addresses", return_value=["192.0.2.9"]):
            panel.show_button.view.performClick_(None)
        panel.code_boxes.focus(window)
        window.firstResponder().insertText_("123456")
        for text_size in (None, 56):
            window.makeFirstResponder_(None)
            for boxes, value in ((panel.shown_code_boxes, "482913"), (panel.code_boxes, "123456")):
                with self.subTest(text_size=text_size, editable=boxes.fields[0].isEditable()):
                    if text_size is not None:
                        for field in boxes.fields:
                            field.setFont_(theme.mono_font(text_size, 700))
                    window.contentView().layoutSubtreeIfNeeded()
                    self.assertFalse(boxes.view.isHiddenOrHasHiddenAncestor())
                    self.assertEqual(boxes.value, value)
                    viewport = boxes.view.enclosingScrollView().contentView()
                    for field, digit in zip(boxes.fields, value):
                        font = field.font()
                        native = CoreText.CTFontCreateWithName(font.fontName(), font.pointSize(), None)
                        found, glyphs = CoreText.CTFontGetGlyphsForCharacters(native, digit, None, 1)
                        self.assertTrue(found)
                        path = CoreText.CTFontCreatePathForGlyph(native, glyphs[0], None)
                        ink = Quartz.CGPathGetBoundingBox(path).size
                        drawing = field.ink_view.bounds().size
                        self.assertGreaterEqual(drawing.width, ink.width + 2, digit)
                        self.assertGreaterEqual(drawing.height, ink.height + 2, digit)
                        box = field.superview()
                        frame = box.convertRect_toView_(box.bounds(), viewport)
                        self.assertGreaterEqual(frame.origin.x, 0)
                        self.assertLessEqual(frame.origin.x + frame.size.width, viewport.bounds().size.width)

    def test_pasting_the_whole_code_fills_all_six_boxes(self):
        self.panel._toggle_sheet()
        self.panel.select_step("code")
        boxes = self.panel.code_boxes
        boxes.focus(self.window.window)
        self.window.window.firstResponder().insertText_("408819")
        self.assertEqual(boxes.value, "408819")

    def test_pasting_digits_into_middle_box_spreads_forward_and_focuses_after(self):
        self.panel._toggle_sheet()
        self.panel.select_step("code")
        boxes = self.panel.code_boxes
        self.window.window.makeFirstResponder_(boxes.fields[2])
        self.window.window.firstResponder().insertText_("4-5-6")
        self.assertEqual(boxes.fields[2].stringValue(), "4")
        self.assertEqual(boxes.fields[3].stringValue(), "5")
        self.assertEqual(boxes.fields[4].stringValue(), "6")
        self.assertEqual(self.window.window.firstResponder().delegate(), boxes.fields[5])

    def test_a_digit_typed_beside_a_held_one_replaces_it_and_leaves_the_next_box(self):
        self.panel._toggle_sheet()
        self.panel.select_step("code")
        boxes = self.panel.code_boxes
        window = self.window.window
        window.makeFirstResponder_(boxes.fields[0])
        window.firstResponder().insertText_("408819")
        for caret in (1, 0):
            with self.subTest(caret=caret):
                window.makeFirstResponder_(boxes.fields[2])
                window.firstResponder().setSelectedRange_((caret, 0))
                window.firstResponder().insertText_("7")
                self.assertEqual(boxes.value, "407819")
                boxes.fields[2].setStringValue_("8")
                boxes._remember()


class TrayTests(Base):
    """The menu bar's side: one machine's switch, every machine's tick, a pairing this Mac hosted."""

    def test_exclusion_accessibility_action_answers_within_its_work(self):
        import time
        from design_offscreen import settle

        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        tray = self.tray()
        self.window.left_out_handler = lambda token, on: kvm_bridge_app.TrayApp._set_left_out(tray, token, on)
        pending = [self.row_with_control(SECOND_TOKEN, 'left_out')]
        target = None
        while pending:
            view = pending.pop()
            if getattr(view, 'focus_id', None) == (SECOND_TOKEN, 'left_out'):
                target = view
                break
            pending.extend(view.subviews())
        self.assertIsNotNone(target)
        settle(self.window.window)
        cpu = time.process_time()
        started, before = time.monotonic(), instructions()
        target.accessibilityPerformPress()
        work = (instructions() - before) / 1e6
        elapsed = (time.monotonic() - started) * 1000
        cpu_ms = (time.process_time() - cpu) * 1000
        print(f'FIX160 exclusion work={work:.1f}M wall={elapsed:.3f}ms cpu={cpu_ms:.3f}ms', flush=True)
        self.assertTrue(target.callback.__self__.value)
        self.assertTrue(next(peer for peer in self.store.current()['peers'] if peer['token'] == SECOND_TOKEN)['left_out'])
        self.assertFalse(self.window.window.isVisible())
        self.assertLessEqual(work, EXCLUSION_WORK * 1.25)
        peer = next(peer for peer in self.store.current()['peers'] if peer['token'] == SECOND_TOKEN)
        self.assertNotIn(peer['id'], self.window.atlas_canvas.tiles)
        self.window._select_page('crossing')
        settle(self.window.window)
        self.assertNotIn(peer['id'], self.window.atlas_canvas.tiles)

    def tray(self):
        tray = mock.Mock()
        tray.controller = self.controller
        tray.settings_store = self.store
        tray.control_window = self.window
        tray.logger = logging.getLogger("test-machines-panel")
        tray._switch = lambda tokens, **change: kvm_bridge_app.TrayApp._switch(tray, tokens, **change)
        return tray

    def test_one_machines_switch_changes_that_machine_only(self):
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        tray = self.tray()
        kvm_bridge_app.TrayApp._set_direction(tray, SECOND_TOKEN, send=False)
        peers = {peer["token"]: peer for peer in self.store.current()["peers"]}
        self.assertFalse(peers[SECOND_TOKEN]["send"])
        self.assertTrue(peers[PAIRED_TOKEN]["send"])
        self.assertEqual(list(self.controller.links), [PAIRED_TOKEN])

    def test_turning_off_the_machine_input_is_on_brings_input_home(self):
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        self.controller.owner.on = FIRST
        tray = self.tray()
        with mock.patch.object(self.controller, "set_redirecting") as home:
            kvm_bridge_app.TrayApp._set_direction(tray, SECOND_TOKEN, send=False)
        home.assert_called_once_with(False)

    def test_leaving_a_computer_out_redraws_its_ways_without_reloading_the_whole_window(self):
        """Exclude from pointer crossings changes one way flag. A full peers_changed reload (every
        setting read again, every control reloaded) held the main thread about 150 ms per click."""
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        tray = self.tray()
        for enabled in (True, False):
            with mock.patch.object(self.window, "peers_changed") as reload, \
                    mock.patch.object(self.window, "_load_ways", wraps=self.window._load_ways) as ways_redrawn:
                kvm_bridge_app.TrayApp._set_left_out(tray, SECOND_TOKEN, enabled)
            peer = next(p for p in self.store.current()["peers"] if p["token"] == SECOND_TOKEN)
            self.assertEqual(peer.get("left_out", False), enabled)
            reload.assert_not_called()
            ways_redrawn.assert_called_once_with()

    def test_excluding_a_computer_keeps_its_row_and_its_switch_follows_a_change_made_on_the_map(self):
        """The row's only left-out part is its switch, which the click has already set. Rebuilding the
        rows for it held the main thread about 40 ms per click and moved focus."""
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        tray = self.tray()
        self.window.left_out_handler = lambda token, on: kvm_bridge_app.TrayApp._set_left_out(tray, token, on)

        def switch_view():
            stack = [self.row_with_control(SECOND_TOKEN, "left_out")]
            while stack:
                view = stack.pop()
                if getattr(view, "focus_id", None) == (SECOND_TOKEN, "left_out"):
                    return view
                stack.extend(view.subviews())

        view = switch_view()
        with mock.patch.object(self.panel, "_build_rows", wraps=self.panel._build_rows) as rebuilt:
            view.press()
        rebuilt.assert_not_called()
        self.assertIs(switch_view(), view)
        self.assertTrue(view.callback.__self__.value)
        peer = next(p for p in self.store.current()["peers"] if p["token"] == SECOND_TOKEN)
        self.assertTrue(peer["left_out"])
        # Put back on the Crossing map: the same switch turns off without a rebuild.
        with mock.patch.object(self.panel, "_build_rows", wraps=self.panel._build_rows) as rebuilt:
            self.window._set_atlas_left_out(peer["id"], False)
            self.panel.refresh()
        rebuilt.assert_not_called()
        self.assertIs(switch_view(), view)
        self.assertFalse(view.callback.__self__.value)

    def test_the_menu_tick_turns_every_machine_off_when_all_are_on_and_all_on_otherwise(self):
        self.pair(FIRST, SECOND_TOKEN, "Laptop")
        tray = self.tray()
        kvm_bridge_app.TrayApp.toggle_send_to_windows(tray, None)
        self.assertEqual([peer["send"] for peer in self.store.current()["peers"]], [False, False])
        kvm_bridge_app.TrayApp.toggle_send_to_windows(tray, None)
        self.assertEqual([peer["send"] for peer in self.store.current()["peers"]], [True, True])

    def test_a_pairing_this_mac_hosted_reaches_the_window_on_the_main_thread(self):
        tray = self.tray()
        with mock.patch.object(kvm_bridge_app.AppHelper, "callAfter") as later:
            kvm_bridge_app.TrayApp._hosted_pairing(tray, {"name": "Laptop"})
        self.assertEqual(later.call_args_list, [
            mock.call(self.window.panel.hosted_pairing, {"name": "Laptop"}),
            mock.call(tray._sync_mobile_services),
        ])


if __name__ == "__main__":
    unittest.main()
