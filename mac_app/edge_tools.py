"""The selected display: its saved actions and the edge a person edits."""

import AppKit
import objc

import macos_compat
import theme
import widgets
from core import desk_zones, drawn, identify_screens, ways
from core.i18n import tr

# Inset past the 12 pt edge and 9 pt corner hit bands, so a padlock never takes an edge stroke.
PADLOCK_SIZE = 20
PADLOCK_INSET = 14


class LockButton(widgets._WrappingButton):
    ring_inset = 0.0

    def canBecomeKeyView(self):
        return self.window() is not None and self.isEnabled() and not self.isHiddenOrHasHiddenAncestor()

    def intrinsicContentSize(self):
        return self.frame().size


def padlock_words(machine, screen, locked):
    """The padlock's accessible name and tooltip for one screen tile."""
    if locked:
        return (tr("Unlock {screen} on {machine}").format(screen=screen, machine=machine),
                tr("{screen} on {machine} is locked: its zones and position cannot change. Click to unlock.").format(
                    screen=screen, machine=machine))
    return (tr("Lock {screen} on {machine}").format(screen=screen, machine=machine),
            tr("Lock {screen} on {machine} so its zones and position cannot change.").format(
                screen=screen, machine=machine))

def place_tile_padlocks(canvas, rows, is_locked, boxes=None):
    seen = set()
    window = canvas.window()
    focused = window.firstResponder() if window is not None else None
    for computer, display, machine, screen, rect in rows:
        key = (computer, display)
        seen.add(key)
        button = canvas.padlocks.get(key)
        if button is None:
            if hasattr(window, "key_loop_pending"):
                window.key_loop_pending = True
            target = widgets.callback_target(lambda key=key: canvas.padlock_pressed(*key))
            button = LockButton.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, PADLOCK_SIZE, PADLOCK_SIZE))
            button.setBordered_(False)
            button.setFocusRingType_(AppKit.NSFocusRingTypeNone)
            button.setImagePosition_(AppKit.NSImageOnly)
            button.setTitle_("")
            button.setTarget_(target)
            button.setAction_("fire:")
            canvas.padlock_targets[key] = target
            canvas.padlocks[key] = button
            canvas.addSubview_(button)
        locked = bool(is_locked(computer, display))
        name, tip = padlock_words(machine, screen, locked)
        if canvas.padlock_states.get(key) != locked:
            image = macos_compat.system_symbol(AppKit, "lock.fill" if locked else "lock.open", name)
            if image is not None:
                image.setTemplate_(True)
            button.setImage_(image)
            button.setTitle_("" if image is not None else tr("Locked") if locked else tr("Lock"))
            macos_compat.configure_symbol(AppKit, button, 13 if boxes is None else 19)
            canvas.padlock_states[key] = locked
        button.setContentTintColor_(theme.colour("ink" if locked else "ink_3"))
        button.setAccessibilityLabel_(name)
        button.setToolTip_(tip)
        button.setEnabled_(not canvas.read_only)
        if boxes is not None:
            box = boxes.get(key)
            if box is None and focused is not None and focused == button:
                window.makeFirstResponder_(canvas)
            button.setHidden_(box is None)
            if box is not None:
                button.setFrame_(AppKit.NSMakeRect(*box))
            continue
        x, y, width, height = rect
        button.setHidden_(min(width, height) < PADLOCK_SIZE)
        base_inset = 6 if min(width, height) < 90 else PADLOCK_INSET
        inset = min(base_inset, max(0, (min(width, height) - PADLOCK_SIZE) / 2))
        button.setFrame_(AppKit.NSMakeRect(x + width - inset - PADLOCK_SIZE, y + inset, PADLOCK_SIZE, PADLOCK_SIZE))
    for key in set(canvas.padlocks) - seen:
        if focused is not None and focused == canvas.padlocks[key]:
            window.makeFirstResponder_(canvas)
        canvas.padlocks.pop(key).removeFromSuperview()
        canvas.padlock_targets.pop(key, None)
        canvas.padlock_states.pop(key, None)


class EdgeCanvas(AppKit.NSView):
    def isFlipped(self):
        return True

    def setFrameSize_(self, size):
        objc.super(EdgeCanvas, self).setFrameSize_(size)
        if hasattr(self, 'map_height'):
            self.setNeedsLayout_(True)

    def layout(self):
        if hasattr(self, 'map_height'):
            self.place_padlocks()
        objc.super(EdgeCanvas, self).layout()

    @objc.python_method
    def setup(self, control):
        self.control = control
        self.tool = "select"
        self.document = desk_zones.empty()
        self.runtime_paths = []
        self.runtime_routes = []
        self.computer, self.display = "", "0"
        self.display_label = ""
        self.selected_zone = None
        self.selected_part = None
        self.gesture = None
        self.read_only = False
        # The selected screen's padlock; each tile reads its own through screen_locked().
        self.locked = False
        self.padlocks = {}
        self.padlock_targets = {}
        self.padlock_states = {}
        self.corners = set()
        self.has_notch = False
        self.notch_on = False
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilityButtonRole)
        self.setAccessibilityLabel_(tr("Screen edge, corners and notch"))
        self.setAccessibilityHelp_(tr("Arrow keys select an edge third, saved zone, corner or notch without saving. Shift and arrows adjust the end by one percent; Option and arrows adjust the start. Control and arrows choose a path segment. Control and Return add the next edge. Space or Return applies the current tool. Page Up and Page Down choose a display. Escape cancels the draft."))
        self.keyboard_index = 0
        self.keyboard_path = []
        self.keyboard_piece = 0
        self.keyboard_dirty = False
        self.keyboard_ready = True
        self.keyboard_committing = False
        self.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.map_height = self.heightAnchor().constraintEqualToConstant_(216)
        self.map_height.setActive_(True)
        return self

    def acceptsFirstResponder(self):
        return True

    def becomeFirstResponder(self):
        self.scrollRectToVisible_(self.bounds())
        self.setNeedsDisplay_(True)
        return True

    def resignFirstResponder(self):
        self.setNeedsDisplay_(True)
        return True

    @objc.python_method
    def screen_rect(self):
        return next((rect for computer, display, _label, rect in self.map_frames()
                     if (computer, display) == (self.computer, self.display)),
                    (20.0, 44.0, max(40.0, self.bounds().size.width - 40.0), 120.0))

    @objc.python_method
    def map_frames(self):
        """A readable editing atlas; physical placement remains in Arrange mode in this area."""
        atlas = self.control.atlas_canvas
        tiles = atlas.tiles or {self.computer: {}}
        from core.editor_displays import layout
        # Keep Identify's numbering, including custom physical display pictures.
        tiles = {key: dict(tile, display_numbers=identify_screens.display_numbers(tile))
                 for key, tile in tiles.items()}
        rows = []
        for computer, display, rect in layout(tiles, self.control.own_id(), self.bounds().size.width):
            identity = atlas.labels.get(computer, tr("This Mac"))
            screen = tr("Screen {number}").format(number=tiles[computer]["display_numbers"].get(display, 1))
            rows.append((computer, display, f"{identity}\n{screen}", rect))
        height = max((rect[1] + rect[3] + 56 for *_, rect in rows), default=216)
        if abs(self.map_height.constant() - height) > .5:
            self.map_height.setConstant_(height)
            self.invalidateIntrinsicContentSize()
        return rows

    @objc.python_method
    def screen_locked(self, computer, display):
        reader = getattr(self.control, "_screen_locked", None)
        return bool(reader(computer, display)) if callable(reader) else False

    @objc.python_method
    def place_padlocks(self):
        rows = ((computer, display, *label.rsplit("\n", 1), rect)
                for computer, display, label, rect in self.map_frames())
        place_tile_padlocks(self, rows, self.screen_locked)

    @objc.python_method
    def padlock_pressed(self, computer, display):
        if self.read_only:
            return
        self.gesture = None
        self.reset_keyboard_draft()
        toggle = getattr(self.control, "_toggle_screen_lock", None)
        if callable(toggle):
            toggle(computer, display)
        self.place_padlocks()
        self.setNeedsDisplay_(True)

    @objc.python_method
    def visual_groups(self, computer=None, display=None):
        """Combine matching actions for presentation without rewriting any saved zone."""
        computer = self.computer if computer is None else computer
        display = self.display if display is None else display
        groups = []
        for zone in self.document["zones"]:
            if zone["computer"] != computer or zone["display"] not in (None, display):
                continue
            job = zone.get("job")
            group = next((item for item in groups if item["job"] == job), None)
            if group is None:
                kind = (job or {}).get("kind")
                group = dict(job=job, path=[], ids=[], corners=[], notch=False,
                             ink=("ink_2" if job is None else "amber" if kind == "wrap"
                                  else "ink_2" if kind in ("desktop", "next", "previous")
                                  else "signal"))
                groups.append(group)
            group["ids"].append(zone["id"])
            group["path"].extend(dict(side=piece["side"], span=list(piece["span"]))
                                 for piece in zone.get("path", []))
            if zone.get("shape") == "corner":
                group["corners"].append(zone["corner"])
        for route in self.runtime_routes if (computer, display) == (self.computer, self.display) else []:
            group = next((item for item in groups if item["job"] == route["job"]), None)
            if group is None:
                group = dict(job=route["job"], path=[], ids=[], corners=[], notch=False, ink="signal")
                groups.append(group)
            group["path"].extend(route["path"])
        for group in groups:
            merged = []
            for side in ways.EDGES:
                spans = sorted(
                    piece["span"] for piece in group["path"]
                    if piece["side"] == side
                    and isinstance(piece.get("span"), (list, tuple))
                    and len(piece["span"]) == 2
                    and piece["span"][1] - piece["span"][0] > drawn.MIN_SPAN
                )
                for low, high in spans:
                    if merged and merged[-1]["side"] == side and low <= merged[-1]["span"][1]:
                        merged[-1]["span"][1] = max(high, merged[-1]["span"][1])
                    else:
                        merged.append(dict(side=side, span=[low, high]))
            group["path"] = merged
        groups = [group for group in groups if group["path"] or group["corners"] or group["notch"]]
        for marker in self.document["notches"]:
            if marker["computer"] != computer or marker["display"] not in (None, display):
                continue
            job = marker.get("job")
            if job is None:
                continue
            group = next((item for item in groups if item["job"] == job), None)
            if group is None:
                group = dict(job=job, path=[], ids=[], corners=[], notch=True,
                             ink="ink_2" if job.get("kind") == "blocked" else "signal")
                groups.append(group)
            group["notch"] = True
        return groups

    @objc.python_method
    def selected_ids(self):
        selected = next((zone for zone in self.document["zones"] if zone["id"] == self.selected_zone), None)
        if selected is None:
            return set()
        found = {selected["id"]}
        paths = list(selected["path"])
        candidates = [zone for zone in self.document["zones"]
                      if (zone["computer"], zone["display"], zone["job"]) ==
                         (selected["computer"], selected["display"], selected["job"])]
        changed = True
        while changed:
            changed = False
            for zone in candidates:
                if zone["id"] in found:
                    continue
                if any(one["side"] == two["side"] and one["span"][0] <= two["span"][1] + 1e-9
                       and two["span"][0] <= one["span"][1] + 1e-9
                       for one in paths for two in zone["path"]):
                    found.add(zone["id"])
                    paths.extend(zone["path"])
                    changed = True
        return found

    @objc.python_method
    def refresh(self, document, computer, display, *, read_only, corners, has_notch, notch_on,
                runtime_paths, display_label):
        normalised = desk_zones.normalise(document)
        if ((computer, display) != (self.computer, self.display) or read_only
                or (normalised != self.document and not self.keyboard_committing)):
            self.reset_keyboard_draft()
        if (computer, display) != (self.computer, self.display) or read_only:
            self.gesture = None
            self.selected_zone = None
            self.selected_part = None
        self.document = normalised
        self.runtime_paths = runtime_paths
        self.computer, self.display = computer, display
        self.display_label = display_label
        self.read_only = read_only
        self.locked = self.screen_locked(computer, display)
        self.corners, self.has_notch, self.notch_on = set(corners), has_notch, notch_on
        if self.selected_zone not in {zone["id"] for zone in self.document["zones"]}:
            self.selected_zone = None
        self.setNeedsDisplay_(True)
        self.place_padlocks()

    @objc.python_method
    def set_tool(self, tool):
        if self.tool == tool and self.accessibilityValue():
            return
        self.tool = tool
        self.gesture = None
        self.setAccessibilityValue_({"select": tr("Select"), "clear": tr("Clear"),
                                     "reset": tr("Reset"), "draw": tr("Draw it"),
                                     "redraw": tr("Redraw")}[tool])
        self.setNeedsDisplay_(True)
        if self.window() is not None:
            self.window().invalidateCursorRectsForView_(self)

    def resetCursorRects(self):
        cursor = (AppKit.NSCursor.arrowCursor() if self.read_only or self.tool == "select"
                  else AppKit.NSCursor.disappearingItemCursor() if self.tool == "erase"
                  else AppKit.NSCursor.crosshairCursor())
        self.addCursorRect_cursor_(self.bounds(), cursor)

    @objc.python_method
    def _point(self, event):
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        return point.x, point.y

    @objc.python_method
    def _hit(self, px, py):
        x, y, width, height = self.screen_rect()
        if not (x - 10 <= px <= x + width + 10 and y - 10 <= py <= y + height + 10):
            return None
        distances = {"left": abs(px - x), "right": abs(px - x - width),
                     "top": abs(py - y), "bottom": abs(py - y - height)}
        side = min(distances, key=distances.get)
        if distances[side] > 12:
            return None
        fraction = ((py - y) / height if side in ("left", "right") else (px - x) / width)
        return side, max(0.0, min(1.0, fraction))

    @objc.python_method
    def _zone_at(self, side, fraction):
        return next((zone for zone in reversed(self.document["zones"])
                     if zone["computer"] == self.computer and zone["display"] in (None, self.display)
                     and any(piece["side"] == side and piece["span"][0] <= fraction <= piece["span"][1]
                             for piece in zone.get("path", []))), None)

    def mouseDown_(self, event):
        self.reset_keyboard_draft()
        px, py = self._point(event)
        target = next(((computer, display) for computer, display, _label, (x, y, w, h) in self.map_frames()
                       if x - 10 <= px <= x + w + 10 and y - 10 <= py <= y + h + 10), None)
        if target is None:
            return
        computer, display = target
        if self.tool == "clear":
            if not self.read_only and not self.screen_locked(computer, display):
                self.control._clear_drawing_from_map(computer)
            elif not self.read_only:
                self.control.edge_tool_note.set(tr("This screen is locked. Click its padlock to unlock it."))
            return
        if computer != self.computer:
            self.control._atlas_selected(computer)
            if computer != self.computer:
                return
        if display != self.display:
            self.control._zone_notch_display_changed(display)
        # A locked screen keeps Select only: it can pick a zone but never paint, erase or reshape one.
        self.locked = self.screen_locked(computer, display)
        if self.locked and self.tool != "select":
            self.control._reset_crossing_tool()
        if self.read_only:
            return
        self.window().makeFirstResponder_(self)
        if self.tool == "reset":
            self.selected_zone, self.selected_part = None, None
            self.control._edge_selected_feature = None
            self.control._clear_painted_zones()
            return
        hit = self._hit(px, py)
        if hit is None:
            self.control._edge_clear_selection()
            return
        side, fraction = hit
        zone = self._zone_at(side, fraction) if self.tool == "redraw" else None
        x, y, width, height = self.screen_rect()
        stroke = drawn.Stroke(width, height)
        stroke.begin(px - x, py - y)
        self.gesture = {"side": side, "start": fraction, "end": fraction, "stroke": stroke,
                        "origin": (px, py), "moved": False,
                        "redraw_zone": zone.get("id") if zone else None}
        self.setNeedsDisplay_(True)

    def mouseDragged_(self, event):
        if self.gesture is None:
            return
        px, py = self._point(event)
        x, y, width, height = self.screen_rect()
        origin = self.gesture["origin"]
        # Locked: a drag stays a click, so Select can pick a zone but never reshape one.
        self.gesture["moved"] |= not self.locked and abs(px - origin[0]) + abs(py - origin[1]) >= 4
        self.gesture["stroke"].move(px - x, py - y)
        self.gesture["end"] = max(0.0, min(1.0,
            (py - y) / height if self.gesture["side"] in ("left", "right") else (px - x) / width))
        self.setNeedsDisplay_(True)

    @objc.python_method
    def _gesture_path(self):
        data = self.gesture
        if data is None:
            return []
        if self.tool == "select" and not data["moved"]:
            return []
        if self.tool in ("draw", "redraw", "select"):
            stroke = data["stroke"]
            return drawn.path(stroke.width, stroke.height, stroke.start, stroke.travel)
        low, high = sorted((data["start"], data["end"]))
        return [{"side": data["side"], "span": [low, high]}] if high - low > .002 else []

    def mouseUp_(self, event):
        if self.gesture is None:
            return
        self.mouseDragged_(event)
        if self.tool == "redraw":
            if not self.gesture["redraw_zone"]:
                moved = self.gesture["moved"]
                self.gesture = None
                if moved:
                    self.control.edge_tool_note.set(tr("Start on a zone to redraw it."))
                return
            if not self.gesture["moved"]:
                self.gesture = None
                return
        if self.tool == "select" and not self.gesture["moved"]:
            px, py = self.gesture["origin"]
            side, fraction = self.gesture["side"], self.gesture["start"]
            self.gesture = None
            self._select_at(px, py, side, fraction)
            return
        if not self.gesture["moved"]:
            feature = self.feature_at(*self.gesture["origin"])
            if feature:
                self.gesture = None
                self.control._edge_feature_edited(feature, self.tool == "erase")
                return
        path = self._gesture_path()
        redraw_zone = self.gesture.get("redraw_zone") if self.tool == "redraw" else None
        if not path and self.tool in ("paint", "draw", "erase"):
            zone = self._zone_at(self.gesture["side"], self.gesture["start"])
            if zone and self.tool == "erase":
                path = zone.get("path", [])
            else:
                start = min(2, int(self.gesture["start"] * 3)) / 3
                path = [{"side": self.gesture["side"], "span": [start, start + 1 / 3]}]
        self.gesture = None
        if path:
            self.control._edge_path_edited(self.computer, self.display, path, self.tool == "erase",
                                           replace_id=redraw_zone, keep_replaced_job=bool(redraw_zone))
        self.setNeedsDisplay_(True)

    @objc.python_method
    def feature_at(self, px, py):
        x, y, width, height = self.screen_rect()
        if self.has_notch and abs(px - x - width / 2) <= 12 and abs(py - y) <= 10:
            return "notch"
        corner = next((corner for corner in ways.CORNERS
                       if abs(px - (x if corner.endswith("left") else x + width)) <= 9
                       and abs(py - (y if corner.startswith("top") else y + height)) <= 9), None)
        return corner

    @objc.python_method
    def _select_at(self, px, py, side, fraction):
        feature = self.feature_at(px, py)
        if feature:
            if feature == "notch":
                self.control._edge_notch_clicked()
            else:
                self.control._edge_corner_clicked(feature)
            return
        zone = self._zone_at(side, fraction)
        self.selected_zone = zone["id"] if zone else None
        start = min(2, int(fraction * 3)) / 3
        self.selected_part = {"side": side, "span": [start, start + 1 / 3]}
        self.control._edge_part_selected(zone, side, fraction)
        self.setNeedsDisplay_(True)

    def keyDown_(self, event):
        code = event.keyCode()
        modifiers = event.modifierFlags()
        if code in (116, 121):
            self.cycle_display(-1 if code == 116 else 1)
            return
        if self.read_only:
            return objc.super(EdgeCanvas, self).keyDown_(event)
        if code == 53:
            self.gesture = None
            self.reset_keyboard_draft()
            self.control._reset_crossing_tool()
        elif code in (123, 124, 125, 126):
            direction = -1 if code in (123, 126) else 1
            if modifiers & AppKit.NSEventModifierFlagControl:
                if self.keyboard_path:
                    self.keyboard_piece = (self.keyboard_piece + direction) % len(self.keyboard_path)
                    self.announce_keyboard_path()
                return
            if modifiers & (AppKit.NSEventModifierFlagShift | AppKit.NSEventModifierFlagOption):
                self.adjust_keyboard_span(direction, start=bool(modifiers & AppKit.NSEventModifierFlagOption))
                return
            targets = self.keyboard_targets()
            self.keyboard_index = (self.keyboard_index + direction) % len(targets)
            self.setAccessibilityValue_(targets[self.keyboard_index][2])
            self.select_keyboard_target()
        elif code in (36, 49, 76):
            if modifiers & AppKit.NSEventModifierFlagControl:
                self.append_keyboard_edge()
            else:
                self.activate_keyboard_target()
        else:
            objc.super(EdgeCanvas, self).keyDown_(event)

    @objc.python_method
    def cycle_display(self, direction):
        displays = [(computer, display) for computer, display, _label, _rect in self.map_frames()]
        if not displays:
            return
        current = (self.computer, self.display)
        index = displays.index(current) if current in displays else 0
        computer, display = displays[(index + direction) % len(displays)]
        if computer != self.computer:
            self.control._atlas_selected(computer)
        if computer == self.computer and display != self.display:
            self.control._zone_notch_display_changed(display)
        self.keyboard_index = 0
        self.reset_keyboard_draft()
        self.setNeedsDisplay_(True)

    @objc.python_method
    def reset_keyboard_draft(self):
        self.keyboard_path = []
        self.keyboard_piece = 0
        self.keyboard_dirty = False
        self.keyboard_ready = False

    @objc.python_method
    def keyboard_targets(self):
        targets = [(side, (index + .5) / 3, tr("{side} edge, third {number}").format(
            side=tr(side.capitalize()), number=index + 1))
            for side in ("left", "right", "top", "bottom") for index in range(3)]
        targets.extend((corner, None, tr(corner.replace("_", " ").capitalize())) for corner in ways.CORNERS)
        if self.has_notch:
            targets.append(("notch", None, tr("Notch")))
        for number, zone in enumerate(self.document["zones"], 1):
            if zone["computer"] == self.computer and zone["display"] in (None, self.display):
                path = ", ".join(tr("{side} {start} to {end} percent").format(
                    side=tr(piece["side"].capitalize()), start=round(piece["span"][0] * 100, 2),
                    end=round(piece["span"][1] * 100, 2)) for piece in zone.get("path", []))
                targets.append(("zone:" + zone["id"], None,
                                tr("Saved zone {number}: {path}").format(number=number, path=path or tr("Corner"))))
        return targets

    @objc.python_method
    def select_keyboard_target(self):
        if self.read_only:
            return False
        targets = self.keyboard_targets()
        self.keyboard_index %= len(targets)
        target, fraction, title = targets[self.keyboard_index]
        self.setAccessibilityValue_(title)
        AppKit.NSAccessibilityPostNotification(self, AppKit.NSAccessibilityValueChangedNotification)
        self.keyboard_path = []
        self.keyboard_piece = 0
        self.keyboard_dirty = False
        self.keyboard_ready = True
        if target.startswith("zone:"):
            zone = next(zone for zone in self.document["zones"] if zone["id"] == target[5:])
            self.selected_zone, self.selected_part = zone["id"], None
            self.keyboard_path = [dict(side=piece["side"], span=list(piece["span"])) for piece in zone.get("path", [])]
            if self.keyboard_path:
                piece = self.keyboard_path[0]
                self.control._edge_part_selected(zone, piece["side"], sum(piece["span"]) / 2)
            else:
                self.control._edge_corner_clicked(zone["corner"])
        elif target == "notch":
            self.control._edge_notch_clicked()
        elif fraction is None:
            self.control._edge_corner_clicked(target)
        else:
            zone = self._zone_at(target, fraction)
            self.selected_zone = zone["id"] if zone else None
            start = int(fraction * 3) / 3
            self.selected_part = None if zone else {"side": target, "span": [start, start + 1 / 3]}
            self.keyboard_path = ([dict(side=piece["side"], span=list(piece["span"])) for piece in zone["path"]]
                                  if zone else [dict(side=target, span=list(self.selected_part["span"]))])
            if zone:
                self.keyboard_piece = next((index for index, piece in enumerate(self.keyboard_path)
                    if piece["side"] == target and piece["span"][0] <= fraction <= piece["span"][1]), 0)
            self.control._edge_part_selected(zone, target, fraction)
        self.setNeedsDisplay_(True)
        return True

    @objc.python_method
    def announce_keyboard_path(self):
        if self.keyboard_path:
            self.keyboard_piece %= len(self.keyboard_path)
            piece = self.keyboard_path[self.keyboard_piece]
            text = tr("Draft segment {number} of {count}: {side}, {start} to {end} percent. Press Return to apply.").format(
                number=self.keyboard_piece + 1, count=len(self.keyboard_path), side=tr(piece["side"].capitalize()),
                start=round(piece["span"][0] * 100, 2), end=round(piece["span"][1] * 100, 2))
            self.setAccessibilityValue_(text)
            AppKit.NSAccessibilityPostNotification(self, AppKit.NSAccessibilityValueChangedNotification)
            self.control._say(text)
        self.setNeedsDisplay_(True)

    @objc.python_method
    def adjust_keyboard_span(self, direction, start=False):
        if not self.keyboard_path:
            self.select_keyboard_target()
        if not self.keyboard_path:
            return
        piece = self.keyboard_path[self.keyboard_piece]
        low, high = piece["span"]
        if start:
            low = min(high - .0001, max(0.0, round(low + direction * .01, 4)))
        else:
            high = max(low + .0001, min(1.0, round(high + direction * .01, 4)))
        piece["span"] = [low, high]
        self.keyboard_dirty = True
        self.announce_keyboard_path()

    @objc.python_method
    def append_keyboard_edge(self):
        if not self.keyboard_path:
            self.select_keyboard_target()
        if not self.keyboard_path or len(self.keyboard_path) >= drawn.MAX_PIECES:
            return
        side = drawn.CLOCKWISE[(drawn.CLOCKWISE.index(self.keyboard_path[-1]["side"]) + 1) % 4]
        self.keyboard_path.append(dict(side=side, span=[0.0, .01] if side in ("top", "right") else [.99, 1.0]))
        self.keyboard_piece = len(self.keyboard_path) - 1
        self.keyboard_dirty = True
        self.announce_keyboard_path()

    @objc.python_method
    def activate_keyboard_target(self):
        if self.read_only or self.locked or (not self.keyboard_ready and self.tool != "clear"):
            return False
        if self.tool == "redraw":
            return True
        if not self.keyboard_path:
            self.select_keyboard_target()
        self.keyboard_committing = True
        try:
            if self.tool == "clear":
                self.control._clear_drawing_from_map(self.computer)
            elif self.tool == "reset":
                self.control._clear_painted_zones()
            elif not self.keyboard_path and self.tool in ("paint", "draw", "erase"):
                if self.tool == "erase":
                    self.control._remove_edge_selection()
                else:
                    self.control._edge_action_changed(None)
            elif self.keyboard_path and (self.tool in ("paint", "draw", "erase") or self.keyboard_dirty):
                if self.tool == "select" and self.keyboard_dirty and self.selected_zone:
                    self.control._edge_path_edited(self.computer, self.display, self.keyboard_path, False,
                                                   replace_id=self.selected_zone)
                else:
                    self.control._edge_path_edited(self.computer, self.display, self.keyboard_path, self.tool == "erase")
                self.keyboard_dirty = False
        finally:
            self.keyboard_committing = False
        return True

    def accessibilityPerformPress(self):
        return self.activate_keyboard_target()

    def accessibilityPerformIncrement(self):
        if self.read_only:
            return False
        self.keyboard_index += 1
        return self.select_keyboard_target()

    def accessibilityPerformDecrement(self):
        if self.read_only:
            return False
        self.keyboard_index -= 1
        return self.select_keyboard_target()

    @objc.python_method
    def _line(self, pieces, ink, line_width, rect=None):
        x, y, width, height = rect or self.screen_rect()
        path = AppKit.NSBezierPath.bezierPath()
        for piece in pieces:
            a, b = piece["span"]
            side = piece["side"]
            if side in ("left", "right"):
                px = x if side == "left" else x + width
                start, end = (px, y + a * height), (px, y + b * height)
            else:
                py = y if side == "top" else y + height
                start, end = (x + a * width, py), (x + b * width, py)
            path.moveToPoint_(start)
            path.lineToPoint_(end)
        theme.colour(ink).setStroke()
        path.setLineWidth_(line_width)
        path.setLineCapStyle_(AppKit.NSRoundLineCapStyle)
        path.stroke()

    def drawRect_(self, _rect):
        if widgets.keyboard_focus_visible(self):
            theme.colour("signal").setStroke()
            ring = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                AppKit.NSInsetRect(self.bounds(), 1, 1), 5, 5)
            ring.setLineWidth_(2)
            ring.stroke()
        atlas = self.control.atlas_canvas
        for computer, display, label, rect in self.map_frames():
            x, y, width, height = rect
            selected = (computer, display) == (self.computer, self.display)
            offline = not atlas.states.get(computer, {}).get("linked", True)
            theme.colour("well").setFill()
            tile = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                AppKit.NSMakeRect(*rect), 6, 6)
            tile.fill()
            theme.colour("signal" if selected else "edge").setStroke()
            tile.setLineWidth_(1.5 if selected else 1)
            tile.stroke()
            panel = theme.colour("panel")
            (panel.colorWithAlphaComponent_(.45) if offline else panel).setFill()
            AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                AppKit.NSMakeRect(x + 4, y + 4, max(1, width - 8), max(1, height - 8)), 3, 3).fill()
            groups = self.visual_groups(computer, display)
            if selected:
                if self.keyboard_dirty:
                    self._line(self.keyboard_path, "amber", 6)
                self._line(self.runtime_paths, "signal", 4)
                if self.tool == "select" and self.selected_zone is None and self.selected_part:
                    self._line([self.selected_part], "ink", 7)
                for zone in self.document["zones"]:
                    if zone["id"] in self.selected_ids():
                        self._line(zone["path"], "ink", 10)
            for group in groups:
                self._line(group["path"], group["ink"], 5, rect)
            if selected and self.gesture:
                self._line(self._gesture_path(), "ink_2" if self.tool == "erase" else "signal", 6)
            for corner in ways.CORNERS:
                cx = x if corner.endswith("left") else x + width
                cy = y if corner.startswith("top") else y + height
                group = next((item for item in groups if corner in item["corners"]), None)
                ink = group["ink"] if group else "signal" if selected and corner in self.corners else "edge"
                if selected or group:
                    # Preserve the corner hit target while drawing a mark on the bezel.
                    theme.colour(ink).setStroke()
                    mark = AppKit.NSBezierPath.bezierPath()
                    dx = 1 if corner.endswith("left") else -1
                    dy = 1 if corner.startswith("top") else -1
                    mark.moveToPoint_((cx, cy + dy * 7))
                    mark.lineToPoint_((cx, cy))
                    mark.lineToPoint_((cx + dx * 7, cy))
                    mark.setLineWidth_(2)
                    mark.setLineCapStyle_(AppKit.NSRoundLineCapStyle)
                    mark.setLineJoinStyle_(AppKit.NSRoundLineJoinStyle)
                    mark.stroke()
            if selected and self.has_notch:
                theme.colour("signal" if self.notch_on else "ink_3").setFill()
                AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    AppKit.NSMakeRect(x + width / 2 - 8, y + 1, 16, 3), 1.5, 1.5).fill()
            machine, screen = label.splitlines()
            self._words(machine, (x - 8, y + height + 10, width + 16, 18), size=theme.TYPE["small"],
                        weight=600, ink="ink_3" if offline else "ink" if selected else "ink_2",
                        wrap=False)
            label_x, label_w = x + 12, max(1, width - 24)
            label_y = y + height / 2 - 9
            if min(width, height) >= PADLOCK_SIZE:
                base_inset = 6 if min(width, height) < 90 else PADLOCK_INSET
                inset = min(base_inset, max(0, (min(width, height) - PADLOCK_SIZE) / 2))
                lock_x = x + width - inset - PADLOCK_SIZE
                lock_bottom = y + inset + PADLOCK_SIZE
                if lock_bottom + 2 > label_y:
                    shifted_y = min(y + height - 22, lock_bottom + 2)
                    if shifted_y >= lock_bottom + 1:
                        label_y = shifted_y
                    else:
                        label_x = x + 8
                        label_w = max(1, lock_x - label_x - 4)
            self._words(screen, (label_x, label_y, label_w, 18),
                        size=theme.TYPE["note"], weight=600)
            locked = self.screen_locked(computer, display)
            self._words(tr("Offline") if offline else (tr("Locked") if locked else tr("Editing")) if selected
                        else tr("Click to select"),
                        (x - 8, y + height + 30, width + 16, 16), size=theme.TYPE["small"],
                        ink="ink_3" if offline else "ink_2")

    @objc.python_method
    def _words(self, text, rect, *, size=None, weight=400, ink="ink_2", align=AppKit.NSTextAlignmentCenter, wrap=True):
        words = widgets.attributed(text, size or theme.TYPE["note"], weight, ink,
                                   align=align, wrap=wrap)
        words.drawInRect_(AppKit.NSMakeRect(*rect))
