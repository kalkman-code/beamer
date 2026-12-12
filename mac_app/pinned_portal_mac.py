"""Visible nonactivating AppKit portal for deliberate ordinary file offers."""
import AppKit
import Foundation
import objc

from core import pinned_portal
from core.fx_two_portals import BLUE, ORANGE
from core.i18n import tr
from macos_compat import native_dictionary
from phone_zone_mac import displays, _local_file_paths


def _colour(value, alpha=1.0):
    value = value.lstrip("#")
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(
        int(value[:2], 16) / 255, int(value[2:4], 16) / 255, int(value[4:6], 16) / 255, float(alpha))


def _tab_path(rect, edge, radius=6.0):
    x = float(rect.origin.x)
    y = float(rect.origin.y)
    w = float(rect.size.width)
    h = float(rect.size.height)
    r = max(0.0, min(float(radius), w / 2.0, h / 2.0))
    tl = r if edge in ("right", "bottom") else 0.0
    tr_r = r if edge in ("left", "bottom") else 0.0
    br = r if edge in ("left", "top") else 0.0
    bl = r if edge in ("right", "top") else 0.0

    path = AppKit.NSBezierPath.bezierPath()
    path.moveToPoint_(AppKit.NSMakePoint(x + bl, y))
    path.lineToPoint_(AppKit.NSMakePoint(x + w - br, y))
    if br > 0:
        path.appendBezierPathWithArcFromPoint_toPoint_radius_(
            AppKit.NSMakePoint(x + w, y), AppKit.NSMakePoint(x + w, y + br), br)
    path.lineToPoint_(AppKit.NSMakePoint(x + w, y + h - tr_r))
    if tr_r > 0:
        path.appendBezierPathWithArcFromPoint_toPoint_radius_(
            AppKit.NSMakePoint(x + w, y + h), AppKit.NSMakePoint(x + w - tr_r, y + h), tr_r)
    path.lineToPoint_(AppKit.NSMakePoint(x + tl, y + h))
    if tl > 0:
        path.appendBezierPathWithArcFromPoint_toPoint_radius_(
            AppKit.NSMakePoint(x, y + h), AppKit.NSMakePoint(x, y + h - tl), tl)
    path.lineToPoint_(AppKit.NSMakePoint(x, y + bl))
    if bl > 0:
        path.appendBezierPathWithArcFromPoint_toPoint_radius_(
            AppKit.NSMakePoint(x, y), AppKit.NSMakePoint(x + bl, y), bl)
    path.closePath()
    return path


class _PortalPanel(AppKit.NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


class _PortalView(AppKit.NSView):
    def updateTrackingAreas(self):
        objc.super(_PortalView, self).updateTrackingAreas()
        for area in list(self.trackingAreas() or ()):
            self.removeTrackingArea_(area)
        options = (
            AppKit.NSTrackingMouseEnteredAndExited
            | AppKit.NSTrackingMouseMoved
            | AppKit.NSTrackingActiveAlways
            | AppKit.NSTrackingInVisibleRect
        )
        area = AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), options, self, None)
        self.addTrackingArea_(area)

    def mouseEntered_(self, _event):
        self.adapter.set_hovered(True)

    def mouseExited_(self, _event):
        self.adapter.set_hovered(False)

    def draggingEntered_(self, info):
        return self.adapter.drag_enter(info)

    def draggingUpdated_(self, info):
        return self.adapter.drag_update(info)

    def draggingExited_(self, _info):
        self.adapter.clear_candidate()
        self.adapter.refresh()

    def prepareForDragOperation_(self, info):
        return self.adapter.prepare_drop(info)

    def performDragOperation_(self, info):
        return self.adapter.perform_drop(info)

    def drawRect_(self, _rect):
        bounds = self.bounds()
        width = float(bounds.size.width)
        height = float(bounds.size.height)
        adapter = self.adapter
        edge = getattr(adapter, "edge", "right")
        state = getattr(adapter, "state_name", "ready")
        arrival = bool(adapter.arrival or state == "arrival")
        unavailable = not arrival and state in ("unavailable", "refused")
        active = bool(adapter.candidate or getattr(adapter, "hovered", False))

        spine = float(pinned_portal.SPINE_WIDTH)
        well_w = float(getattr(adapter, "well_width", pinned_portal.ACTION_WELL_WIDTH))
        spine_left = spine if edge == "left" else 0.0
        spine_right = spine if edge == "right" else 0.0
        spine_top = spine if edge == "top" else 0.0
        spine_bottom = spine if edge == "bottom" else 0.0

        AppKit.NSGraphicsContext.currentContext().saveGraphicsState()
        clip_path = _tab_path(bounds, edge, pinned_portal.CORNER_RADIUS)
        clip_path.addClip()

        bg_hex = "#20140a" if arrival else ("#181c1e" if active else "#141614")
        _colour(bg_hex).setFill()
        AppKit.NSBezierPath.fillRect_(bounds)

        well_x = max(spine_left, width - spine_right - well_w)
        well_rect = AppKit.NSMakeRect(well_x, spine_bottom, well_w, max(0.0, height - spine_top - spine_bottom))
        _colour("#1a1c18").setFill()
        AppKit.NSBezierPath.fillRect_(well_rect)
        _colour("#2a2b26").setFill()
        AppKit.NSBezierPath.fillRect_(
            AppKit.NSMakeRect(well_x, spine_bottom, 1.0, max(0.0, height - spine_top - spine_bottom)))

        if arrival:
            spine_fill, spine_seam = ORANGE, "#ffb34c"
        elif unavailable:
            spine_fill, spine_seam = "#f2b544", "#f2b544"
        elif active:
            spine_fill, spine_seam = "#5fd4f4", "#5fd4f4"
        else:
            spine_fill, spine_seam = BLUE, "#5fd4f4"

        _colour(spine_fill).setFill()
        if edge == "left":
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(0.0, 0.0, spine, height))
            _colour(spine_seam).setFill()
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(spine - 1.0, 0.0, 1.0, height))
        elif edge == "top":
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(0.0, height - spine, width, spine))
            _colour(spine_seam).setFill()
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(0.0, height - spine, width, 1.0))
        elif edge == "bottom":
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(0.0, 0.0, width, spine))
            _colour(spine_seam).setFill()
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(0.0, spine - 1.0, width, 1.0))
        else:
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(width - spine, 0.0, spine, height))
            _colour(spine_seam).setFill()
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(width - spine, 0.0, 1.0, height))

        AppKit.NSGraphicsContext.currentContext().restoreGraphicsState()

        if arrival:
            border_hex = "#ffb34c"
        elif unavailable:
            border_hex = "#f2b544"
        elif active:
            border_hex = "#5fd4f4"
        else:
            border_hex = "#6e6f66"
        border_path = _tab_path(AppKit.NSInsetRect(bounds, 0.5, 0.5), edge, max(0.0, pinned_portal.CORNER_RADIUS - 0.5))
        _colour(border_hex).setStroke()
        border_path.setLineWidth_(1.0)
        border_path.stroke()

        cap_w = max(34.0, well_w - 12.0)
        cap_h = 24.0
        cap_rect = AppKit.NSMakeRect(
            well_x + (well_w - cap_w) / 2.0,
            spine_bottom + (max(0.0, height - spine_top - spine_bottom) - cap_h) / 2.0,
            cap_w,
            cap_h,
        )
        cap_path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(cap_rect, 4.0, 4.0)
        _colour("#272924" if active else "#1f201c").setFill()
        cap_path.fill()
        _colour("#efeee6" if active else "#6e6f66").setStroke()
        cap_path.setLineWidth_(1.0)
        cap_path.stroke()

        body_x = spine_left + 10.0
        body_w = max(0.0, well_x - body_x - 8.0)
        inner_h = max(0.0, height - spine_top - spine_bottom)
        center_y = spine_bottom + inner_h / 2.0

        led_y = center_y + 7.5
        if unavailable:
            ring_rect = AppKit.NSMakeRect(body_x + 0.5, led_y - 3.5, 7.0, 7.0)
            ring = AppKit.NSBezierPath.bezierPathWithOvalInRect_(ring_rect)
            _colour("#f2b544").setStroke()
            ring.setLineWidth_(1.5)
            ring.stroke()
            status_colour = _colour("#f2b544")
        else:
            dot_colour = _colour("#ffb34c" if arrival else "#5fd4f4")
            dot_rect = AppKit.NSMakeRect(body_x, led_y - 3.0, 6.0, 6.0)
            dot = AppKit.NSBezierPath.bezierPathWithOvalInRect_(dot_rect)
            dot_colour.setFill()
            dot.fill()
            status_colour = dot_colour

        status_style = AppKit.NSMutableParagraphStyle.alloc().init()
        status_style.setAlignment_(AppKit.NSTextAlignmentLeft)
        status_style.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        status_text = Foundation.NSAttributedString.alloc().initWithString_attributes_(
            str(getattr(adapter, "status_text", "") or ""),
            native_dictionary({
                AppKit.NSForegroundColorAttributeName: status_colour,
                AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(11.5, AppKit.NSFontWeightMedium),
                AppKit.NSParagraphStyleAttributeName: status_style,
            }),
        )
        status_text.drawInRect_(AppKit.NSMakeRect(body_x + 11.0, center_y + 1.0, max(0.0, body_w - 11.0), 16.0))

        peer_name = str(getattr(adapter, "peer_name", "") or adapter.label or "")
        name_colour = _colour("#b9bab0" if unavailable else "#efeee6")
        name_style = AppKit.NSMutableParagraphStyle.alloc().init()
        name_style.setAlignment_(AppKit.NSTextAlignmentLeft)
        name_style.setLineBreakMode_(AppKit.NSLineBreakByClipping)
        chosen_font = AppKit.NSFont.systemFontOfSize_weight_(12.5, AppKit.NSFontWeightSemibold)
        for pt in (12.5, 11.5, 10.5, 9.5, 9.0):
            candidate_font = AppKit.NSFont.systemFontOfSize_weight_(pt, AppKit.NSFontWeightSemibold)
            measured = Foundation.NSAttributedString.alloc().initWithString_attributes_(
                peer_name, native_dictionary({AppKit.NSFontAttributeName: candidate_font}))
            if measured.size().width <= max(1.0, body_w):
                chosen_font = candidate_font
                break
            chosen_font = candidate_font
        name_text = Foundation.NSAttributedString.alloc().initWithString_attributes_(
            peer_name,
            native_dictionary({
                AppKit.NSForegroundColorAttributeName: name_colour,
                AppKit.NSFontAttributeName: chosen_font,
                AppKit.NSParagraphStyleAttributeName: name_style,
            }),
        )
        name_text.drawInRect_(AppKit.NSMakeRect(body_x, max(spine_bottom + 2.0, center_y - 16.0), body_w, 17.0))


class PinnedPortalTarget(Foundation.NSObject):
    @objc.python_method
    def configure(self, policy, config, hide):
        self.policy, self._config, self._hide = policy, config, hide
        self.panel = self.view = self.hide_button = self.timer = self.proximity_timer = None
        self.sequence = None
        self.candidate = self.arrival = self.hovered = False
        self.label = ""
        self.status_text = ""
        self.peer_name = ""
        self.state_name = "hidden"
        self.edge = "right"
        self.well_width = pinned_portal.ACTION_WELL_WIDTH
        self.current_rect = None
        self._pointer_point = None
        self._baseline_mouse = None
        self.current_opacity = pinned_portal.DEFAULT_IDLE_OPACITY / 100.0
        self._last_config = None
        self.unavailable_reason = ""
        return self

    @objc.python_method
    def screens(self):
        return displays()

    @objc.python_method
    def clear_candidate(self):
        self.candidate = False
        self.sequence = None
        self.policy.invalidate()
        self._apply_opacity()

    @objc.python_method
    def set_hovered(self, hovered):
        self.hovered = bool(hovered)
        if not self.hovered:
            self._pointer_point = None
        self._apply_opacity()
        if self.view is not None:
            self.view.setNeedsDisplay_(True)

    @objc.python_method
    def _active_visual(self):
        return bool(self.candidate or self.arrival or self.hovered or self.timer is not None)

    @objc.python_method
    def _apply_opacity(self):
        config = self.policy.config()
        self.current_opacity = pinned_portal.proximity_opacity(
            config, self.current_rect, self._pointer_point, active=self._active_visual())
        if self.panel is not None:
            self.panel.setAlphaValue_(self.current_opacity)
        return self.current_opacity

    @objc.python_method
    def update_proximity(self, pointer=None):
        self._pointer_point = pointer
        return self._apply_opacity()

    @objc.python_method
    def paint(self, decision):
        status = self.policy.status()
        name = decision.get("name") or status.get("name", "")
        state = decision.get("state", "ready")
        self.state_name = state
        self.peer_name = name
        if state in ("ready", "candidate"):
            self.status_text = tr("Drop files to")
        else:
            self.status_text = decision.get("text", name)
        self.label = name if state == "ready" else decision.get("text", name)
        self._apply_opacity()
        if self.view is not None:
            self.view.setAccessibilityLabel_(tr("Pinned portal to {name}").format(name=name))
            self.view.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
            self.view.setToolTip_(decision.get("text", ""))
            self.view.setNeedsDisplay_(True)

    @objc.python_method
    def refresh(self):
        config = self.policy.config()
        if self._last_config != config:
            self.clear_candidate()
            self._last_config = config
            self.arrival = False
            self._stop_timer()
        status = self.policy.status()
        if status["state"] == "hidden" and not (self.arrival and config["receive_enabled"]):
            self.clear_candidate()
            self._stop_proximity_timer()
            if self.panel is not None:
                self.panel.orderOut_(None)
            return
        if status["state"] != "ready":
            self.clear_candidate()
        name = status.get("name", "")
        try:
            x, y, width, height = pinned_portal.geometry(config, self.screens(), name=name)
        except (ValueError, TypeError, KeyError):
            self.clear_candidate()
            self._stop_proximity_timer()
            if self.panel is not None:
                self.panel.orderOut_(None)
            return
        self.current_rect = (x, y, width, height)
        self.edge = pinned_portal.edge_of(config["position"])
        rect = AppKit.NSMakeRect(x, -y - height, width, height)
        if self.panel is None:
            self.panel = _PortalPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                rect, AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
                AppKit.NSBackingStoreBuffered, False)
            self.panel.setOpaque_(False)
            self.panel.setHasShadow_(False)
            self.panel.setBackgroundColor_(AppKit.NSColor.clearColor())
            self.panel.setLevel_(AppKit.NSStatusWindowLevel)
            self.panel.setHidesOnDeactivate_(False)
            self.panel.setReleasedWhenClosed_(False)
            self.panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces |
                                              AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
            self.view = _PortalView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, width, height))
            self.view.adapter = self
            self.view.registerForDraggedTypes_([AppKit.NSPasteboardTypeFileURL])
            self.panel.setContentView_(self.view)
            self.hide_button = AppKit.NSButton.alloc().initWithFrame_(AppKit.NSMakeRect(width - 48, 0, 44, 44))
            self.hide_button.setTitle_(tr("Hide"))
            self.hide_button.setFont_(AppKit.NSFont.systemFontOfSize_weight_(11, AppKit.NSFontWeightMedium))
            self.hide_button.setBordered_(False)
            self.hide_button.setContentTintColor_(_colour("#efeee6"))
            self.hide_button.setAccessibilityLabel_(tr("Hide pinned portal"))
            self.hide_button.setTarget_(self)
            self.hide_button.setAction_("hidePortal:")
            self.view.addSubview_(self.hide_button)
        self.panel.setFrame_display_(rect, False)
        self.view.setFrame_(AppKit.NSMakeRect(0, 0, width, height))
        title_attr = Foundation.NSAttributedString.alloc().initWithString_attributes_(
            tr("Hide"), native_dictionary({AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(11, AppKit.NSFontWeightMedium)}))
        self.well_width = max(float(pinned_portal.ACTION_WELL_WIDTH), float(title_attr.size().width) + 20.0)
        spine_right = float(pinned_portal.SPINE_WIDTH) if self.edge == "right" else 0.0
        well_x = max(0.0, width - spine_right - self.well_width)
        btn_w = max(44.0, self.well_width - 4.0)
        self.hide_button.setFrame_(
            AppKit.NSMakeRect(well_x + (self.well_width - btn_w) / 2.0, (height - 44.0) / 2.0, btn_w, 44.0))
        if self.timer is None:
            self.paint(status)
        else:
            self._apply_opacity()
        self.panel.orderFrontRegardless()
        self._start_proximity_timer()

    def hidePortal_(self, _sender):
        self.hide()

    @objc.python_method
    def hide(self):
        self.clear_candidate()
        self.arrival = False
        self.hovered = False
        self._pointer_point = None
        self._stop_timer()
        self._stop_proximity_timer()
        if self.panel is not None:
            self.panel.orderOut_(None)
        self._hide()

    @objc.python_method
    def drag_enter(self, info):
        copy = bool(info.draggingSourceOperationMask() & AppKit.NSDragOperationCopy)
        types = info.draggingPasteboard().types() or ()
        local_type = AppKit.NSPasteboardTypeFileURL in types
        unsupported = any("promise" in str(value).lower() or "virtual" in str(value).lower() for value in types)
        decision = self.policy.enter(copy=copy) if local_type and not unsupported else self.policy.leave()
        if not copy or not local_type or unsupported or decision["state"] != "candidate":
            self.clear_candidate()
            return AppKit.NSDragOperationNone
        self.candidate = True
        self.sequence = info.draggingSequenceNumber()
        self.paint(decision)
        return AppKit.NSDragOperationCopy

    @objc.python_method
    def drag_update(self, info):
        if not self.prepare_drop(info):
            self.clear_candidate()
            return AppKit.NSDragOperationNone
        return AppKit.NSDragOperationCopy

    @objc.python_method
    def prepare_drop(self, info):
        return bool(self.candidate and self.sequence == info.draggingSequenceNumber()
                    and info.draggingSourceOperationMask() & AppKit.NSDragOperationCopy
                    and self.policy.status()["state"] == "ready")

    @objc.python_method
    def perform_drop(self, info):
        valid = self.prepare_drop(info)
        self.sequence = None
        self.candidate = False
        if not valid:
            self.policy.invalidate()
            self._apply_opacity()
            return False
        result = self.policy.drop(_local_file_paths(info) or (), copy=True)
        self._receipt_timer()
        self.paint(result)
        return result["state"] == "sent"

    @objc.python_method
    def received(self, snapshots):
        result = self.policy.received(snapshots)
        if result:
            self.refresh()
            self.arrival = True
            self.refresh()
            self._receipt_timer()
            self.paint(result)
        return result

    @objc.python_method
    def _start_proximity_timer(self):
        if self.proximity_timer is not None:
            return
        try:
            mouse = AppKit.NSEvent.mouseLocation()
            self._baseline_mouse = (round(float(mouse.x), 1), round(float(-mouse.y), 1))
        except Exception:
            self._baseline_mouse = None
        self.proximity_timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.06, self, "proximityTick:", None, True)

    @objc.python_method
    def _stop_proximity_timer(self):
        if self.proximity_timer is not None:
            self.proximity_timer.invalidate()
            self.proximity_timer = None
        self._baseline_mouse = None

    def proximityTick_(self, _timer):
        if self.panel is None or not self.panel.isVisible():
            return
        try:
            mouse = AppKit.NSEvent.mouseLocation()
            point = (round(float(mouse.x), 1), round(float(-mouse.y), 1))
        except Exception:
            return
        if self._baseline_mouse is not None and point == self._baseline_mouse and self._pointer_point is None:
            return
        self._baseline_mouse = None
        self.update_proximity(point)

    @objc.python_method
    def _stop_timer(self):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None

    @objc.python_method
    def _receipt_timer(self):
        self._stop_timer()
        self.timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            2.5, self, "receiptExpired:", None, False)

    def receiptExpired_(self, _timer):
        self.timer = None
        self.arrival = False
        self.refresh()

    @objc.python_method
    def close(self):
        self.clear_candidate()
        self._stop_timer()
        self._stop_proximity_timer()
        if self.panel is not None:
            self.panel.orderOut_(None)
            self.panel.close()
            self.panel = self.view = self.hide_button = None
