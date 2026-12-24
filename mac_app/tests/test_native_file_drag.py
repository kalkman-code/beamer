"""Native file-promise contracts."""

import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import Foundation
import AppKit

import file_drag_mac as drag
import Quartz
from core.tests import waiting


def _covering_window(point):
    """Another process's on-screen window above the edge panels' level at this point, or None.
    These tests hit-test the live window server, so a locked screen (loginwindow's shield at layer
    2004) or another app's overlay answers instead of the panel; that is the desktop, not Beamer."""
    primary = AppKit.NSScreen.screens()[0].frame()
    x, y = point[0], primary.size.height - point[1]
    for info in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0) or ():
        if info.get("kCGWindowOwnerPID") == os.getpid() or info.get("kCGWindowLayer", 0) <= AppKit.NSStatusWindowLevel:
            continue
        bounds = info.get("kCGWindowBounds") or {}
        if (bounds.get("X", 0) <= x < bounds.get("X", 0) + bounds.get("Width", 0)
                and bounds.get("Y", 0) <= y < bounds.get("Y", 0) + bounds.get("Height", 0)):
            return f"{info.get('kCGWindowOwnerName')} layer {info.get('kCGWindowLayer')}"
    return None


class EdgePanelTests(unittest.TestCase):
    def test_edge_panels_contain_the_inset_drag_coordinate(self):
        screen = ((0, 0), (1000, 1000))
        for edge, point in (("left", (1, 500)), ("right", (998, 500)),
                            ("top", (500, 999)), ("bottom", (500, 2))):
            with self.subTest(edge=edge):
                ((x, y, width, height),) = drag._edge_frames(screen, {edge})
                self.assertTrue(x <= point[0] < x + width and y <= point[1] < y + height)

    def require_uncovered(self, point):
        if os.environ.get("BEAMER_LIVE_DESKTOP_TESTS") != "1":
            self.skipTest("live desktop window-server hit test requires BEAMER_LIVE_DESKTOP_TESTS=1")
        owner = _covering_window(point)
        if owner:
            self.skipTest(f"the live desktop covers {tuple(point)} with {owner} (screen locked or an overlay app)")

    def test_edge_panel_participates_in_native_hit_testing(self):
        AppKit.NSApplication.sharedApplication()
        screen = AppKit.NSScreen.mainScreen().frame()
        frame = AppKit.NSMakeRect(screen.origin.x + 450,
                                 screen.origin.y + screen.size.height - 2, 150, 2)
        panel = drag._panel(frame)
        try:
            view = drag.EdgeView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 150, 2))
            view.registerForDraggedTypes_([AppKit.NSPasteboardTypeFileURL])
            panel.setContentView_(view)
            panel.orderFrontRegardless()
            Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
                Foundation.NSDate.dateWithTimeIntervalSinceNow_(.5))
            point = (frame.origin.x + 75, frame.origin.y + 1)
            self.require_uncovered(point)
            hit = AppKit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_(point, 0)
            self.assertEqual(panel.windowNumber(), hit,
                             "The visible edge panel is transparent to native mouse hit testing")
        finally:
            panel.orderOut_(None)
            panel.close()

    def test_top_edge_panel_owns_the_pointer_row_at_the_screen_top(self):
        # A Finder drag pushed into the notch reported the pointer at y == screen top,
        # where the server hit the menu bar instead of a panel ending exactly at the top.
        AppKit.NSApplication.sharedApplication()
        screen = AppKit.NSScreen.mainScreen().frame()
        (frame,) = drag._edge_frames(screen, {"top"})
        panel = drag._panel(AppKit.NSMakeRect(*frame))
        try:
            panel.setContentView_(drag.EdgeView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, frame[2], frame[3])))
            panel.orderFrontRegardless()
            Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
                Foundation.NSDate.dateWithTimeIntervalSinceNow_(.5))
            top = screen.origin.y + screen.size.height
            for x in (screen.origin.x + 100, screen.origin.x + screen.size.width / 2):
                self.require_uncovered((x, top - 1))
                hit = AppKit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_((x, top), 0)
                self.assertEqual(panel.windowNumber(), hit, f"the menu bar owns the top pointer row at x={x}")
        finally:
            panel.orderOut_(None)
            panel.close()

    def test_pointer_probe_logs_once_per_press_with_the_window_under_the_pointer(self):
        frame = AppKit.NSMakeRect(450, 998, 150, 2)
        panel = mock.Mock()
        panel.frame.return_value = ((frame.origin.x, frame.origin.y), (frame.size.width, frame.size.height))
        panel.isVisible.return_value = True
        panel.windowNumber.return_value = 9001
        adapter = drag.NativeFileDrag.alloc().init()
        adapter.targets, adapter._probe = [panel], None
        outside = Foundation.NSMakePoint(frame.origin.x + 75, frame.origin.y - 50)
        inside = Foundation.NSMakePoint(frame.origin.x + 75, frame.origin.y + 1)
        pasteboard = mock.Mock(changeCount=mock.Mock(return_value=7))
        window_cls = mock.Mock(windowNumberAtPoint_belowWindowWithWindowNumber_=mock.Mock(return_value=9001))
        with self.assertLogs("Beamer", level="INFO") as captured, \
                mock.patch.object(drag.AppKit, "NSPasteboard", mock.Mock(
                    pasteboardWithName_=mock.Mock(return_value=pasteboard),
                    NSPasteboardNameDrag="drag")), \
                mock.patch.object(drag.AppKit, "NSEvent", mock.Mock(**{"mouseLocation.side_effect": [outside, inside, inside]})), \
                mock.patch.object(drag.AppKit, "NSWindow", window_cls), \
                mock.patch.object(drag.Quartz, "CGWindowListCopyWindowInfo", return_value=[{
                    drag.Quartz.kCGWindowOwnerName: "Beamer",
                    drag.Quartz.kCGWindowLayer: AppKit.NSStatusWindowLevel,
                }]):
            adapter._probe_pointer()
            adapter._probe_pointer()
            adapter._probe_pointer()
            drag.LOGGER.info("end")
        probes = [line for line in captured.output if "pointer at edge target" in line]
        self.assertEqual(1, len(probes))
        self.assertIn("drag_session_started=False under_point=target", probes[0])


class TimerTests(unittest.TestCase):
    """The drag timer ticked at 33 Hz for the life of the app, each tick
    taking the settings lock three or four times. It runs only while a press or a session needs it."""

    def setUp(self):
        controller = mock.MagicMock()
        controller.crossing.peers, controller.crossing.ways = [], []
        controller.redirecting = False
        controller.owner.sends.return_value = True
        self.adapter = drag.NativeFileDrag.alloc().init().configure(controller)
        self.addCleanup(self.adapter.close)

    def buttons(self, pressed):
        return mock.patch.object(drag.AppKit, "NSEvent", mock.Mock(**{
            "pressedMouseButtons.return_value": pressed, "mouseLocation.return_value": Foundation.NSMakePoint(0, 0)}))

    def arm(self):
        with mock.patch.object(drag.AppHelper, "callAfter", lambda function, *args: function(*args)):
            self.adapter.wake()

    def test_the_timer_is_idle_at_rest(self):
        self.assertIsNone(self.adapter.timer)

    def test_a_mouse_down_records_the_drag_before_polling_starts(self):
        pasteboard = mock.Mock(changeCount=mock.Mock(return_value=7))
        with mock.patch.object(drag.AppKit, "NSPasteboard", mock.Mock(
                pasteboardWithName_=mock.Mock(return_value=pasteboard))):
            self.adapter.prepare()
            self.assertIsNone(self.adapter.timer)
            self.arm()
        self.assertEqual(self.adapter._idle_drag_count, 7)
        self.assertTrue(self.adapter.timer.isValid())

    def test_a_plain_mouse_press_keeps_polling_until_release(self):
        self.adapter._arm()
        with self.buttons(1), mock.patch.object(self.adapter, "_tick"):
            self.adapter.tick_(None)
            self.assertTrue(self.adapter.timer.isValid())
        with self.buttons(0), mock.patch.object(self.adapter, "_tick"):
            self.adapter.tick_(None)
        self.assertIsNone(self.adapter.timer, "a button press without a drag kept the poller alive")

    def test_a_press_without_a_drag_hides_edge_targets(self):
        self.adapter._idle_drag_count = 7
        self.adapter.controller.receiving = False
        self.adapter.controller.crossing_paused = False
        self.adapter.controller.full_screen_app = None
        with (self.buttons(1),
              mock.patch.object(drag.AppKit, "NSPasteboard", mock.Mock(pasteboardWithName_=mock.Mock(
                  return_value=mock.Mock(changeCount=mock.Mock(return_value=7))))),
              mock.patch.object(self.adapter, "_cancel_native"),
              mock.patch.object(self.adapter, "_hide_targets") as hide):
            self.adapter._tick()
        hide.assert_called_once_with("not-dragging")

    def test_an_active_drag_keeps_the_timer_alive(self):
        self.adapter._arm()
        self.adapter.drag_started = True
        with self.buttons(1), mock.patch.object(self.adapter, "_tick"):
            self.adapter.tick_(None)
        self.assertTrue(self.adapter.timer.isValid())

    def test_a_session_in_progress_keeps_it_running_after_the_release(self):
        self.arm()
        with self.buttons(0), mock.patch.object(self.adapter.service, "active", return_value=True):
            self.adapter.tick_(None)
            self.assertTrue(self.adapter.timer.isValid())
        with self.buttons(0):
            self.adapter.tick_(None)
        self.assertIsNone(self.adapter.timer)

    def test_a_real_phone_zone_lets_the_timer_stop_and_a_later_press_rearm_it(self):
        from types import SimpleNamespace
        import phone_zone_mac
        controller = self.adapter.controller
        controller.clock = lambda: 10.0
        controller.responder = None
        controller.settings_store = None
        store = SimpleNamespace(current=lambda: {"peers": [], "phone_zone": {}})
        zone = phone_zone_mac.PhoneZoneTarget.alloc().init()
        zone.configure(controller, self.adapter, store)
        self.addCleanup(zone.close)
        self.adapter.phone_zone = zone
        self.arm()
        with self.buttons(0):
            self.adapter.tick_(None)
        self.assertIsNone(self.adapter.timer, "a failing quiet check left the timer armed but dead")
        self.arm()
        self.assertIsNotNone(self.adapter.timer)

    def test_an_exception_in_a_tick_stops_the_timer_so_the_next_press_rearms_it(self):
        self.arm()
        with self.buttons(0), mock.patch.object(self.adapter, "_tick", side_effect=RuntimeError("boom")):
            self.adapter.tick_(None)
        self.assertIsNone(self.adapter.timer)

    def test_a_release_during_the_tick_is_cleaned_up_by_one_more_tick(self):
        self.arm()
        with mock.patch.object(self.adapter, "_tick"), mock.patch.object(self.adapter, "_quiet", side_effect=[False, True]):
            self.adapter.tick_(None)
        self.assertTrue(self.adapter.timer.isValid(), "stopped before a tick had seen the button up")

    def test_a_finished_incoming_drag_does_not_keep_the_timer_running(self):
        self.arm()
        self.adapter.cancelled = threading.Event()
        with self.buttons(0):
            self.adapter.tick_(None)
        self.assertIsNone(self.adapter.timer)

    def test_a_cancelled_incoming_drag_keeps_it_running_until_cleaned_up(self):
        self.arm()
        self.adapter.cancelled = threading.Event()
        self.adapter.cancelled.set()
        with self.buttons(0), mock.patch.object(self.adapter, "_cancel_native"):
            self.adapter.tick_(None)
        self.assertTrue(self.adapter.timer.isValid())

    def test_a_drag_message_from_a_peer_wakes_it(self):
        with mock.patch.object(drag.AppHelper, "callAfter", lambda function, *args: function(*args)):
            self.adapter.service.receive(bytes(16), {"type": "nothing"})
        self.assertIsNotNone(self.adapter.timer)


class CarryTests(unittest.TestCase):
    """The edge and the shortcut hand a drag over through one path."""

    PEER = bytes(range(16))

    def setUp(self):
        self.adapter = drag.NativeFileDrag.alloc().init()
        self.adapter.controller = mock.Mock(**{"owner.sends.return_value": True, "set_redirecting.return_value": True})
        self.adapter.service = mock.Mock(**{"capable.return_value": True, "begin.return_value": True})
        self.adapter.paths, self.adapter.targets, self.adapter.phone_zone = [], [], None
        self.adapter.handing_off, self.adapter.drag_started, self.adapter._probe = False, False, None
        self.adapter._target_state = None
        self.adapter._target_log = drag.TargetLog()
        self.adapter.controller._owner_lock = threading.Lock()
        self.adapter.controller._shake_presses_lock = threading.Lock()
        self.adapter.controller._shake_presses = {}
        for name, patcher in (("after", mock.patch.object(drag.AppHelper, "callAfter")),
                              ("later", mock.patch.object(drag.AppHelper, "callLater")),
                              ("keys", mock.patch.object(drag, "input_injector_mac"))):
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def run_handoff(self, drag_files=(), button=1):
        args = self.after.call_args.args
        with mock.patch.object(drag, "_file_paths", return_value=list(drag_files)):
            args[0](*args[1:])
        if self.later.called:
            later = self.later.call_args.args
            with mock.patch.object(drag.AppKit, "NSEvent", mock.Mock(**{"pressedMouseButtons.return_value": button})):
                later[1](*later[2:])

    def test_file_paths_reads_only_file_urls_from_a_pasteboard(self):
        pasteboard = AppKit.NSPasteboard.pasteboardWithUniqueName()
        try:
            pasteboard.clearContents()
            pasteboard.writeObjects_([Foundation.NSURL.fileURLWithPath_("/tmp/c.ini"),
                                      Foundation.NSURL.URLWithString_("https://example.com/")])
            self.assertEqual(["/tmp/c.ini"], drag._file_paths(pasteboard))
            pasteboard.clearContents()
            pasteboard.setString_forType_("text", AppKit.NSPasteboardTypeString)
            self.assertEqual([], drag._file_paths(pasteboard))
        finally:
            pasteboard.releaseGlobally()

    def test_draggingExited_keeps_the_files_for_the_rest_of_the_press(self):
        # The live log: an exit while the pointer was still pinned at the top dropped the file mid-push.
        view = drag.EdgeView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 2, 2))
        view.adapter = self.adapter
        self.adapter.paths = ["/tmp/a.ini"]
        view.draggingExited_(None)
        self.assertEqual(["/tmp/a.ini"], self.adapter.paths)
        self.assertTrue(self.adapter.capture())

    def test_edge_crossing_switches_with_the_edge_and_begins_the_drag(self):
        self.adapter.paths = ["/tmp/a.ini"]
        self.assertTrue(self.adapter.cross(self.PEER, "bottom", .5, None, None))
        self.run_handoff()
        self.adapter.controller.set_redirecting.assert_called_once_with(
            True, peer=drag.protocol.id_text(self.PEER), reason="edge", edge="bottom", offset=.5, display=None, side=None)
        self.adapter.service.begin.assert_called_once_with(self.PEER, ["/tmp/a.ini"])
        self.adapter.controller.owner.continue_file_drag.assert_called_once()
        self.assertFalse(self.adapter.handing_off)

    def test_notch_crossing_keeps_its_return_stretch_through_native_handoff(self):
        self.adapter.paths = ["/tmp/a.ini"]
        self.assertTrue(self.adapter.cross(self.PEER, "bottom", .5, None, None, notch_return=[.45, .55]))
        self.run_handoff()
        self.assertEqual(self.adapter.controller.set_redirecting.call_args.kwargs["notch_return"], [.45, .55])
        self.adapter.service.begin.assert_called_once_with(self.PEER, ["/tmp/a.ini"])

    def test_shortcut_mid_drag_reads_the_files_from_the_drag_pasteboard(self):
        self.adapter.drag_started = True
        self.assertTrue(self.adapter.carry(self.PEER, reason="shortcut double-tap"))
        self.run_handoff(drag_files=["/tmp/b.ini"])
        self.keys.inject_key.assert_any_call("esc", True)
        self.adapter.controller.set_redirecting.assert_called_once_with(
            True, peer=drag.protocol.id_text(self.PEER), reason="shortcut double-tap")
        self.adapter.service.begin.assert_called_once_with(self.PEER, ["/tmp/b.ini"])

    def test_shortcut_with_a_drag_holding_no_files_switches_without_cancelling_it(self):
        self.adapter.drag_started = True
        self.assertTrue(self.adapter.carry(self.PEER, reason="shortcut double-tap"))
        self.run_handoff()
        self.keys.inject_key.assert_not_called()
        self.adapter.controller.set_redirecting.assert_called_once_with(
            True, peer=drag.protocol.id_text(self.PEER), reason="shortcut double-tap")
        self.adapter.service.begin.assert_not_called()
        self.assertFalse(self.adapter.handing_off)

    def test_no_drag_this_press_leaves_the_shortcut_to_switch_alone(self):
        self.assertFalse(self.adapter.carry(self.PEER, reason="shortcut double-tap"))
        self.after.assert_not_called()

    def test_a_peer_without_file_drag_is_not_carried_to(self):
        self.adapter.drag_started = True
        self.adapter.service.capable.return_value = False
        self.assertFalse(self.adapter.carry(self.PEER, reason="shortcut double-tap"))

    def test_a_drag_coming_home_is_asked_of_the_owner_by_the_peer_it_left(self):
        # The owner says whether input just came home from that peer holding the button.
        self.adapter.controller.owner.home_drag.return_value = True
        self.assertTrue(self.adapter._came_home(self.PEER))
        self.adapter.controller.owner.home_drag.assert_called_once_with(drag.protocol.id_text(self.PEER))

    def test_a_home_drag_released_before_the_file_came_starts_nothing(self):
        self.adapter.controller.responder.owner = None
        with mock.patch.object(drag.AppKit, "NSEvent", mock.Mock(**{"pressedMouseButtons.return_value": 0})):
            with self.assertRaises(RuntimeError):
                self.adapter.start("id", [{"path": "a.txt", "kind": "file"}], None, None, None, None)
        self.keys.inject_mouse_button.assert_not_called()

    def test_a_home_drag_held_through_the_tap_is_not_read_as_released(self):
        # The tap swallowed the press on the peer, so AppKit read up while held.
        self.adapter.controller.responder.owner = None
        self.adapter.controller._shake_presses[("button", "left")] = 1
        with mock.patch.object(drag.AppKit, "NSEvent", mock.Mock(**{"pressedMouseButtons.return_value": 0})):
            self.assertTrue(self.adapter._left_held())

    def test_released_button_stops_the_handoff(self):
        self.adapter.paths = ["/tmp/a.ini"]
        self.adapter.carry(self.PEER, reason="shortcut double-tap")
        self.run_handoff(button=0)
        self.adapter.controller.set_redirecting.assert_not_called()
        self.assertFalse(self.adapter.handing_off)


class DragEndTests(unittest.TestCase):
    """windows-36 (09-12-2026): the edge target was hidden mid-drag at the handoff, AppKit often
    never sent it draggingEnded, and the next drag's first push at the edge then got no
    draggingEntered until the pointer left the edge and came back. A target a drag entered now
    stays up until AppKit ends that drag."""

    PEER = bytes(range(16))

    def setUp(self):
        AppKit.NSApplication.sharedApplication()
        controller = mock.MagicMock()
        controller.crossing.peers, controller.crossing.ways = [], []
        controller.redirecting = False
        controller.owner.sends.return_value = True
        controller.set_redirecting.return_value = True
        self.adapter = drag.NativeFileDrag.alloc().init().configure(controller)
        self.addCleanup(self.adapter.close)
        self.panel = drag._panel(AppKit.NSMakeRect(0, 0, 2, 40))
        self.view = drag.EdgeView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 2, 40))
        self.view.adapter = self.adapter
        self.panel.setContentView_(self.view)
        self.panel.orderFrontRegardless()
        self.addCleanup(self.panel.close)
        self.adapter.targets = [self.panel]

    def enter(self, paths=("/tmp/a.ini",)):
        info = mock.Mock(**{"draggingPasteboard.return_value.pasteboardItems.return_value": [object()]})
        with mock.patch.object(drag, "_file_paths", return_value=list(paths)):
            return self.view.draggingEntered_(info)

    def test_an_entered_target_stays_up_through_the_hide_until_the_drag_ends(self):
        self.assertEqual(AppKit.NSDragOperationCopy, self.enter())
        self.adapter._hide_targets("handoff")
        self.assertTrue(self.panel.isVisible(), "hidden mid-drag: AppKit may never end this drag")
        self.assertFalse(self.adapter._quiet(), "the timer stopped with a target held up")
        self.view.draggingEnded_(None)
        self.assertFalse(self.panel.isVisible())
        self.assertIsNone(self.adapter._hide_pending)
        self.assertFalse(self.adapter._drag_inside)

    def test_a_held_target_takes_no_files_and_answers_no_operation(self):
        self.enter()
        self.adapter.paths = []
        self.adapter._hide_targets("redirecting")
        self.assertEqual(AppKit.NSDragOperationNone, self.enter(["/tmp/b.ini"]))
        self.assertEqual([], self.adapter.paths)
        self.assertEqual(AppKit.NSDragOperationNone, self.view.draggingUpdated_(None))

    def test_a_held_target_hides_after_the_wait_without_draggingEnded(self):
        self.enter()
        with mock.patch.object(drag.time, "monotonic", return_value=100.0):
            self.adapter._hide_targets("handoff")
        with mock.patch.object(drag.time, "monotonic", return_value=100.0 + drag.DRAG_END_WAIT_S - .01):
            self.adapter._hide_targets("redirecting")
        self.assertTrue(self.panel.isVisible())
        with mock.patch.object(drag.time, "monotonic", return_value=100.0 + drag.DRAG_END_WAIT_S):
            self.adapter._hide_targets("redirecting")
        self.assertFalse(self.panel.isVisible())
        self.assertIsNone(self.adapter._hide_pending)
        self.assertFalse(self.adapter._drag_inside)

    def test_a_target_no_drag_entered_hides_at_once(self):
        self.adapter._hide_targets("left-button-up")
        self.assertFalse(self.panel.isVisible())
        self.assertIsNone(self.adapter._hide_pending)

    def test_a_drag_that_ended_before_the_hide_does_not_hold_it(self):
        self.enter()
        self.view.draggingEnded_(None)
        self.assertTrue(self.panel.isVisible(), "draggingEnded with nothing held hid the targets")
        self.adapter._hide_targets("left-button-up")
        self.assertFalse(self.panel.isVisible())

    def test_close_hides_a_held_target(self):
        self.enter()
        self.adapter._hide_targets("handoff")
        self.adapter.close()
        self.assertFalse(self.panel.isVisible())

    def test_the_edge_handoff_holds_the_entered_target_until_the_drag_ends(self):
        self.enter()
        self.adapter.service = mock.Mock(**{"capable.return_value": True, "begin.return_value": True})
        with (mock.patch.object(drag.AppHelper, "callAfter") as after,
              mock.patch.object(drag.AppHelper, "callLater") as later,
              mock.patch.object(drag, "input_injector_mac") as keys):
            self.assertTrue(self.adapter.cross(self.PEER, "left", .5, None, None))
            after.call_args.args[0](*after.call_args.args[1:])
            keys.inject_key.assert_any_call("esc", True)
            with mock.patch.object(drag.AppKit, "NSEvent", mock.Mock(**{"pressedMouseButtons.return_value": 1})):
                later.call_args.args[1](*later.call_args.args[2:])
        self.adapter.controller.set_redirecting.assert_called_once()
        self.assertTrue(self.panel.isVisible())
        self.view.draggingEnded_(None)
        self.assertFalse(self.panel.isVisible())
        # The next drag finds a clean target: its first entry is a normal one.
        self.panel.orderFrontRegardless()
        self.assertEqual(AppKit.NSDragOperationCopy, self.enter(["/tmp/c.ini"]))
        self.assertEqual(["/tmp/c.ini"], self.adapter.paths)


class PromiseDelegateTests(unittest.TestCase):
    def setUp(self):
        self.delegate = drag.PromiseDelegate.alloc().init()
        self.delegate.relative = "folder/item.txt"
        self.delegate.queue = mock.Mock()
        self.delegate.ended = mock.Mock()
        self.delegate.cancelled = threading.Event()

    def test_promise_name_and_queue_are_bound_to_the_manifest_entry(self):
        self.assertEqual("folder/item.txt",
                         self.delegate.filePromiseProvider_fileNameForType_(None, "public.data"))
        self.assertIs(self.delegate.queue,
                      self.delegate.operationQueueForFilePromiseProvider_(None))

    def test_promise_callback_waits_for_verified_file_then_writes_destination(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory)
            source = root / "verified.txt"
            source.write_bytes(b"complete verified contents")
            destination = root / "out" / "item.txt"
            destination.parent.mkdir()
            url = mock.Mock()
            url.path.return_value = str(destination)
            completion = mock.Mock()
            self.delegate.wait_file = mock.Mock(return_value=source)
            done = threading.Event()

            worker = threading.Thread(target=lambda: (
                self.delegate.filePromiseProvider_writePromiseToURL_completionHandler_(
                    None, url, completion), done.set()))
            worker.start()
            self.assertTrue(waiting.happened(done), "file promise callback did not finish")
            worker.join(waiting.HANG_SECONDS)

            self.delegate.ended.assert_called_once_with(True)
            self.delegate.wait_file.assert_called_once_with("folder/item.txt")
            self.assertEqual(source.read_bytes(), destination.read_bytes())
            completion.assert_called_once_with(None)

    def test_promise_never_overwrites_an_existing_destination(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory)
            source = root / "verified.txt"
            source.write_bytes(b"verified")
            destination = root / "item.txt"
            destination.write_bytes(b"keep this")
            url = mock.Mock()
            url.path.return_value = str(destination)
            completion = mock.Mock()
            self.delegate.wait_file = mock.Mock(return_value=source)

            self.delegate.filePromiseProvider_writePromiseToURL_completionHandler_(
                None, url, completion)

            self.assertEqual(b"keep this", destination.read_bytes())
            error = completion.call_args.args[0]
            self.assertIsInstance(error, Foundation.NSError)
            self.assertTrue(error.localizedDescription())

    def test_failed_verified_file_lookup_completes_with_an_error(self):
        url = mock.Mock()
        completion = mock.Mock()
        self.delegate.wait_file = mock.Mock(side_effect=OSError("transfer did not finish"))

        self.delegate.filePromiseProvider_writePromiseToURL_completionHandler_(
            None, url, completion)

        error = completion.call_args.args[0]
        self.assertIsInstance(error, Foundation.NSError)
        self.assertIn("transfer did not finish", error.localizedDescription())


if __name__ == "__main__":
    unittest.main()
