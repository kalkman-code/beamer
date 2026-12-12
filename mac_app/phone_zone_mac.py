"""Local AppKit destination for deliberate file drops to paired phones."""
from __future__ import annotations

import os
import stat
import uuid

import AppKit
import CoreFoundation
import Foundation
import Quartz
import objc
from PyObjCTools import AppHelper

from core import alpha as core_alpha
from core import peerlist, phone_zone, protocol
from core.popup import popup_height
from core.file_transfer import MAX_ACTIVE, TERMINAL
from core.i18n import N_, tr
from macos_compat import native_dictionary
import link_state
import mobile_onboarding


_SESSION_DISPLAY_IDS = {}


def _chooser_content_geometry(origin, visible, room, peer_count):
    width = min(320, visible[2])
    height = popup_height([48] * max(1, peer_count), room[3], 70)
    x = min(max(origin[0], room[0]), room[0] + room[2] - width)
    y = min(max(origin[1], room[1]), room[1] + room[3] - height)
    return x, y, width, height


def displays():
    primary_id = int(Quartz.CGMainDisplayID())
    screens = list(AppKit.NSScreen.screens())
    current_keys = {int(screen.deviceDescription().get("NSScreenNumber"))
                    if screen.deviceDescription().get("NSScreenNumber") is not None else id(screen)
                    for screen in screens}
    for key in tuple(_SESSION_DISPLAY_IDS):
        if key not in current_keys:
            _SESSION_DISPLAY_IDS.pop(key, None)
    records = []
    for screen in screens:
        visible = screen.visibleFrame()
        number = screen.deviceDescription().get("NSScreenNumber")
        stable_id = None
        if number is not None:
            try:
                cf_uuid = Quartz.CGDisplayCreateUUIDFromDisplayID(int(number))
                value = CoreFoundation.CFUUIDCreateString(None, cf_uuid)
                stable_id = "mac:" + str(uuid.UUID(str(value).strip("{}")))
            except (AttributeError, TypeError, ValueError):
                stable_id = None
        session_key = int(number) if number is not None else id(screen)
        records.append((screen, number, stable_id, session_key, visible))
    counts = {}
    for _screen, _number, stable_id, _key, _visible in records:
        if stable_id is not None:
            counts[stable_id] = counts.get(stable_id, 0) + 1
    result = []
    for screen, number, stable_id, session_key, visible in records:
        hardware_id = stable_id
        if stable_id is None or counts.get(stable_id) != 1:
            stable_id = _SESSION_DISPLAY_IDS.setdefault(session_key, "session:" + str(uuid.uuid4()))
        # Core geometry uses a top-left logical origin on both adapters. Convert the AppKit
        # bottom-left screen coordinates only at the boundary where frames are installed.
        rect = (visible.origin.x, -(visible.origin.y + visible.size.height),
                visible.size.width, visible.size.height)
        is_primary = number is not None and int(number) == primary_id
        result.append({
            "id": "primary" if is_primary else stable_id,
            "hardware_id": hardware_id,
            "name": str(screen.localizedName()),
            "rect": rect,
            "primary": is_primary,
        })
    return result


def _local_file_paths(info):
    board = info.draggingPasteboard()
    items = board.pasteboardItems() or []
    if not items:
        return None
    for item in items:
        item_types = item.types() or []
        types = [str(value).lower() for value in item_types]
        if (AppKit.NSPasteboardTypeFileURL not in item_types
                or any("promise" in value or "virtual" in value for value in types)):
            return None
    urls = board.readObjectsForClasses_options_(
        [Foundation.NSURL], native_dictionary({AppKit.NSPasteboardURLReadingFileURLsOnlyKey: True})) or []
    if len(urls) != len(items):
        return None
    paths = []
    try:
        for url in urls:
            if not url.isFileURL():
                return None
            path = url.path()
            if not path:
                return None
            # Reject promised, virtual, linked and folder entries as one drop. The transfer
            # scanner repeats this check immediately before it starts the offer.
            mode = os.lstat(str(path)).st_mode
            if not stat.S_ISREG(mode):
                return None
            paths.append(str(path))
    except (OSError, TypeError, ValueError):
        return None
    return paths or None


class _ZoneView(AppKit.NSView):
    def draggingEntered_(self, info):
        return self.adapter.drag_enter(info)

    def draggingUpdated_(self, info):
        return self.adapter.drag_update(info)

    def draggingExited_(self, _info):
        self.adapter.drag_leave()

    def prepareForDragOperation_(self, info):
        return self.adapter.prepare_drop(info)

    def performDragOperation_(self, info):
        return self.adapter.perform_drop(info)

    def drawRect_(self, _rect):
        adapter = self.adapter
        bounds = self.bounds()
        if not adapter.active:
            AppKit.NSColor.clearColor().setFill()
            AppKit.NSBezierPath.fillRect_(bounds)
            return
        fill = "panel" if adapter.active else "ground"
        border = "signal" if adapter.candidate else "fault"
        adapter._paint(self, bounds, fill, border, 1.5 if adapter.candidate else 1.0)
        label = adapter.label
        paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
        paragraph.setAlignment_(AppKit.NSTextAlignmentCenter)
        paragraph.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        text = Foundation.NSAttributedString.alloc().initWithString_attributes_(
            label, native_dictionary({AppKit.NSForegroundColorAttributeName: adapter._colour("ink" if adapter.active else "ink_2"),
                    AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(13, AppKit.NSFontWeightMedium),
                    AppKit.NSParagraphStyleAttributeName: paragraph}))
        text.drawInRect_(AppKit.NSInsetRect(bounds, 8, 5))
        self.setAccessibilityLabel_(tr(label))
        self.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)


class _ReceiptView(AppKit.NSView):
    def drawRect_(self, _rect):
        import theme
        bounds = self.bounds()
        theme.colour("panel").setFill()
        AppKit.NSBezierPath.fillRect_(bounds)
        theme.colour("edge").setStroke()
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, 5, 5)
        path.setLineWidth_(1)
        path.stroke()
        paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
        paragraph.setAlignment_(AppKit.NSTextAlignmentCenter)
        paragraph.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        text = Foundation.NSAttributedString.alloc().initWithString_attributes_(
            self.label, native_dictionary({AppKit.NSForegroundColorAttributeName: theme.colour("ink"),
                         AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_(13),
                         AppKit.NSParagraphStyleAttributeName: paragraph}))
        text.drawInRect_(AppKit.NSInsetRect(bounds, 12, 5))
        self.setAccessibilityLabel_(tr(self.label))
        self.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)


class _ChooserPanel(AppKit.NSPanel):
    def cancelOperation_(self, _sender):
        if getattr(self, "adapter", None) is not None:
            self.adapter.cancel_candidate()

    def keyDown_(self, event):
        adapter = getattr(self, "adapter", None)
        if adapter is None:
            return objc.super(_ChooserPanel, self).keyDown_(event)
        characters = event.charactersIgnoringModifiers() or ""
        flags = event.modifierFlags()
        if characters == "\x1b" or flags & AppKit.NSEventModifierFlagCommand and characters.lower() == "w":
            adapter.cancel_candidate()
            return
        if event.keyCode() in (125, 126):
            adapter.move_selection(1 if event.keyCode() == 125 else -1)
            return
        if event.keyCode() in (36, 76, 49):
            if adapter.selected_peer is None:
                adapter.move_selection(1)
            else:
                adapter.send_selected()
            return
        return objc.super(_ChooserPanel, self).keyDown_(event)


class _ChooserTarget(Foundation.NSObject):
    def initWithAdapter_peer_(self, adapter, peer):
        self = objc.super(_ChooserTarget, self).init()
        if self is not None:
            self.adapter, self.peer = adapter, peer
        return self

    def cancel_(self, _sender):
        self.adapter.cancel_candidate()

    def select_(self, _sender):
        self.adapter.select_peer(self.peer)

    def sendSelected_(self, _sender):
        self.adapter.send_selected()


class PhoneZoneTarget(Foundation.NSObject):
    @objc.python_method
    def configure(self, controller, file_drag, settings_store):
        self.controller = controller
        self.file_drag = file_drag
        self.settings_store = settings_store
        self.panel = None
        self.view = None
        self.chooser = None
        self.receipt_panel = None
        self.receipt_transfer_id = None
        self.receipt_state = None
        self.receipt_updated = 0.0
        self.receipt_progress = None
        self.last_native_frame = None
        self.targets = []
        self.chooser_rows = []
        self.candidate = False
        self.active = False
        self.label = core_alpha.titled(tr(N_("Phone zone")))
        self.paths = []
        self.sequence = None
        self._refused = False
        self.selected_peer = None
        self._chooser_send = None
        self.policy = phone_zone.Controller(
            self._offer, self.peers, allowed=self.allowed, capacity=self.capacity, clock=controller.clock)
        return self

    @property
    def owns_drag(self):
        return self.candidate

    @objc.python_method
    def busy(self):
        """Whether the tick still has work: a drag over the strip, a chooser or a receipt on screen."""
        return bool(self.candidate or self.chooser is not None or self.receipt_panel is not None
                    or self.policy.state in ("candidate", "choose"))

    @objc.python_method
    def _offer(self, peer, paths):
        if not mobile_onboarding.unlocked(self.settings_store.current()):
            raise ValueError(tr(N_("Pair a phone once to enable this. Open Mobile.")))
        return self.controller.file_transfers.offer(peer, paths, regular_files_only=True)

    @objc.python_method
    def peers(self):
        rows = []
        settings = self.settings_store.current()
        peers = settings.get("peers", [])
        hide = settings.get("hide_addresses", False)
        names = peerlist.labels(peers, hide=True) if hide else {}
        responder = self.controller.responder
        incoming = responder.links() if responder is not None else set()
        for peer in peers:
            if not peer.get("in_use", True) or not peer.get("id"):
                continue
            ident = protocol.read_id(peer["id"])
            if ident is None:
                continue
            outbound = self.controller._peers_up.get(protocol.id_text(ident))
            connected = bool((outbound is not None and outbound.live()) or ident in incoming)
            caps = self.controller.file_channel_caps(ident)
            rows.append(dict(peer, id=ident, connected=connected, name=names.get(peer.get("token"), peer.get("name")),
                             caps=sorted(caps)))
        return rows

    @objc.python_method
    def allowed(self, *, explain=False):
        if not mobile_onboarding.unlocked(self.settings_store.current()):
            return tr("Pair a phone once to enable this. Open Mobile.") if explain else False
        controller = self.controller
        drag = self.file_drag
        if not self._config().get("enabled"):
            return tr(N_("Files cannot be sent while input is in use. Drop the files again.")) if explain else False
        reason = None
        if controller.redirecting or controller.owner.away:
            name = getattr(controller, "on_label", None)
            if not name:
                on = getattr(controller.owner, "on", None)
                peers = self.settings_store.current().get("peers", ())
                name = next((str(p["name"]) for p in peers if p.get("id") == on and p.get("name")), None)
            reason = (tr("Files cannot be sent while you are controlling {name}.").format(name=name)
                      if name else tr("Files cannot be sent while you are controlling another computer."))
        elif controller.receiving:
            name = getattr(controller, "driver_label", None)
            if not name:
                driver = getattr(controller, "driver", None)
                peers = self.settings_store.current().get("peers", ())
                name = next((str(p["name"]) for p in peers if p.get("id") == driver and p.get("name")), None)
            reason = (tr("Files cannot be sent while {name} is controlling this screen.").format(name=name)
                      if name else tr("Files cannot be sent while another computer is controlling this screen."))
        elif controller.full_screen_app is not None:
            reason = tr("Files cannot be sent while a full-screen app is in front.")
        elif controller.crossing_paused:
            reason = tr("Files cannot be sent while crossing is paused.")
        elif controller.home_hold.blocks(controller.clock()):
            reason = tr("Files cannot be sent while a crossing is in progress.")
        elif drag is not None and drag.handing_off:
            reason = tr("Files cannot be sent while a file drag is in progress.")
        if reason is not None:
            return link_state.shown(controller, reason) if explain else False
        return None if explain else True

    @objc.python_method
    def capacity(self):
        return sum(item.get("state") not in TERMINAL
                   for item in self.controller.file_transfers.snapshot()) < MAX_ACTIVE

    @objc.python_method
    def _config(self):
        return phone_zone.normalise(self.settings_store.current().get("phone_zone"))

    @objc.python_method
    def refresh_privacy(self):
        self._update_receipt(force=True)
        if self.chooser is not None:
            self.tick()

    @objc.python_method
    def tick(self, _now=None):
        self._update_receipt()
        config = self._config()
        blocked = not config.get("enabled") or not self.allowed()
        if blocked or not (AppKit.NSEvent.pressedMouseButtons() & 1):
            if self.candidate:
                self.policy.leave()
            self._hide_target()
            if blocked:
                self.policy.cancel_candidate()
                self._close_chooser()
            decision = self.policy.tick(_now)
            if decision.get("state") in ("idle", "refused"):
                self._close_chooser()
            elif decision.get("state") == "choose":
                self._refresh_chooser(decision.get("peers", []))
            return
        screens = displays()
        frame = phone_zone.geometry(config, screens)
        mouse = AppKit.NSEvent.mouseLocation()
        mouse_y = -mouse.y
        x, y, width, height = frame
        margin = 48
        if not (x - margin <= mouse.x <= x + width + margin and y - margin <= mouse_y <= y + height + margin):
            if self.candidate:
                self.policy.leave()
            self._hide_target()
            self.policy.leave()
            return
        self._show_target(frame)
        decision = self.policy.tick(_now)
        if decision.get("state") == "choose":
            self._refresh_chooser(decision.get("peers", []))

    @objc.python_method
    def _show_target(self, frame):
        native_frame = (frame[0], -frame[1] - frame[3], frame[2], frame[3])
        self.last_native_frame = native_frame
        if self.panel is None:
            self.panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                AppKit.NSMakeRect(*native_frame),
                AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
                AppKit.NSBackingStoreBuffered, False)
            self.panel.setOpaque_(False)
            self.panel.setHasShadow_(False)
            self.panel.setBackgroundColor_(AppKit.NSColor.clearColor())
            self.panel.setLevel_(AppKit.NSStatusWindowLevel)
            self.panel.setHidesOnDeactivate_(False)
            self.panel.setReleasedWhenClosed_(False)
            self.panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces |
                                              AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
            self.view = _ZoneView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, frame[2], frame[3]))
            self.view.adapter = self
            self.view.registerForDraggedTypes_([AppKit.NSPasteboardTypeFileURL])
            self.panel.setContentView_(self.view)
        self.panel.setIgnoresMouseEvents_(False)
        self.panel.setFrame_display_(AppKit.NSMakeRect(*native_frame), False)
        if not self.active:
            self.panel.setAlphaValue_(0.01)
        self.panel.orderFrontRegardless()
        self.view.setNeedsDisplay_(True)

    @objc.python_method
    def _hide_target(self):
        if self.panel is not None:
            self.panel.orderOut_(None)
        self.active = False
        self.candidate = False
        self.paths = []
        self.sequence = None

    @objc.python_method
    def drag_enter(self, info):
        if not self.allowed():
            self._hide_target()
            return AppKit.NSDragOperationNone
        self.file_drag.paths = []
        if not info.draggingSourceOperationMask() & AppKit.NSDragOperationCopy:
            self.active = True
            self._refused = True
            self.label = core_alpha.titled(tr(N_("Drop a copy of the files here.")))
            self.panel.setAlphaValue_(1)
            self.view.setNeedsDisplay_(True)
            return AppKit.NSDragOperationNone
        paths = _local_file_paths(info)
        if paths is None:
            self.active = True
            self._refused = True
            self.label = core_alpha.titled(tr(N_("Send files, or zip folders first")))
            self.panel.setAlphaValue_(1)
            self.view.setNeedsDisplay_(True)
            return AppKit.NSDragOperationNone
        decision = self.policy.enter(paths)
        if decision.get("state") != "candidate":
            self.active = True
            self._refused = True
            self.label = core_alpha.titled(tr(decision.get("text", N_("Files cannot be sent to a phone"))))
            self.panel.setAlphaValue_(1)
            self.view.setNeedsDisplay_(True)
            return AppKit.NSDragOperationNone
        self.active = True
        self._refused = False
        self.sequence = info.draggingSequenceNumber()
        self.paths = paths
        self.candidate = True
        self.panel.setAlphaValue_(1)
        self.label = core_alpha.titled(tr(decision.get("text", N_("Send to phone…"))))
        self.view.setAccessibilityLabel_(tr(self.label))
        self.view.setNeedsDisplay_(True)
        return AppKit.NSDragOperationCopy

    @objc.python_method
    def drag_update(self, info):
        if not self.allowed() or not self.candidate or info.draggingSequenceNumber() != self.sequence:
            self.drag_leave()
            return AppKit.NSDragOperationNone
        return AppKit.NSDragOperationCopy

    @objc.python_method
    def drag_leave(self):
        self.policy.leave()
        self._hide_target()

    @objc.python_method
    def prepare_drop(self, info):
        return bool(self.allowed() and self.candidate and info.draggingSequenceNumber() == self.sequence
                    and info.draggingSourceOperationMask() & AppKit.NSDragOperationCopy
                    and _local_file_paths(info))

    @objc.python_method
    def perform_drop(self, info):
        paths = _local_file_paths(info)
        valid = self.prepare_drop(info) and paths is not None and paths == self.paths
        self.paths = []
        self.candidate = False
        self.sequence = None
        if not valid:
            self.policy.leave()
            self._hide_target()
            return False
        decision = self.policy.drop(paths)
        self._apply_decision(decision)
        self._hide_target()
        return True

    @objc.python_method
    def _apply_decision(self, decision):
        state = decision.get("state")
        if state == "choose":
            self._show_chooser(decision.get("peers", []))
        elif state in ("refused", "sent"):
            self._show_receipt(decision.get("text", ""), decision.get("transfer_id"))

    @objc.python_method
    def choose(self, peer):
        if not self.allowed():
            self.policy.cancel_candidate()
            self._close_chooser()
            return
        self._apply_decision(self.policy.choose(peer))
        self._close_chooser()

    @objc.python_method
    def select_peer(self, peer, *, reveal=True):
        self.selected_peer = peer
        for target in self.targets:
            button = getattr(target, "button", None)
            if button is not None and target.peer is not None:
                button.setState_(AppKit.NSControlStateValueOn if target.peer == peer
                                  else AppKit.NSControlStateValueOff)
                if reveal and target.peer == peer:
                    button.scrollRectToVisible_(button.bounds())
        if self._chooser_send is not None:
            eligible = next((item for item in phone_zone.eligible_phones(self.peers())
                             if item.get("id") == peer and item.get("eligible")), None)
            self._chooser_send.setEnabled_(eligible is not None)

    @objc.python_method
    def move_selection(self, direction):
        eligible = [item for item in phone_zone.eligible_phones(self.peers()) if item.get("eligible")]
        if not eligible:
            return
        ids = [item["id"] for item in eligible]
        try:
            index = ids.index(self.selected_peer)
        except ValueError:
            index = -1 if direction > 0 else 0
        self.select_peer(ids[(index + direction) % len(ids)])

    @objc.python_method
    def send_selected(self):
        if self.selected_peer is not None:
            self.choose(self.selected_peer)

    @objc.python_method
    def cancel_candidate(self):
        self.policy.cancel_candidate()
        self._close_chooser()

    @objc.python_method
    def _show_chooser(self, peers):
        self._close_chooser()
        origin = self.panel.frame().origin if self.panel is not None else AppKit.NSEvent.mouseLocation()
        screen = next((screen for screen in AppKit.NSScreen.screens()
                       if AppKit.NSPointInRect(origin, screen.frame())), AppKit.NSScreen.screens()[0])
        visible = screen.visibleFrame()
        style = AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
        room_rect = _ChooserPanel.contentRectForFrameRect_styleMask_(visible, style)
        geometry = _chooser_content_geometry(
            (origin.x, origin.y),
            (visible.origin.x, visible.origin.y, visible.size.width, visible.size.height),
            (room_rect.origin.x, room_rect.origin.y, room_rect.size.width, room_rect.size.height),
            len(peers))
        _, _, width, height = geometry
        panel = _ChooserPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(*geometry),
            style,
            AppKit.NSBackingStoreBuffered, False)
        panel.setTitle_(core_alpha.titled(tr(N_("Send to phone"))))
        panel.adapter = self
        content = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, width, height))
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(AppKit.NSMakeRect(14, 52, width - 28, height - 70))
        scroll.setHasVerticalScroller_(True)
        scroll.setAutohidesScrollers_(True)
        rows_view = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, width - 42, len(peers) * 48))
        self.targets = []
        self.chooser_rows = []
        self.selected_peer = None
        self._chooser_send = None
        for index, peer in enumerate(peers):
            title = self._chooser_title(peer, peers)
            button = AppKit.NSButton.alloc().initWithFrame_(AppKit.NSMakeRect(0, len(peers) * 48 - (index + 1) * 48, width - 44, 44))
            button.setTitle_(title)
            button.setAccessibilityLabel_(title)
            button.setToolTip_(title)
            button.setAccessibilityRole_(AppKit.NSAccessibilityRadioButtonRole)
            button.cell().setLineBreakMode_(AppKit.NSLineBreakByTruncatingMiddle)
            button.setEnabled_(bool(peer.get("eligible")))
            target = _ChooserTarget.alloc().initWithAdapter_peer_(self, peer.get("id"))
            target.button = button
            button.setTarget_(target)
            button.setButtonType_(AppKit.NSButtonTypeRadio)
            button.setAction_("select:")
            rows_view.addSubview_(button)
            self.targets.append(target)
            self.chooser_rows.append((peer.get("id"), button))
        scroll.setDocumentView_(rows_view)
        content.addSubview_(scroll)
        cancel = AppKit.NSButton.alloc().initWithFrame_(AppKit.NSMakeRect(width - 176, 12, 76, 30))
        cancel.setTitle_(tr(N_("Cancel")))
        cancel_target = _ChooserTarget.alloc().initWithAdapter_peer_(self, None)
        cancel.setTarget_(cancel_target)
        cancel.setAction_("cancel:")
        send = AppKit.NSButton.alloc().initWithFrame_(AppKit.NSMakeRect(width - 92, 12, 78, 30))
        send.setTitle_(tr(N_("Send")))
        send.setEnabled_(False)
        send_target = _ChooserTarget.alloc().initWithAdapter_peer_(self, None)
        send.setTarget_(send_target)
        send.setAction_("sendSelected:")
        content.addSubview_(cancel)
        content.addSubview_(send)
        panel.setContentView_(content)
        panel.setDelegate_(self)
        panel.setAccessibilityLabel_(tr(N_("Send to phone")))
        panel.setAccessibilityRole_(AppKit.NSAccessibilityWindowRole)
        panel.setAccessibilitySubrole_(AppKit.NSAccessibilityDialogSubrole)
        if self.chooser_rows:
            first = self.chooser_rows[0][1]
            first.scrollRectToVisible_(first.bounds())
        panel.makeKeyAndOrderFront_(None)
        self.chooser, self.targets = panel, self.targets + [cancel_target, send_target]
        self._chooser_send = send

    @staticmethod
    def _chooser_title(peer, peers):
        status = peer.get("state", "Unavailable")
        platform = {"ios": tr(N_("iOS")), "android": tr(N_("Android"))}.get(
            peer.get("platform"), tr(N_("Phone")))
        title = tr(N_("{name} · {platform} · {status}")).format(
            name=peer.get("name") or tr(N_("Phone")), platform=platform, status=tr(N_(status)))
        return title

    @objc.python_method
    def _refresh_chooser(self, peers):
        current = {peer.get("id"): peer for peer in peers}
        for ident, button in self.chooser_rows:
            peer = current.get(ident)
            if peer is None:
                button.setEnabled_(False)
                continue
            title = self._chooser_title(peer, peers)
            button.setTitle_(title)
            button.setAccessibilityLabel_(title)
            button.setToolTip_(title)
            button.setEnabled_(bool(peer.get("eligible")))
        if self.selected_peer is not None:
            self.select_peer(self.selected_peer, reveal=False)

    @objc.python_method
    def _close_chooser(self):
        if self.chooser is not None:
            panel = self.chooser
            self.chooser.orderOut_(None)
            panel.setDelegate_(None)
            self.chooser = None
            self.targets = []
            self.chooser_rows = []
            self.selected_peer = None
            self._chooser_send = None

    @objc.python_method
    def _show_receipt(self, text, transfer_id=None):
        if not text or self.last_native_frame is None:
            return
        if self.receipt_panel is not None:
            self.receipt_panel.orderOut_(None)
        x, y, width, height = self.last_native_frame
        message = core_alpha.titled(tr(N_("{message} · See Transfers")).format(message=tr(text)))
        width = max(280, min(420, len(message) * 7.5))
        screen = next((screen for screen in AppKit.NSScreen.screens()
                       if AppKit.NSPointInRect(AppKit.NSMakePoint(x, y), screen.frame())), AppKit.NSScreen.screens()[0])
        visible = screen.visibleFrame()
        width = min(width, visible.size.width)
        x = min(max(x, visible.origin.x), visible.origin.x + visible.size.width - width)
        y = min(max(y - 60, visible.origin.y), visible.origin.y + visible.size.height - 48)
        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(x, y, width, 48),
            AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered, False)
        panel.setOpaque_(False)
        panel.setHasShadow_(False)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setIgnoresMouseEvents_(True)
        panel.setLevel_(AppKit.NSStatusWindowLevel)
        panel.setHidesOnDeactivate_(False)
        panel.setReleasedWhenClosed_(False)
        view = _ReceiptView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, panel.frame().size.width, 48))
        view.label = message
        panel.setContentView_(view)
        panel.orderFrontRegardless()
        self.receipt_panel = panel
        self.receipt_transfer_id = transfer_id
        self.receipt_state = "preparing" if transfer_id else "refused"
        self.receipt_updated = 0.0
        self.receipt_progress = None
        self._announce_receipt(message)
        AppHelper.callLater(2.0, self._dismiss_receipt, panel)

    @objc.python_method
    def _update_receipt(self, *, force=False):
        if self.receipt_panel is None or not self.receipt_transfer_id:
            return
        now = self.controller.clock()
        if not force and now - self.receipt_updated < .2:
            return
        self.receipt_updated = now
        item = next((row for row in self.controller.file_transfers.snapshot()
                     if row.get("id") == self.receipt_transfer_id), None)
        if item is None:
            return
        state = item.get("state")
        progress = (item.get("done", 0), item.get("total", 0)) if state == "transferring" else None
        announce = state != self.receipt_state
        if not force and not announce and progress == self.receipt_progress:
            return
        peer_id = item.get("peer")
        peer = next((row for row in self.peers() if getattr(row.get("id"), "hex", lambda: None)() == peer_id), None)
        name = peer.get("name") if peer else tr(N_("phone"))
        if state == "awaiting_accept":
            text = tr(N_("Waiting for {name}…")).format(name=name)
        elif state == "transferring":
            text = tr(N_("Sending to {name} · {done} of {total} bytes")).format(
                name=name, done=item.get("done", 0), total=item.get("total", 0))
        elif state == "paused":
            text = tr(N_("Connection lost — waiting to reconnect"))
        elif state in ("verifying", "publishing"):
            text = tr(N_("Finishing…"))
        elif state == "complete":
            text = tr(N_("Saved on {name}")).format(name=name)
        elif state in TERMINAL:
            text = link_state.shown(self.controller, item.get("error")) or tr(N_("Transfer ended"))
        else:
            self.receipt_state = state
            return
        self.receipt_state = state
        self.receipt_progress = progress
        message = core_alpha.titled(tr(N_("{message} · See Transfers")).format(message=text))
        view = self.receipt_panel.contentView()
        view.label = message
        view.setAccessibilityLabel_(message)
        view.setNeedsDisplay_(True)
        if announce:
            self._announce_receipt(message)

    @objc.python_method
    def _announce_receipt(self, message):
        if self.receipt_panel is None:
            return
        view = self.receipt_panel.contentView()
        view.setAccessibilityLabel_(message)
        AppKit.NSAccessibilityPostNotificationWithUserInfo(
            view, AppKit.NSAccessibilityAnnouncementRequestedNotification,
            {AppKit.NSAccessibilityAnnouncementKey: message,
             AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityMedium})

    @objc.python_method
    def _dismiss_receipt(self, panel):
        if self.receipt_panel is panel:
            panel.orderOut_(None)
            self.receipt_panel = None
            self.receipt_transfer_id = None
            self.receipt_state = None
            self.receipt_progress = None

    def windowWillClose_(self, notification):
        if self.chooser is notification.object():
            self.cancel_candidate()

    @staticmethod
    def _colour(name):
        import theme
        return theme.colour(name)

    @staticmethod
    def _paint(view, bounds, fill, stroke, line):
        import theme
        theme.colour(fill).setFill()
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, 5, 5).fill()
        theme.colour(stroke).setStroke()
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, 5, 5)
        path.setLineWidth_(line)
        path.stroke()

    @objc.python_method
    def close(self):
        self.policy.cancel_candidate()
        self._close_chooser()
        self._hide_target()
        if self.receipt_panel is not None:
            self.receipt_panel.orderOut_(None)
            self.receipt_panel = None
