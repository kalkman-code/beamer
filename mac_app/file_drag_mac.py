"""AppKit edge drop targets and asynchronous native file promises."""
import logging
import os
import threading
import time
from pathlib import Path

import AppKit
import Foundation
import objc
import Quartz
from PyObjCTools import AppHelper

from core import ignored, log_repeat, protocol
from core.file_drag import FileDrag
from core.file_promise import copy_promise
import input_injector_mac

LOGGER = logging.getLogger("Beamer")

# Diagnostic switches only: remove these and their branches before any merge.
DRAG19_KEEP_PANEL = os.environ.get("BEAMER_DRAG19_KEEP_PANEL") == "1"
DRAG19_REAL_DOWN_ONLY = os.environ.get("BEAMER_DRAG19_REAL_DOWN_ONLY") == "1"
DRAG19_UP_THEN_DOWN = os.environ.get("BEAMER_DRAG19_UP_THEN_DOWN") == "1"

# A target a drag has entered stays on screen until AppKit ends that drag (draggingEnded), at most
# this long. Hidden mid-drag at the handoff, it often never got draggingEnded, and the next drag's
# first push at the edge then got no draggingEntered at all until the pointer left and came back.
DRAG_END_WAIT_S = 2.0


class PromiseDelegate(Foundation.NSObject, protocols=[objc.protocolNamed("NSFilePromiseProviderDelegate")]):
    def filePromiseProvider_fileNameForType_(self, provider, file_type):
        return self.relative

    def operationQueueForFilePromiseProvider_(self, provider):
        return self.queue

    def filePromiseProvider_writePromiseToURL_completionHandler_(self, provider, url, completion):
        try:
            self.ended(True)
            source = self.wait_file(self.relative)
            destination = Path(str(url.path()))
            copy_promise(source, destination, self.cancelled)
            completion(None)
        except Exception as error:
            self.ended(False)
            completion(Foundation.NSError.errorWithDomain_code_userInfo_(
                "uk.co.kalkman.beamer.file-drag", 1,
                {Foundation.NSLocalizedDescriptionKey: str(error)}))


class EdgeView(AppKit.NSView):
    def draggingEntered_(self, info):
        self.adapter._drag_inside = True
        if getattr(self.adapter, "_hide_pending", None) is not None:
            # Kept up only so AppKit can end the drag that was handed off: it takes no files now.
            return AppKit.NSDragOperationNone
        pasteboard = info.draggingPasteboard()
        LOGGER.info("Native file drag Mac draggingEntered: pasteboard_items=%d",
                    len(pasteboard.pasteboardItems() or []))
        paths = _file_paths(pasteboard)
        LOGGER.info("Native file drag Mac draggingEntered: local_urls=%d", len(paths))
        if paths:
            self.adapter.paths = paths
            LOGGER.info("Native file drag source detected on Mac: %d items", len(paths))
            self.adapter.controller.file_drag_captured()
            return AppKit.NSDragOperationCopy
        return AppKit.NSDragOperationNone

    def draggingUpdated_(self, info):
        if getattr(self.adapter, "_hide_pending", None) is not None:
            return AppKit.NSDragOperationNone
        return AppKit.NSDragOperationCopy if self.adapter.paths else AppKit.NSDragOperationNone

    def draggingEnded_(self, info):
        self.adapter._drag_ended()

    def draggingExited_(self, info):
        # Finder reports an exit while the pointer is still pushed against the edge, and
        # clearing the files here dropped them mid-push. They last for the press; tick_ clears them.
        if self.adapter.paths and not self.adapter.handing_off:
            LOGGER.info("Native file drag left the Mac edge before handoff")

    def performDragOperation_(self, info):
        self.adapter.paths = []
        return False


class PromiseView(AppKit.NSView, protocols=[objc.protocolNamed("NSDraggingSource")]):
    def acceptsFirstMouse_(self, event):
        return True

    def mouseUp_(self, event):
        LOGGER.info("DRAG19 promise mouseUp: eventNumber=%d window=%d pressedMouseButtons=%d",
                    event.eventNumber(), event.windowNumber(), AppKit.NSEvent.pressedMouseButtons())

    def mouseDown_(self, event):
        self.down_event = event
        self.delivered_down = True
        LOGGER.info("DRAG19 promise mouseDown: eventNumber=%d window=%d pressedMouseButtons=%d",
                    event.eventNumber(), event.windowNumber(), AppKit.NSEvent.pressedMouseButtons())

    def mouseDragged_(self, event):
        if not getattr(self, "dragged_logged", False):
            self.dragged_logged = True
            down = getattr(self, "down_event", None)
            LOGGER.info("DRAG19 promise mouseDragged: from=%s eventNumber=%s",
                        "delivered" if getattr(self, "delivered_down", False) else "made",
                        down.eventNumber() if down is not None else None)
        if self.begun:
            return
        if DRAG19_REAL_DOWN_ONLY and not getattr(self, "delivered_down", False):
            if not getattr(self, "no_down_logged", False):
                self.no_down_logged = True
                LOGGER.info("DRAG19 promise: no delivered down")
            return
        if self.finished:
            return
        self.begun = True
        try:
            if getattr(self, "down_event", None) is None:
                raise RuntimeError("The drag has no initiating mouse-down event")
            began_at = time.monotonic()
            self.session = self.beginDraggingSessionWithItems_event_source_(self.items, self.down_event, self)
            LOGGER.info("DRAG19 promise session begun: returned_in_ms=%.0f",
                        (time.monotonic() - began_at) * 1000)
            self.session.setAnimatesToStartingPositionsOnCancelOrFail_(False)
            self.started()
            if not DRAG19_KEEP_PANEL:
                self.window().orderOut_(None)
        except Exception:
            LOGGER.exception("Could not start the native file promise")
            self.finished = True
            self.ended(False)
            self.window().orderOut_(None)

    def draggingSession_sourceOperationMaskForDraggingContext_(self, session, context):
        return AppKit.NSDragOperationCopy

    def ignoreModifierKeysForDraggingSession_(self, session):
        return True

    def draggingSession_willBeginAtPoint_(self, session, point):
        LOGGER.info("DRAG19 promise session willBegin: point=(%.0f, %.0f)", point.x, point.y)

    def draggingSession_movedToPoint_(self, session, point):
        if not getattr(self, "moved_logged", False):
            self.moved_logged = True
            LOGGER.info("DRAG19 promise session moved: point=(%.0f, %.0f)", point.x, point.y)

    def draggingSession_endedAtPoint_operation_(self, session, point, operation):
        LOGGER.info("DRAG19 promise session ended: operation=%d point=(%.0f, %.0f) pressedMouseButtons=%d",
                    operation, point.x, point.y, AppKit.NSEvent.pressedMouseButtons())
        self.controller._drag19_trace_until = 0.0
        self.finished = True
        if self.home:
            # The physical release ended this drag, not an injected one: forget the injected press.
            input_injector_mac._buttons_down.discard("left")
        self.ended(bool(operation & AppKit.NSDragOperationCopy))
        self.window().orderOut_(None)


class TargetLog:
    SUMMARY_SECONDS = 60.0

    def __init__(self):
        self._lock = threading.Lock()
        self._seen = set()
        self._at = None
        self._summary = None
        log_repeat.register(self.flush)

    def targets(self, reason, frames):
        with self._lock:
            if self._repeated(reason):
                summary = self._summary
                summary["count"] += 1
                summary["reasons"][reason] = summary["reasons"].get(reason, 0) + 1
                summary["max_targets"] = max(summary["max_targets"], len(frames))
                summary["last_frames"] = frames
            else:
                LOGGER.info("Native file drag Mac targets: reason=%s frames=%s", reason, frames)
            self._write_due()

    def held(self, reason):
        with self._lock:
            if self._repeated("held"):
                self._summary["held"] += 1
            else:
                LOGGER.info("Native file drag Mac targets held until the drag ends: reason=%s", reason)
            self._write_due()

    def timed_out(self, waited):
        with self._lock:
            if self._repeated("timeout"):
                self._summary["timeouts"] += 1
                self._summary["worst_wait_s"] = max(self._summary["worst_wait_s"], waited)
            else:
                LOGGER.info("Native file drag Mac targets: no draggingEnded within %.1fs", DRAG_END_WAIT_S)
            self._write_due()

    def flush(self):
        with self._lock:
            self._write()

    def _repeated(self, event):
        now = time.monotonic()
        if event not in self._seen:
            self._seen.add(event)
            if self._at is None:
                self._at = now
            return False
        if self._summary is None:
            if now - self._at >= self.SUMMARY_SECONDS:
                self._at = now
                return False
            self._summary = dict(count=0, reasons={}, max_targets=0, held=0, timeouts=0,
                                 worst_wait_s=0.0, last_frames=())
        return True

    def _write_due(self):
        if time.monotonic() - self._at >= self.SUMMARY_SECONDS:
            self._write()

    def _write(self):
        summary, self._summary = self._summary, None
        if summary is None:
            return
        self._at = time.monotonic()
        reasons = ",".join(f"{key}:{value}" for key, value in sorted(summary["reasons"].items()))
        LOGGER.info(
            "Native file drag Mac targets summary: count=%d reasons=%s max_targets=%d held=%d timeouts=%d"
            " worst_wait_s=%.1f last_frames=%s",
            summary["count"], reasons or "none", summary["max_targets"], summary["held"],
            summary["timeouts"], summary["worst_wait_s"], summary["last_frames"])


class NativeFileDrag(Foundation.NSObject):
    @objc.python_method
    def configure(self, controller):
        self.controller = controller
        self.paths, self.targets, self.promises = [], [], []
        self._target_state = None
        self._target_log = TargetLog()
        self._probe = None
        self._drag_inside = False
        self._hide_pending = None
        self._idle_drag_count = None
        self.drag_started = False
        self.handing_off = False
        self.phone_zone = None
        self.cancelled = None
        self.service = FileDrag(controller.file_transfers, controller._send_file,
                                lambda peer: controller._file_peer_caps.get(peer, ()),
                                lambda: controller.responder.owner if controller.responder else None, self,
                                source_ready=lambda peer: controller.owner.file_drag_ready(protocol.id_text(peer)),
                                came_home=self._came_home, on_activity=self.wake)
        # Input going home holding a drag on a peer leaves that peer to release it, so a
        # file under the press can come home with it.
        controller.owner.carries_home = lambda peer: self.service.capable(protocol.read_id(peer))
        self.timer = None
        return self

    @objc.python_method
    def wake(self):
        """Any thread: a drag or file-transfer event starts the tick; it stops itself when
        nothing needs it (33 Hz for the life of the app took the settings lock on every tick)."""
        AppHelper.callAfter(self._arm)

    @objc.python_method
    def prepare(self):
        """Remember the drag board on mouse-down without polling until dragging starts."""
        self._idle_drag_count = AppKit.NSPasteboard.pasteboardWithName_(AppKit.NSPasteboardNameDrag).changeCount()

    @objc.python_method
    def _arm(self):
        if self.timer is not None:
            return
        if self._idle_drag_count is None:
            self.prepare()
        self.timer = Foundation.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            .03, self, "tick:", None, True)
        Foundation.NSRunLoop.mainRunLoop().addTimer_forMode_(self.timer, Foundation.NSRunLoopCommonModes)

    @objc.python_method
    def _quiet(self):
        phone = self.phone_zone
        return not (AppKit.NSEvent.pressedMouseButtons() & 1 or self.drag_started or self.handing_off
                    or self.promises or self.cancelled is not None and self.cancelled.is_set()
                    or self.service.active() or phone is not None and phone.busy()
                    or getattr(self, "_hide_pending", None) is not None)

    @objc.python_method
    def _came_home(self, peer):
        with self.controller._owner_lock:
            came = self.controller.owner.home_drag(protocol.id_text(peer))
        if came:
            # The owner leaves this release at home to end the native drop; the bridge's captured
            # route would otherwise swallow the event and send it to the peer.
            self.controller.release_press_home(ignored.button("left"))
        return came

    @objc.python_method
    def _may_carry(self):
        return bool(self.controller.owner.sends("mouse") and not self.handing_off
                    and not (self.phone_zone is not None and self.phone_zone.owns_drag))

    @objc.python_method
    def capture(self):
        return bool(self.paths) and self._may_carry()

    @objc.python_method
    def cross(self, peer, edge, offset, display, side, *, notch_return=None):
        return self.carry(peer, reason="edge", edge=edge, offset=offset, display=display, side=side,
                          **({"notch_return": notch_return} if notch_return is not None else {}))

    @objc.python_method
    def carry(self, peer, **switch):
        """Moves input to `peer` taking the drag in progress with it: the edge once the drag has
        shown its files there, the shortcut for any drag this press started (event tap thread)."""
        peer_bytes = protocol.read_id(peer) if isinstance(peer, str) else peer
        if not (self.paths or self.drag_started) or not self._may_carry() or not self.service.capable(peer_bytes):
            return False
        self.handing_off = True
        paths = list(self.paths)
        LOGGER.info("Native file drag Mac handoff requested: %d items by %s", len(paths), switch["reason"])
        AppHelper.callAfter(self._handoff, peer_bytes, switch, paths)
        return True

    @objc.python_method
    def _handoff(self, peer, switch, paths):
        if not self.controller.owner.sends("mouse"):
            self.handing_off = False
            return
        paths = paths or _file_paths(AppKit.NSPasteboard.pasteboardWithName_(AppKit.NSPasteboardNameDrag))
        if not paths:
            # A text or image drag: the switch still happens, and the drag stays on this Mac.
            self.handing_off = False
            LOGGER.info("Native file drag Mac handoff without files: the drag holds no files")
            self.controller.set_redirecting(True, peer=protocol.id_text(peer), **switch)
            return
        self.paths = []
        self._hide_targets("handoff")
        input_injector_mac.inject_key("esc", True)
        input_injector_mac.inject_key("esc", False)
        AppHelper.callLater(.03, self._switch, peer, switch, paths)

    @objc.python_method
    def _switch(self, peer, switch, paths):
        try:
            if not self.controller.owner.sends("mouse"):
                return
            if not AppKit.NSEvent.pressedMouseButtons() & 1:
                LOGGER.info("Native file drag Mac handoff stopped: left button released")
                return
            if not self.controller.set_redirecting(True, peer=protocol.id_text(peer), **switch):
                LOGGER.info("Native file drag Mac handoff stopped: input switch refused")
                return
            self.controller._home_presses.discard(("button", "left"))
            if self.service.begin(peer, paths):
                with self.controller._owner_lock:
                    self.controller.owner.continue_file_drag()
                self.controller.carry_press_away(ignored.button("left"))
        finally:
            self.handing_off = False

    def tick_(self, timer):
        # Quiet both before and after the tick: a release in between left edge panels up and the
        # last drag's paths held, because this tick never saw the button up. A tick that raises
        # stops the timer too, so the next press arms a fresh one; an NSTimer whose action raised
        # never fires again, and `_arm` returns early while `self.timer` is set.
        try:
            idle = self._quiet()
            self._tick()
            stop = idle and self._quiet()
        except Exception:
            LOGGER.exception("Native file drag tick failed; the next press restarts it")
            stop = True
        if self.timer is not None and stop:
            self.timer.invalidate()
            self.timer = None

    @objc.python_method
    def _tick(self):
        self.service.tick()
        drag_count = AppKit.NSPasteboard.pasteboardWithName_(AppKit.NSPasteboardNameDrag).changeCount()
        if not AppKit.NSEvent.pressedMouseButtons() & 1:
            self._idle_drag_count = drag_count
        self.drag_started = self._idle_drag_count is not None and drag_count != self._idle_drag_count
        if self.phone_zone is not None:
            self.phone_zone.tick()
        self.promises = [panel for panel in self.promises
                         if not (panel.contentView().finished and panel.contentView().queue.operationCount() == 0)]
        self._cancel_native()
        controller = self.controller
        reason = next((reason for blocked, reason in (
            (not controller.owner.sends("mouse"), "keyboard-only"),
            (controller.redirecting, "redirecting"),
            (controller.receiving, "receiving"),
            (self.handing_off, "handoff"),
            (controller.crossing_paused, "paused"),
            (controller.full_screen_app is not None, "full-screen"),
            (not AppKit.NSEvent.pressedMouseButtons() & 1, "left-button-up"),
            (not self.drag_started, "not-dragging"),
        ) if blocked), None)
        if reason is None and not any(self.service.capable(protocol.read_id(peer))
                                      for peer in controller.crossing.peers):
            reason = "no-capable-peer"
        if reason is not None:
            self._hide_targets(reason)
            if not self.handing_off:
                self.paths = []
            return
        frames = []
        edges = set()
        for way in controller.crossing.ways:
            if not self.service.capable(protocol.read_id(way.peer)):
                continue
            if way.methods & {"edge", "part"}:
                edges.add(way.edge)
            if "corner" in way.methods:
                edges.update(way.corner.split("_"))
            if "notch" in way.methods:
                edges.add("top")
        for screen in AppKit.NSScreen.screens():
            frames.extend(_edge_frames(screen.frame(), edges))
        while len(self.targets) < len(frames):
            panel = _panel(AppKit.NSMakeRect(0, 0, 2, 2))
            view = EdgeView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 2, 2))
            view.adapter = self
            view.registerForDraggedTypes_([AppKit.NSPasteboardTypeFileURL])
            panel.setContentView_(view)
            self.targets.append(panel)
        self._hide_pending = None
        for index, panel in enumerate(self.targets):
            if index < len(frames):
                panel.setFrame_display_(AppKit.NSMakeRect(*frames[index]), False)
                panel.orderFrontRegardless()
            else:
                panel.orderOut_(None)
        self._log_targets("armed" if frames else "no-eligible-edge")
        self._probe_pointer()

    @objc.python_method
    def _probe_pointer(self):
        # Once per press: whether a drag session exists and which window the server finds under
        # the pointer, so a missing draggingEntered can be told apart from a lost hit test.
        drag_count = AppKit.NSPasteboard.pasteboardWithName_(AppKit.NSPasteboardNameDrag).changeCount()
        if self._probe is None:
            self._probe = drag_count
        if self._probe is True:
            return
        point = AppKit.NSEvent.mouseLocation()
        for panel in self.targets:
            ((x, y), (w, h)) = panel.frame()
            if panel.isVisible() and x <= point.x <= x + w and y <= point.y <= y + h:
                break
        else:
            return
        under = AppKit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_(point, 0)
        info = (Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, under) or [{}])[0]
        LOGGER.info("Native file drag Mac pointer at edge target: point=(%.1f, %.1f) drag_session_started=%s "
                    "under_point=%s owner=%s layer=%s", point.x, point.y, drag_count != self._probe,
                    "target" if under == panel.windowNumber() else under,
                    info.get(Quartz.kCGWindowOwnerName), info.get(Quartz.kCGWindowLayer))
        self._probe = True

    @objc.python_method
    def _hide_targets(self, reason, force=False):
        if getattr(self, "_drag_inside", False) and not force and any(panel.isVisible() for panel in self.targets):
            # Leave the targets up until AppKit ends the drag that entered them: see DRAG_END_WAIT_S.
            now = time.monotonic()
            pending = getattr(self, "_hide_pending", None)
            if pending is None:
                self._hide_pending = pending = now
                self._target_log.held(reason)
            if now - pending < DRAG_END_WAIT_S:
                return
            self._target_log.timed_out(now - pending)
        self._drag_inside = False
        self._hide_pending = None
        self._probe = None
        for panel in self.targets:
            panel.orderOut_(None)
        self._log_targets(reason)

    @objc.python_method
    def _drag_ended(self):
        """AppKit ended the drag that entered a target; a hide held for it happens now."""
        self._drag_inside = False
        if self._hide_pending is not None:
            self._hide_targets("drag-ended")

    @objc.python_method
    def _log_targets(self, reason):
        frames = tuple((tuple(panel.frame().origin), tuple(panel.frame().size), bool(panel.isVisible()))
                       for panel in self.targets)
        state = (reason, frames)
        if state != self._target_state:
            self._target_state = state
            self._target_log.targets(reason, frames)

    @objc.python_method
    def _cancel_native(self):
        if self.cancelled is not None and self.cancelled.is_set():
            self.controller._drag19_trace_until = 0.0
            self.cancelled = None
            if any(not panel.contentView().finished for panel in self.promises):
                input_injector_mac.inject_key("esc", True)
                input_injector_mac.inject_key("esc", False)
                input_injector_mac.inject_mouse_button("left", False)

    @objc.python_method
    def start(self, ident, manifest, cancelled, started, ended, wait_file):
        responder = self.controller.responder
        home = responder is None or responder.owner is None
        # The tap swallowed the press while input was on the peer, so AppKit can read it as up
        # though the hardware still holds it; the bridge's own record of physical presses knows.
        if home and not (AppKit.NSEvent.pressedMouseButtons() & 1 or self._left_held()):
            # Let go before the file came home: a press injected now would have no release to end it.
            raise RuntimeError("The button was released before the file came home")
        self.cancelled = cancelled
        roots = [entry for entry in manifest if "/" not in entry["path"]]
        queue = Foundation.NSOperationQueue.alloc().init()
        queue.setMaxConcurrentOperationCount_(2)
        delegates, items = [], []
        for entry in roots:
            delegate = PromiseDelegate.alloc().init()
            delegate.relative, delegate.wait_file, delegate.ended, delegate.queue = entry["path"], wait_file, ended, queue
            delegate.cancelled = cancelled
            file_type = "public.folder" if entry["kind"] == "dir" else "public.data"
            provider = AppKit.NSFilePromiseProvider.alloc().initWithFileType_delegate_(file_type, delegate)
            item = AppKit.NSDraggingItem.alloc().initWithPasteboardWriter_(provider)
            icon = AppKit.NSWorkspace.sharedWorkspace().iconForFileType_(file_type)
            item.setDraggingFrame_contents_(AppKit.NSMakeRect(0, 0, 32, 32), icon)
            delegates.append(delegate)
            items.append(item)
        point = AppKit.NSEvent.mouseLocation()
        if home:
            self.controller._drag19_trace_until = self.controller.clock() + 60
            self.controller._drag19_trace_moves = 0
            self.controller._drag19_annotated_moves = 0
            self.controller._drag19_trace_gate_counts = {}
        LOGGER.info("DRAG19 start: home=%s pressedMouseButtons=%d hid_left=%s session_left=%s point=(%.0f, %.0f)",
                    home, AppKit.NSEvent.pressedMouseButtons(),
                    Quartz.CGEventSourceButtonState(Quartz.kCGEventSourceStateHIDSystemState, 0),
                    Quartz.CGEventSourceButtonState(Quartz.kCGEventSourceStateCombinedSessionState, 0),
                    point.x, point.y)
        panel = _panel(AppKit.NSMakeRect(point.x-8, point.y-8, 16, 16), PromisePanel)
        # Above the edge targets: a file coming home over the edge lands on a target that tick
        # re-shows at the same level, which took the injected press.
        panel.setLevel_(AppKit.NSPopUpMenuWindowLevel)
        panel.setAlphaValue_(.05)
        view = PromiseView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 16, 16))
        view.items, view.delegates, view.queue = items, delegates, queue
        view.started, view.ended, view.begun, view.finished = started, ended, False, False
        view.home = home
        view.controller = self.controller
        view.delivered_down = False
        panel.setContentView_(view)
        self.promises.append(panel)
        panel.orderFrontRegardless()
        LOGGER.info("DRAG19 panel: window=%d windowUnder=%d", panel.windowNumber(),
                    AppKit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_(point, 0))
        # An injected down while the hardware button is held can time out without mouseDown_.
        # Begin from a down made for the panel instead;
        # a real one arriving first replaces it.
        view.down_event = None
        if not DRAG19_REAL_DOWN_ONLY:
            view.down_event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                AppKit.NSEventTypeLeftMouseDown, AppKit.NSMakePoint(8, 8), 0,
                Foundation.NSProcessInfo.processInfo().systemUptime(), panel.windowNumber(), None, 0, 1, 1.0)
        def press(attempt=0):
            # orderFront is asynchronous: 2 ms after it the server still hit-tested the window
            # beneath, so Finder's Desktop received the posted down.
            # The hand keeps moving meanwhile, so the panel follows the pointer until it is the
            # window under it, then the down is posted.
            if view.finished or cancelled.is_set():
                return
            if home and not (AppKit.NSEvent.pressedMouseButtons() & 1 or self._left_held()):
                LOGGER.info("DRAG19 press: released before the panel took the press, carry failed")
                view.finished = True
                ended(False)
                panel.orderOut_(None)
                return
            now = AppKit.NSEvent.mouseLocation()
            panel.setFrameOrigin_(AppKit.NSMakePoint(now.x-8, now.y-8))
            under = AppKit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_(now, 0)
            if under != panel.windowNumber():
                if attempt < 20:
                    AppHelper.callLater(.005, press, attempt + 1)
                    return
                # Never post the down into whatever lies beneath: that is the live 11:27 failure.
                LOGGER.info("DRAG19 press: panel never under the pointer (under=%s), carry failed", under)
                view.finished = True
                ended(False)
                panel.orderOut_(None)
                return
            LOGGER.info("DRAG19 press: attempt=%d under=panel point=(%.0f, %.0f)", attempt, now.x, now.y)
            if home and DRAG19_UP_THEN_DOWN:
                import desktop_mac

                input_injector_mac.inject_home_press(*desktop_mac.cursor_position())
            else:
                input_injector_mac.inject_mouse_button("left", True)
            input_injector_mac.inject_mouse_move(1, 0)
            view.performSelector_withObject_afterDelay_("mouseDragged:", None, .1)
            if DRAG19_REAL_DOWN_ONLY:
                def check_down():
                    if not view.delivered_down and not view.finished:
                        LOGGER.info("DRAG19 promise: no delivered down within 300 ms, carry failed")
                        view.finished = True
                        self.controller._drag19_trace_until = 0.0
                        ended(False)
                        panel.orderOut_(None)

                AppHelper.callLater(.3, check_down)

        press()

    @objc.python_method
    def _left_held(self):
        controller = self.controller
        with controller._shake_presses_lock:
            return ("button", "left") in controller._shake_presses

    @objc.python_method
    def close(self):
        self.service.close()
        self._cancel_native()
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        if self.phone_zone is not None:
            self.phone_zone.close()
        self._hide_targets("closed", force=True)
        self._target_log.flush()
        for panel in self.promises:
            panel.orderOut_(None)


def _file_paths(pasteboard):
    urls = pasteboard.readObjectsForClasses_options_(
        [Foundation.NSURL], {AppKit.NSPasteboardURLReadingFileURLsOnlyKey: True}) or []
    return [str(url.path()) for url in urls if url.isFileURL()]


def _edge_frames(screen_frame, edges):
    ((x, y), (w, h)) = screen_frame
    # The pointer pinned at the top reads y == y+h, outside a frame ending there, and the menu bar
    # takes the drag; the top panel reaches past the screen so that row is inside it.
    return [frame for edge, frame in zip(("left", "right", "bottom", "top"),
            ((x, y, 3, h), (x+w-3, y, 3, h), (x, y, w, 3), (x, y+h-3, w, 5)))
            if edge in edges]


class PromisePanel(AppKit.NSPanel):
    def sendEvent_(self, event):
        if event.type() in (AppKit.NSEventTypeLeftMouseDown, AppKit.NSEventTypeLeftMouseUp):
            LOGGER.info("DRAG19 promise panel sendEvent: type=%d eventNumber=%d window=%d pressedMouseButtons=%d",
                        event.type(), event.eventNumber(), event.windowNumber(), AppKit.NSEvent.pressedMouseButtons())
        objc.super(PromisePanel, self).sendEvent_(event)


def _panel(frame, panel_class=AppKit.NSPanel):
    panel = panel_class.alloc().initWithContentRect_styleMask_backing_defer_(
        frame, AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
        AppKit.NSBackingStoreBuffered, False)
    panel.setLevel_(AppKit.NSStatusWindowLevel)
    panel.setOpaque_(False)
    # Transparent pixels and near-zero window alpha are skipped by native hit testing.
    panel.setBackgroundColor_(AppKit.NSColor.blackColor())
    panel.setAlphaValue_(.05)
    panel.setHasShadow_(False)
    panel.setHidesOnDeactivate_(False)
    panel.setReleasedWhenClosed_(False)
    return panel
