"""The Crossing ledger: saved intent, with stable native controls for each paired desktop."""

import math

import AppKit
import objc
import Quartz

import highlight_style
import theme
import widgets
from core import alpha as core_alpha, peerlist, ways
from core.i18n import N_, tr, trc

CHIP_HEIGHT = 26
CHIP_GAP = 6
CORNER_SIZE = 28
CORNER_GAP = 4
CORNERS_COLUMN = 70
# Wide enough for the "Notch" checkbox in the body face.
NOTCH_COLUMN = 64
KEYS_COLUMN = 128


class _ActionButton(AppKit.NSButton):
    def acceptsFirstResponder(self):
        return self.isEnabled()

    def resetCursorRects(self):
        self.addCursorRect_cursor_(self.bounds(), AppKit.NSCursor.pointingHandCursor()
                                  if self.isEnabled() else AppKit.NSCursor.arrowCursor())


class _ShortcutLink(widgets.JumpKeyRecorder):
    """The map shows the chord; Switching shortcuts owns its recorder."""
    title_suffix = ' ›'
    compact_empty_title = N_('Change jump shortcut')

    def _clicked(self):
        self.open_destination()

    def _title(self):
        return super()._title() if self.value else tr('Change jump shortcut')

    def set_value(self, value):
        super().set_value(value)
        title = tr('Change jump shortcut')
        self.view.setAccessibilityLabel_(f'{title} · {self._title()}' if value else title)


class _CellView(AppKit.NSView):
    def isFlipped(self):
        return True


def quiet_button(title, callback):
    target = widgets.callback_target(callback)
    view = _ActionButton.alloc().initWithFrame_(((0, 0), (40, 24)))
    view.setTitle_(title)
    view.setTarget_(target)
    view.setAction_("fire:")
    view.setAccessibilityElement_(True)
    view.setAccessibilityRole_(AppKit.NSAccessibilityButtonRole)
    view.setBordered_(False)
    view.setAlignment_(AppKit.NSTextAlignmentLeft)
    view.cell().setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
    view.cell().setUsesSingleLineMode_(True)
    view.cell().setWraps_(False)
    view.setAttributedTitle_(widgets.attributed(title, 12.5, 500, "ink_2"))
    view.setAccessibilityLabel_(title)
    view._ledger_target = target
    return view


def _stroke(path, name, alpha=1.0, width=1.5, dash=None):
    colour = theme.colour(name)
    (colour.colorWithAlphaComponent_(alpha) if alpha < 1 else colour).setStroke()
    path.setLineWidth_(width)
    path.setLineCapStyle_(AppKit.NSRoundLineCapStyle)
    path.setLineJoinStyle_(AppKit.NSRoundLineJoinStyle)
    if dash:
        path.setLineDash_count_phase_(dash, len(dash), 0)
    path.stroke()


def _icon(kind, name, x, y):
    """The 14 px drawn icons of the chips, on the 14 px grid of the render, at (x, y)."""
    def at(px, py):
        return (x + px, y + py)
    path = AppKit.NSBezierPath.bezierPath()
    if kind == "plus":
        path.moveToPoint_(at(7, 3)); path.lineToPoint_(at(7, 11))
        path.moveToPoint_(at(3, 7)); path.lineToPoint_(at(11, 7))
    elif kind == "wrap":
        path.moveToPoint_(at(10.5, 4.5)); path.lineToPoint_(at(5, 4.5))
        path.curveToPoint_controlPoint1_controlPoint2_(at(5, 9.5), at(1.67, 4.5), at(1.67, 9.5))
        path.lineToPoint_(at(11, 9.5))
        path.moveToPoint_(at(9, 7.5)); path.lineToPoint_(at(11, 9.5)); path.lineToPoint_(at(9, 11.5))
    else:
        path.moveToPoint_(at(2, 2.5)); path.lineToPoint_(at(2, 11.5))
        path.moveToPoint_(at(5, 7)); path.lineToPoint_(at(12, 7))
        path.moveToPoint_(at(9.5, 4.5)); path.lineToPoint_(at(12, 7)); path.lineToPoint_(at(9.5, 9.5))
    _stroke(path, name)


class _Control(widgets._LayoutPressable):
    """A drawn button of the ledger: the pointing hand, a hover and a pressed look, Space and Return,
    and the signal focus ring Pressable already draws. A control that is not `enabled` takes none."""

    hovered = False
    pressed = False

    def isFlipped(self):
        return True

    def resetCursorRects(self):
        self.addCursorRect_cursor_(self.bounds(), AppKit.NSCursor.pointingHandCursor()
                                  if self.enabled else AppKit.NSCursor.arrowCursor())

    def updateTrackingAreas(self):
        objc.super(_Control, self).updateTrackingAreas()
        for area in list(self.trackingAreas()):
            self.removeTrackingArea_(area)
        self.addTrackingArea_(AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveInKeyWindow
            | AppKit.NSTrackingInVisibleRect, self, None))

    def mouseEntered_(self, _event):
        self.hovered = True
        self.setNeedsDisplay_(True)

    def mouseExited_(self, _event):
        self.hovered = False
        self.pressed = False
        self.setNeedsDisplay_(True)

    def mouseDown_(self, event):
        objc.super(_Control, self).mouseDown_(event)
        self.pressed = True
        self.setNeedsDisplay_(True)

    def mouseUp_(self, event):
        self.pressed = False
        self.setNeedsDisplay_(True)
        objc.super(_Control, self).mouseUp_(event)

    @objc.python_method
    def refresh_cursor(self):
        if self.window() is not None:
            self.window().invalidateCursorRectsForView_(self)


class Chip(_Control):
    """One side of This Mac's screen as a chip: the side the machine touches (with its thirds bar), a
    side that wraps round to it, one kept while Edge is off, a free one to add, or one another
    machine holds."""

    kind = "free"
    label = ""
    bar = None
    segments = None

    @objc.python_method
    def setup(self, callback):
        self.callback = callback
        self.enabled = True
        self.segments = {}
        self.setAccessibilityRole_(AppKit.NSAccessibilityButtonRole)
        return self

    @objc.python_method
    def natural_width(self):
        label = widgets.attributed(self.label, 12).size().width
        return math.ceil(label) + 20 + (28 if self.bar is not None else 0)

    @objc.python_method
    def apply(self, kind, label, bar, enabled):
        if (kind, label, bar, enabled) != (self.kind, self.label, self.bar, self.enabled):
            self.kind, self.label, self.bar, self.enabled = kind, label, bar, enabled
            self.setNeedsDisplay_(True)
            self.refresh_cursor()

    @objc.python_method
    def bar_x(self):
        return self.bounds().size.width - 11 - 22

    @objc.python_method
    def place_segments(self):
        for index, button in enumerate(self.segments.values()):
            button.setFrame_(((self.bar_x() - 1 + index * 22 / 3, 0), (9, CHIP_HEIGHT)))

    def setFrameSize_(self, size):
        objc.super(Chip, self).setFrameSize_(size)
        if self.segments:
            self.place_segments()

    def drawRect_(self, _rect):
        bounds = self.bounds()
        width = bounds.size.width
        context = AppKit.NSGraphicsContext.currentContext()
        context.saveGraphicsState()
        held = self.kind == "held"
        if held:
            Quartz.CGContextSetAlpha(context.CGContext(), .45)
        hover = self.hovered and self.enabled and not held
        pressed = self.pressed and self.enabled and not held
        fill, border, alpha, dashed = None, "edge", 1.0, False
        text, icon = "ink_2", "ink_2"
        if self.kind in ("contact_on", "on"):
            fill, border, text, icon = [("signal_dim", 1)], "signal", "ink", "signal"
        elif self.kind == "contact_off":
            text, icon = "ink_3", "ink_3"
        elif self.kind == "kept":
            border, alpha, dashed, text = "signal", .45, True, "ink_3"
        elif self.kind == "free":
            dashed = True
        else:
            border, text, icon = "rule", "ink_3", "ink_3"
        state = "pressed" if pressed else "hover" if hover else (
            "selected" if self.kind in ("contact_on", "on") else None)
        hover_fill = [("well", 1)]
        pressed_fill = [("well", 1), ("signal", .35)]
        if state in ("hover", "pressed"):
            border, alpha, dashed, text = (("signal", 1.0, False, "ink") if state == "pressed"
                                           else ("ink_2", 1.0, False, "ink"))
        if not self.enabled:
            fill, border, alpha, dashed, text, icon = None, "rule", 1.0, False, "ink_3", "ink_3"
            state = None
        highlight_style.paint_box(bounds, fills=fill or (), state=state, hover=hover_fill,
                                  pressed=pressed_fill, selected=fill or (), border=border,
                                  border_alpha=alpha, dashed=dashed, radius=5, line_width=1)
        bar_room = 28 if self.bar is not None else 0
        title = widgets.attributed(self.label, 12, ink=text)
        height = title.size().height
        title.drawInRect_(((9, (CHIP_HEIGHT - height) / 2), (max(1, width - 19 - bar_room), height)))
        if self.bar is not None:
            active_ink = "ink" if state == "pressed" else "signal"
            for index, part in enumerate(ways.PARTS):
                on = part in self.bar
                path = AppKit.NSBezierPath.bezierPath()
                path.moveToPoint_((self.bar_x() + 1 + index * 7.3, 13))
                path.lineToPoint_((self.bar_x() + 6 + index * 7.3, 13))
                _stroke(path, "ink_3" if not self.enabled else active_ink if on else "edge", 1, 3 if on else 1.5)
        context.restoreGraphicsState()


class CornerButton(_Control):
    """One corner of This Mac's screen: an L bracket in a square, on or free to add, held by another
    machine, or not offered until the machine sits beside this one."""

    corner = ""
    kind = "free"

    @objc.python_method
    def setup(self, corner, callback):
        self.corner, self.callback, self.enabled = corner, callback, True
        self.setAccessibilityRole_(AppKit.NSAccessibilityButtonRole)
        return self

    @objc.python_method
    def apply(self, kind, enabled):
        if (kind, enabled) != (self.kind, self.enabled):
            self.kind, self.enabled = kind, enabled
            self.setNeedsDisplay_(True)
            self.refresh_cursor()

    def drawRect_(self, _rect):
        bounds = self.bounds()
        context = AppKit.NSGraphicsContext.currentContext()
        context.saveGraphicsState()
        if self.kind == "unavailable":
            Quartz.CGContextSetAlpha(context.CGContext(), .4)
        hover = self.hovered and self.enabled
        pressed = self.pressed and self.enabled
        fill, border, alpha, dashed, bracket, bracket_alpha = None, "edge", 1.0, True, "ink_2", 1.0
        if self.kind == "on":
            fill, border, dashed, bracket = [("signal", 1)], "signal", False, "ground"
        elif self.kind == "held":
            border, alpha, dashed, bracket, bracket_alpha = "signal", .35, False, "signal", .5
        state = "pressed" if pressed else "hover" if hover else "selected" if self.kind == "on" else None
        hover_fill = fill if self.kind == "on" else [("well", 1)]
        pressed_fill = [("well", 1), ("signal", .35)]
        if state in ("hover", "pressed"):
            border, alpha, dashed = (("signal", 1.0, False) if state == "pressed"
                                     else ("ink_2", 1.0, False))
        if state == "pressed" and self.kind == "on":
            bracket = "ink"
        if not self.enabled:
            fill, border, alpha, dashed, bracket, bracket_alpha = None, "rule", 1.0, False, "ink_3", 1.0
            state = None
        highlight_style.paint_box(bounds, fills=fill or (), state=state, hover=hover_fill,
                                  pressed=pressed_fill, selected=fill or (), border=border,
                                  border_alpha=alpha, dashed=dashed, radius=5, line_width=1)
        vertical, horizontal = self.corner.split("_")
        # The 7 pt bracket sits centred in the square, its corner towards the square's corner.
        inset_x, inset_y = (bounds.size.width - 7) / 2, (bounds.size.height - 7) / 2
        sx = inset_x if horizontal == "left" else bounds.size.width - inset_x
        sy = inset_y if vertical == "top" else bounds.size.height - inset_y
        dx, dy = (1 if horizontal == "left" else -1), (1 if vertical == "top" else -1)
        path = AppKit.NSBezierPath.bezierPath()
        path.moveToPoint_((sx, sy + dy * 7))
        path.lineToPoint_((sx, sy))
        path.lineToPoint_((sx + dx * 7, sy))
        _stroke(path, bracket, bracket_alpha, 1.8)
        context.restoreGraphicsState()


class Row(AppKit.NSView):
    def isFlipped(self):
        return True

    @objc.python_method
    def setup(self, ledger, peer):
        self.ledger, self.control, self.peer = ledger, ledger.control, peer
        self.setAutoresizesSubviews_(False)
        self.renaming = False
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilityRowRole)
        self.cells = {}
        for key in ("machine", "edge", "corner", "notch", "keys"):
            cell = _CellView.alloc().init()
            cell.setAutoresizesSubviews_(False)
            if hasattr(cell, "setClipsToBounds_"):
                cell.setClipsToBounds_(False)
            self.addSubview_(cell)
            self.cells[key] = cell
        self.name = widgets.Label("", theme.TYPE["body"], 600)
        self.status = widgets.Label("", theme.TYPE["small"], ink="ink_3")
        self.rename = quiet_button(tr("Rename in Computers"), lambda: self.control.settings_filter.open_destination(
            'computers', 'paired', peer=self.peer, focus='rename'))
        self.leave = quiet_button(tr("Change crossing exclusion in Computers"), lambda: self.control.settings_filter.open_destination(
            'computers', 'paired', peer=self.peer, focus='left_out'))
        self.name_field = AppKit.NSTextField.alloc().init()
        self.name_field.setDelegate_(self.control)
        self.name_field.setFont_(theme.font(theme.TYPE["body"]))
        self.name_field.setHidden_(True)
        self.rename_hint = widgets.Label(tr("Return saves, Escape cancels"), theme.TYPE["small"], ink="ink_3", wrap=True)
        self.scope = widgets.Label(tr("Only on this Mac"), theme.TYPE["small"], ink="ink_3")
        for item in (self.name.view, self.status.view, self.rename, self.leave, self.name_field,
                     self.rename_hint.view, self.scope.view):
            self._add("machine", item)
        self.chips, self.chip_order = {}, list(ways.EDGES)
        for side in ways.EDGES:
            chip = self._chip(side)
            self.chips[side] = chip
            self._add("edge", chip)
        self.edge_note = widgets.Label(tr("Place it on the map"), theme.TYPE["small"], ink="ink_3")
        self._add("edge", self.edge_note.view)
        self.drawn = False
        self.draw_button = quiet_button(core_alpha.titled(tr("Draw it")), lambda: self.control._ledger_draw(self.peer))
        self.drawn_note = widgets.Label(core_alpha.titled(tr("Drawn on screen")), theme.TYPE["small"], ink="ink_3")
        self.redraw = quiet_button(core_alpha.titled(tr("Redraw")), lambda: self.control._ledger_draw(self.peer))
        self.clear_drawing = quiet_button(tr("Remove drawn crossing"), lambda: self.control._ledger_clear_drawing(self.peer))
        self.clear_drawing.setAccessibilityLabel_(tr("Remove drawn crossing"))
        for item in (self.draw_button, self.drawn_note.view, self.redraw, self.clear_drawing):
            self._add("edge", item)
        self.corner_buttons = {}
        for corner in ways.CORNERS:
            button = widgets.box(None, None, 5, cls=CornerButton).setup(
                corner, lambda corner=corner: self.control._ledger_corner(self.peer, corner))
            button._ledger_target = widgets._Target.alloc().initWithCallback_(lambda _sender, b=button: b.press())
            self.corner_buttons[corner] = button
            self._add("corner", button)
        self.notch = self._check(lambda on: self.control._ledger_notch(self.peer, on))
        self.no_notch = widgets.Label(tr("No notch"), theme.TYPE["body"], ink="ink_3", wrap=True)
        self.cycle = quiet_button(tr('Change cycle membership in Computers'), lambda: self.control.settings_filter.open_destination(
            'computers', 'paired', peer=self.peer, focus='cycle'))
        self.notch_return = self._check(lambda on: self.control._ledger_notch_return(self.peer, on))
        self.notch_return.setTitle_(tr("Come back through the notch"))
        self._add("notch", self.notch)
        self._add("notch", self.no_notch.view)
        self._add("notch", self.notch_return)
        self._add("keys", self.cycle)
        self.jump_caption = widgets.Label(tr("Jump"), theme.TYPE["small"], ink="ink_3")
        self.jump = _ShortcutLink(on_change=lambda value: self.control._save_jump_key(value, self.peer),
                                          on_arm=self._arm_jump, compact=True,
                                          hint=tr(widgets.JumpKeyRecorder.HINT),
                                          recording_title=tr("Press a key combination…"),
                                          recording_hint=tr("Click again to cancel"))
        self.jump.open_destination = lambda: self.control.settings_filter.open_destination(
            'crossing', 'shortcut', shortcut='peer:' + self.peer)
        self.clear = quiet_button(tr("Clear"), lambda: self.control._save_jump_key("", self.peer))
        self.leave_state = None
        for item in (self.jump_caption.view, self.jump.view, self.clear):
            self._add("keys", item)
        return self

    @objc.python_method
    def _chip(self, side):
        chip = widgets.box(None, None, 5, cls=Chip).setup(lambda side=side: self.control._ledger_side(self.peer, side))
        chip._ledger_target = widgets._Target.alloc().initWithCallback_(lambda _sender: chip.press())
        for part in ways.PARTS:
            segment = quiet_button("", lambda part=part: self.control._ledger_edge(self.peer, part))
            segment.setTransparent_(True)
            chip.addSubview_(segment)
            chip.segments[part] = segment
        return chip

    @objc.python_method
    def _add(self, cell, view):
        view.setTranslatesAutoresizingMaskIntoConstraints_(True)
        self.cells[cell].addSubview_(view)

    @objc.python_method
    def _check(self, callback):
        target = widgets._Target.alloc().initWithCallback_(lambda sender: callback(sender.state() == AppKit.NSControlStateValueOn))
        view = _ActionButton.alloc().initWithFrame_(((0, 0), (100, 28)))
        view.setButtonType_(AppKit.NSSwitchButton)
        view.setTarget_(target)
        view.setAction_("fire:")
        view.setTitle_("")
        view.setFont_(theme.font(theme.TYPE["body"]))
        view.setAccessibilityElement_(True)
        view.setAccessibilityRole_(AppKit.NSAccessibilityCheckBoxRole)
        view._ledger_target = target
        return view

    @objc.python_method
    def _arm_jump(self, armed):
        if armed:
            for row in self.ledger.rows.values():
                if row is not self:
                    row.jump.cancel()
        self.control._jump_arming(any(row.jump.monitor is not None for row in self.ledger.rows.values()))
        self.jump.hint.view.setHidden_(not armed)
        self.ledger.reflow()

    @objc.python_method
    def begin_rename(self):
        if self.ledger.remote or self.ledger.read_only:
            return
        self.control._select_page("crossing")
        page = getattr(self.control, "crossing_page", None)
        if page is not None:
            page.show_extras(False)
            if not getattr(self.control, "_other_ways_open", False):
                page.toggle_other_ways()
        self.control.window.contentView().layoutSubtreeIfNeeded()
        self.renaming = True
        self.name_field.setStringValue_("" if self.control.controller.cfg.hide_addresses
                                        else self.entry.get("label") or self.entry.get("name") or "")
        self.ledger.reflow()
        self.control.window.makeFirstResponder_(self.name_field)
        self.name_field.selectText_(None)

    @objc.python_method
    def finish_rename(self, save):
        self.renaming = False
        text = self.name_field.stringValue()
        if save and (text.strip() or not self.control.controller.cfg.hide_addresses):
            self.control._rename_peer(self.entry["token"], text)
        self.ledger.refresh(self.control.settings_store.current(), self.control.chosen_peer)
        self.control.window.makeFirstResponder_(self.control.atlas_canvas)

    @objc.python_method
    def _reach(self, settings, out):
        """What each side and corner of This Mac is to this machine. A left-out machine is answered as
        if put back, so its kept ways are drawn as they would cross; `out` makes them inert."""
        return self.control._reach(self.peer, settings)

    @objc.python_method
    def refresh(self, settings, entry, selected):
        self.settings, self.entry, self.selected = settings, entry, selected
        self.held = ways.ways(settings, self.peer)
        tiles, own = ways.derive_layout(settings, gap=0), settings.get("machine_id")
        contact = ways._rect_contact(tiles[own], tiles[self.peer]) if own in tiles and self.peer in tiles else None
        self.side = contact[0] if contact and contact[0] != "corner" else ""
        name = self.control._peer_label(settings["peers"], self.peer) or tr(peerlist.UNNAMED)
        linked = self.control._live(self.peer)
        out = entry.get("left_out") is True or entry.get("in_use", True) is False
        inert = out or self.ledger.read_only
        self.dimmed = out or not linked
        platform = tr({"macos": N_("macOS"), "windows": N_("Windows"), "linux": N_("Linux")}.get(entry.get("platform"), N_("Computer")))
        caps = self.control._design_peer_caps()
        status = tr("Left out") if out else tr("Linked") if linked else tr("Offline, ways kept")
        self.status_text = tr("{platform} · {status}").format(platform=platform, status=status)
        self.old_peer = self.peer in caps and "layout" not in caps[self.peer]
        if self.old_peer:
            self.status_text = tr("Beamer {version} · side only").format(version=entry.get("app") or "1.5.2")
        self.name.set(name, ink="ink_2" if self.dimmed else "ink")
        self.name.view.setToolTip_(name)
        self.name.view.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        self.status.set(self.status_text)
        leave_title = tr("Change crossing exclusion in Computers")
        if self.leave_state != out:
            self.leave.setAttributedTitle_(widgets.attributed(leave_title, 12.5, 500, "ink_2"))
            self.leave_state = out
        self.leave.setAccessibilityLabel_(leave_title)
        self.leave.setToolTip_(tr("Left out computers stay paired and linked. The shortcut, menu and clipboard still reach them.") if out else tr("Leave this computer out of pointer crossings"))
        self.reach = self._reach(settings, out)
        self._refresh_chips(name, out)
        self._refresh_drawing(name, out)
        self._refresh_corners(name, out)
        has_notch = self.ledger.has_notch
        self.notch.setTitle_(tr("Notch") if has_notch else "")
        self.no_notch.view.setHidden_(has_notch or self.ledger.remote)
        self.notch.setAccessibilityLabel_(tr("Notch, no notch") if not has_notch else
                                         tr("Notch, on") if "notch" in self.held["methods"] else tr("Notch, off"))
        self.notch.setState_(int("notch" in self.held["methods"]))
        self.notch.setEnabled_(has_notch and not inert)
        self.notch.setToolTip_(tr("Push into the notch to reach {name}").format(name=name))
        notch_return = entry.get("notch_return") is not False
        self.notch_return.setHidden_(not has_notch or "notch" not in self.held["methods"])
        self.notch_return.setState_(int(notch_return))
        self.notch_return.setEnabled_(not inert)
        self.notch_return.setAccessibilityLabel_(tr("Come back through the notch, on") if notch_return else tr("Come back through the notch, off"))
        self.notch_return.setToolTip_(tr("After crossing through the notch, push back through the matching part of the other computer's edge. The layout edge also works."))
        self.cycle.setTitle_(tr('Change cycle membership in Computers'))
        self.cycle.setToolTip_(tr("Change cycle membership in Computers"))
        if self.jump.monitor is None:
            self.jump.set_value(entry.get("jump_key", ""))
        self.jump.hint.view.setHidden_(self.jump.monitor is None)
        # Translators: {key} is the recorded key combination; {name} is the machine name.
        destination = tr('Opens Switching shortcuts for {name}.').format(name=name)
        self.jump.view.setToolTip_(destination)
        self.jump.view.setAccessibilityHelp_(destination)
        self.clear.setHidden_(True)
        self.rename.setAccessibilityLabel_(tr("Rename {name}").format(name=name))
        self.leave.setAccessibilityLabel_(tr("Put back {name}").format(name=name) if out else tr("Leave out {name}").format(name=name))
        self.cells["keys"].setHidden_(self.ledger.remote)
        self.cells["notch"].setHidden_(self.ledger.remote and not has_notch)
        self.rename.setHidden_(self.ledger.remote)
        self.leave.setHidden_(self.ledger.remote)
        self.rename.setEnabled_(not self.ledger.read_only)
        self.leave.setEnabled_(not self.ledger.read_only)
        self.cycle.setEnabled_(not self.ledger.read_only)
        if self.ledger.remote:
            self.renaming = False
            self.jump.cancel()
        self.setAccessibilityLabel_(name)
        self.setNeedsDisplay_(True)

    @objc.python_method
    def contact(self):
        """The chip of the side this machine touches, None when it touches none."""
        return next((chip for chip in self.chips.values() if chip.kind in ("contact_on", "contact_off")), None)

    @objc.python_method
    def _holder(self, state):
        return self.control._peer_label(self.settings["peers"], state.get("by")) or tr(peerlist.UNNAMED)

    @objc.python_method
    def _refresh_chips(self, name, out):
        sides = self.reach["sides"]
        contact = [side for side in ways.EDGES if sides[side]["state"] == "contact"]
        self.chip_order = contact + [side for side in ways.EDGES if side not in contact]
        picked = ways.picked_thirds(self.held["methods"], self.held["parts"])
        for side, chip in self.chips.items():
            state = sides[side]
            kind, bar = state["state"], None
            side_title = tr({"left": N_("Left"), "right": N_("Right"),
                             "top": N_("Top"), "bottom": N_("Bottom")}[side])
            title = side_title
            lead = tr("{side} edge").format(side=side_title)
            on_word, off_word = trc("switch state", "on"), trc("switch state", "off")
            if kind == "contact":
                kind, bar = "contact_on" if picked else "contact_off", picked
                tip = tr("{edge}: touches {name}; click to turn it {state}").format(
                    edge=lead, name=name, state=off_word if picked else on_word)
                label = tr("{edge}, touches {name}, {state}").format(
                    edge=lead, name=name, state=on_word if picked else off_word)
            elif kind == "on":
                title = tr("{side}, wraps").format(side=side_title)
                tip = tr("{edge} wraps round to {name}; click to remove").format(edge=lead, name=name)
                label = tr("{edge}, wraps round, {state}").format(edge=lead, state=on_word)
            elif kind == "kept":
                title = tr("{side}, wraps").format(side=side_title)
                tip = (tr("{edge} wraps round to {name} once Edge is on; click to turn Edge on").format(edge=lead, name=name) if not picked else
                       tr("{edge}: none of it is free just now; click to remove").format(edge=lead, name=name))
                label = tr("{edge}, wraps round, kept").format(edge=lead)
            elif kind == "free":
                tip = tr("{edge}: click to wrap round to {name}").format(edge=lead, name=name)
                label = tr("{edge}, wraps round, {state}").format(edge=lead, state=off_word)
            elif kind == "held":
                other = self._holder(state)
                title = tr("{side}, {name}").format(side=side_title, name=other)
                tip = tr("{edge}: {name}'s").format(edge=lead, name=other)
                label = tr("{edge}, held by {name}").format(edge=lead, name=other)
            else:
                tip = label = ""
            chip.setToolTip_(tr("Left out: Put back to change its ways") if out and kind != "unavailable" else tip)
            chip.setAccessibilityLabel_(label)
            chip.setAccessibilityValue_(on_word if kind in ("contact_on", "on") else off_word)
            chip.apply(kind, title, bar, kind not in ("held", "unavailable") and not out and not self.ledger.read_only)
            # A left-out row shows only the ways it keeps.
            chip.setHidden_(kind == "unavailable" or out and kind in ("free", "held"))
            for part, segment in chip.segments.items():
                segment.setHidden_(bar is None)
                if bar is not None:
                    third = tr({"Top": N_("Top"), "Middle": N_("Middle"), "Bottom": N_("Bottom"),
                                "Left": N_("Left"), "Right": N_("Right")}[ways.part_names(side)[part]])
                    segment.setEnabled_(not out and not self.ledger.read_only)
                    segment.setAccessibilityLabel_(tr("{edge}, {third} third, {state}").format(
                        edge=lead, third=third.lower(), state=on_word if part in picked else off_word))
                    segment.setAccessibilityValue_(on_word if part in picked else off_word)
                    segment.setToolTip_(tr("Left out: Put back to change its ways") if out else
                                        tr("{third} third: click to leave it out").format(third=third) if part in picked else
                                        tr("{third} third: click to turn it on").format(third=third))
            chip.place_segments()
        self.edge_note.view.setHidden_(any(not chip.isHidden() for chip in self.chips.values()))

    @objc.python_method
    def _refresh_drawing(self, name, out):
        """A drawn crossing replaces the sides and thirds, so the chips give way to its note; only
        this Mac's own row can draw, and not while the machine is left out or the page is read-only."""
        # Shown by the zones it made, so a drawing kept but not in use (Edge off, its display gone)
        # gives the row its ordinary controls back.
        self.drawn = not self.ledger.remote and any(zone.get("drawn") and zone.get("peer") == self.peer
                                                    for zone in self.settings.get("zones", []))
        can_draw = not (self.ledger.remote or out or self.ledger.read_only
                        or getattr(self.control, "_selected_screen_locked", lambda: False)())
        if self.drawn:
            for chip in self.chips.values():
                chip.setHidden_(True)
            self.edge_note.view.setHidden_(True)
        self.drawn_note.view.setHidden_(not self.drawn)
        self.redraw.setHidden_(not (self.drawn and can_draw))
        draw_title = tr("Draw a crossing to {name}").format(name=name)
        if getattr(self, "_draw_title", None) != draw_title:
            self.draw_button.setAttributedTitle_(widgets.attributed(draw_title, 12.5, 500, "ink_2"))
            self._draw_title = draw_title
        self.clear_drawing.setHidden_(not (self.drawn and can_draw))
        self.draw_button.setHidden_(self.drawn or not can_draw)
        self.draw_button.setToolTip_(
            tr("Draw where the pointer crosses to {name}: along the screen's edge, round a corner if you like").format(name=name))

    @objc.python_method
    def _refresh_corners(self, name, out):
        for corner, button in self.corner_buttons.items():
            state = self.reach["corners"][corner]
            kind = state["state"]
            if kind == "unavailable" and corner in self.held["corners"]:
                # A corner left on after its machine moved away must still be removable.
                kind = "on"
            title = tr({"top_left": N_("Top left"), "top_right": N_("Top right"),
                        "bottom_left": N_("Bottom left"), "bottom_right": N_("Bottom right")}[corner])
            holder = self._holder(state) if kind == "held" else ""
            tip = {"on": tr("{corner} corner: click to turn it off").format(corner=title),
                   "free": tr("{corner} corner: click to turn it on").format(corner=title),
                   "held": tr("{name}'s corner").format(name=holder),
                   "unavailable": tr("Place {name} beside this Mac first").format(name=name)}[kind]
            button.setToolTip_(tr("Left out: Put back to change its ways") if out else tip)
            on_word, off_word = trc("switch state", "on"), trc("switch state", "off")
            state_word = {"on": on_word, "free": off_word, "unavailable": tr("unavailable"),
                          "held": tr("held by {name}").format(name=holder)}[kind]
            button.setAccessibilityLabel_(tr("{corner} corner, {state}").format(corner=title, state=state_word))
            button.setAccessibilityValue_(on_word if kind == "on" else off_word)
            button.apply(kind, kind in ("on", "free") and not out and not self.ledger.read_only)

    def mouseDown_(self, event):
        self.control._machine_picked(self.peer)

    def accessibilityRowHeaderUIElements(self):
        return [self.name.view]

    @objc.python_method
    def _flow(self, width):
        """Lay the visible chips out in wrapping lines; the cell is as tall as the lines."""
        x = y = 0
        placed = False
        for side in self.chip_order:
            chip = self.chips[side]
            if chip.isHidden():
                continue
            chip_width = min(chip.natural_width(), max(1, width))
            if x and x + chip_width > width:
                x, y = 0, y + CHIP_HEIGHT + CHIP_GAP
            chip.setFrame_(((x, y), (chip_width, CHIP_HEIGHT)))
            x += chip_width + CHIP_GAP
            placed = True
        return y + CHIP_HEIGHT if placed else 22

    @objc.python_method
    def arrange(self, width, narrow):
        rename_space = 74 if self.renaming else 0
        positions = self.ledger.columns(width)
        keys_below = False
        stack_identity = False
        if narrow:
            inner = max(1, width - 24)
            stack_identity = inner < 320
            leave_need = math.ceil(self.leave.fittingSize().width) + 16
            machine_width = min(max(144, leave_need), inner * .48)
            keys_x = 12 + CORNERS_COLUMN + 16 + NOTCH_COLUMN + 16
            # Under 318 (the window minimum zoomed to 200%) the keys take their own line below the
            # corners and notch; beside them they would run past the row.
            keys_below = not self.ledger.remote and width - 12 - keys_x < KEYS_COLUMN
            positions = [(0, machine_width), (machine_width + 12, max(1, inner - machine_width)),
                         (12, CORNERS_COLUMN), (12 + CORNERS_COLUMN + 16, NOTCH_COLUMN),
                         (12, inner) if keys_below else (keys_x, max(KEYS_COLUMN, width - 12 - keys_x))]
            if stack_identity:
                positions[:2] = [(0, width), (12, inner)]
            if self.ledger.remote and not self.ledger.has_notch:
                positions[3] = (width, 0)
        positions[0] = (12, positions[0][1] - 12)
        for key, (x, w) in zip(self.cells, positions):
            self.cells[key].setFrame_(((x, 12), (w, 72)))
            self.cells[key].setAlphaValue_(.5 if self.dimmed else 1)
        actions_width = max(54, math.ceil(self.rename.fittingSize().width)) + 2 + max(74, math.ceil(self.leave.fittingSize().width))
        actions_fit = actions_width <= self.cells["machine"].bounds().size.width
        cell_heights = {"machine": (72 if actions_fit else 98) + rename_space,
                        "notch": 28 if self.ledger.has_notch else 72,
                        "corner": 2 * CORNER_SIZE + CORNER_GAP}
        if self.ledger.remote:
            cell_heights["machine"] = 48
            if not self.ledger.has_notch:
                cell_heights["notch"] = 0
        edge_width = self.cells["edge"].bounds().size.width
        cell_heights["edge"] = self._flow(edge_width)
        self.edge_note.view.setFrame_(((0, 2), (edge_width, 20)))
        draw_w = min(edge_width, max(54, math.ceil(self.draw_button.fittingSize().width)))
        if self.drawn:
            self.drawn_note.view.setFrame_(((0, 2), (edge_width, 20)))
            redraw_w = max(54, math.ceil(self.redraw.fittingSize().width))
            self.redraw.setFrame_(((0, 24), (redraw_w, 24)))
            self.clear_drawing.setFrame_(((redraw_w + 2, 24), (max(46, math.ceil(self.clear_drawing.fittingSize().width)), 24)))
            cell_heights["edge"] = 48
        elif not self.draw_button.isHidden():
            self.draw_button.setFrame_(((0, cell_heights["edge"] + 4), (draw_w, 24)))
            cell_heights["edge"] += 28
        for index, corner in enumerate(ways.CORNERS):
            self.corner_buttons[corner].setFrame_((
                ((index % 2) * (CORNER_SIZE + CORNER_GAP), (index // 2) * (CORNER_SIZE + CORNER_GAP)),
                (CORNER_SIZE, CORNER_SIZE)))
        w = self.cells["keys"].bounds().size.width
        self.cycle.setFrame_(((0, 2), (w, 24)))
        # The caption takes its title's width ("Springen"), and the recorder starts after it.
        caption_w = max(35, math.ceil(self.jump_caption.view.fittingSize().width))
        self.jump_caption.view.setFrame_(((0, 34), (caption_w, 24)))
        jump_x = caption_w + 6
        jump_w, jump_h = self.jump.arrange_compact(max(1, w - jump_x))
        self.jump.view.setFrame_(((jump_x, 32), (jump_w, jump_h)))
        clear_x, clear_y = jump_x + jump_w + 4, 32
        clear_w = 38
        if clear_x + clear_w > w:
            clear_x, clear_y = jump_x, 32 + jump_h + 2
        self.clear.setFrame_(((clear_x, clear_y), (clear_w, 24)))
        self.clear.setHidden_(True)
        cell_heights["keys"] = max(60, 32 + jump_h,
                                   clear_y + 24 if not self.clear.isHidden() else 0)
        if self.ledger.remote:
            cell_heights["keys"] = 0
        # Return through the notch runs on under the notch, corners and keys, from the notch's column to
        # the row's end: no column is wide enough for it.
        return_y = max(cell_heights["corner"], cell_heights["notch"], 0 if keys_below else cell_heights["keys"]) + 8
        if not self.notch_return.isHidden():
            cell_heights["notch"] = return_y + 28
        if narrow:
            edge_y = 12 + cell_heights["machine"] + 12 if stack_identity else 12
            bottom_y = (edge_y + cell_heights["edge"] + 12 if stack_identity else
                        12 + max(cell_heights["machine"], cell_heights["edge"]) + 12)
            if keys_below:
                bottom_h = max(cell_heights["corner"], cell_heights["notch"])
                keys_y = bottom_y + bottom_h + 12
                places = [(12, cell_heights["machine"]), (edge_y, cell_heights["edge"]), (bottom_y, bottom_h),
                          (bottom_y, bottom_h), (keys_y, cell_heights["keys"])]
                height = keys_y + cell_heights["keys"] + 12
            else:
                bottom_h = max(cell_heights["corner"], cell_heights["notch"], cell_heights["keys"])
                places = [(12, cell_heights["machine"]), (edge_y, cell_heights["edge"]), (bottom_y, bottom_h),
                          (bottom_y, bottom_h), (bottom_y, bottom_h)]
                height = bottom_y + bottom_h + 12
        else:
            height = max(76, max(cell_heights.values()) + 24)
            places = [(12, height-24)] * 5
        for key, (y, h) in zip(self.cells, places):
            cell = self.cells[key]
            if self.ledger.remote and (key == "keys" or key == "notch" and not self.ledger.has_notch):
                h = 0
            cell.setFrame_(((cell.frame().origin.x, y), (cell.bounds().size.width, h)))
        machine = self.cells["machine"].bounds().size.width
        self.name.view.setFrame_(((0, 0), (machine, 22)))
        self.status.view.setFrame_(((12, 25), (machine-12, 19)))
        # Sized to the title, so a longer translation ("Rinomina") is not cut.
        rename_w = min(machine, max(54, math.ceil(self.rename.fittingSize().width)))
        self.rename.setFrame_(((0, 48), (rename_w, 24)))
        # Sized to its title too ("Ausschließen"), within what the machine cell has left. The
        # old fold row kept this cell off the page until opened, so the cut went unseen.
        # A long title is cut with an ellipsis (the button truncates its tail), never run past the cell.
        leave_w = min(machine, max(74, math.ceil(self.leave.fittingSize().width)))
        actions_fit = rename_w + 2 + leave_w <= machine
        self.leave.setFrame_(((rename_w + 2 if actions_fit else 0, 48 if actions_fit else 74),
                              (leave_w, 24)))
        self.name_field.setFrame_(((0, 0), (machine, 24)))
        self.name_field.setHidden_(not self.renaming)
        self.name.view.setHidden_(self.renaming)
        for label, y in ((self.rename_hint, 104 if not actions_fit else 74),
                         (self.scope, 140 if not actions_fit else 110)):
            label.view.setFrame_(((0, y), (machine, 32)))
            label.view.setHidden_(not self.renaming or label is self.scope and self.control.controller.cfg.same_on_both)
        w = self.cells["notch"].bounds().size.width
        self.notch.setFrame_(((0, 0), (w if self.ledger.has_notch else 22, 28)))
        # Wraps inside its column: the keys column sits beside it when rows stack, so it cannot grow sideways.
        self.no_notch.view.setFrame_(((0, 32), (w, 40)))
        self.notch_return.setFrame_(((0, return_y), (max(w, width - 12 - self.cells["notch"].frame().origin.x), 28)))
        return height

    def drawRect_(self, rect):
        width = self.bounds().size.width
        theme.colour("rule").setFill()
        AppKit.NSRectFill(((0, 0), (width, 1)))
        if self.selected:
            theme.colour("signal").setFill()
            AppKit.NSRectFill(((0, 12), (3, self.bounds().size.height-24)))
        cell = self.cells["machine"].frame()
        theme.colour("amber" if self.old_peer else "signal" if self.control._live(self.peer) else "ink_3").setFill()
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(((cell.origin.x+1, cell.origin.y+32), (6, 6))).fill()


class Ledger(AppKit.NSView):
    def isFlipped(self):
        return True

    @objc.python_method
    def setup(self, control):
        self.control, self.rows = control, {}
        self.setAutoresizesSubviews_(False)
        self.remote = self.read_only = False
        self.has_notch = control.has_notch
        self.order = []
        self.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.height = self.heightAnchor().constraintEqualToConstant_(0)
        self.height.setActive_(True)
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilityTableRole)
        self.setAccessibilityLabel_(tr("Computers and crossing ways"))
        self.headers = []
        for title in (tr("Computer"), tr("Edges"), tr("Corners & notch"), "", tr("Keys")):
            label = widgets.Label(title, theme.TYPE["eyebrow"], 700, "ink_3",
                                  tracking=theme.TRACKING["eyebrow"], upper=True)
            label.view.setTranslatesAutoresizingMaskIntoConstraints_(True)
            label.view.setAccessibilityRole_(AppKit.NSAccessibilityColumnRole)
            self.addSubview_(label.view)
            self.headers.append(label)
        return self

    @objc.python_method
    def narrow_below(self):
        """Below this width, identity and edges share a line above corners and keys."""
        if self.remote and not self.has_notch:
            return 132 + 160 + CORNERS_COLUMN + 2 * 12
        if self.remote:
            return 132 + 160 + CORNERS_COLUMN + NOTCH_COLUMN + 3 * 12
        return 144 + 160 + CORNERS_COLUMN + NOTCH_COLUMN + 132 + 4 * 12

    @objc.python_method
    def columns(self, width):
        if self.remote:
            gaps = 48 if self.has_notch else 32
            notch = NOTCH_COLUMN if self.has_notch else 0
            remaining = max(352, width - gaps - CORNERS_COLUMN - notch)
            machine = max(132, remaining - max(220, remaining * 2 / 3.3))
            edge = remaining - machine
            return [(0, machine), (machine + 16, edge),
                    (machine + edge + 32, CORNERS_COLUMN),
                    (machine + edge + CORNERS_COLUMN + 48, NOTCH_COLUMN) if self.has_notch else (width, 0),
                    (width, 0)]
        weights = (1.2, 1.8, 0, 0, 1)
        widths = [144, 160, CORNERS_COLUMN, NOTCH_COLUMN, 132]
        remaining = max(436, width - 48 - CORNERS_COLUMN - NOTCH_COLUMN)
        flexible = {0, 1, 4}
        while flexible:
            unit = remaining / sum(weights[index] for index in flexible)
            fixed = {index for index in flexible if widths[index] > unit * weights[index]}
            if not fixed:
                for index in flexible:
                    widths[index] = unit * weights[index]
                break
            remaining -= sum(widths[index] for index in fixed)
            flexible -= fixed
        result, x = [], 0
        for w in widths:
            result.append((x, w))
            x += w+12
        return result

    @objc.python_method
    def refresh(self, settings, selected, *, remote=False, read_only=False, has_notch=None):
        self.remote, self.read_only = bool(remote), bool(read_only)
        self.has_notch = self.control.has_notch if has_notch is None else bool(has_notch)
        self.headers[2].set(tr("Corners & notch") if self.has_notch else tr("Corners"))
        entries = peerlist.desktops(settings["peers"])
        tiles = ways.derive_layout(settings, gap=0)
        entries.sort(key=lambda entry: (entry["id"] not in tiles,
                     tiles.get(entry["id"], {}).get("x", 0), tiles.get(entry["id"], {}).get("y", 0)))
        ids = [entry["id"] for entry in entries]
        for peer in list(self.rows):
            if peer not in ids:
                self.rows[peer].jump.cancel()
                self.rows.pop(peer).removeFromSuperview()
        for entry in entries:
            peer = entry["id"]
            if peer not in self.rows:
                row = Row.alloc().init().setup(self, peer)
                self.rows[peer] = row
                self.addSubview_(row)
            self.rows[peer].refresh(settings, entry, peer == selected)
        self.order = ids
        self.reflow()

    @objc.python_method
    def reflow(self, width=None):
        width = self.bounds().size.width if width is None else width
        narrow = width < self.narrow_below()
        y = 0 if narrow or not self.rows else 34
        for index, (label, (x, w)) in enumerate(zip(self.headers, self.columns(width))):
            label.view.setHidden_(index == 3 or narrow or not self.rows or self.remote and
                                  (index == 4 or index == 3 and not self.has_notch))
            if index == 2 and self.has_notch:
                w = self.columns(width)[3][0] + self.columns(width)[3][1] - x
            label.view.setFrame_(((x, 0), (w, 24)))
        for peer in self.order:
            row = self.rows[peer]
            h = row.arrange(width, narrow)
            row.setFrame_(((0, y), (width, h)))
            y += h
        if self.height.constant() != y:
            self.height.setConstant_(y)
            self.invalidateIntrinsicContentSize()
        self.setNeedsDisplay_(True)

    def setFrameSize_(self, size):
        objc.super(Ledger, self).setFrameSize_(size)
        if hasattr(self, "rows"):
            self.setNeedsLayout_(True)

    def layout(self):
        # A height constraint changed inside setFrameSize_ leaves AppKit applying the old height.
        if hasattr(self, "rows"):
            self.reflow()
        objc.super(Ledger, self).layout()

    def accessibilityRows(self):
        return [self.rows[peer] for peer in self.order]

    def accessibilityColumns(self):
        indices = (0, 1, 2) if self.remote else (0, 1, 2, 4)
        return [self.headers[index].view for index in indices]

    def accessibilityColumnHeaderUIElements(self):
        return self.accessibilityColumns()
