"""The Crossing page's two drawings, in Core Animation layers so every change can move: the
arrangement, which shows where the other machine sits and what crosses, and the push strip, which shows how
far the pointer is pushed past the edge before it gives."""

from __future__ import annotations

import math
import copy
import platform
import AppKit
import Quartz
import objc

import motion
import pages
import theme
from macos_compat import native_dictionary
from core.resistance_strip import MAX_RESISTANCE, resistance_x, slider_fraction, slider_value
from core import crossing_resistance
from core import map_viewport
from core.map_viewport import MapViewport
from core import ways as core_ways
from core import identify_screens
from core import i18n
from core import desk_zones, drawn, edge_segments, feature_flags
from core.i18n import N_, tr, trc, trn

POSITION_WORDS = {"right of": N_("right of"), "left of": N_("left of"),
                  "below": N_("below"), "above": N_("above")}
THIRD_WORDS = {"start": N_("start"), "middle": N_("middle"), "end": N_("end")}


def _rect(frame):
    x, y, w, h = frame
    return ((x, y), (w, h))


def _beside_tile_overlays(frame, overlays):
    x, y, width, height = frame
    spans = [(x, x + width)]
    for overlay in overlays:
        if overlay.isHidden():
            continue
        box = overlay.frame()
        if y + height <= box.origin.y or y >= box.origin.y + box.size.height:
            continue
        left, right = box.origin.x - 4, box.origin.x + box.size.width + 4
        spans = [(start, end) for a, b in spans
                 for start, end in ((a, min(b, left)), (max(a, right), b)) if end > start]
    left, right = max(spans, key=lambda span: span[1] - span[0]) if spans else (x, x + 1)
    return left, y, right - left, height


def _set_layer_frame_if_changed(layer, frame):
    x, y, width, height = frame[0][0], frame[0][1], frame[1][0], frame[1][1]
    current = layer.frame()
    if (abs(current.origin.x - x) < 0.01 and abs(current.origin.y - y) < 0.01
            and abs(current.size.width - width) < 0.01
            and abs(current.size.height - height) < 0.01):
        return
    layer.setFrame_(frame)


def _text_width(text, font):
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(
        text, native_dictionary({AppKit.NSFontAttributeName: font})
    ).size().width


def fitted_screen_label(label, number, width, *, custom=False):
    """Text and size for a screen tile label that fits whole: smaller type, then the number alone (or elided custom name)."""
    for size in (theme.TYPE["note"], theme.TYPE["small"], 10.0):
        if _text_width(label, theme.font(size, 600)) <= width:
            return label, size
    if custom:
        return label, 10.0
    return str(number), theme.TYPE["note"]


def _text_layer(size, ink, align=Quartz.kCAAlignmentCenter):
    layer = Quartz.CATextLayer.layer()
    layer.setFont_(theme.font(size, 500))
    layer.setFontSize_(size)
    theme.tint(layer, foreground=ink)
    layer.setAlignmentMode_(align)
    layer.setTruncationMode_(Quartz.kCATruncationEnd)
    layer.setContentsScale_(2.0)
    return layer


def _text_height(text, font, width):
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(
        text, native_dictionary({AppKit.NSFontAttributeName: font})
    ).boundingRectWithSize_options_((max(1, width), 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin).size.height


def _fit_text(layer, text, frame):
    x, y, width, height = frame
    layer.setString_(text)
    layer.setWrapped_(True)
    layer.setTruncationMode_(Quartz.kCATruncationNone)
    text_height = _text_height(text, layer.font(), width)
    layer.setFrame_(((x, y + max(0, (height - text_height) / 2)), (width, text_height)))


def _box(fill=None, stroke=None, radius=0.0):
    layer = Quartz.CALayer.layer()
    theme.tint(layer, background=fill, border=stroke)
    if stroke:
        layer.setBorderWidth_(1)
    layer.setCornerRadius_(radius)
    return layer


def _collapsed(frame, side):
    """`frame` shrunk to its middle along the side it runs down, where a mark grows from."""
    x, y, w, h = frame
    if side in ("left", "right"):
        return (x, y + h / 2, w, 0.0)
    return (x + w / 2, y, 0.0, h)


# The clear space centred on each third boundary of the selected machine's seam and tracks.
THIRD_GAP = 2.0
CYCLE_BOX = 16.0
RESIZE_GRIP = 12.0
SCREEN_NAMES = 30.0


def _at_break(value, breaks):
    return any(abs(value - point) < 1e-6 for point in breaks)


def _split_at_breaks(stretch, breaks):
    side, low, high = stretch
    cuts = [low] + sorted(point for point in breaks if low + 1e-6 < point < high - 1e-6) + [high]
    return [(side, one, two) for one, two in zip(cuts, cuts[1:])]


def notch_span(notch_range, displays):
    """(display key, left, right) of the notch as fractions of its display's width, or None: the
    display whose x-range holds `notch_range` and whose top is the desktop's, from global rects with
    x/y/width/height as `desktop_mac.display_map()` gives them."""
    if not notch_range or not displays:
        return None
    left, right = notch_range
    top = min(rect.y for rect in displays.values())
    for key, rect in displays.items():
        if rect.y == top and rect.width > 0 and rect.x <= left and right <= rect.x + rect.width:
            return key, (left - rect.x) / rect.width, (right - rect.x) / rect.width
    return None


class ArrangementDiagram(AppKit.NSView):
    """This Mac's screen in the middle, each placed machine's beside the side it is on, and this
    Mac lit where a way in crosses: the chosen machine's ways in the signal colour, the others'
    quieter, so the picture says which edge leads where."""

    # The screens take the space above the legend row (the key cap and the machines not placed),
    # which they would otherwise run into once neighbours push this Mac off the middle.
    HEIGHT = 210.0
    LEGEND = 36.0
    # A mark's colour by its tone in pages.diagram_marks. A third the chosen machine does not use
    # stays as a dim track while Part of the edge is on, so the gaps read as walls, not as nothing.
    # signal_dim all but vanishes on the dark ground, so the others' marks are signal held back.
    TONES = {"chosen": "signal", "other": ("signal", 0.45), "track": "edge"}

    def isFlipped(self):
        return True

    @objc.python_method
    def setup(self):
        self.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.heightAnchor().constraintEqualToConstant_(self.HEIGHT).setActive_(True)
        self.setWantsLayer_(True)
        root = self.layer()
        theme.tint(root, background="ground", border="rule")
        root.setBorderWidth_(1)
        root.setCornerRadius_(3)
        self.this = _box("well", "edge", 4)
        self.this_label = _text_layer(theme.TYPE["small"], "ink_2")
        self.notch = _box("ground", None, 2)
        self.key = _box("well", "edge", theme.RADIUS["keycap"])
        # The shortcut as a key cap in the corner, and how it is pressed beside it: a legend, not a
        # sentence, since the note above the drawing already says it in words.
        self.key_label = _text_layer(theme.TYPE["small"], "ink", Quartz.kCAAlignmentCenter)
        self.key_label.setFont_(theme.font(theme.TYPE["small"], 600))
        self.key.addSublayer_(self.key_label)
        self.key_how = _text_layer(theme.TYPE["small"], "ink_3", Quartz.kCAAlignmentLeft)
        self.not_placed = _text_layer(theme.TYPE["small"], "ink_3", Quartz.kCAAlignmentRight)
        for layer in (self.this, self.this_label, self.notch, self.key, self.key_how, self.not_placed):
            root.addSublayer_(layer)
        # Made as machines and their marks first appear, by the machine's key, and dropped with it.
        self.screens = {}
        self.marks = {}
        self.machines = []
        self.state = None
        self.lit = {}
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilityImageRole)
        return self

    def layout(self):
        objc.super(ArrangementDiagram, self).layout()
        if self.state is not None:
            self._draw(False)

    @objc.python_method
    def show(self, machines, key_text, has_notch, description, key_how="", shortcut=False):
        """Draws these machines, moving from the last drawing when on screen. Each machine is a dict
        with `key`, `label`, `side` ("" when not placed), its ways (`methods`, `parts`, `corner`) and
        whether it is `chosen`. `key_text` is the shortcut's key as its cap reads, `key_how` how it
        is pressed, `shortcut` whether it is on."""
        state = (tuple((m["key"], m["label"], m["side"], tuple(m["methods"]), tuple(m["parts"]), m["corner"], m["chosen"])
                       for m in machines), key_text, has_notch, key_how, shortcut)
        if state == self.state:
            return
        first = self.state is None
        self.state = state
        self.machines = [dict(machine) for machine in machines]
        self.setAccessibilityLabel_(description)
        self._draw(not first and motion.live(self))

    @objc.python_method
    def _screen(self, key):
        if key not in self.screens:
            screen = _box("panel", "rule", 4)
            label = _text_layer(theme.TYPE["small"], "ink_3")
            # Under this Mac's marks, which may sit at its edge beside a screen.
            for layer in (screen, label):
                self.layer().insertSublayer_below_(layer, self.this)
            self.screens[key] = (screen, label)
        return self.screens[key]

    @objc.python_method
    def _mark_layer(self, key):
        if key not in self.marks:
            layer = _box("signal", None, 2 if key[1] == "corner" else 1.5)
            self.layer().insertSublayer_above_(layer, self.notch)
            self.marks[key] = layer
        return self.marks[key]

    @objc.python_method
    def _draw(self, animate):
        _machines, key_text, has_notch, key_how, shortcut = self.state
        machines = self.machines
        bounds = self.bounds().size
        if bounds.width <= 0:
            return
        font = theme.font(theme.TYPE["small"], 500)
        width = min(bounds.width - 24, 24 + _text_width(key_text, theme.font(theme.TYPE["small"], 600)))
        how = _text_width(key_how, font) + 4
        stacked = bool(shortcut and width + 8 + how > bounds.width - 24)
        legend = self.LEGEND + (20 if stacked else 0)
        this, frames = pages.diagram_layout(bounds.width, bounds.height - legend, [pages.placement(m) for m in machines])
        # With one machine nothing is chosen between, and it looks as the one-machine drawing did.
        several = len(machines) > 1
        motion.transaction(animate)
        self.this.setFrame_(_rect(this))
        line = theme.TYPE["small"] + 4
        x, y, w, h = this
        _fit_text(self.this_label, tr("This Mac"), (x + 6, y + (4 if has_notch else 0), w - 12, h))
        keys = {machine["key"] for machine in machines}
        for key in [key for key in self.screens if key not in keys]:
            for layer in self.screens.pop(key):
                layer.removeFromSuperlayer()
        for machine, frame in zip(machines, frames):
            screen, label = self._screen(machine["key"])
            strong = several and machine["chosen"]
            screen.setHidden_(frame is None)
            label.setHidden_(frame is None)
            if frame is None:
                continue
            theme.tint(screen, border="ink_3" if strong else "rule")
            theme.tint(label, foreground="ink" if strong else "ink_3")
            label.setFont_(theme.font(theme.TYPE["small"], 600 if strong else 500))
            screen.setFrame_(_rect(frame))
            fx, fy, fw, fh = frame
            _fit_text(label, machine["label"], (fx + 4, fy, fw - 8, fh))
        marks, notch = pages.diagram_marks(this, machines)
        for key in [key for key in self.marks if key not in marks]:
            self.marks.pop(key).removeFromSuperlayer()
            self.lit.pop(key, None)
        sides = {machine["key"]: machine["side"] for machine in machines}
        for key, (frame, tone) in marks.items():
            layer = self._mark_layer(key)
            if tone is not None:
                theme.tint(layer, background=self.TONES[tone])
            # The chosen machine's ways on top where two machines' marks meet.
            layer.setZPosition_(1.0 if tone in ("chosen", "track") else 0.0)
            self._mark(key, layer, frame, tone, sides[key[0]] if key[1] != "corner" else None, animate)
        self.notch.setFrame_(_rect(pages.notch_mark(this)))
        self.notch.setHidden_(not has_notch)
        lit_notch = has_notch and notch is not None
        self.notch.setBorderWidth_(1.5 if lit_notch else 0)
        theme.tint(self.notch, border=self.TONES[notch] if lit_notch else "signal",
                   background=("signal", 0.25 if notch == "chosen" else 0.12) if lit_notch else "ground")
        shortcut = shortcut and bool(key_text)
        self.key_label.setString_(key_text)
        self.key_how.setString_(key_how)
        top = bounds.height - legend
        self.key.setFrame_(((12, top), (width, 24)))
        self.key_label.setFrame_(((0, (24 - line) / 2), (width, line)))
        how_left = 12 if stacked else 12 + width + 8
        how_top = top + 26 if stacked else top + (24 - line) / 2
        self.key_how.setFrame_(((how_left, how_top), (min(how, bounds.width - 12 - how_left), line)))
        for layer in (self.key, self.key_how):
            layer.setOpacity_(1.0 if shortcut else 0.0)
        # The machines with no side, on the key cap's line, from wherever the legend ends.
        start = how_left + how + 16 if shortcut else 12
        self.not_placed.setString_(pages.not_placed(machines))
        self.not_placed.setFrame_(((min(start, bounds.width - 12), how_top), (max(0, bounds.width - 12 - start), line)))
        Quartz.CATransaction.commit()

    @objc.python_method
    def _mark(self, key, layer, frame, tone, side, animate):
        """Places a mark; switched on or newly lit while moving, it grows out from its middle as
        it fades in. A mark with no frame (its machine has no side) is not drawn."""
        on = tone is not None and frame is not None
        # The side is part of the state: moved to another side, a mark grows in afresh there, which
        # reads far better than a strip stretching across the screen from one side to the other.
        state = (on, tone, side)
        was = self.lit.get(key)
        self.lit[key] = state
        if frame is None:
            layer.setOpacity_(0.0)
            return
        if not (on and was != state and animate):
            layer.setFrame_(_rect(frame))
            layer.setOpacity_(1.0 if on else 0.0)
            return
        # An implicit animation would start from the prior frame, not the collapsed mark.
        start = _collapsed(frame, side) if side else (frame[0] + frame[2] / 2, frame[1] + frame[3] / 2, 0, 0)
        motion.transaction(False)
        layer.setFrame_(_rect(frame))
        layer.setOpacity_(1.0)
        Quartz.CATransaction.commit()
        x, y, w, h = frame
        sx, sy, sw, sh = start
        for key, old, new in (
            ("bounds", AppKit.NSValue.valueWithRect_(((0, 0), (sw, sh))), AppKit.NSValue.valueWithRect_(((0, 0), (w, h)))),
            ("position", AppKit.NSValue.valueWithPoint_((sx + sw / 2, sy + sh / 2)), AppKit.NSValue.valueWithPoint_((x + w / 2, y + h / 2))),
            ("opacity", 0.0, 1.0),
        ):
            grow = Quartz.CABasicAnimation.animationWithKeyPath_(key)
            grow.setFromValue_(old)
            grow.setToValue_(new)
            grow.setDuration_(motion.DURATION)
            grow.setTimingFunction_(motion.timing())
            layer.addAnimation_forKey_(grow, key)
        if not (on and was != state and animate):
            layer.setFrame_(_rect(frame))
        layer.setOpacity_(1.0 if on else 0.0)


def outcome_for_tile(state, crosses, is_own=False):
    if is_own:
        return ""
    if state == "overlap":
        return tr("Overlaps")
    if state in ("gap", "between", "set-elsewhere", "set_elsewhere"):
        return tr("Drag to touch")
    if not crosses:
        return tr("Edge off")
    return tr("Crosses")


class AtlasAccessibleElement(AppKit.NSObject):
    def initWithCanvas_key_kind_(self, canvas, key, kind):
        self = objc.super(AtlasAccessibleElement, self).init()
        if self is None:
            return None
        self.canvas, self.key, self.kind = canvas, key, kind
        return self

    def accessibilityRole(self):
        if self.kind == "cycle":
            return AppKit.NSAccessibilityCheckBoxRole
        if self.kind == "segment_handle":
            return AppKit.NSAccessibilitySliderRole
        return AppKit.NSAccessibilityButtonRole

    def accessibilityLabel(self):
        if self.kind == "recentre":
            if self.canvas._can_recentre_tile():
                name = self.canvas.labels.get(self.canvas.selected, tr("computer"))
                return tr("Recentre {name}").format(name=name)
            return tr("Fit")
        if self.kind == "segment":
            return self.canvas._segment_accessibility_label(self.key)
        if self.kind == "segment_handle":
            return self.canvas._handle_accessibility_label(self.key)
        name = self.canvas.labels.get(self.key, tr("an unknown computer"))
        if self.kind == "cycle":
            return tr("{name}, In the shortcut's cycle").format(name=name)
        word = self.canvas.tile_words.get(self.key)
        return tr("{name}, {status}").format(name=name, status=word) if word else name

    def accessibilityValue(self):
        if self.kind == "cycle":
            return self.canvas.cycle.get(self.key, True) is True
        if self.kind == "segment":
            return tr("Selected") if self.canvas.segment_focus == ("segment", *self.key) else ""
        if self.kind == "segment_handle":
            return self.canvas._handle_accessibility_value(self.key)
        return tr("Selected") if self.canvas.selected == self.key else ""

    def accessibilityHelp(self):
        if self.kind == "segment":
            return tr("Return to edit, S to split, Delete to merge")
        if self.kind == "segment_handle":
            return tr("Arrow keys to resize, Delete to merge")
        if self.kind == "tile" and self.canvas._can_resize(self.key):
            return tr("Drag a corner to resize, or use Option and the arrow keys.")
        return ""

    def accessibilityParent(self):
        return self.canvas

    def accessibilityFrame(self):
        if self.kind == "recentre":
            return self.canvas._recentre_screen_frame()
        if self.kind == "segment":
            return self.canvas._segment_screen_frame(self.key)
        if self.kind == "segment_handle":
            return self.canvas._handle_screen_frame(self.key)
        frames, _scale = self.canvas._map()
        frame = frames.get(self.key)
        if frame is None:
            return AppKit.NSZeroRect
        if self.kind == "cycle":
            frame = self.canvas._cycle_hit_rect(frame)
        rect = AppKit.NSMakeRect(*frame)
        window = self.canvas.window()
        if window is None:
            return rect
        return window.convertRectToScreen_(self.canvas.convertRect_toView_(rect, None))

    def accessibilityPerformPress(self):
        if self.kind == "recentre":
            self.canvas.recentre_selected()
            return True
        if self.kind == "segment":
            self.canvas._activate_segment_key(self.key)
            return True
        if self.kind == "segment_handle":
            self.canvas.set_segment_focus(("handle", *self.key))
            return True
        if self.kind == "cycle":
            self.canvas.toggle_cycle(self.key)
        else:
            self.canvas.select_tile(self.key)
        return True

    def accessibilityPerformShowMenu(self):
        return self.kind == "tile" and self.canvas.show_menu_for(self.key)

    def accessibilityPerformIncrement(self):
        if self.kind == "segment_handle":
            self.canvas._nudge_handle(self.key, edge_segments.SNAP_STEP)
            return True
        return False

    def accessibilityPerformDecrement(self):
        if self.kind == "segment_handle":
            self.canvas._nudge_handle(self.key, -edge_segments.SNAP_STEP)
            return True
        return False


class AtlasCanvas(AppKit.NSView):
    """Interactive map of machine tiles; geometry stays in the shared core layout units."""

    HEIGHT = 260.0
    INSET = 14.0
    # (machine, display or None) -> whether the Map's padlock holds that screen, or any of the machine's.
    locked_at = None

    @staticmethod
    def snap_radius_for_scale(scale):
        return 12 / max(float(scale), 0.01)

    def isFlipped(self):
        return True

    @objc.python_method
    def setup(self):
        self.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.heightAnchor().constraintEqualToConstant_(self.HEIGHT).setActive_(True)
        self.setWantsLayer_(True)
        theme.tint(self.layer(), background="well", border="edge")
        self.layer().setBorderWidth_(1)
        self.layer().setCornerRadius_(4)
        self.layer().setMasksToBounds_(True)
        self.tiles = {}
        self.viewport = MapViewport()
        self.states = {}
        self.labels = {}
        self.display_labels = {}
        self.tile_words = {}
        self.machine_picker = False
        self.read_only = False
        self.arranging = True
        self.easy_mode = True
        self.advanced_edges = False
        self.identifying = False
        self.screen_names = {}
        self.on_screen_rename = None
        self.on_segment_click = None
        self.on_segment_split = None
        self.on_segment_resize = None
        self.on_segment_merge = None
        self.on_segment_focus = None
        self.segment_layers = []
        self.segment_handle_layers = []
        self.segment_split_layer = None
        self.segment_drag_badge = None
        self.segment_hover = None
        self.segment_focus = None
        self.segment_drag = None
        self.segment_press = None
        self.segment_press_point = None
        self._segment_hit_cache = {"segments": [], "handles": [], "split": None}
        self.fixed_machine_id = ""
        self.older = set()
        self.selected = None
        self.own_id = ""
        self.cycle = {}
        self.cycle_enabled = False
        self.keyboard_focus = False
        self.hovered = None
        self.hover_edge = None
        self.active_edge = None
        self.easy_press = None
        self.easy_press_point = None
        self.on_easy_click = None
        self._context_menu_targets = []
        self.outcome_pill_layers = {}
        self.perimeter_tick_layers = []
        self.perimeter_highlight_layer = Quartz.CAShapeLayer.layer()
        self.perimeter_highlight_layer.setFillColor_(AppKit.NSColor.clearColor().CGColor())
        self.perimeter_highlight_layer.setLineCap_(Quartz.kCALineCapRound)
        self.perimeter_highlight_layer.setLineWidth_(5)
        self.perimeter_highlight_layer.setZPosition_(26)
        self.perimeter_highlight_layer.setHidden_(True)
        self.layer().addSublayer_(self.perimeter_highlight_layer)
        self.perimeter_corner_layers = []
        self.focus_layer = _box(None, "ink_2", 4)
        self.focus_layer.setBorderWidth_(2)
        self.focus_layer.setHidden_(True)
        self.layer().addSublayer_(self.focus_layer)
        self.focus_layers = [self.focus_layer]
        self.layer_for_tile = {}
        self.display_layers = {}
        self.display_number_layers = {}
        self.label_for_tile = {}
        self.state_for_tile = {}
        self.outcome_for_tile = {}
        self.dot_for_tile = {}
        self.cycle_for_tile = {}
        self.resize_layers = {}
        self.accessible_elements = {}
        self.contact_layers = {}
        self.seam_segments = []
        self.mark_layers = {}
        self.desk_zone_layers = {}
        self.desk_zone_document = desk_zones.empty()
        self.corner_halo_layers = {}
        self.wrap_layers = {}
        self.recentre_layer = _box("panel", None, 4)
        self.recentre_label = _text_layer(theme.TYPE["note"], "ink_3")
        self.recentre_layer.addSublayer_(self.recentre_label)
        self.recentre_layer.setHidden_(True)
        self.recentre_layer.setZPosition_(22)
        self.layer().addSublayer_(self.recentre_layer)
        self.recentre_hovered = False
        self.snap_ghost = Quartz.CAShapeLayer.layer()
        self.snap_ghost.setFillColor_(AppKit.NSColor.clearColor().CGColor())
        self.snap_ghost.setStrokeColor_(theme.cg("signal"))
        self.snap_ghost.setLineWidth_(1)
        self.snap_ghost.setLineDashPattern_([4, 3])
        self.snap_ghost.setOpacity_(0.4)
        self.snap_ghost.setLineCap_(Quartz.kCALineCapRound)
        self.snap_ghost.setHidden_(True)
        self.layer().addSublayer_(self.snap_ghost)
        self.snap_seam = Quartz.CAShapeLayer.layer()
        self.snap_seam.setFillColor_(AppKit.NSColor.clearColor().CGColor())
        self.snap_seam.setStrokeColor_(theme.cg("signal"))
        self.snap_seam.setLineWidth_(4)
        self.snap_seam.setLineCap_(Quartz.kCALineCapRound)
        self.snap_seam.setOpacity_(0.5)
        self.snap_seam.setHidden_(True)
        self.layer().addSublayer_(self.snap_seam)
        self.guide_layers = []
        self.grid_layers = []
        self.dragging = None
        self.third_pressed = None
        self.third_layers = {}
        self.on_layout_change = None
        self.on_select = None
        self.on_third = None
        self.on_rename = None
        self.on_cycle_change = None
        self.on_leave_out = None
        self.on_screen_lock = None
        self.padlocks = {}
        self.padlock_targets = {}
        self.padlock_states = {}
        self.on_tool_reset = None
        self.clear_mode = False
        self.on_clear_drawing = None
        self.reset_mode = False
        self.on_reset_zones = None
        self.reduced_motion = False
        self.last_announcement = ""
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
        self.setAccessibilityLabel_(tr("Whole desk layout"))
        return self

    def acceptsFirstResponder(self):
        return True

    def resignFirstResponder(self):
        self.keyboard_focus = False
        self._draw(False)
        return True

    @objc.python_method
    def refresh_keyboard_focus(self):
        from widgets import keyboard_focus_visible

        self.keyboard_focus = keyboard_focus_visible(self)
        self._draw(False)

    @objc.python_method
    def show_layout(self, tiles, states, labels, own_id, selected, cycle=None, cycle_enabled=False,
                    older=(), animate=False, tile_words=None, machine_picker=False, read_only=False,
                    fixed_machine_id=None, display_labels=None):
        """`own_id` anchors the viewed machine's seams; picker mode includes it in selection."""
        cycle = dict(cycle or {})
        older = set(older)
        tile_words = dict(tile_words or {})
        fixed_machine_id = own_id if fixed_machine_id is None else fixed_machine_id
        display_labels = display_labels or {}
        if (tiles == self.tiles and states == self.states and labels == self.labels
                and own_id == self.own_id and selected == self.selected
                and cycle == self.cycle and bool(cycle_enabled) == self.cycle_enabled
                and older == self.older and tile_words == self.tile_words
                and bool(machine_picker) == self.machine_picker and bool(read_only) == self.read_only
                and fixed_machine_id == self.fixed_machine_id):
            if display_labels == self.display_labels:
                return
        self.tiles = copy.deepcopy(tiles)
        self.states = copy.deepcopy(states)
        self.labels = dict(labels)
        self.display_labels = copy.deepcopy(display_labels)
        self.own_id = own_id
        if selected != self.selected:
            self.last_announcement = ""
        self.selected = selected
        self.cycle = cycle
        self.cycle_enabled = bool(cycle_enabled)
        self.older = older
        self.tile_words = tile_words
        self.machine_picker = bool(machine_picker)
        self.read_only = bool(read_only)
        self.fixed_machine_id = fixed_machine_id
        if self.read_only:
            self.dragging = self.third_pressed = None
        for key in list(self.layer_for_tile):
            if key not in self.tiles:
                for layer in self.display_layers.pop(key, []):
                    layer.removeFromSuperlayer()
                for layer in self.display_number_layers.pop(key, []):
                    layer.removeFromSuperlayer()
                for layer in (self.layer_for_tile.pop(key), self.label_for_tile.pop(key),
                              self.state_for_tile.pop(key), self.outcome_for_tile.pop(key),
                              self.dot_for_tile.pop(key), self.cycle_for_tile.pop(key),
                              self.resize_layers.pop(key)):
                    layer.removeFromSuperlayer()
                pill = self.outcome_pill_layers.pop(key, None)
                if pill is not None:
                    pill.removeFromSuperlayer()
        self.setAccessibilityLabel_(self.last_announcement or self._description())
        self.setNeedsLayout_(True)
        self.setNeedsDisplay_(True)
        self._draw(animate and not self.reduced_motion)

    @objc.python_method
    def set_desk_zones(self, document):
        document = desk_zones.normalise(document)
        if document == self.desk_zone_document:
            return
        self.desk_zone_document = document
        self._draw(False)

    @objc.python_method
    def _description(self):
        parts = []
        for key, tile in self.tiles.items():
            label = self.labels.get(key, tr("an unknown computer"))
            state = self.states.get(key, {}).get("state")
            sentence = self.states.get(key, {}).get("sentence", "")
            if sentence:
                parts.append(sentence)
            elif self.machine_picker and key == self.own_id:
                parts.append(label)
            elif key == self.own_id:
                name = self.states.get(key, {}).get("machine_name")
                parts.append(tr("{label}, {name}, this Mac.").format(label=label, name=name) if name else
                             tr("{label}, this Mac.").format(label=label))
            else:
                status = self.states.get(key, {})
                outcome = (tr("Offline") if not status.get("linked") else
                           tr("Crosses") if status.get("crosses") else
                           tr("Edge off") if status.get("edge_off") else
                           outcome_for_tile(state, False))
                parts.append(tr("{label}, {outcome}.").format(label=label, outcome=outcome))
            if self.tile_words.get(key):
                parts.append(self.tile_words[key])
            if self._can_resize(key):
                parts.append(tr("{name}: drag a corner to resize, or use Option and the arrow keys.").format(name=label))
            if self.cycle_enabled and key != self.own_id:
                sentence = (tr("{name} is in the shortcut's cycle.") if self.cycle.get(key, True) else
                            tr("{name} is out of the shortcut's cycle."))
                parts.append(sentence.format(name=label))
        return " ".join(parts) or tr("No computers paired.")

    def accessibilityChildren(self):
        children = []
        for key in self.tiles:
            children.append(self.accessible_elements.setdefault(
                key, AtlasAccessibleElement.alloc().initWithCanvas_key_kind_(self, key, "tile")))
            if self.cycle_enabled and key != self.own_id:
                children.append(self.accessible_elements.setdefault(
                    (key, "cycle"), AtlasAccessibleElement.alloc().initWithCanvas_key_kind_(self, key, "cycle")))
        if self._show_recentre():
            children.append(self.accessible_elements.setdefault(
                "recentre", AtlasAccessibleElement.alloc().initWithCanvas_key_kind_(self, self.selected, "recentre")))
        children.extend(button for button in self.padlocks.values() if not button.isHidden())
        if self.advanced_edges and self.easy_mode and not self.read_only:
            for item in self._segment_hit_cache.get("segments", ()):
                seg_key = (item["display"], item["side"], item["index"])
                children.append(self.accessible_elements.setdefault(
                    ("segment", seg_key),
                    AtlasAccessibleElement.alloc().initWithCanvas_key_kind_(self, seg_key, "segment"),
                ))
            for item in self._segment_hit_cache.get("handles", ()):
                h_key = (item["display"], item["side"], item["boundary_index"])
                children.append(self.accessible_elements.setdefault(
                    ("segment_handle", h_key),
                    AtlasAccessibleElement.alloc().initWithCanvas_key_kind_(self, h_key, "segment_handle"),
                ))
        return children

    @objc.python_method
    def _focus_tile(self, key):
        self.selected = key
        # A click can change the resolution editor without reloading the map.
        # Replace the previous screen's announcement on the native view too.
        self.last_announcement = ""
        name = self.labels.get(key, tr("an unknown computer"))
        self.setAccessibilityLabel_(tr("Selected computer: {name}").format(name=name))

    @objc.python_method
    def select_tile(self, key):
        if key not in self.tiles or (key == self.own_id and not self.machine_picker):
            return
        self._focus_tile(key)
        if self.on_select:
            self.on_select(key)
        self._draw(False)

    @objc.python_method
    def reading_order(self):
        placed = sorted(((tile["y"] + tile["h"] / 2, tile["x"] + tile["w"] / 2,
                          tile["h"], key) for key, tile in self.tiles.items()
                         if self.machine_picker or key != self.own_id))
        rows = []
        for item in placed:
            if not rows or item[0] - rows[-1][0][0] > min(item[2], rows[-1][0][2]) / 2:
                rows.append([item])
            else:
                rows[-1].append(item)
        return [item[3] for row in rows for item in sorted(row, key=lambda entry: entry[1])]

    @objc.python_method
    def _is_locked(self, machine, display):
        return bool(machine is not None and callable(self.locked_at) and self.locked_at(machine, display))

    @objc.python_method
    def _locked(self, machine, display):
        """A locked screen neither moves nor takes zone edits here; say why instead."""
        if not self._is_locked(machine, display):
            return False
        boxes = self._lock_boxes(list(self._padlock_frames()))
        shown = any(box is not None and key[0] == machine and display in (None, key[1])
                    and self._is_screen_locked(*key) for key, box in boxes.items())
        self.announce(tr("This screen is locked. Unlock it with its padlock on the Map.") if shown else
                      tr("This screen is locked. Right-click it to unlock it."))
        return True

    @objc.python_method
    def announce(self, sentence):
        self.last_announcement = sentence
        self.setAccessibilityLabel_(sentence)
        AppKit.NSAccessibilityPostNotificationWithUserInfo(
            self, AppKit.NSAccessibilityAnnouncementRequestedNotification,
            {AppKit.NSAccessibilityAnnouncementKey: sentence,
             AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityMedium})

    @objc.python_method
    def announce_move(self, peer, tile, state):
        name = self.labels.get(peer, tr("an unknown computer"))
        own = self.tiles.get(self.own_id, {})
        side = "right of" if tile["x"] >= own.get("x", 0) + own.get("w", 0) else \
            "left of" if tile["x"] + tile["w"] <= own.get("x", 0) else \
            "below" if tile["y"] >= own.get("y", 0) + own.get("h", 0) else "above"
        thirds = state.get("thirds", [])
        map_state = state.get("state")
        if not state.get("crosses") and core_ways._rect_contact(own, tile) is None:
            map_state = "gap"
        outcome = outcome_for_tile(map_state, state.get("crosses"))
        if len(thirds) == 1:
            # Translators: {third} is one of the three sections along an edge.
            sentence = tr("{name}, {side} This Mac, {third} third. {outcome}.")
            position = tr(POSITION_WORDS[side])
            third = tr(THIRD_WORDS[thirds[0]])
            self.announce(sentence.format(name=name, side=position, third=third, outcome=outcome))
        else:
            sentence = tr("{name}, {side} This Mac. {outcome}.")
            position = tr(POSITION_WORDS[side])
            self.announce(sentence.format(name=name, side=position, outcome=outcome))

    @objc.python_method
    def announce_resize(self, key):
        name = self.labels.get(key, tr("an unknown computer"))
        self.announce(tr("{name} resized.").format(name=name))

    @objc.python_method
    def _commit_resize(self, key):
        if self.on_layout_change:
            self.on_layout_change(self.tiles, key, snap=False)
        else:
            self.announce_resize(key)

    @objc.python_method
    def _layer(self, key):
        if key not in self.layer_for_tile:
            tile = _box("panel", "rule", 4)
            title = _text_layer(theme.TYPE["body"], "ink")
            title.setFont_(theme.font(theme.TYPE["body"], 600))
            state = _text_layer(theme.TYPE["eyebrow"], "ink_3")
            outcome = _text_layer(theme.TYPE["note"], "ink_2")
            dot = _box("signal", None, 3)
            cycle = _box("well", "edge", 3)
            check = Quartz.CAShapeLayer.layer()
            # The sublayer inherits the view's flipped geometry, so the tick is authored y-down.
            path = Quartz.CGPathCreateMutable()
            Quartz.CGPathMoveToPoint(path, None, 4.5, 8.5)
            Quartz.CGPathAddLineToPoint(path, None, 7, 11)
            Quartz.CGPathAddLineToPoint(path, None, 11.5, 5)
            check.setPath_(path)
            check.setFillColor_(AppKit.NSColor.clearColor().CGColor())
            theme.tint(check, stroke="ground")
            check.setLineWidth_(1.8)
            check.setLineCap_(Quartz.kCALineCapRound)
            check.setLineJoin_(Quartz.kCALineJoinRound)
            check.setFrame_(((0, 0), (CYCLE_BOX, CYCLE_BOX)))
            check.setAnchorPoint_((0, 0))
            check.setPosition_((0, 0))
            check.setHidden_(True)
            cycle.addSublayer_(check)
            grip = Quartz.CAShapeLayer.layer()
            grip.setFillColor_(AppKit.NSColor.clearColor().CGColor())
            grip.setLineWidth_(1.5)
            grip.setLineCap_(Quartz.kCALineCapRound)
            grip.setZPosition_(23)
            grip.setHidden_(True)
            self.layer().addSublayer_(tile)
            self.layer().addSublayer_(title)
            self.layer().addSublayer_(state)
            self.layer().addSublayer_(outcome)
            self.layer().addSublayer_(dot)
            self.layer().addSublayer_(cycle)
            self.layer().addSublayer_(grip)
            self.layer_for_tile[key] = tile
            self.label_for_tile[key] = title
            self.state_for_tile[key] = state
            self.outcome_for_tile[key] = outcome
            self.dot_for_tile[key] = dot
            self.cycle_for_tile[key] = cycle
            self.resize_layers[key] = grip
        return (self.layer_for_tile[key], self.label_for_tile[key], self.state_for_tile[key],
                self.outcome_for_tile[key], self.dot_for_tile[key], self.cycle_for_tile[key])

    @staticmethod
    def _title_top(frame):
        if frame[3] < 32:
            return frame[1] + 11
        if frame[3] < 44:
            return frame[1] + max(12, frame[3] - 21)
        return frame[1] + (4 if frame[3] < 56 else 10)

    @objc.python_method
    def _shows_cycle(self, key):
        if not self.cycle_enabled or key == self.own_id:
            return False
        frames, _ = self._map()
        return key in frames and min(frames[key][2:]) >= 30

    @objc.python_method
    def _label_frame(self, key, frame):
        """The part of a tile its words may use: a tile with several displays puts them over the
        first, so the name and state never run across the divider into the next display."""
        screens = self._screen_frames(key)
        return min(screens, key=lambda screen: (screen[0], screen[1])) if screens else frame

    @objc.python_method
    def _screen_frames(self, key):
        # Hidden layers survive display removal and must not remain interactive.
        layers = [layer for layer in self.display_layers.get(key) or () if not layer.isHidden()]
        if len(layers) < 2:
            return []
        return [(layer.frame().origin.x, layer.frame().origin.y,
                 layer.frame().size.width, layer.frame().size.height) for layer in layers]

    @objc.python_method
    def _tile_overlays(self, key):
        return tuple(self.display_number_layers.get(key, ()))

    @objc.python_method
    def _title_rect(self, key, frame):
        frame = self._label_frame(key, frame)
        return _beside_tile_overlays(self._title_without_numbers(key, frame), self._tile_overlays(key))

    @objc.python_method
    def _is_screen_locked(self, computer, display):
        return bool(computer and callable(self.locked_at) and self.locked_at(computer, display))

    @objc.python_method
    def _title_without_numbers(self, key, frame):
        x, y, width, height = frame
        pad = 12.0 if width >= 76 else 6.0
        if height < 32:
            return x + 5, self._title_top(frame), max(1, width - 10), max(1, height - 12)
        if not self._shows_cycle(key):
            return x + pad, self._title_top(frame), max(1, width - 2 * pad), 20
        if 44 <= height < 56:
            return x + pad, y + 4, max(1, width - 2 * pad), 20
        room = max(8 + CYCLE_BOX + 6, pad)
        label = self.labels.get(key, tr("an unknown computer"))
        if height >= 56 and _text_width(label, theme.font(theme.TYPE["body"], 600)) <= width - 2 * room:
            return x + room, self._title_top(frame), width - 2 * room, 20
        right_edge = self._cycle_box(frame)[0] - 6
        return x + pad, self._title_top(frame), max(1, right_edge - x - pad), 20

    @staticmethod
    def _cycle_box(frame):
        """The shortcut-cycle tick: its own column at the right end of the name's line, or in the
        bottom-right corner of a tile 44 to 56pt tall, under the name."""
        x, y, width, height = frame
        if height < 32:
            return x + width - 15, y + 1, 10, 10
        if 44 <= height < 56:
            return x + width - 8 - CYCLE_BOX, y + height - 4 - CYCLE_BOX, CYCLE_BOX, CYCLE_BOX
        return x + width - 8 - CYCLE_BOX, AtlasCanvas._title_top(frame) + 10 - CYCLE_BOX / 2, CYCLE_BOX, CYCLE_BOX

    @staticmethod
    def _cycle_hit_rect(frame):
        x, y, width, height = AtlasCanvas._cycle_box(frame)
        return x - 4, y - 4, width + 8, height + 8

    @objc.python_method
    def _can_resize(self, key):
        tile = self.tiles.get(key)
        state = self.states.get(key, {})
        return (tile is not None and not self.read_only and not self.machine_picker
                and not any(tile.get(flag) or state.get(flag) for flag in ("left_out", "shelved", "dormant"))
                and tile.get("in_use") is not False and state.get("in_use") is not False
                and (key == self.fixed_machine_id or not tile.get("display_offsets")))

    @objc.python_method
    def _resize_frame(self, key, frame):
        screens = self._screen_frames(key)
        return max(screens, key=lambda screen: (screen[0] + screen[2], screen[1] + screen[3]), default=frame)

    @staticmethod
    def _resize_rect(frame):
        x, y, width, height = frame
        size = min(RESIZE_GRIP, width, height)
        return x + width - size, y + height - size, size, size

    @objc.python_method
    def _resize_hit(self, point):
        # An edge third's 5 px band wins over a grip it overlaps, as on the PC map.
        if self._third_hit(point):
            return None
        frames, _scale = self._map()
        display_owner, _display = self.display_at(point)
        for key, frame in reversed(list(frames.items())):
            # Only the tile whose grip is drawn (selected or hovered) answers, as on the PC map.
            if (not self._can_resize(key) or key not in (self.selected, self.hovered)
                    or (display_owner is not None and display_owner != key)):
                continue
            resize_frame = self._resize_frame(key, frame)
            if min(resize_frame[2:]) < 2 * RESIZE_GRIP:
                continue
            x, y, width, height = self._resize_rect(resize_frame)
            # A tile drawn smaller than the grip has its whole grip inside the band of the side it
            # shares; the hit area keeps the full grip size, reaching out past the corner.
            if x <= point.x <= x + max(width, RESIZE_GRIP) and y <= point.y <= y + max(height, RESIZE_GRIP):
                return key
        return None

    @staticmethod
    def _resize_cursor():
        cursor = getattr(AppKit.NSCursor, "resizeNorthWestSouthEastCursor", None)
        return cursor() if cursor is not None else AppKit.NSCursor.crosshairCursor()

    @objc.python_method
    def _map(self):
        width, height = self.bounds().size.width, self.bounds().size.height
        if not self.tiles or width <= 0 or height <= 0:
            self.viewport.geometry = None
            self.viewport.reset()
            return {}, 1.0
        if self.dragging is not None and all(key in self.dragging for key in ("scale", "map_x", "map_y")):
            scale = self.dragging["scale"]
            offset_x, offset_y = self.dragging["map_x"], self.dragging["map_y"]
            return {key: (tile["x"] * scale + offset_x, tile["y"] * scale + offset_y,
                          tile["w"] * scale, tile["h"] * scale)
                    for key, tile in self.tiles.items()}, scale
        panels = [frame for key in sorted(self.tiles) for frame in core_ways._display_frames(self.tiles[key])]
        cx, cy, _, _, scale, ox, oy = self.viewport.fit(
            [(f["x"], f["y"], f["w"], f["h"]) for f in panels], width, height,
            *map_viewport.room(width, height, self.INSET, 31 + self.INSET))
        offset_x, offset_y = ox - cx * scale, oy - cy * scale
        frames = {key: (tile["x"] * scale + offset_x, tile["y"] * scale + offset_y,
                        tile["w"] * scale, tile["h"] * scale)
                  for key, tile in self.tiles.items()}
        return frames, scale

    @objc.python_method
    def fit_map(self):
        self.viewport.reset()
        self._draw(False)

    @objc.python_method
    def _zoom_at(self, event, delta):
        if self.dragging is not None or self.segment_drag is not None:
            return
        self._map()
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        size = self.bounds().size
        self.viewport.zoom_at(point.x, point.y, size.width, size.height, delta)
        self._draw(False)

    def scrollWheel_(self, event):
        self._zoom_at(event, event.scrollingDeltaY() / (180 if event.hasPreciseScrollingDeltas() else 5))

    def magnifyWithEvent_(self, event):
        self._zoom_at(event, math.log(max(0.01, 1 + event.magnification())))

    @objc.python_method
    def set_clear_mode(self, enabled):
        self.clear_mode = bool(enabled) and not self.read_only
        if self.clear_mode:
            self.reset_mode = False
        self.setNeedsDisplay_(True)

    @objc.python_method
    def set_reset_mode(self, enabled):
        self.reset_mode = bool(enabled) and not self.read_only
        if self.reset_mode:
            self.set_clear_mode(False)
        self.setNeedsDisplay_(True)

    def layout(self):
        objc.super(AtlasCanvas, self).layout()
        if self.tiles:
            self._draw(False)

    @objc.python_method
    def set_arranging(self, arranging):
        self.arranging = bool(arranging)
        self.place_padlocks()

    @objc.python_method
    def set_easy_mode(self, enabled):
        self.easy_mode = bool(enabled)
        if not self.easy_mode:
            self.hover_edge = None
            self.active_edge = None
            self.segment_hover = None
            self.segment_drag = None
        self.place_padlocks()
        self._draw(False)

    @objc.python_method
    def set_advanced_edges(self, enabled):
        enabled = bool(enabled)
        if enabled == self.advanced_edges:
            return
        self.advanced_edges = enabled
        self.segment_hover = None
        self.segment_drag = None
        self.segment_press = None
        if not self.advanced_edges:
            self.segment_focus = None
        self._draw(False)

    @objc.python_method
    def set_screen_names(self, names):
        cleaned = {tuple(k): str(v) for k, v in (names or {}).items() if v}
        if cleaned == self.screen_names:
            return
        self.screen_names = cleaned
        self._draw(False)

    @objc.python_method
    def set_segment_focus(self, focus, *, notify=True):
        if focus == self.segment_focus:
            return
        self.segment_focus = focus
        if notify and callable(self.on_segment_focus):
            self.on_segment_focus(focus)
        self._draw(False)

    @objc.python_method
    def _screen_name(self, computer, display):
        return self.screen_names.get((computer, str(display)), "")

    @objc.python_method
    def _screen_label(self, computer, display, number):
        return self._screen_name(computer, display) or tr("Screen {number}").format(number=number)

    @objc.python_method
    def set_identifying(self, active):
        active = bool(active)
        if active != self.identifying:
            self.identifying = active
            self._draw(False)

    @objc.python_method
    def set_active_edge(self, active):
        if active != self.active_edge:
            self.active_edge = active
            self._draw(False)

    @objc.python_method
    def _own_screen_entries(self, frames=None):
        if frames is None:
            frames, _scale = self._map()
        if self.own_id not in frames or self.own_id not in self.tiles:
            return []
        tile = self.tiles[self.own_id]
        frame = frames[self.own_id]
        screens = core_ways._display_frames(tile) if tile.get("displays") else []
        if len(screens) > 1:
            scale_x = frame[2] / tile["w"]
            scale_y = frame[3] / tile["h"]
            out = []
            for screen in screens:
                sx = screen["x"] * scale_x + frame[0] - tile["x"] * scale_x + 2
                sy = screen["y"] * scale_y + frame[1] - tile["y"] * scale_y + 2
                sw = max(1, screen["w"] * scale_x - 4)
                sh = max(1, screen["h"] * scale_y - 4)
                out.append((str(screen["display"]), (sx, sy, sw, sh)))
            return out
        key = str(next(iter(tile.get("displays") or {"0": {}}), "0"))
        return [(key, frame)]

    @objc.python_method
    def _easy_edge_at(self, point):
        if (not self.easy_mode or self.read_only
                or self.clear_mode or self.reset_mode):
            return None
        frames, _scale = self._map()
        entries = self._own_screen_entries(frames)
        notch = self.states.get(self.own_id, {}).get("notch_span")
        notch_hit = None
        corner_hit = None
        edge_hit = None
        for display, (rx, ry, rw, rh) in entries:
            if notch and str(notch[0]) == str(display):
                n_low, n_high = rx + notch[1] * rw, rx + notch[2] * rw
                if n_low - 6 <= point.x <= n_high + 6 and abs(point.y - ry) <= 10:
                    notch_hit = (abs(point.y - ry), (display, "notch", "notch", None))
                    continue
            for cname, (vx, vy) in (
                ("top_left", (rx, ry)),
                ("top_right", (rx + rw, ry)),
                ("bottom_left", (rx, ry + rh)),
                ("bottom_right", (rx + rw, ry + rh)),
            ):
                dist = abs(point.x - vx) + abs(point.y - vy)
                if dist <= 10.0 and (corner_hit is None or dist < corner_hit[0]):
                    corner_hit = (dist, (display, "corner", cname, None))
            if corner_hit is not None:
                continue
            if not (rx - 3.5 <= point.x <= rx + rw + 3.5 and ry - 3.5 <= point.y <= ry + rh + 3.5):
                continue
            for side, dist, signed_in in (
                ("left", abs(point.x - rx), point.x - rx),
                ("right", abs(point.x - (rx + rw)), (rx + rw) - point.x),
                ("top", abs(point.y - ry), point.y - ry),
                ("bottom", abs(point.y - (ry + rh)), (ry + rh) - point.y),
            ):
                if signed_in < -3.5 or signed_in > 9.0:
                    continue
                frac = (point.y - ry) / max(1.0, rh) if side in ("left", "right") else (point.x - rx) / max(1.0, rw)
                if -0.02 <= frac <= 1.02:
                    clamped = max(0.0, min(1.0, frac))
                    part = "start" if clamped < 1 / 3 else "middle" if clamped < 2 / 3 else "end"
                    if edge_hit is None or dist < edge_hit[0]:
                        edge_hit = (dist, (display, "edge", side, part))
        if notch_hit is not None:
            return notch_hit[1]
        if corner_hit is not None:
            return corner_hit[1]
        return edge_hit[1] if edge_hit is not None else None

    @objc.python_method
    def place_padlocks(self):
        from edge_tools import place_tile_padlocks

        rows = list(self._padlock_frames())
        place_tile_padlocks(self, rows, self.locked_at or (lambda *_args: False), self._lock_boxes(rows))

    @objc.python_method
    def _shows_lock(self, key):
        if not callable(self.on_screen_lock):
            return False
        return self._is_screen_locked(*key) if self.read_only else True

    @objc.python_method
    def screen_caption(self, computer, display):
        name = self.labels.get(computer, tr("Computer"))
        if not display:
            return name
        numbers = identify_screens.display_numbers(self.tiles.get(computer, {}))
        return f"{name}, {self._screen_label(computer, display, numbers.get(display, 1))}"

    @objc.python_method
    def _grip_box(self, key):
        if not self._can_resize(key) or key not in (self.selected, self.hovered):
            return None
        frames, _scale = self._map()
        frame = self._resize_frame(key, frames[key])
        return self._resize_rect(frame) if min(frame[2:]) >= 2 * RESIZE_GRIP else None

    @objc.python_method
    def _lock_boxes(self, rows):
        boxes = {}
        for computer, display, _machine, _screen, rect in rows:
            key, foot = (computer, display), map_viewport.LOCK_MARGIN
            boxes[key] = None
            if not self._shows_lock(key):
                continue
            taken = []
            if len(self.tiles[computer].get("displays") or {}) > 1:
                x, y, width, height = rect
                inset = min(2, width / 4, height / 4)
                rect = x + inset, y + inset, width - 2 * inset, height - 2 * inset
                top, fits = map_viewport.names_top(rect[2], rect[3], SCREEN_NAMES, 25.0 if rect[3] >= 56 else 0.0, True)
                if not fits:
                    continue
                below = rect[1] + top + SCREEN_NAMES
                taken.append((rect[0] + 5, rect[1] + rect[3] - 23, 20, 18))
            else:
                below = rect[1] + 51
                if self.states.get(computer, {}).get("in_use") is False:
                    foot = 24
            grip = self._grip_box(computer)
            if grip is not None:
                taken.append(grip)
            boxes[key] = map_viewport.lock_box(rect, below, foot, taken)
        return boxes

    @objc.python_method
    def _padlock_frames(self):
        frames, scale = self._map()
        for computer, tile in self.tiles.items():
            if computer not in frames:
                continue
            frame = frames[computer]
            map_x = frame[0] - tile["x"] * scale
            map_y = frame[1] - tile["y"] * scale
            numbers = identify_screens.display_numbers(tile)
            for screen in core_ways._display_frames(tile):
                display = screen.get("display") or "0"
                rect = (screen["x"] * scale + map_x, screen["y"] * scale + map_y,
                        screen["w"] * scale, screen["h"] * scale)
                yield (computer, display, self.labels.get(computer, tr("Computer")),
                       self._screen_label(computer, display, numbers.get(display, 1)), rect)

    @objc.python_method
    def padlock_pressed(self, computer, display):
        if self.read_only:
            return
        if callable(self.on_screen_lock):
            self.on_screen_lock(computer, display)
        self.place_padlocks()
        self.setNeedsDisplay_(True)

    @objc.python_method
    def resistance_segments(self):
        frames, scale = self._map()
        if self.own_id not in frames:
            return []
        x, y, _width, _height = frames[self.own_id]
        own = self.tiles[self.own_id]

        def project(point):
            return (x + (point[0] - own["x"]) * scale, y + (point[1] - own["y"]) * scale)

        excluded = {key for key, state in self.states.items()
                    if state.get("in_use") is False or state.get("shelved") or state.get("left_out")}
        return [(key, project(start), project(end))
                for key, start, end in crossing_resistance.segments(self.tiles, self.own_id, excluded)]

    @objc.python_method
    def _draw_resistance(self):
        for layer in getattr(self, "resistance_layers", ()):
            layer.removeFromSuperlayer()
        self.resistance_layers = []
        editor = getattr(self, "resistance_editor", None)
        if editor is None or not editor.editing:
            return
        for key, (x1, y1), (x2, y2) in self.resistance_segments():
            line = Quartz.CALayer.layer()
            line.setFrame_(((x1 - 1, y1 - 1), (max(2, x2 - x1), max(2, y2 - y1))))
            theme.tint(line, background="signal" if key in editor.selection else "ink_2")
            label = _text_layer(theme.TYPE["small"], "ink")
            value = editor.value(key)
            text = tr("Off") if value is None else f"{value} px"
            width = 46
            if value is None:
                width = max(width, math.ceil(_text_width(text, theme.font(theme.TYPE["small"], 500))) + 8)
            label.setString_(text)
            x, y = x1 + (x2 - x1) * 0.68 - width / 2, y1 + (y2 - y1) * 0.68 - 9
            if x1 == x2 and any(
                    not badge.isHidden() and AppKit.NSIntersectsRect(((x, y), (width, 18)), badge.frame())
                    for badge in self._tile_overlays(self.own_id)):
                y = y1 - 14
            label.setFrame_(((x, y), (width, 18)))
            theme.tint(label, foreground="ink", background="panel")
            for layer in (line, label):
                layer.setZPosition_(1000)
                self.layer().addSublayer_(layer)
                self.resistance_layers.append(layer)

    @objc.python_method
    def _draw(self, animate):
        frames, _scale = self._map()
        if not frames:
            return
        self.place_padlocks()
        motion.transaction(animate and motion.live(self))
        occupied = [AppKit.NSMakeRect(
            frame["x"] * _scale + frames[key][0] - self.tiles[key]["x"] * _scale,
            frame["y"] * _scale + frames[key][1] - self.tiles[key]["y"] * _scale,
            frame["w"] * _scale, frame["h"] * _scale)
            for key in frames for frame in core_ways._display_frames(self.tiles[key])]
        for key, frame in frames.items():
            tile, title, state_layer, outcome_layer, dot, cycle_layer = self._layer(key)
            state = self.states.get(key, {}).get("state", "")
            is_own = key == self.own_id
            inactive = self.states.get(key, {}).get("in_use") is False
            selected = key == self.selected
            elsewhere = (self.machine_picker and self.own_id != self.fixed_machine_id
                         and state in ("gap", "between", "set-elsewhere", "set_elsewhere"))
            gap = not elsewhere and state in ("gap", "set-elsewhere", "set_elsewhere", "between", "overlap")
            hover = key == self.hovered and not self.keyboard_focus
            _set_layer_frame_if_changed(tile, _rect(frame))
            border_width = 2 if selected and self.machine_picker else 1 if is_own else 2 if selected or gap else 1
            border = ("ink_2" if selected and self.machine_picker else "edge" if is_own else "ink_2" if selected else
                      "ink_3" if hover else "amber" if gap else "edge")
            fill = "well" if is_own else "panel"
            tile.setBorderWidth_(border_width)
            theme.tint(tile, background=fill, border=border)
            tile.setOpacity_(0.42 if inactive else 1.0)
            screens = core_ways._display_frames(self.tiles[key]) if self.tiles[key].get("displays") else []
            # Several screens are several tiles, each with its machine's name and its number. A
            # single box made them look like one computer with panes.
            separate = len(screens) > 1
            tile.setHidden_(separate)
            tile.setZPosition_(0)
            layers = self.display_layers.setdefault(key, [])
            while len(layers) < len(screens):
                screen_layer = Quartz.CALayer.layer()
                screen_layer.setBorderWidth_(1)
                screen_layer.setCornerRadius_(2)
                screen_layer.setMasksToBounds_(True)
                screen_layer.addSublayer_(_text_layer(theme.TYPE["small"], "ink_2", Quartz.kCAAlignmentLeft))
                # Directly above the tile, under its labels: a snapshot (cacheDisplayInRect) draws
                # sublayers in array order and ignores zPosition, so appended they hid the name.
                self.layer().insertSublayer_above_(screen_layer, layers[-1] if layers else tile)
                layers.append(screen_layer)
            screen_frames = []
            for index, layer in enumerate(layers):
                if index >= len(screens):
                    layer.setHidden_(True)
                    continue
                screen = screens[index]
                scale_x = frame[2] / self.tiles[key]["w"]
                scale_y = frame[3] / self.tiles[key]["h"]
                screen_frame = (screen["x"] * scale_x + frame[0] - self.tiles[key]["x"] * scale_x,
                                screen["y"] * scale_y + frame[1] - self.tiles[key]["y"] * scale_y,
                                screen["w"] * scale_x, screen["h"] * scale_y)
                if separate:
                    # A 4 pt gap between neighbouring screens keeps each one its own tile.
                    inset = min(2, screen_frame[2] / 4, screen_frame[3] / 4)
                    screen_frame = (screen_frame[0] + inset, screen_frame[1] + inset,
                                    screen_frame[2] - 2 * inset, screen_frame[3] - 2 * inset)
                screen_frames.append(screen_frame)
                _set_layer_frame_if_changed(layer, _rect(screen_frame))
                layer.setHidden_(False)
                layer.setZPosition_(1)
                layer.setCornerRadius_(4 if separate else 2)
                layer.setBorderWidth_(border_width if separate else 1)
                layer.setOpacity_(0.42 if inactive and separate else 1.0)
                theme.tint(layer, background=fill if separate else "well", border=border if separate else "edge")
            numbered_frames = core_ways._display_frames(self.tiles[key])
            numbers = identify_screens.badge_numbers(self.tiles[key], identifying=self.identifying)
            all_numbers = identify_screens.display_numbers(self.tiles[key])
            shown_frames = [s for s in numbered_frames if (s.get("display") or "0") in numbers]
            badges = self.display_number_layers.setdefault(key, [])
            while len(badges) < len(shown_frames):
                badge = _text_layer(theme.TYPE["note"], "ink_2")
                badge.setCornerRadius_(theme.RADIUS["field"])
                theme.tint(badge, background="panel", foreground="ink_2")
                self.layer().insertSublayer_below_(badge, title)
                badges.append(badge)
            for index, badge in enumerate(badges):
                badge.setHidden_(index >= len(shown_frames))
                if index >= len(shown_frames):
                    continue
                screen = shown_frames[index]
                display = screen.get("display") or "0"
                badge.setString_(str(numbers[display]))
                # A separate screen takes the machine's fill; the badge keeps its own box against it.
                theme.tint(badge, background="well" if separate and fill == "panel" else "panel",
                           foreground="ink_2")
                if separate and index < len(screen_frames):
                    sx, sy, sw, sh = screen_frames[index]
                    left, top, bottom = sx, sy, sy + sh
                else:
                    left, top, bottom = frame[0], frame[1], frame[1] + frame[3]
                    sw = frame[2]
                if bottom - top < 32:
                    badge.setFontSize_(7)
                    badge_frame = ((left + 5, top + 1), (12, 8))
                elif bottom - top < 44:
                    badge.setFontSize_(8)
                    badge_frame = ((left + 5, top + 1), (14, 10))
                elif bottom - top < 56:
                    badge.setFontSize_(10)
                    badge_frame = ((left + 5, bottom - 15), (16, 14))
                else:
                    badge.setFontSize_(theme.TYPE["note"])
                    badge_frame = ((left + 5, bottom - 23), (20, 18))
                badge.setHidden_(badge_frame[0][0] + badge_frame[1][0] > left + sw
                                 or badge_frame[0][1] + badge_frame[1][1] > bottom)
                _set_layer_frame_if_changed(badge, badge_frame)
            # Cluster bounding rect (for cluster header above and status pill below).
            if separate and screen_frames:
                cx0 = min(r[0] for r in screen_frames)
                cy0 = min(r[1] for r in screen_frames)
                cx1 = max(r[0] + r[2] for r in screen_frames)
                cy1 = max(r[1] + r[3] for r in screen_frames)
                cluster = (cx0, cy0, cx1 - cx0, cy1 - cy0)
            else:
                cluster = frame

            status_info = self.states.get(key, {})
            word = self.tile_words.get(key)
            dot_colour = (("signal" if word in (tr("Desk"), tr("Own")) else "ink_3") if word else
                          "ink_3" if key in self.older else "signal" if status_info.get("linked") else "ink_3")

            if separate:
                title.setHidden_(True)
                state_layer.setHidden_(True)
                dot.setHidden_(True)
                cname = self.labels.get(key, tr("an unknown computer"))
                for index, layer in enumerate(layers):
                    name = layer.sublayers()[0]
                    if index >= len(screen_frames):
                        name.setHidden_(True)
                        continue
                    sx, sy, sw, sh = screen_frames[index]
                    disp_id = screens[index].get("display") or "0"
                    snum = all_numbers.get(disp_id, index + 1)
                    custom_name = self._screen_name(key, disp_id)
                    raw_label = custom_name or tr("Screen {number}").format(number=snum)
                    pad_x = 12.0 if sw >= 68 else 6.0
                    name.setHidden_(sw < 28 or sh < 56)
                    label, size = fitted_screen_label(raw_label, snum,
                                                      sw - 2 * pad_x, custom=bool(custom_name))
                    name.setString_(f"{cname}\n{label}")
                    name.setWrapped_(False)
                    name.setFont_(theme.font(size, 600))
                    name.setFontSize_(size)
                    name.setAlignmentMode_(Quartz.kCAAlignmentCenter)
                    name.setTruncationMode_(Quartz.kCATruncationEnd)
                    theme.tint(name, foreground="ink_2")
                    names_y, _fits = map_viewport.names_top(sw, sh, SCREEN_NAMES, 25.0 if sh >= 56 else 0.0,
                                                            self._shows_lock((key, disp_id)))
                    _set_layer_frame_if_changed(name, ((pad_x, names_y), (max(1.0, sw - 2 * pad_x), SCREEN_NAMES)))
            else:
                for layer in layers:
                    layer.sublayers()[0].setHidden_(True)
                title.setHidden_(False)
                title.setString_(self.labels.get(key, tr("an unknown computer")))
                title_size = 10 if self._label_frame(key, frame)[3] < 32 else theme.TYPE["body"]
                if title.fontSize() != title_size:
                    title.setFont_(theme.font(title_size, 600))
                    title.setFontSize_(title_size)
                title.setWrapped_(False)
                title.setTruncationMode_(Quartz.kCATruncationEnd)
                title_rect = self._title_rect(key, frame)
                title.setHidden_(title_rect[2] < 12 or title_rect[3] < title_size
                                 or title_rect[1] + title_rect[3] > frame[1] + frame[3])
                _set_layer_frame_if_changed(title, _rect(title_rect))
                first_disp = str(next(iter(self.tiles[key].get("displays") or {"0": {}}), "0"))
                state_layer.setString_(self._screen_label(key, first_disp, 1))
                state_layer.setAlignmentMode_(Quartz.kCAAlignmentLeft)
                words = self._label_frame(key, frame)
                _set_layer_frame_if_changed(state_layer, _rect(_beside_tile_overlays(
                    (words[0] + 24, words[1] + 35, max(1, words[2] - 36), 16), self._tile_overlays(key))))
                state_layer.setHidden_(words[3] < 52 or words[2] < 56)
                theme.tint(state_layer, foreground="amber" if gap else "ink_3")
                _set_layer_frame_if_changed(dot, ((words[0] + 12, words[1] + 40), (6, 6)))
                dot.setCornerRadius_(3)
                dot.setHidden_(words[3] < 72 or words[2] < 100 or any(
                    AppKit.NSIntersectsRect(dot.frame(), badge.frame()) for badge in badges if not badge.isHidden()))
                theme.tint(dot, background=dot_colour)

            crosses = status_info.get("crosses", is_own)
            outcome_kind = ("offline" if not is_own and not status_info.get("linked") else
                            "crosses" if crosses and (status_info.get("corner_ways") or status_info.get("wrap_sides")
                                                       or status_info.get("notch_way")) else
                            "edge_off" if status_info.get("edge_off") or status_info.get("unpicked") else
                            "tile")
            outcome = {"offline": tr("Offline"), "crosses": tr("Crosses"), "edge_off": tr("Edge off")}.get(
                outcome_kind, outcome_for_tile(state, crosses, is_own))
            if is_own or state == "overlap":
                outcome = ""
            outcome_text = tr("Set elsewhere") if elsewhere and not is_own else outcome
            outcome_layer.setString_(outcome_text)
            pill = self.outcome_pill_layers.get(key)
            if pill is None:
                pill = _box("panel", "rule", 8)
                pill.setBorderWidth_(1)
                pill.setZPosition_(21)
                self.layer().insertSublayer_below_(pill, outcome_layer)
                self.outcome_pill_layers[key] = pill
            show_pill = bool(outcome_text) and not is_own and cluster[3] >= 32
            pill.setHidden_(not show_pill)
            outcome_layer.setHidden_(not show_pill)
            if show_pill:
                # Status pill sits cleanly BELOW the screen box, outside perimeter and seam lines.
                pill_font = theme.font(theme.TYPE["small"], 600)
                outcome_layer.setFont_(pill_font)
                outcome_layer.setFontSize_(theme.TYPE["small"])
                pill_w = min(max(64.0, cluster[2] + 24.0),
                             _text_width(outcome_text, pill_font) + 18.0)
                pill_h = 17.0
                pill_x = cluster[0] + (cluster[2] - pill_w) / 2.0
                pill_y = min(self.bounds().size.height - pill_h - 3.0, cluster[1] + cluster[3] + 5.0)
                pill_rect = AppKit.NSMakeRect(pill_x, pill_y, pill_w, pill_h)
                show_pill = AppKit.NSContainsRect(self.bounds(), pill_rect) and not any(
                    AppKit.NSIntersectsRect(pill_rect, box) for box in occupied)
                pill.setHidden_(not show_pill)
                outcome_layer.setHidden_(not show_pill)
                if show_pill:
                    occupied.append(pill_rect)
                _set_layer_frame_if_changed(pill, ((pill_x, pill_y), (pill_w, pill_h)))
                _set_layer_frame_if_changed(outcome_layer, ((pill_x + 4.0, pill_y + 1.5), (max(1.0, pill_w - 8.0), 14.0)))
                outcome_layer.setZPosition_(22)
                is_cross = outcome_kind == "crosses" or outcome_text == tr("Crosses")
                is_warn = state in ("gap", "between", "set-elsewhere", "set_elsewhere", "overlap")
                fg = "ink_3" if elsewhere else "signal" if is_cross else "amber" if is_warn else "ink_3"
                theme.tint(pill, background="panel", border="rule")
                theme.tint(outcome_layer, foreground=fg)
            cycle_layer.setHidden_(not self._shows_cycle(key))
            _set_layer_frame_if_changed(cycle_layer, _rect(self._cycle_box(frame)))
            ticked = self.cycle.get(key, True) is True
            cycle_layer.setBorderWidth_(0 if ticked else 1)
            theme.tint(cycle_layer, background="ink_2" if ticked else "well", border="edge")
            check = cycle_layer.sublayers()[0]
            check.setHidden_(not ticked)
            tick_scale = self._cycle_box(frame)[2] / CYCLE_BOX
            check.setAffineTransform_(Quartz.CGAffineTransformMakeScale(tick_scale, tick_scale))
            if self.display_layers.get(key):
                z_position = max(layer.zPosition() for layer in self.display_layers[key]) + 1.0
                for layer in (title, state_layer, dot, cycle_layer):
                    layer.setZPosition_(z_position)
            grip = self.resize_layers[key]
            grip.setHidden_(not (self._can_resize(key) and (selected or key == self.hovered)
                                 and min(self._resize_frame(key, frame)[2:]) >= 2 * RESIZE_GRIP))
            gx, gy, gw, gh = self._resize_rect(self._resize_frame(key, frame))
            path = Quartz.CGPathCreateMutable()
            for inset in (4, 8):
                Quartz.CGPathMoveToPoint(path, None, gx + gw - inset, gy + gh - 3)
                Quartz.CGPathAddLineToPoint(path, None, gx + gw - 3, gy + gh - inset)
            grip.setPath_(path)
            theme.tint(grip, stroke="ink_2" if selected else "ink_3")
        focus = frames.get(self.selected) if self.keyboard_focus else None
        rings = (self._screen_frames(self.selected) or [focus]) if focus is not None else []
        while len(self.focus_layers) < len(rings):
            ring = _box(None, "ink_2", 4)
            ring.setBorderWidth_(2)
            self.layer().addSublayer_(ring)
            self.focus_layers.append(ring)
        for index, ring in enumerate(self.focus_layers):
            ring.setHidden_(index >= len(rings))
            if index < len(rings):
                x, y, width, height = rings[index]
                _set_layer_frame_if_changed(ring, _rect((x - 3, y - 3, width + 6, height + 6)))
        self._draw_guides(frames.get(self.own_id))
        self._draw_contacts(frames)
        self._draw_marks(frames)
        self._draw_advanced_segments(frames)
        self._draw_perimeter_ticks(frames)
        self._draw_snap_preview(frames, _scale)
        self._draw_resistance()
        show_recentre = self._show_recentre()
        self.recentre_layer.setHidden_(not show_recentre)
        if show_recentre:
            button = self._recentre_frame()
            _set_layer_frame_if_changed(self.recentre_layer, _rect(button))
            self.recentre_layer.setBorderWidth_(1 if self.keyboard_focus or self.recentre_hovered else 0)
            theme.tint(self.recentre_layer, background="panel",
                       border="ink_2" if self.keyboard_focus or self.recentre_hovered else "rule")
            self.recentre_label.setString_(tr("Recentre") if self._can_recentre_tile() else tr("Fit"))
            self.recentre_label.setAlignmentMode_(Quartz.kCAAlignmentCenter)
            _set_layer_frame_if_changed(self.recentre_label, ((4, 2), (button[2] - 8, button[3] - 4)))
            theme.tint(self.recentre_label, foreground="ink_2" if self.recentre_hovered or self.keyboard_focus else "ink_3")
        self.removeAllToolTips()
        for _peer, _third, _side, start, end in self._third_segments(frames):
            if self.read_only:
                continue
            rect = (AppKit.NSMakeRect(start[0] - 5, start[1], 10, end[1] - start[1])
                    if start[0] == end[0] else
                    AppKit.NSMakeRect(start[0], start[1] - 5, end[0] - start[0], 10))
            self.addToolTipRect_owner_userData_(rect, self, 1)
        for key, frame in frames.items():
            for screen in self._screen_frames(key) or [frame]:
                self.addToolTipRect_owner_userData_(AppKit.NSMakeRect(*screen), self, 2)
            if self._shows_cycle(key):
                self.addToolTipRect_owner_userData_(AppKit.NSMakeRect(*self._cycle_hit_rect(frame)), self, 0)
        Quartz.CATransaction.commit()

    @objc.python_method
    def _draw_contacts(self, frames):
        self.seam_segments = []
        contacts = {}
        own = self.own_id
        if not (self.advanced_edges and self.easy_mode):
            for peer, state in self.states.items():
                if (peer != own and own in frames and peer in frames
                        and state.get("state") in ("edge", "part", "corner") and state.get("crosses")
                        and state.get("picked_thirds", ["start"])):
                    found = [(screen, stretch, self._third_breaks(contact, screen) if self.machine_picker or peer == self.selected else set())
                             for screen, contact in self._side_contacts(peer)
                             for stretch in core_ways.crossing_stretches(contact, screen, state.get("lit_thirds", []))]
                    if found:
                        contacts[(own, peer, "signal")] = found
        peers = [key for key, state in self.states.items()
                 if key in frames and state.get("state") in ("between", "set-elsewhere")]
        for index, one in enumerate(peers):
            for two in peers[index + 1:]:
                if core_ways._rect_contact(self.tiles[one], self.tiles[two]):
                    pair = tuple(sorted((one, two)))
                    contacts[(pair[0], pair[1], "amber")] = [(None, core_ways._rect_contact(
                        self.tiles[pair[0]], self.tiles[pair[1]]), set())]
        for key in list(self.contact_layers):
            if key not in contacts:
                self.contact_layers.pop(key).removeFromSuperlayer()
        for key, stretches in contacts.items():
            one, two, kind = key
            a, b = frames[one], frames[two]
            layer = self.contact_layers.get(key)
            if layer is None:
                layer = Quartz.CAShapeLayer.layer()
                layer.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                layer.setStrokeColor_(theme.cg("signal" if kind == "signal" else "amber"))
            for _screen, (side, start, end), _breaks in stretches:
                if kind == "signal":
                    layer.setFillColor_(theme.cg("signal"))
                layer.setLineWidth_(4 if kind == "signal" else 2)
                if kind == "amber":
                    layer.setLineDashPattern_([4, 3])
                layer.setLineCap_(Quartz.kCALineCapRound)
                layer.setZPosition_(20)
                self.layer().addSublayer_(layer)
                self.contact_layers[key] = layer
            path = Quartz.CGPathCreateMutable()
            scale = a[2] / self.tiles[one]["w"]
            layer.setStrokeColor_(theme.cg("signal" if kind == "signal" else "amber"))
            layer.setOpacity_(0.55 if kind == "signal" and not self.states.get(two, {}).get("linked", True) else 1.0)
            for screen, (side, start, end), breaks in stretches:
                if side == "corner":
                    tile = self.tiles[one]
                    x, y = core_ways.corner_vertex(tile, start, screen.get("display") if screen else None)
                    x, y = a[0] + (x - tile["x"]) * a[2] / tile["w"], a[1] + (y - tile["y"]) * a[3] / tile["h"]
                    Quartz.CGPathMoveToPoint(path, None, x - 2, y - 2)
                    Quartz.CGPathAddLineToPoint(path, None, x + 2, y + 2)
                elif kind == "signal":
                    for piece in _split_at_breaks((side, start, end), breaks):
                        ends = self._seam_ends(frames, screen, *piece, breaks, 4.0)
                        if ends is not None:
                            Quartz.CGPathMoveToPoint(path, None, *ends[0])
                            Quartz.CGPathAddLineToPoint(path, None, *ends[1])
                            self.seam_segments.append({"peer": two, "kind": "seam", "side": side,
                                                       "start": ends[0], "end": ends[1], "width": 4.0})
                elif side in ("left", "right"):
                    x = (a[0] + a[2]) if side == "right" else a[0]
                    inset = min(2.0, max(0.0, (end - start) * scale / 2))
                    y1 = a[1] + (start - self.tiles[one]["y"]) * scale + inset
                    y2 = a[1] + (end - self.tiles[one]["y"]) * scale - inset
                    if y2 > y1:
                        Quartz.CGPathMoveToPoint(path, None, x, y1)
                        Quartz.CGPathAddLineToPoint(path, None, x, y2)
                else:
                    y = (a[1] + a[3]) if side == "bottom" else a[1]
                    inset = min(2.0, max(0.0, (end - start) * scale / 2))
                    x1 = a[0] + (start - self.tiles[one]["x"]) * scale + inset
                    x2 = a[0] + (end - self.tiles[one]["x"]) * scale - inset
                    if x2 > x1:
                        Quartz.CGPathMoveToPoint(path, None, x1, y)
                        Quartz.CGPathAddLineToPoint(path, None, x2, y)
            layer.setPath_(path)
        self._draw_thirds(frames)
        self._draw_wraps(frames)
        self._draw_desk_zones(frames)

    @objc.python_method
    def _draw_desk_zones(self, frames):
        wanted = set()
        for index, zone in enumerate(self.desk_zone_document.get("zones", [])):
            machine, display = zone.get("computer"), zone.get("display")
            if (self.advanced_edges and self.easy_mode
                    and machine == self.own_id and zone.get("shape") != "corner"):
                continue
            if machine not in frames or machine not in self.tiles:
                continue
            tile = self.tiles[machine]
            screen = next((item for item in core_ways._display_frames(tile)
                           if item.get("display") == display), None)
            if screen is None:
                continue
            frame = frames[machine]
            screens_list = core_ways._display_frames(tile) if tile.get("displays") else []
            if len(screens_list) > 1:
                scale = frame[2] / tile["w"]
                map_x = frame[0] - tile["x"] * scale
                map_y = frame[1] - tile["y"] * scale
                rect = (screen["x"] * scale + map_x + 2, screen["y"] * scale + map_y + 2,
                        max(1, screen["w"] * scale - 4), max(1, screen["h"] * scale - 4))
            else:
                rect = frame
            job = pages.visible_job(zone.get("job")) or {}
            colour = ("signal" if job.get("kind") == "cross" else
                      "amber" if job.get("kind") in ("wrap", "next", "previous", "desktop", "shell") else "ink_3")
            key = ("zone", zone.get("id", index))
            path_layer = self.desk_zone_layers.get(key)
            if path_layer is None:
                path_layer = Quartz.CAShapeLayer.layer()
                path_layer.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                path_layer.setLineCap_(Quartz.kCALineCapRound)
                path_layer.setLineJoin_(Quartz.kCALineJoinRound)
                path_layer.setZPosition_(24)
                self.layer().addSublayer_(path_layer)
                self.desk_zone_layers[key] = path_layer
            path = Quartz.CGPathCreateMutable()
            for piece in zone.get("path", []):
                low, high = piece["span"]
                side = piece["side"]
                if side in ("left", "right"):
                    x = rect[0] if side == "left" else rect[0] + rect[2]
                    start, end = rect[1] + low * rect[3], rect[1] + high * rect[3]
                    Quartz.CGPathMoveToPoint(path, None, x, start)
                    Quartz.CGPathAddLineToPoint(path, None, x, end)
                else:
                    y = rect[1] if side == "top" else rect[1] + rect[3]
                    start, end = rect[0] + low * rect[2], rect[0] + high * rect[2]
                    Quartz.CGPathMoveToPoint(path, None, start, y)
                    Quartz.CGPathAddLineToPoint(path, None, end, y)
            if zone.get("shape") == "corner":
                corner = zone["corner"]
                cx = rect[0] if corner.endswith("left") else rect[0] + rect[2]
                cy = rect[1] if corner.startswith("top") else rect[1] + rect[3]
                Quartz.CGPathMoveToPoint(path, None, cx - 3, cy - 3)
                Quartz.CGPathAddLineToPoint(path, None, cx + 3, cy + 3)
            path_layer.setPath_(path)
            path_layer.setStrokeColor_(theme.cg(colour))
            path_layer.setLineWidth_(5 if machine == self.selected else 3)
            path_layer.setOpacity_(0.95 if machine == self.selected else 0.72)
            wanted.add(key)
        notches = list(self.desk_zone_document.get("notches", []))
        notch_keys = {(row.get("computer"), row.get("display")) for row in notches}
        for machine, tile in self.tiles.items():
            state = self.states.get(machine, {})
            actual = state.get("notch_span") if machine == self.own_id else None
            if not actual:
                continue
            display = actual[0] if actual else next(iter(tile.get("displays", {})), None)
            if display is not None and (machine, display) not in notch_keys:
                notches.append({"computer": machine, "display": display, "job": None})
        for index, notch in enumerate(notches):
            machine, display = notch.get("computer"), notch.get("display")
            if machine not in frames or machine not in self.tiles:
                continue
            tile = self.tiles[machine]
            screen = next((item for item in core_ways._display_frames(tile)
                           if item.get("display") == display), None)
            if screen is None:
                continue
            frame = frames[machine]
            scale = frame[2] / tile["w"]
            map_x, map_y = frame[0] - tile["x"] * scale, frame[1] - tile["y"] * scale
            rect = (screen["x"] * scale + map_x, screen["y"] * scale + map_y,
                    screen["w"] * scale, screen["h"] * scale)
            actual = self.states.get(machine, {}).get("notch_span") if machine == self.own_id else None
            low, high = ((actual[1], actual[2]) if actual and actual[0] == display
                         else (0.45, 0.55))
            job = notch.get("job") or {}
            colour = "fault" if job.get("kind") == "blocked" else "signal" if job.get("kind") == "cross" else "ink_3"
            key = ("notch", machine, display)
            layer = self.desk_zone_layers.get(key)
            if layer is None:
                layer = Quartz.CAShapeLayer.layer()
                layer.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                layer.setLineCap_(Quartz.kCALineCapRound)
                layer.setZPosition_(25)
                self.layer().addSublayer_(layer)
                self.desk_zone_layers[key] = layer
            path = Quartz.CGPathCreateMutable()
            y = rect[1]
            Quartz.CGPathMoveToPoint(path, None, rect[0] + low * rect[2], y)
            Quartz.CGPathAddLineToPoint(path, None, rect[0] + high * rect[2], y)
            layer.setPath_(path)
            layer.setStrokeColor_(theme.cg(colour))
            layer.setLineWidth_(6)
            layer.setLineDashPattern_([2, 2] if job.get("kind") == "blocked" else None)
            wanted.add(key)
        for key in set(self.desk_zone_layers) - wanted:
            self.desk_zone_layers.pop(key).removeFromSuperlayer()

    @objc.python_method
    def _draw_wraps(self, frames):
        """A wrap-around edge: a seam along This Mac's own side, with a label inside the tile naming
        where it leads and, on a left or right side, an arrow pointing out of it. A side kept while
        Edge is off is a faint dashed seam and says so."""
        wanted = {}
        own = frames.get(self.own_id)
        if own is not None:
            pads = self._pad_corners(frames)
            for peer, state in self.states.items():
                if peer == self.own_id or peer not in frames or state.get("in_use") is False:
                    continue
                opacity = (1.0 if state.get("linked", True) else 0.55) * (1.0 if self.machine_picker or peer == self.selected else 0.7)
                for kept, sides in ((False, state.get("wrap_sides", [])), (True, state.get("kept_sides", []))):
                    for side in sides:
                        wanted[(peer, side)] = (kept, opacity)
        for key in list(self.wrap_layers):
            if key not in wanted:
                for layer in self.wrap_layers.pop(key):
                    layer.removeFromSuperlayer()
        for (peer, side), (kept, opacity) in wanted.items():
            if (peer, side) not in self.wrap_layers:
                seam = Quartz.CAShapeLayer.layer()
                seam.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                seam.setLineCap_(Quartz.kCALineCapRound)
                arrow = Quartz.CAShapeLayer.layer()
                arrow.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                arrow.setLineWidth_(1.6)
                arrow.setLineCap_(Quartz.kCALineCapRound)
                arrow.setLineJoin_(Quartz.kCALineJoinRound)
                text = _text_layer(theme.TYPE["eyebrow"], "signal", Quartz.kCAAlignmentLeft)
                for layer in (seam, arrow, text):
                    layer.setZPosition_(21)
                    self.layer().addSublayer_(layer)
                self.wrap_layers[(peer, side)] = (seam, arrow, text)
            seam, arrow, text = self.wrap_layers[(peer, side)]
            x, y, width, height = own
            horizontal = side in ("top", "bottom")
            first, last = {"left": ("top_left", "bottom_left"), "right": ("top_right", "bottom_right"),
                           "top": ("top_left", "top_right"), "bottom": ("bottom_left", "bottom_right")}[side]
            start = (x if horizontal else y) + (13 if first in pads else 2)
            end = (x + width if horizontal else y + height) - (13 if last in pads else 2)
            fixed = {"left": x, "right": x + width, "top": y, "bottom": y + height}[side]
            path = Quartz.CGPathCreateMutable()
            if end > start:
                Quartz.CGPathMoveToPoint(path, None, *((start, fixed) if horizontal else (fixed, start)))
                Quartz.CGPathAddLineToPoint(path, None, *((end, fixed) if horizontal else (fixed, end)))
            seam.setPath_(path)
            seam.setLineWidth_(2 if kept else 4)
            seam.setLineDashPattern_([3, 5] if kept else None)
            theme.tint(seam, stroke="signal")
            seam.setOpacity_(0.35 if kept else opacity)
            ink = "ink_3" if kept else "signal"
            label = tr("wrap kept, Edge off") if kept else tr("wraps to {name}").format(name=self.labels.get(peer, tr("another computer")))
            text.setString_(label)
            theme.tint(text, foreground=ink)
            text.setOpacity_(0.8 if kept else opacity)
            theme.tint(arrow, stroke=ink)
            arrow.setOpacity_(0.7 if kept else opacity)
        if own is not None:
            self._place_wrap_labels(own, [(side, *self.wrap_layers[(peer, side)][1:]) for peer, side in wanted])

    @objc.python_method
    def _place_wrap_labels(self, own, marks):
        """Each wrap label gets its own row below This Mac's name and status line, so none ever lands on
        them or on another label: a top side's row nearest the name, a bottom side's nearest the
        bottom edge, left and right in between, sharing one row when both fit. Sides that say the
        same thing, as when one machine wraps on several, share one label naming them. Rows that do
        not fit the tile are hidden; the seam still shows the side."""
        x, y, width, height = own
        header = y + (51 if height >= 72 else 30)
        first, last = header + 4, y + height - 22
        order = {"merged": 0, "top": 0, "left": 1, "right": 2, "bottom": 3}
        marks = sorted(marks, key=lambda mark: order[mark[0]])
        said = {}
        for side, arrow, text in marks:
            said.setdefault(text.string(), []).append((side, arrow, text))
        marks = []
        for words, same in said.items():
            marks.append(same[0])
            if len(same) > 1:
                side, arrow, text = same[0]
                # The sides named, else counted, else the plain words: the seams still show which.
                merged = next((option for option in (f"{words} · {trc('list', ', ').join(tr(core_ways.EDGE_NAMES[mark[0]]) for mark in same)}",
                                                     f"{words} · {trn('{count} side', '{count} sides', len(same)).format(count=len(same))}")
                               if _text_width(option, text.font()) + 2 <= width - 24), words)
                text.setString_(merged)
                marks[-1] = ("merged", arrow, text)
                for _side, other_arrow, other_text in same[1:]:
                    other_text.setHidden_(True)
                    other_arrow.setHidden_(True)
        rows = []
        for side, arrow, text in sorted(marks, key=lambda mark: order[mark[0]]):
            label_width = min(math.ceil(_text_width(text.string(), text.font())) + 2,
                              max(1, width - (52 if side in ("left", "right") else 24)))
            mark = (side, arrow, text, label_width)
            if (side == "right" and rows and len(rows[-1]) == 1 and rows[-1][0][0] == "left"
                    and 26 + rows[-1][0][3] + 8 + label_width + 26 <= width):
                rows[-1].append(mark)
            else:
                rows.append([mark])
        room = 0 if height < 56 or last < first else int((last - first) // 18) + 1
        wanted = {"top": first, "merged": first, "left": y + height / 2 + 10, "right": y + height / 2 + 10,
                  "bottom": last}
        tops = []
        for row in rows[:room]:
            tops.append(max(min(last, wanted[row[0][0]]), tops[-1] + 18 if tops else first))
        for index in range(len(tops) - 1, -1, -1):
            tops[index] = min(tops[index], last if index == len(tops) - 1 else tops[index + 1] - 18)
        for index, row in enumerate(rows):
            for side, arrow, text, label_width in row:
                shown = index < len(tops)
                text.setHidden_(not shown)
                arrow.setHidden_(not shown or side not in ("left", "right"))
                if not shown:
                    continue
                label_y = tops[index]
                label_x = (x + 26 if side == "left" else x + width - 26 - label_width if side == "right"
                           else x + width - 12 - label_width)
                _set_layer_frame_if_changed(text, ((label_x, label_y), (label_width, 16)))
                arrow_path = Quartz.CGPathCreateMutable()
                if side in ("left", "right"):
                    direction = -1 if side == "left" else 1
                    tip, centre = (x + 16 if side == "left" else x + width - 16), label_y + 8
                    Quartz.CGPathMoveToPoint(arrow_path, None, tip - direction * 9, centre)
                    Quartz.CGPathAddLineToPoint(arrow_path, None, tip, centre)
                    Quartz.CGPathMoveToPoint(arrow_path, None, tip - direction * 4, centre - 4)
                    Quartz.CGPathAddLineToPoint(arrow_path, None, tip, centre)
                    Quartz.CGPathAddLineToPoint(arrow_path, None, tip - direction * 4, centre + 4)
                arrow.setPath_(arrow_path)

    @objc.python_method
    def _pad_corners(self, frames):
        """Every corner of This Mac's tile that carries a pad, whichever machine's it is."""
        return {corner for peer, state in self.states.items()
                if peer != self.own_id and peer in frames and state.get("in_use") is not False
                for corner in state.get("corner_ways", [])}

    @objc.python_method
    def _side_contacts(self, peer):
        """[(screen, contact)]: this Mac's display frames that meet `peer`'s along a side, as the engine
        finds them; thirds are measured along `screen`, the pointer's own display."""
        return core_ways.side_contacts(self.tiles[self.own_id], self.tiles[peer])

    @objc.python_method
    def _third_breaks(self, contact, screen):
        """The third boundaries of `screen`'s side inside `contact`, where the selected machine's
        seam and tracks break."""
        if not contact or contact[0] == "corner":
            return set()
        stretches = core_ways.third_stretches(contact, screen)
        return {before[3] for before, after in zip(stretches, stretches[1:])
                if before[1] == after[1] and abs(before[3] - after[2]) < 1e-6}

    @objc.python_method
    def _seam_ends(self, frames, screen, side, low, high, breaks, width):
        """The path ends, in view points, of the stretch `low`..`high` of `screen`'s `side`: 2pt in
        from an outer end and stopped at a corner halo; at a third boundary, far enough short that
        the round cap leaves half of THIRD_GAP clear. None when nothing is left to draw."""
        tile, frame = self.tiles[self.own_id], frames[self.own_id]
        scale = frame[2] / tile["w"]
        vertical = side in ("left", "right")
        origin, base = (frame[1], tile["y"]) if vertical else (frame[0], tile["x"])
        first, last = origin + (low - base) * scale, origin + (high - base) * scale
        outer = min(2.0, max(0.0, (last - first) / 2))
        first += THIRD_GAP / 2 + width / 2 if _at_break(low, breaks) else outer
        last -= THIRD_GAP / 2 + width / 2 if _at_break(high, breaks) else outer
        if vertical:
            fixed = frame[0] + (screen["x"] + (screen["w"] if side == "right" else 0) - tile["x"]) * scale
            start, end = self._stop_at_corner_halos(frames, side, (fixed, first), (fixed, last))
        else:
            fixed = frame[1] + (screen["y"] + (screen["h"] if side == "bottom" else 0) - tile["y"]) * scale
            start, end = self._stop_at_corner_halos(frames, side, (first, fixed), (last, fixed))
        along = 1 if vertical else 0
        return (start, end) if end[along] > start[along] else None

    @objc.python_method
    def _stop_at_corner_halos(self, frames, side, start, end):
        along = 1 if side in ("left", "right") else 0
        fixed = 1 - along
        first, last = start[along], end[along]
        for peer, state in self.states.items():
            if peer == self.own_id or peer not in frames or state.get("in_use") is False:
                continue
            for corner in state.get("corner_ways", []):
                vertex = self._corner_point(frames, peer, corner)
                if abs(vertex[fixed] - start[fixed]) > .5:
                    continue
                if abs(vertex[along] - start[along]) < 11:
                    first = max(first, vertex[along] + 11)
                if abs(vertex[along] - end[along]) < 11:
                    last = min(last, vertex[along] - 11)
        return (((start[0], first), (end[0], last)) if along else
                ((first, start[1]), (last, end[1])))

    @objc.python_method
    def _third_segments(self, frames, peer=None):
        if peer is None and self.machine_picker:
            return [segment for key in self.tiles if key != self.own_id
                    for segment in self._third_segments(frames, key)]
        peer, own = self.selected if peer is None else peer, self.own_id
        state = self.states.get(peer, {})
        if (peer == own or peer not in frames or own not in frames
                or state.get("in_use") is False):
            return []
        tile, frame = self.tiles[own], frames[own]
        scale = frame[2] / tile["w"]
        segments = []
        for screen, contact in self._side_contacts(peer):
            for third, side, low, high in core_ways.third_stretches(contact, screen):
                if side in ("left", "right"):
                    x = frame[0] + (screen["x"] + (screen["w"] if side == "right" else 0) - tile["x"]) * scale
                    start, end = (x, frame[1] + (low - tile["y"]) * scale), (x, frame[1] + (high - tile["y"]) * scale)
                else:
                    y = frame[1] + (screen["y"] + (screen["h"] if side == "bottom" else 0) - tile["y"]) * scale
                    start, end = (frame[0] + (low - tile["x"]) * scale, y), (frame[0] + (high - tile["x"]) * scale, y)
                segments.append((peer, third, side, start, end))
        return segments

    @objc.python_method
    def _draw_thirds(self, frames):
        marks = {}
        segments = self._third_segments(frames)
        for peer in dict.fromkeys(segment[0] for segment in segments):
            state = self.states.get(peer, {})
            if state.get("edge_off") or not state.get("picked_thirds"):
                continue
            contacts = self._side_contacts(peer)
            for index, (screen, contact) in enumerate(contacts):
                breaks = self._third_breaks(contact, screen)
                for third, side, low, high in core_ways.third_stretches(contact, screen):
                    if third in (state.get("lit_thirds") or state["picked_thirds"]):
                        continue
                    ends = self._seam_ends(frames, screen, side, low, high, breaks, 2.0)
                    if ends is not None:
                        marks[(peer, third, "track") if len(contacts) == 1 else (peer, index, third, "track")] = ends
                        self.seam_segments.append({"peer": peer, "kind": "track", "side": side,
                                                   "start": ends[0], "end": ends[1], "width": 2.0})
        for key in list(self.third_layers):
            if key not in marks:
                self.third_layers.pop(key).removeFromSuperlayer()
        for key, (start, end) in marks.items():
            layer = self.third_layers.get(key)
            if layer is None:
                layer = Quartz.CAShapeLayer.layer()
                layer.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                layer.setLineCap_(Quartz.kCALineCapRound)
                layer.setZPosition_(21)
                self.layer().addSublayer_(layer)
                self.third_layers[key] = layer
            layer.setStrokeColor_(theme.cg("signal"))
            layer.setLineWidth_(2)
            layer.setOpacity_(0.3)
            path = Quartz.CGPathCreateMutable()
            Quartz.CGPathMoveToPoint(path, None, *start)
            Quartz.CGPathAddLineToPoint(path, None, *end)
            layer.setPath_(path)

    @objc.python_method
    def _third_hit_segment(self, point):
        frames, _scale = self._map()
        for peer, third, side, start, end in self._third_segments(frames):
            if side in ("left", "right"):
                hit = abs(point.x - start[0]) <= 5 and start[1] <= point.y <= end[1]
            else:
                hit = abs(point.y - start[1]) <= 5 and start[0] <= point.x <= end[0]
            if hit:
                return peer, third, side
        return None

    @objc.python_method
    def _third_hit(self, point):
        if self.read_only:
            return None
        corner = self._corner_hit(point)
        if corner is not None:
            return corner
        hit = self._third_hit_segment(point)
        return hit[:2] if hit else None

    @objc.python_method
    def _corner_hit(self, point):
        frames, _scale = self._map()
        own = frames.get(self.own_id)
        if own is None:
            return None
        candidates = []
        for peer, state in self.states.items():
            if peer == self.own_id or peer not in frames or state.get("in_use") is False:
                continue
            for corner in state.get("corner_options", state.get("corner_ways", [])):
                if corner not in core_ways.CORNERS:
                    continue
                vertex = self._corner_point(frames, peer, corner)
                if abs(point.x - vertex[0]) + abs(point.y - vertex[1]) <= 14:
                    candidates.append((peer, corner))
        selected = next((candidate for candidate in candidates if candidate[0] == self.selected), None)
        return selected or (candidates[0] if len(candidates) == 1 else None)

    @objc.python_method
    def _corner_point(self, frames, peer, corner):
        own, frame = self.tiles[self.own_id], frames[self.own_id]
        x, y = core_ways.corner_vertex(own, corner, self.states.get(peer, {}).get("corner_displays", {}).get(corner))
        return (frame[0] + (x - own["x"]) * frame[2] / own["w"],
                frame[1] + (y - own["y"]) * frame[3] / own["h"])

    @objc.python_method
    def _third_tooltip(self, peer, third, side=None):
        side = side or core_ways._rect_contact(self.tiles[self.own_id], self.tiles[peer])[0]
        name = core_ways.part_names(side)[third]
        picked = self.states.get(peer, {}).get("picked_thirds", [])
        # Translators: third names are one of the three sections of a screen edge.
        detail = tr("click to turn it off") if third in picked else tr("click to turn it on")
        return tr("{name} third: {detail}").format(name=tr(name), detail=detail)

    @objc.python_method
    def _draw_marks(self, frames):
        marks = {}
        own_frame = frames.get(self.own_id)
        if own_frame is not None:
            x, y, width, height = own_frame
            for peer, state in self.states.items():
                if peer == self.own_id or peer not in frames or state.get("in_use") is False:
                    continue
                corners = (state.get("corner_ways", []) if (self.advanced_edges and self.easy_mode)
                           else state.get("corner_options", state.get("corner_ways", [])))
                for corner in corners:
                    if corner not in core_ways.CORNERS:
                        continue
                    px, py = self._corner_point(frames, peer, corner)
                    path = Quartz.CGPathCreateMutable()
                    Quartz.CGPathAddRoundedRect(path, None, Quartz.CGRectMake(px - 8, py - 8, 16, 16), 4, 4)
                    marks[(peer, "corner", corner)] = (path, (px, py))
                if state.get("notch_way"):
                    path = Quartz.CGPathCreateMutable()
                    Quartz.CGPathAddRoundedRect(path, None, Quartz.CGRectMake(*self._notch_rect(own_frame)), 2, 2)
                    marks[(peer, "notch")] = (path, None)
        for key in list(self.mark_layers):
            if key not in marks:
                self.mark_layers.pop(key).removeFromSuperlayer()
                if key in self.corner_halo_layers:
                    self.corner_halo_layers.pop(key).removeFromSuperlayer()
        for key, (path, vertex) in marks.items():
            layer = self.mark_layers.get(key)
            if layer is None:
                layer = Quartz.CAShapeLayer.layer()
                layer.setLineWidth_(4)
                layer.setLineCap_(Quartz.kCALineCapRound)
                layer.setLineJoin_(Quartz.kCALineJoinRound)
                if vertex is not None:
                    halo = Quartz.CAShapeLayer.layer()
                    halo.setFillColor_(theme.cg("ground"))
                    self.layer().addSublayer_(halo)
                    self.corner_halo_layers[key] = halo
                    chevron = Quartz.CAShapeLayer.layer()
                    chevron.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                    chevron.setStrokeColor_(theme.cg("ground"))
                    chevron.setLineWidth_(1.8)
                    chevron.setLineCap_(Quartz.kCALineCapRound)
                    chevron.setLineJoin_(Quartz.kCALineJoinRound)
                    layer.addSublayer_(chevron)
                self.layer().addSublayer_(layer)
                self.mark_layers[key] = layer
            clear = AppKit.NSColor.clearColor().CGColor()
            layer.setFillColor_(theme.cg("signal"))
            layer.setStrokeColor_(clear)
            if vertex is not None:
                px, py = vertex
                halo = self.corner_halo_layers[key]
                chevron = layer.sublayers()[0]
                halo_path = Quartz.CGPathCreateMutable()
                Quartz.CGPathAddRoundedRect(halo_path, None, Quartz.CGRectMake(px - 11, py - 11, 22, 22), 5, 5)
                halo.setPath_(halo_path)
                dx = 1 if key[2].endswith("left") else -1
                dy = 1 if key[2].startswith("top") else -1
                chevron_path = Quartz.CGPathCreateMutable()
                # The 7 pt bracket centred on the vertex, as in the 16 pt pad around it.
                Quartz.CGPathMoveToPoint(chevron_path, None, px - 3.5 * dx, py + 3.5 * dy)
                Quartz.CGPathAddLineToPoint(chevron_path, None, px - 3.5 * dx, py - 3.5 * dy)
                Quartz.CGPathAddLineToPoint(chevron_path, None, px + 3.5 * dx, py - 3.5 * dy)
                chevron.setPath_(chevron_path)
            selected = self.machine_picker or key[0] == self.selected
            corner_off = len(key) > 2 and key[1] == "corner" and key[2] not in self.states.get(key[0], {}).get("corner_ways", [])
            layer.setOpacity_(0.22 if corner_off else 1.0 if selected else 0.55)
            layer.setZPosition_(21 if selected else 20)
            if vertex is not None:
                halo.setZPosition_(19.5)
            layer.setPath_(path)

    @objc.python_method
    def _notch_rect(self, frame):
        """The notch dash, 4pt tall across the top edge: over the notch on the built-in display when
        this Mac's tile has its displays and `notch_span`, else a 14pt dash at the tile's top centre."""
        x, y, width, _height = frame
        own = self.tiles[self.own_id]
        span = self.states.get(self.own_id, {}).get("notch_span")
        screen = next((screen for screen in core_ways._display_frames(own)
                       if span and own.get("displays") and screen["display"] == span[0]), None)
        if screen is None:
            return x + width / 2 - 7, y - 2, 14, 4
        scale = width / own["w"]
        left = x + (screen["x"] - own["x"]) * scale
        top = y + (screen["y"] - own["y"]) * scale
        span_width = screen["w"] * scale
        return left + span[1] * span_width, top - 2, (span[2] - span[1]) * span_width, 4

    @objc.python_method
    def snap_preview(self):
        if self.dragging is None or self.dragging.get("display") is not None or self.dragging.get("resize"):
            return None
        key = self.dragging.get("key")
        if key in (None, self.own_id) or key not in self.tiles or self.own_id not in self.tiles:
            return None
        _frames, scale = self._map()
        radius = self.snap_radius_for_scale(scale)
        tile = self.tiles[key]
        layout = {ident: value for ident, value in self.tiles.items() if ident != key}
        snapped = core_ways.snap_position(tile, self.own_id, layout, radius=radius)
        if ((snapped["x"], snapped["y"]) == (tile["x"], tile["y"])
                or not core_ways.within_snap_radius(tile, snapped, self.own_id, layout, radius)):
            return None
        return {**tile, **snapped}

    @objc.python_method
    def _draw_snap_preview(self, frames, scale):
        snapped = self.snap_preview()
        if snapped is None:
            self.snap_ghost.setHidden_(True)
            self.snap_seam.setHidden_(True)
            return
        key = self.dragging["key"]
        own = self.tiles[self.own_id]
        own_frame = frames[self.own_id]
        offset_x = own_frame[0] - own["x"] * scale
        offset_y = own_frame[1] - own["y"] * scale
        peer_frame = (snapped["x"] * scale + offset_x, snapped["y"] * scale + offset_y,
                      snapped["w"] * scale, snapped["h"] * scale)
        path = Quartz.CGPathCreateMutable()
        Quartz.CGPathAddRect(path, None, Quartz.CGRectMake(*peer_frame))
        self.snap_ghost.setPath_(path)
        self.snap_ghost.setZPosition_(19)
        self.snap_ghost.setHidden_(False)
        contact = core_ways._rect_contact(own, snapped)
        self.snap_seam.setHidden_(contact is None)
        if contact is None:
            return
        side, start, end = contact
        x, y, width, height = frames[self.own_id]
        seam = Quartz.CGPathCreateMutable()
        if side == "corner":
            px = x if start.endswith("left") else x + width
            py = y if start.startswith("top") else y + height
            Quartz.CGPathAddEllipseInRect(seam, None, Quartz.CGRectMake(px - 3.5, py - 3.5, 7, 7))
            self.snap_seam.setStrokeColor_(AppKit.NSColor.clearColor().CGColor())
        elif side in ("left", "right"):
            px = x if side == "left" else x + width
            inset = min(2.0, max(0.0, (end - start) * scale / 2))
            self.snap_seam.setStrokeColor_(theme.cg("signal"))
            Quartz.CGPathMoveToPoint(seam, None, px, y + (start - own["y"]) * scale + inset)
            Quartz.CGPathAddLineToPoint(seam, None, px, y + (end - own["y"]) * scale - inset)
        else:
            py = y if side == "top" else y + height
            inset = min(2.0, max(0.0, (end - start) * scale / 2))
            self.snap_seam.setStrokeColor_(theme.cg("signal"))
            Quartz.CGPathMoveToPoint(seam, None, x + (start - own["x"]) * scale + inset, py)
            Quartz.CGPathAddLineToPoint(seam, None, x + (end - own["x"]) * scale - inset, py)
        self.snap_seam.setPath_(seam)
        self.snap_seam.setFillColor_(theme.cg("signal"))
        self.snap_seam.setZPosition_(21)

    @objc.python_method
    def _draw_guides(self, frame):
        # Permanent interior 3x3 grid lines are removed; keep any legacy grid layers hidden.
        for layer in self.grid_layers:
            layer.setHidden_(True)
        visible = self.dragging is not None and frame is not None
        while len(self.guide_layers) < 16:
            guide = _box(("ink_3", 0.36), None)
            self.layer().addSublayer_(guide)
            self.guide_layers.append(guide)
        for guide in self.guide_layers:
            guide.setHidden_(not visible)
        if not visible:
            return
        x, y, width, height = frame
        marks = []
        for part in range(4):
            cx, cy = x + width * part / 3, y + height * part / 3
            marks.extend(((cx - 0.8, y - 7, 1.6, 6), (cx - 0.8, y + height + 1, 1.6, 6),
                          (x - 7, cy - 0.8, 6, 1.6), (x + width + 1, cy - 0.8, 6, 1.6)))
        for layer, rect in zip(self.guide_layers, marks):
            layer.setFrame_(_rect(rect))

    @objc.python_method
    def _draw_perimeter_ticks(self, frames):
        """Show 5 pt perimeter ticks on the outer border only while hovering or editing an edge."""
        focus = self.active_edge or self.hover_edge
        if not self.easy_mode or self.advanced_edges or focus is None:
            for layer in self.perimeter_tick_layers:
                layer.setHidden_(True)
            for layer in self.perimeter_corner_layers:
                layer.setHidden_(True)
            self.perimeter_highlight_layer.setHidden_(True)
            return
        display, kind, target_id, part = focus
        entries = dict(self._own_screen_entries(frames))
        rect = entries.get(str(display))
        if rect is None:
            return
        rx, ry, rw, rh = rect
        while len(self.perimeter_tick_layers) < 2:
            tick = _box("ink_2", None)
            tick.setZPosition_(26)
            self.layer().addSublayer_(tick)
            self.perimeter_tick_layers.append(tick)
        if kind == "edge":
            tick_rects = []
            for frac in (1 / 3, 2 / 3):
                if target_id == "left":
                    tick_rects.append((rx - 5, ry + rh * frac - 0.75, 5, 1.5))
                elif target_id == "right":
                    tick_rects.append((rx + rw, ry + rh * frac - 0.75, 5, 1.5))
                elif target_id == "top":
                    tick_rects.append((rx + rw * frac - 0.75, ry - 5, 1.5, 5))
                else:
                    tick_rects.append((rx + rw * frac - 0.75, ry + rh, 1.5, 5))
            for layer, trect in zip(self.perimeter_tick_layers, tick_rects):
                theme.tint(layer, background="ink_2")
                _set_layer_frame_if_changed(layer, _rect(trect))
                layer.setHidden_(False)
            span = (0.0, 1.0) if part == "whole" else (
                (0.0, 1 / 3) if part == "start" else (1 / 3, 2 / 3) if part == "middle" else (2 / 3, 1.0))
            path = Quartz.CGPathCreateMutable()
            if target_id in ("left", "right"):
                x = rx if target_id == "left" else rx + rw
                Quartz.CGPathMoveToPoint(path, None, x, ry + span[0] * rh)
                Quartz.CGPathAddLineToPoint(path, None, x, ry + span[1] * rh)
            else:
                y = ry if target_id == "top" else ry + rh
                Quartz.CGPathMoveToPoint(path, None, rx + span[0] * rw, y)
                Quartz.CGPathAddLineToPoint(path, None, rx + span[1] * rw, y)
            self.perimeter_highlight_layer.setPath_(path)
            self.perimeter_highlight_layer.setStrokeColor_(theme.cg("signal"))
            self.perimeter_highlight_layer.setOpacity_(0.9 if self.active_edge else 0.55)
            self.perimeter_highlight_layer.setHidden_(False)
        else:
            for layer in self.perimeter_tick_layers:
                layer.setHidden_(True)
            self.perimeter_highlight_layer.setHidden_(True)
        while len(self.perimeter_corner_layers) < 4:
            box = _box("panel", "edge", 2)
            box.setBorderWidth_(1.2)
            box.setZPosition_(27)
            self.layer().addSublayer_(box)
            self.perimeter_corner_layers.append(box)
        for layer, (cname, (vx, vy)) in zip(self.perimeter_corner_layers, (
            ("top_left", (rx, ry)), ("top_right", (rx + rw, ry)),
            ("bottom_left", (rx, ry + rh)), ("bottom_right", (rx + rw, ry + rh)),
        )):
            active_c = kind == "corner" and target_id == cname
            r = 4.0 if active_c else 2.5
            theme.tint(layer, background="signal" if active_c else "panel",
                       border="signal" if active_c else "edge")
            _set_layer_frame_if_changed(layer, ((vx - r, vy - r), (2 * r, 2 * r)))
            layer.setHidden_(False)

    @objc.python_method
    def _excluded_peers(self):
        return {key for key, state in self.states.items()
                if state.get("in_use") is False or state.get("shelved") or state.get("left_out")
                or any(self.tiles.get(key, {}).get(flag) for flag in ("left_out", "shelved", "dormant"))}

    @objc.python_method
    def _notch_for_display(self, display):
        notch = self.states.get(self.own_id, {}).get("notch_span")
        if notch and str(notch[0]) == str(display):
            tile = self.tiles.get(self.own_id, {})
            disp_info = (tile.get("displays") or {}).get(str(display), {})
            width_px = disp_info.get("w") or disp_info.get("width_px") or 1920
            return (notch[1], notch[2]), width_px
        return None, None

    @objc.python_method
    def _segments_for_edge(self, display, side):
        touching = edge_segments.touching_spans_for_edge(
            self.tiles, self.own_id, display, side, shelf_ids=self._excluded_peers())
        notch_span, width_px = self._notch_for_display(display) if side == "top" else (None, None)
        segs = edge_segments.segments_for_edge(
            self.desk_zone_document, self.own_id, display, side,
            touching=touching, notch_span=notch_span, display_width_px=width_px)
        drag = self.segment_drag
        if (drag is not None and str(drag["display"]) == str(display) and drag["side"] == side
                and 0 <= drag["boundary_index"] < len(segs) - 1):
            b = drag["boundary_index"]
            segs = [dict(s, span=list(s["span"])) for s in segs]
            segs[b]["span"][1] = drag["pos"]
            segs[b + 1]["span"][0] = drag["pos"]
        return segs

    @staticmethod
    def _edge_point(rect, side, fraction):
        rx, ry, rw, rh = rect
        if side == "left":
            return rx, ry + fraction * rh
        if side == "right":
            return rx + rw, ry + fraction * rh
        if side == "top":
            return rx + fraction * rw, ry
        return rx + fraction * rw, ry + rh

    @objc.python_method
    def _draw_advanced_segments(self, frames):
        for layer in self.segment_layers:
            layer.removeFromSuperlayer()
        self.segment_layers = []
        for layer in self.segment_handle_layers:
            layer.removeFromSuperlayer()
        self.segment_handle_layers = []
        if self.segment_split_layer is not None:
            self.segment_split_layer.setHidden_(True)
        if self.segment_drag_badge is not None:
            self.segment_drag_badge.setHidden_(True)
        self._segment_hit_cache = {"segments": [], "handles": [], "split": None}
        if not (self.advanced_edges and self.easy_mode) or self.own_id not in frames:
            return
        actions_on = feature_flags.edge_actions_enabled()
        entries = self._own_screen_entries(frames)
        hover = self.segment_hover
        focus = self.segment_focus
        active = self.active_edge
        drag = self.segment_drag
        split_target = None

        for display, rect in entries:
            rx, ry, rw, rh = rect
            for side in ("top", "right", "bottom", "left"):
                vertical = side in ("left", "right")
                edge_len = rh if vertical else rw
                segs = self._segments_for_edge(display, side)
                multi = len(segs) > 1
                for seg in segs:
                    idx = seg["index"]
                    low, high = seg["span"]
                    p1 = self._edge_point(rect, side, low)
                    p2 = self._edge_point(rect, side, high)
                    is_hovered = hover == ("segment", display, side, idx)
                    is_focused = focus == ("segment", display, side, idx)
                    is_active = (active is not None and len(active) == 4
                                 and active == (display, "segment", side, idx))
                    kind = seg["kind"]
                    if kind == "action" and not actions_on:
                        kind = "blocked"
                    explicit = not seg["automatic"]
                    should_draw = (kind == "cross" or kind == "action" or explicit or multi
                                   or is_hovered or is_focused or is_active)
                    self._segment_hit_cache["segments"].append({
                        "display": display, "side": side, "index": idx, "seg": seg,
                        "count": len(segs), "rect": rect, "p1": p1, "p2": p2,
                    })
                    if should_draw:
                        gap_start = 4.5 if idx > 0 else 1.5
                        gap_end = 4.5 if idx < len(segs) - 1 else 1.5
                        if vertical:
                            y1, y2 = p1[1] + gap_start, p2[1] - gap_end
                            if y2 <= y1:
                                y1, y2 = p1[1], p2[1]
                            start_pt, end_pt = (p1[0], y1), (p2[0], y2)
                        else:
                            x1, x2 = p1[0] + gap_start, p2[0] - gap_end
                            if x2 <= x1:
                                x1, x2 = p1[0], p2[0]
                            start_pt, end_pt = (x1, p1[1]), (x2, p2[1])
                        layer = Quartz.CAShapeLayer.layer()
                        layer.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                        layer.setLineCap_(Quartz.kCALineCapRound)
                        path = Quartz.CGPathCreateMutable()
                        Quartz.CGPathMoveToPoint(path, None, *start_pt)
                        Quartz.CGPathAddLineToPoint(path, None, *end_pt)
                        layer.setPath_(path)
                        if kind == "cross":
                            colour = "signal"
                        elif kind == "action":
                            colour = "amber"
                        elif explicit or multi:
                            colour = "ink_3"
                        else:
                            colour = "signal"
                        width = 6.0 if (is_hovered or is_focused or is_active) else (4.5 if kind in ("cross", "action") else 4.0)
                        opacity = 1.0 if (is_hovered or is_focused or is_active) else (0.92 if (kind in ("cross", "action") or explicit or multi) else 0.45)
                        layer.setStrokeColor_(theme.cg(colour))
                        layer.setLineWidth_(width)
                        layer.setOpacity_(opacity)
                        if kind == "blocked" and (explicit or multi):
                            layer.setLineDashPattern_([4, 3])
                        layer.setZPosition_(25.5 if (is_hovered or is_focused or is_active) else 24.5)
                        self.layer().addSublayer_(layer)
                        self.segment_layers.append(layer)

                    can_split = (not self.read_only and drag is None
                                 and (high - low) >= 2 * edge_segments.MIN_SEGMENT_SPAN - 1e-6
                                 and len(segs) < edge_segments.MAX_SEGMENTS
                                 and edge_len * (high - low) >= 18.0)
                    if can_split and (is_hovered or is_focused):
                        mid = round((low + high) / 2.0, drawn.SPAN_PLACES)
                        mx, my = self._edge_point(rect, side, mid)
                        offset = 12.0
                        if side == "left":
                            sx, sy = mx - offset, my
                        elif side == "right":
                            sx, sy = mx + offset, my
                        elif side == "top":
                            sx, sy = mx, my - offset
                        else:
                            sx, sy = mx, my + offset
                        split_target = {"display": display, "side": side, "index": idx,
                                        "pos": mid, "cx": sx, "cy": sy}

                for b_idx in range(len(segs) - 1):
                    pos = segs[b_idx]["span"][1]
                    hx, hy = self._edge_point(rect, side, pos)
                    self._segment_hit_cache["handles"].append({
                        "display": display, "side": side, "boundary_index": b_idx,
                        "pos": pos, "hx": hx, "hy": hy, "rect": rect,
                        "min_pos": segs[b_idx]["span"][0] + edge_segments.MIN_SEGMENT_SPAN,
                        "max_pos": segs[b_idx + 1]["span"][1] - edge_segments.MIN_SEGMENT_SPAN,
                    })
                    is_h_hover = hover == ("handle", display, side, b_idx)
                    is_h_focus = focus == ("handle", display, side, b_idx)
                    is_h_drag = (drag is not None and str(drag["display"]) == str(display)
                                 and drag["side"] == side and drag["boundary_index"] == b_idx)
                    active_h = is_h_hover or is_h_focus or is_h_drag
                    r = 6.5 if active_h else 5.0
                    knob = Quartz.CAShapeLayer.layer()
                    kpath = Quartz.CGPathCreateMutable()
                    Quartz.CGPathAddEllipseInRect(kpath, None, Quartz.CGRectMake(hx - r, hy - r, 2 * r, 2 * r))
                    knob.setPath_(kpath)
                    knob.setFillColor_(theme.cg("signal" if active_h else "panel"))
                    knob.setStrokeColor_(theme.cg("ground" if active_h else "ink"))
                    knob.setLineWidth_(1.8 if active_h else 1.5)
                    knob.setZPosition_(28.0)
                    self.layer().addSublayer_(knob)
                    self.segment_handle_layers.append(knob)

                    # Crisp inner orientation bar perpendicular to the edge.
                    tick = Quartz.CAShapeLayer.layer()
                    tpath = Quartz.CGPathCreateMutable()
                    if vertical:
                        Quartz.CGPathMoveToPoint(tpath, None, hx - 2.5, hy)
                        Quartz.CGPathAddLineToPoint(tpath, None, hx + 2.5, hy)
                    else:
                        Quartz.CGPathMoveToPoint(tpath, None, hx, hy - 2.5)
                        Quartz.CGPathAddLineToPoint(tpath, None, hx, hy + 2.5)
                    tick.setPath_(tpath)
                    tick.setStrokeColor_(theme.cg("ground" if active_h else "ink_2"))
                    tick.setLineWidth_(1.4)
                    tick.setLineCap_(Quartz.kCALineCapRound)
                    tick.setZPosition_(28.5)
                    self.layer().addSublayer_(tick)
                    self.segment_handle_layers.append(tick)

        if split_target is not None:
            self._segment_hit_cache["split"] = split_target
            if self.segment_split_layer is None:
                badge = Quartz.CAShapeLayer.layer()
                badge.setZPosition_(29.0)
                plus = Quartz.CAShapeLayer.layer()
                plus.setFillColor_(AppKit.NSColor.clearColor().CGColor())
                plus.setLineWidth_(1.6)
                plus.setLineCap_(Quartz.kCALineCapRound)
                badge.addSublayer_(plus)
                self.layer().addSublayer_(badge)
                self.segment_split_layer = badge
            cx, cy = split_target["cx"], split_target["cy"]
            sr = 7.5
            bpath = Quartz.CGPathCreateMutable()
            Quartz.CGPathAddEllipseInRect(bpath, None, Quartz.CGRectMake(cx - sr, cy - sr, 2 * sr, 2 * sr))
            self.segment_split_layer.setPath_(bpath)
            is_split_hover = hover is not None and hover[0] == "split"
            self.segment_split_layer.setFillColor_(theme.cg("signal" if is_split_hover else "panel"))
            self.segment_split_layer.setStrokeColor_(theme.cg("signal"))
            self.segment_split_layer.setLineWidth_(1.4)
            plus_layer = self.segment_split_layer.sublayers()[0]
            ppath = Quartz.CGPathCreateMutable()
            Quartz.CGPathMoveToPoint(ppath, None, cx - 3.2, cy)
            Quartz.CGPathAddLineToPoint(ppath, None, cx + 3.2, cy)
            Quartz.CGPathMoveToPoint(ppath, None, cx, cy - 3.2)
            Quartz.CGPathAddLineToPoint(ppath, None, cx, cy + 3.2)
            plus_layer.setPath_(ppath)
            plus_layer.setStrokeColor_(theme.cg("ground" if is_split_hover else "signal"))
            self.segment_split_layer.setHidden_(False)

        if drag is not None:
            hx, hy = self._edge_point(drag["rect"], drag["side"], drag["pos"])
            if self.segment_drag_badge is None:
                pill = _box("panel", "signal", 4)
                pill.setBorderWidth_(1.2)
                pill.setZPosition_(31.0)
                txt = _text_layer(theme.TYPE["small"], "ink")
                txt.setFont_(theme.font(theme.TYPE["small"], 700))
                pill.addSublayer_(txt)
                self.layer().addSublayer_(pill)
                self.segment_drag_badge = pill
            pct = f"{int(round(drag['pos'] * 100))}%"
            bw, bh = 36.0, 18.0
            bx = min(max(4.0, hx + (10.0 if drag["side"] != "right" else -bw - 10.0)), self.bounds().size.width - bw - 4.0)
            by = min(max(4.0, hy - bh / 2.0), self.bounds().size.height - bh - 4.0)
            theme.tint(self.segment_drag_badge, background="panel", border="signal")
            _set_layer_frame_if_changed(self.segment_drag_badge, ((bx, by), (bw, bh)))
            txt = self.segment_drag_badge.sublayers()[0]
            txt.setString_(pct)
            theme.tint(txt, foreground="ink")
            _set_layer_frame_if_changed(txt, ((0, 2), (bw, bh - 2)))
            self.segment_drag_badge.setHidden_(False)

    @objc.python_method
    def _segment_hit_at(self, point):
        if not (self.advanced_edges and self.easy_mode) or self.read_only:
            return None
        split = self._segment_hit_cache.get("split")
        if split is not None:
            if math.hypot(point.x - split["cx"], point.y - split["cy"]) <= 10.0:
                return ("split", split["display"], split["side"], split["index"], split["pos"])
        best_h = None
        for h in self._segment_hit_cache.get("handles", ()):
            d = math.hypot(point.x - h["hx"], point.y - h["hy"])
            if d <= 9.5 and (best_h is None or d < best_h[0]):
                best_h = (d, h)
        if best_h is not None:
            h = best_h[1]
            return ("handle", h["display"], h["side"], h["boundary_index"])
        best_s = None
        for s in self._segment_hit_cache.get("segments", ()):
            x1, y1 = s["p1"]
            x2, y2 = s["p2"]
            dx = max(min(x1, x2) - point.x, 0.0, point.x - max(x1, x2))
            dy = max(min(y1, y2) - point.y, 0.0, point.y - max(y1, y2))
            dist = math.hypot(dx, dy)
            if dist <= 8.0 and (best_s is None or dist < best_s[0]):
                best_s = (dist, s)
        if best_s is not None:
            s = best_s[1]
            return ("segment", s["display"], s["side"], s["index"])
        return None

    @objc.python_method
    def _segment_nav_items(self):
        items = []
        for display, _rect in self._own_screen_entries():
            for side in ("top", "right", "bottom", "left"):
                segs = self._segments_for_edge(display, side)
                for idx in range(len(segs)):
                    items.append(("segment", display, side, idx))
                    if idx < len(segs) - 1:
                        items.append(("handle", display, side, idx))
        return items

    @objc.python_method
    def _segment_accessibility_label(self, key):
        display, side, idx = key
        segs = self._segments_for_edge(display, side)
        if not 0 <= idx < len(segs):
            return ""
        seg = segs[idx]
        desc = edge_segments.describe_segment(seg, peer_labels=self.labels)
        span_text = edge_segments.format_span_percent(seg["span"])
        return tr("{edge}, segment {index} of {count}, {span}, {state}").format(
            edge=tr(core_ways.EDGE_NAMES[side]), index=idx + 1, count=len(segs),
            span=span_text, state=desc,
        )

    @objc.python_method
    def _handle_accessibility_label(self, key):
        display, side, b_idx = key
        segs = self._segments_for_edge(display, side)
        if not 0 <= b_idx < len(segs) - 1:
            return ""
        pct = int(round(segs[b_idx]["span"][1] * 100))
        return tr("{edge}, divider {index} at {percent}%").format(
            edge=tr(core_ways.EDGE_NAMES[side]), index=b_idx + 1, percent=pct,
        )

    @objc.python_method
    def _handle_accessibility_value(self, key):
        display, side, b_idx = key
        segs = self._segments_for_edge(display, side)
        if not 0 <= b_idx < len(segs) - 1:
            return 0
        return int(round(segs[b_idx]["span"][1] * 100))

    @objc.python_method
    def _segment_screen_frame(self, key):
        display, side, idx = key
        item = next((s for s in self._segment_hit_cache.get("segments", ())
                     if s["display"] == display and s["side"] == side and s["index"] == idx), None)
        if item is None:
            return AppKit.NSZeroRect
        x1, y1 = item["p1"]
        x2, y2 = item["p2"]
        rect = AppKit.NSMakeRect(min(x1, x2) - 5, min(y1, y2) - 5, abs(x2 - x1) + 10, abs(y2 - y1) + 10)
        window = self.window()
        return rect if window is None else window.convertRectToScreen_(self.convertRect_toView_(rect, None))

    @objc.python_method
    def _handle_screen_frame(self, key):
        display, side, b_idx = key
        item = next((h for h in self._segment_hit_cache.get("handles", ())
                     if h["display"] == display and h["side"] == side and h["boundary_index"] == b_idx), None)
        if item is None:
            return AppKit.NSZeroRect
        rect = AppKit.NSMakeRect(item["hx"] - 7, item["hy"] - 7, 14, 14)
        window = self.window()
        return rect if window is None else window.convertRectToScreen_(self.convertRect_toView_(rect, None))

    @objc.python_method
    def _activate_segment_key(self, key):
        display, side, idx = key
        segs = self._segments_for_edge(display, side)
        if not 0 <= idx < len(segs) or not callable(self.on_segment_click):
            return
        self.set_segment_focus(("segment", display, side, idx))
        entries = dict(self._own_screen_entries())
        rect = entries.get(str(display))
        if rect is None:
            return
        mid = (segs[idx]["span"][0] + segs[idx]["span"][1]) / 2.0
        mx, my = self._edge_point(rect, side, mid)
        anchor = AppKit.NSMakeRect(mx - 4, my - 4, 8, 8)
        self.on_segment_click(display, side, idx, segs[idx], anchor)

    @objc.python_method
    def _nudge_handle(self, key, delta):
        display, side, b_idx = key
        if self.read_only or self._locked(self.own_id, display):
            return
        segs = self._segments_for_edge(display, side)
        if not 0 <= b_idx < len(segs) - 1:
            return
        low_bound = segs[b_idx]["span"][0] + edge_segments.MIN_SEGMENT_SPAN
        high_bound = segs[b_idx + 1]["span"][1] - edge_segments.MIN_SEGMENT_SPAN
        target = round(max(low_bound, min(high_bound, segs[b_idx]["span"][1] + delta)), drawn.SPAN_PLACES)
        if (target != segs[b_idx]["span"][1] and callable(self.on_segment_resize)
                and self.on_segment_resize(display, side, b_idx, target)):
            self.announce(tr("Divider moved to {percent}%.").format(percent=int(round(target * 100))))

    @objc.python_method
    def _recentre_frame(self):
        width = self.bounds().size.width
        return width - 84, 7, 74, 24

    @objc.python_method
    def _recentre_screen_frame(self):
        rect = AppKit.NSMakeRect(*self._recentre_frame())
        window = self.window()
        if window is None:
            return rect
        return window.convertRectToScreen_(self.convertRect_toView_(rect, None))

    @objc.python_method
    def _nearest_side(self, own, peer):
        targets = {side: core_ways.place_beside({self.own_id: own, self.selected: peer},
                                                self.own_id, self.selected, side)
                   for side in ("left", "right", "top", "bottom")}
        return min(targets, key=lambda side: (targets[side]["x"] - peer["x"]) ** 2
                   + (targets[side]["y"] - peer["y"]) ** 2)

    @objc.python_method
    def _recentre_side(self, peer):
        own = self.tiles.get(self.own_id)
        tile = self.tiles.get(peer)
        if own is None or tile is None:
            return None
        contact = core_ways._rect_contact(own, tile)
        if contact and contact[0] != "corner":
            return contact[0]
        return self._nearest_side(own, tile)

    @objc.python_method
    def _is_centred(self, peer):
        if peer not in self.tiles or self.own_id not in self.tiles:
            return False
        own, tile = self.tiles[self.own_id], self.tiles[peer]
        for side in ("left", "right", "top", "bottom"):
            target = core_ways.place_beside({self.own_id: own, peer: tile}, self.own_id, peer, side)
            if target["x"] == tile["x"] and target["y"] == tile["y"]:
                return True
        return False

    @objc.python_method
    def _viewport_zoomed(self):
        return self.viewport.zoom != 1.0 or self.viewport.pan != (0.0, 0.0)

    @objc.python_method
    def _can_recentre_tile(self):
        return (self.selected not in (None, self.own_id, self.fixed_machine_id)
                and self.selected in self.tiles and self.own_id in self.tiles
                and not self._is_locked(self.selected, None)
                and not self._is_centred(self.selected))

    @objc.python_method
    def _show_recentre(self):
        return not self.read_only and (self._can_recentre_tile() or self._viewport_zoomed())

    @objc.python_method
    def recentre_selected(self):
        if self.read_only or self.dragging is not None:
            return False
        zoomed = self._viewport_zoomed()
        if self._can_recentre_tile():
            peer = self.selected
            side = self._recentre_side(peer)
            if side is not None:
                self.tiles[peer] = core_ways.place_beside(self.tiles, self.own_id, peer, side)
                self.viewport.reset()
                self._draw(True)
                if self.on_layout_change:
                    self.on_layout_change(self.tiles, peer, snap=False)
                return True
        if zoomed:
            self.fit_map()
            return True
        return False

    @objc.python_method
    def _recentre_hit(self, point):
        if not self._show_recentre():
            return False
        x, y, width, height = self._recentre_frame()
        return x <= point.x <= x + width and y <= point.y <= y + height

    @objc.python_method
    def tile_at(self, point):
        frames, _scale = self._map()
        def hit(key, frame):
            rects = [(x - 2, y - 2, width + 4, height + 4)
                     for x, y, width, height in self._screen_frames(key)]
            return any(x <= point.x <= x + width and y <= point.y <= y + height
                       for x, y, width, height in rects or [frame])
        return next((key for key, frame in reversed(list(frames.items())) if hit(key, frame)), None)

    @objc.python_method
    def display_at(self, point):
        frames, scale = self._map()
        for key in reversed(list(self.tiles)):
            tile, state = self.tiles[key], self.states.get(key, {})
            if (not tile.get("displays")
                    or any(tile.get(flag) or state.get(flag) for flag in ("left_out", "shelved", "dormant"))
                    or tile.get("in_use") is False or state.get("in_use") is False):
                continue
            frame = frames[key]
            map_x, map_y = frame[0] - self.tiles[key]["x"] * scale, frame[1] - self.tiles[key]["y"] * scale
            screens = reversed(core_ways._display_frames(self.tiles[key]))
            for screen in screens:
                rect = (screen["x"] * scale + map_x, screen["y"] * scale + map_y,
                        screen["w"] * scale, screen["h"] * scale)
                if rect[0] <= point.x <= rect[0] + rect[2] and rect[1] <= point.y <= rect[1] + rect[3]:
                    return key, screen["display"]
        return None, None

    @objc.python_method
    def _cycle_hit(self, key, point):
        frames, _scale = self._map()
        x, y, width, height = self._cycle_hit_rect(frames[key])
        return self._shows_cycle(key) and x <= point.x <= x + width and y <= point.y <= y + height

    @objc.python_method
    def _stop_tile_animations(self, key):
        layers = [self.layer_for_tile.get(key), self.label_for_tile.get(key),
                  self.state_for_tile.get(key), self.outcome_for_tile.get(key),
                  self.dot_for_tile.get(key), self.cycle_for_tile.get(key),
                  self.resize_layers.get(key), *self.focus_layers]
        layers.extend(self.display_layers.get(key, ()))
        layers.extend(self.display_number_layers.get(key, ()))
        for layer in layers:
            if layer is not None:
                layer.removeAllAnimations()

    @objc.python_method
    def toggle_cycle(self, key):
        if self.read_only or not self.cycle_enabled or key == self.own_id or key not in self.tiles:
            return
        self.cycle[key] = not self.cycle.get(key, True)
        if self.on_cycle_change:
            self.on_cycle_change(key, self.cycle[key])
        self._draw(False)

    def updateTrackingAreas(self):
        for area in self.trackingAreas():
            self.removeTrackingArea_(area)
        area = AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingMouseMoved |
            AppKit.NSTrackingActiveInKeyWindow,
            self, None)
        self.addTrackingArea_(area)
        objc.super(AtlasCanvas, self).updateTrackingAreas()

    def mouseEntered_(self, event):
        self.mouseMoved_(event)

    def mouseMoved_(self, event):
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        recentre_hovered = self._recentre_hit(point)
        seg_hit = self._segment_hit_at(point) if (self.advanced_edges and self.easy_mode) else None
        easy_edge = None if seg_hit is not None else self._easy_edge_at(point)
        if self.advanced_edges and easy_edge is not None and easy_edge[1] == "edge":
            easy_edge = None
        hovered, display = self.display_at(point)
        if hovered is None:
            hovered = self.tile_at(point)
        # Hover first: the resize hit answers only for the hovered or selected tile.
        changed = (hovered != self.hovered or recentre_hovered != self.recentre_hovered
                   or easy_edge != self.hover_edge or seg_hit != self.segment_hover)
        self.hovered = hovered
        self.recentre_hovered = recentre_hovered
        self.hover_edge = easy_edge
        self.segment_hover = seg_hit
        if seg_hit is not None:
            if seg_hit[0] == "handle":
                cursor = (AppKit.NSCursor.resizeUpDownCursor() if seg_hit[2] in ("left", "right")
                          else AppKit.NSCursor.resizeLeftRightCursor())
                cursor.set()
            else:
                AppKit.NSCursor.pointingHandCursor().set()
        elif easy_edge is not None:
            AppKit.NSCursor.pointingHandCursor().set()
        elif self._resize_hit(point) is not None:
            self._resize_cursor().set()
        elif self._third_hit(point):
            AppKit.NSCursor.pointingHandCursor().set()
        elif display is not None and hovered in self.tiles and len(self.tiles[hovered].get("displays") or {}) > 1 and not self.read_only:
            AppKit.NSCursor.openHandCursor().set()
        elif hovered is not None and self.machine_picker:
            AppKit.NSCursor.pointingHandCursor().set()
        elif hovered is not None and hovered != self.fixed_machine_id and not self.read_only:
            AppKit.NSCursor.openHandCursor().set()
        else:
            AppKit.NSCursor.arrowCursor().set()
        if changed:
            self._draw(False)

    def mouseExited_(self, _event):
        self.hovered = None
        self.recentre_hovered = False
        self.hover_edge = None
        self.segment_hover = None
        if self.dragging is None and self.segment_drag is None:
            AppKit.NSCursor.arrowCursor().set()
        self._draw(False)

    def rightMouseDown_(self, event):
        if self.read_only or not (callable(self.on_screen_lock) or callable(self.on_screen_rename)):
            return
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        peer, display = self.display_at(point)
        if peer is None:
            peer = self.tile_at(point)
        if peer is None or peer not in self.tiles:
            return
        self._show_screen_menu(peer, display, point)

    @objc.python_method
    def show_menu_for(self, peer):
        if (self.read_only or peer not in self.tiles
                or not (callable(self.on_screen_lock) or callable(self.on_screen_rename))):
            return False
        row = next((row for row in self._padlock_frames() if row[0] == peer), None)
        if row is None:
            return False
        x, y, width, height = row[4]
        self._show_screen_menu(peer, row[1], AppKit.NSMakePoint(x + width / 2, y + height / 2))
        return True

    @objc.python_method
    def _show_screen_menu(self, peer, display, point):
        tile = self.tiles[peer]
        separate = len(tile.get("displays") or {}) > 1
        if not separate or display is None:
            display = str(next(iter(tile.get("displays") or {"0": {}}), "0"))
        numbers = identify_screens.display_numbers(tile)
        custom_name = self._screen_name(peer, display)
        screen_label = custom_name or (tr("Screen {number}").format(number=numbers.get(display, 1)) if separate else "")
        locked = self._is_screen_locked(peer, display)
        import easy_edge_popover
        easy_edge_popover.show_tile_context_menu(
            self, point,
            machine_label=self.labels.get(peer, tr("Computer")),
            screen_label=screen_label,
            locked=locked,
            multi_screen=separate,
            has_custom_name=bool(custom_name),
            can_toggle_lock=not self.read_only and callable(self.on_screen_lock),
            on_toggle_lock=(lambda m=peer, d=display: self.on_screen_lock(m, d)) if callable(self.on_screen_lock) else None,
            can_rename=not self.read_only and callable(self.on_screen_rename),
            on_rename=(lambda m=peer, d=display: self.on_screen_rename(m, d)) if callable(self.on_screen_rename) else None,
        )

    def view_stringForToolTip_point_userData_(self, _view, _tag, point, _data):
        if _data == 2:
            key, display = self.display_at(point)
            if key is None:
                key = self.tile_at(point)
            name = self.labels.get(key, tr("an unknown computer"))
            screen = self._screen_name(key, display) if display is not None else ""
            return "\n".join(filter(None, (name, screen)))
        hit = self._third_hit_segment(point)
        if hit:
            return self._third_tooltip(*hit)
        return tr("In the shortcut's cycle")

    def accessibilityPerformPress(self):
        if self.clear_mode and self.selected in self.tiles and self.on_clear_drawing:
            self.on_clear_drawing(self.selected)
            return True
        if self.machine_picker and self.selected in self.tiles:
            self.select_tile(self.selected)
            return True
        if self.selected in self.tiles and self.selected != self.own_id:
            self.toggle_cycle(self.selected)
            return True
        return False

    def mouseDown_(self, event):
        self.window().makeFirstResponder_(self)
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        if self.reset_mode and not self.read_only:
            machine, display = self.display_at(point)
            if (machine is not None and display is not None and self.on_reset_zones
                    and not self._locked(machine, display)):
                self.on_reset_zones(machine, display)
            return
        if self.clear_mode and not self.read_only:
            machine, display = self.display_at(point)
            machine = machine or self.tile_at(point)
            if machine is not None and self.on_clear_drawing and not self._locked(machine, display):
                self.on_clear_drawing(machine)
            return
        editor = getattr(self, "resistance_editor", None)
        if editor is not None and editor.editing and not self.read_only:
            key = crossing_resistance.hit(self.resistance_segments(), (point.x, point.y))
            if key is not None:
                editor.select(key, bool(event.modifierFlags() & AppKit.NSEventModifierFlagShift))
                return
        if self.advanced_edges and self.easy_mode and not self.read_only:
            seg_hit = self._segment_hit_at(point)
            if seg_hit is not None:
                kind = seg_hit[0]
                if kind == "split":
                    _k, display, side, seg_idx, pos = seg_hit
                    if not self._locked(self.own_id, display) and callable(self.on_segment_split):
                        self.on_segment_split(display, side, pos, seg_idx)
                    return
                if kind == "handle":
                    _k, display, side, b_idx = seg_hit
                    if self._locked(self.own_id, display):
                        return
                    h = next((item for item in self._segment_hit_cache.get("handles", ())
                              if item["display"] == display and item["side"] == side and item["boundary_index"] == b_idx), None)
                    if h is not None:
                        self.segment_drag = {
                            "display": display, "side": side, "boundary_index": b_idx,
                            "rect": h["rect"], "min_pos": h["min_pos"], "max_pos": h["max_pos"],
                            "pos": h["pos"], "original_pos": h["pos"],
                        }
                        self.set_segment_focus(("handle", display, side, b_idx))
                        self._draw(False)
                    return
                if kind == "segment":
                    _k, display, side, seg_idx = seg_hit
                    self.segment_press = (display, side, seg_idx)
                    self.segment_press_point = (point.x, point.y)
                    self.set_segment_focus(("segment", display, side, seg_idx))
                    return
        if getattr(self, "easy_mode", False) and callable(getattr(self, "on_easy_click", None)):
            easy_hit = self._easy_edge_at(point)
            if easy_hit is not None and not (self.advanced_edges and easy_hit[1] == "edge"):
                self.easy_press = easy_hit
                self.easy_press_point = (point.x, point.y)
                return
        corner = self._corner_hit(point)
        if corner is not None:
            self.third_pressed = corner
            return
        resize_key = self._resize_hit(point)
        if resize_key is not None and not self.read_only and self._locked(resize_key, None):
            return
        if resize_key is not None:
            frames, scale = self._map()
            original = copy.deepcopy(self.tiles[resize_key])
            frame = frames[resize_key]
            self._stop_tile_animations(resize_key)
            self.keyboard_focus = False
            self._focus_tile(resize_key)
            self.third_pressed = None
            self.dragging = {"key": resize_key, "resize": True, "original": original,
                             "pointer_x": point.x, "pointer_y": point.y, "scale": scale,
                             "map_x": frame[0] - original["x"] * scale,
                             "map_y": frame[1] - original["y"] * scale, "moved": False}
            # Picking a machine in profiles mode switches the viewed layout. A grip edits the
            # current picture instead; This Mac's move-selection handler also resets selection.
            if self.on_select and not self.machine_picker and resize_key != self.fixed_machine_id:
                self.on_select(resize_key)
            self._resize_cursor().set()
            self._draw(False)
            return
        screen_editor = getattr(self, "screen_editor", None)
        if screen_editor is not None:
            machine, display = self.display_at(point)
            if machine is None:
                hit = self.tile_at(point)
                if hit is not None and not self.tiles[hit].get("displays"):
                    machine = hit
            screen_editor.select(machine, display)
        hit_key, display = self.display_at(point)
        if hit_key is None:
            hit_key = self.tile_at(point)
        picking = self.machine_picker and hit_key is not None and hit_key != self.own_id
        self.third_pressed = None if self.read_only or picking else self._third_hit(point)
        if self.third_pressed:
            return
        if self._recentre_hit(point):
            self.recentre_selected()
            return
        key = hit_key
        if key is None:
            return
        if event.clickCount() > 1 and self.machine_picker and screen_editor is not None:
            self.select_tile(key)
            return
        if event.clickCount() > 1 and not self.machine_picker and not self.read_only and key != self.own_id and self.on_rename:
            self._focus_tile(key)
            self.on_rename(key)
            return
        if event.clickCount() > 1 and not self.machine_picker and key == self.own_id:
            self.announce(tr("Rename this Mac on Computers."))
            return
        if self._cycle_hit(key, point):
            self.toggle_cycle(key)
            return
        if key == self.fixed_machine_id and display is None:
            if self.machine_picker:
                self.select_tile(key)
            elif screen_editor is not None:
                self.last_announcement = ""
                self.setAccessibilityLabel_(self._description())
            return
        self._stop_tile_animations(key)
        self.keyboard_focus = False
        self._focus_tile(key)
        frames, scale = self._map()
        origin_id = self.own_id if self.own_id in frames else key
        origin = self.tiles[origin_id]
        map_x = frames[origin_id][0] - origin["x"] * scale
        map_y = frames[origin_id][1] - origin["y"] * scale
        tile, state = self.tiles[key], self.states.get(key, {})
        inactive = (any(tile.get(flag) or state.get(flag) for flag in ("left_out", "shelved", "dormant"))
                    or tile.get("in_use") is False or state.get("in_use") is False)
        if self.on_select and (self.read_only or inactive or not self.machine_picker):
            self.on_select(key)
        if self.read_only or inactive or self._locked(key, display):
            self._draw(False)
            return
        single_screen = len(self.tiles[key].get("displays") or {}) == 1
        # A lone display moves as a whole tile. The fixed Mac cannot commit
        # that move on release, so keep its saved seam throughout the drag.
        if single_screen and key == self.fixed_machine_id:
            self._draw(False)
            return
        offsets = self.tiles[key].get("display_offsets", {})
        split = not single_screen and display is not None and display in offsets
        option = bool(event.modifierFlags() & AppKit.NSEventModifierFlagOption)
        if not single_screen and display is not None:
            self.dragging = {"key": key, "display": display, "display_offset": dict(offsets.get(display, {"x": 0, "y": 0})),
                             "pointer_x": point.x, "pointer_y": point.y,
                             "scale": scale,
                             "map_x": map_x, "map_y": map_y,
                             "moved": False,
                             "split_toggle": option and not split, "group_toggle": option and split}
            AppKit.NSCursor.closedHandCursor().set()
            self._draw(False)
            return
        frame = frames[key]
        self.dragging = {"key": key, "pointer_x": point.x - frame[0], "pointer_y": point.y - frame[1],
                         "map_x": map_x, "map_y": map_y, "scale": scale,
                         "moved": False}
        AppKit.NSCursor.closedHandCursor().set()
        self._draw(False)

    def mouseDragged_(self, event):
        if self.segment_drag is not None:
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            drag = self.segment_drag
            rx, ry, rw, rh = drag["rect"]
            raw = ((point.y - ry) / max(1.0, rh) if drag["side"] in ("left", "right")
                   else (point.x - rx) / max(1.0, rw))
            free = bool(event.modifierFlags() & AppKit.NSEventModifierFlagOption)
            drag["pos"] = edge_segments.snap_position(
                raw, free=free, low_bound=drag["min_pos"], high_bound=drag["max_pos"])
            self._draw(False)
            return
        if self.dragging is None:
            return
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        scale = self.dragging["scale"]
        key = self.dragging["key"]
        if self.dragging.get("resize"):
            original = self.dragging["original"]
            self.tiles[key] = core_ways.resize_from_drag(
                original, (point.x - self.dragging["pointer_x"]) / scale,
                (point.y - self.dragging["pointer_y"]) / scale)
            self.dragging["moved"] = self.tiles[key] != original
            self._draw(False)
            return
        if self.dragging.get("display") is not None:
            display = self.dragging["display"]
            dx = round((point.x - self.dragging["pointer_x"]) / scale)
            dy = round((point.y - self.dragging["pointer_y"]) / scale)
            tile = dict(self.tiles[key])
            offsets = dict(tile.get("display_offsets", {}))
            start = self.dragging["display_offset"]
            offsets[display] = {"x": start["x"] + dx, "y": start["y"] + dy}
            tile["display_offsets"] = offsets
            self.tiles[key] = tile
            self.dragging["moved"] = self.dragging["moved"] or bool(dx or dy)
            self._draw(False)
            return
        tile = dict(self.tiles[key])
        tile["x"] = round((point.x - self.dragging["pointer_x"] - self.dragging["map_x"]) / scale)
        tile["y"] = round((point.y - self.dragging["pointer_y"] - self.dragging["map_y"]) / scale)
        self.dragging["moved"] = self.dragging["moved"] or tile["x"] != self.tiles[key]["x"] or tile["y"] != self.tiles[key]["y"]
        self.tiles[key] = tile
        self._draw(False)

    def mouseUp_(self, event):
        if self.segment_drag is not None:
            drag, self.segment_drag = self.segment_drag, None
            AppKit.NSCursor.arrowCursor().set()
            if abs(drag["pos"] - drag["original_pos"]) > 1e-6 and callable(self.on_segment_resize):
                self.on_segment_resize(drag["display"], drag["side"], drag["boundary_index"], drag["pos"])
            self._draw(False)
            return
        if self.segment_press is not None:
            pressed, start_pt = self.segment_press, self.segment_press_point
            self.segment_press = None
            self.segment_press_point = None
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            if (start_pt is not None
                    and abs(point.x - start_pt[0]) + abs(point.y - start_pt[1]) <= 8
                    and callable(self.on_segment_click)):
                display, side, seg_idx = pressed
                segs = self._segments_for_edge(display, side)
                if 0 <= seg_idx < len(segs):
                    anchor = AppKit.NSMakeRect(point.x - 4, point.y - 4, 8, 8)
                    self.on_segment_click(display, side, seg_idx, segs[seg_idx], anchor)
            return
        if getattr(self, "easy_press", None) is not None:
            pressed, start_pt = self.easy_press, getattr(self, "easy_press_point", None)
            self.easy_press = None
            self.easy_press_point = None
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            if (start_pt is not None
                    and abs(point.x - start_pt[0]) + abs(point.y - start_pt[1]) <= 8
                    and callable(getattr(self, "on_easy_click", None))):
                display, kind, target_id, part = pressed
                anchor = AppKit.NSMakeRect(point.x - 4, point.y - 4, 8, 8)
                self.on_easy_click(display, kind, target_id, part, anchor)
            return
        if self.third_pressed:
            pressed, self.third_pressed = self.third_pressed, None
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            if self._third_hit(point) == pressed and self.on_third:
                self.on_third(*pressed)
            return
        if self.dragging is None:
            return
        key, moved = self.dragging["key"], self.dragging["moved"]
        if self.dragging.get("resize"):
            self.dragging = None
            AppKit.NSCursor.arrowCursor().set()
            self._draw(False)
            if moved:
                self._commit_resize(key)
            return
        display = self.dragging.get("display")
        split_toggle = self.dragging.get("split_toggle", False)
        group_toggle = self.dragging.get("group_toggle", False)
        preview = self.snap_preview() if moved and display is None else None
        if moved and display is not None:
            active = {peer: tile for peer, tile in self.tiles.items()
                      if not any(tile.get(flag) or self.states.get(peer, {}).get(flag)
                                 for flag in ("left_out", "shelved", "dormant"))
                      and tile.get("in_use") is not False
                      and self.states.get(peer, {}).get("in_use") is not False}
            self.tiles[key] = core_ways.snap_display(
                active, key, display, radius=self.snap_radius_for_scale(self.dragging["scale"]))
        if preview is not None:
            self.tiles[key] = preview
        self.dragging = None
        if preview is not None or (moved and display is not None):
            self._draw(True)
        AppKit.NSCursor.arrowCursor().set()
        if (not moved and not split_toggle and not group_toggle and self.machine_picker
                and (self.read_only or getattr(self, "screen_editor", None) is None)):
            self.select_tile(key)
        if (key != self.fixed_machine_id or display is not None) and self.on_layout_change and (moved or (display is not None and (split_toggle or group_toggle))):
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            if display is not None and not moved and (split_toggle or group_toggle):
                tile = dict(self.tiles[key])
                offsets = dict(tile.get("display_offsets", {}))
                if split_toggle:
                    offsets[display] = {"x": 0, "y": 0}
                else:
                    offsets.pop(display, None)
                updated = {**tile, "display_offsets": offsets}
                if not offsets:
                    updated.pop("display_offsets", None)
                self.tiles[key] = updated
                self.on_layout_change(self.tiles, key, snap=False)
                return
            if display is None and point.y > self.bounds().size.height and self.on_leave_out:
                self.on_leave_out(key)
                return
            # The preview already decided any snap; a second snap in the app, on the scale after the
            # drop, could move a tile the preview said would stay.
            self.on_layout_change(self.tiles, key, snap=False)

    def keyDown_(self, event):
        self.keyboard_focus = True
        if (self.clear_mode and self.selected in self.tiles and self.on_clear_drawing
                and event.keyCode() in (36, 49)):
            self.on_clear_drawing(self.selected)
            return
        picking = getattr(self, "machine_picker", False)
        editing_segments = (not picking and not self.read_only
                            and self.advanced_edges and self.easy_mode)
        if editing_segments and event.keyCode() == 53 and self.segment_focus is not None:
            self.set_segment_focus(None)
            return
        if (editing_segments and event.keyCode() == 14 and not event.modifierFlags() & (
                    AppKit.NSEventModifierFlagCommand | AppKit.NSEventModifierFlagControl)):
            items = self._segment_nav_items()
            if items:
                self.set_segment_focus(items[0])
                if items[0][0] == "segment":
                    self.announce(self._segment_accessibility_label(items[0][1:]))
            return
        if editing_segments and self.segment_focus is not None:
            code = event.keyCode()
            mods = event.modifierFlags()
            focus_kind, f_disp, f_side, f_idx = self.segment_focus
            if code == 48:
                items = self._segment_nav_items()
                if self.segment_focus in items:
                    backwards = bool(mods & AppKit.NSEventModifierFlagShift)
                    nxt = items.index(self.segment_focus) + (-1 if backwards else 1)
                    if 0 <= nxt < len(items):
                        self.set_segment_focus(items[nxt])
                        if items[nxt][0] == "segment":
                            self.announce(self._segment_accessibility_label(items[nxt][1:]))
                        else:
                            self.announce(self._handle_accessibility_label(items[nxt][1:]))
                        return
                self.set_segment_focus(None)
                objc.super(AtlasCanvas, self).keyDown_(event)
                return
            if focus_kind == "handle":
                vertical = f_side in ("left", "right")
                step = edge_segments.FINE_STEP if (mods & (AppKit.NSEventModifierFlagOption | AppKit.NSEventModifierFlagShift)) else edge_segments.SNAP_STEP
                if (vertical and code == 126) or (not vertical and code == 123):
                    self._nudge_handle((f_disp, f_side, f_idx), -step)
                    return
                if (vertical and code == 125) or (not vertical and code == 124):
                    self._nudge_handle((f_disp, f_side, f_idx), step)
                    return
                if code in (51, 117):
                    if (not self._locked(self.own_id, f_disp) and callable(self.on_segment_merge)
                            and self.on_segment_merge(f_disp, f_side, f_idx)):
                        self.set_segment_focus(("segment", f_disp, f_side, f_idx))
                        self.announce(tr("Merged segments."))
                    return
            elif focus_kind == "segment":
                if code in (36, 49):
                    self._activate_segment_key((f_disp, f_side, f_idx))
                    return
                if code in (1, 24):
                    if (not self._locked(self.own_id, f_disp) and callable(self.on_segment_split)
                            and self.on_segment_split(f_disp, f_side, None, f_idx)):
                        self.announce(tr("Split {edge}.").format(edge=tr(core_ways.EDGE_NAMES[f_side])))
                    return
                if code in (51, 117):
                    segs = self._segments_for_edge(f_disp, f_side)
                    if len(segs) > 1 and not self._locked(self.own_id, f_disp) and callable(self.on_segment_merge):
                        b_idx = min(f_idx, len(segs) - 2)
                        if self.on_segment_merge(f_disp, f_side, b_idx):
                            self.set_segment_focus(("segment", f_disp, f_side, max(0, b_idx)))
                            self.announce(tr("Merged segments."))
                    return
                if code in (123, 124, 125, 126):
                    items = self._segment_nav_items()
                    if self.segment_focus in items:
                        delta = -1 if code in (123, 126) else 1
                        nxt = (items.index(self.segment_focus) + delta) % len(items)
                        self.set_segment_focus(items[nxt])
                        if items[nxt][0] == "segment":
                            self.announce(self._segment_accessibility_label(items[nxt][1:]))
                        else:
                            self.announce(self._handle_accessibility_label(items[nxt][1:]))
                        return
        if picking and event.keyCode() in (36, 49):
            self.select_tile(self.selected)
            return
        if event.keyCode() == 8 and self._show_recentre():
            self.recentre_selected()
            return
        vectors = {123: (-1, 0), 124: (1, 0), 125: (0, 1), 126: (0, -1)}
        vector = vectors.get(event.keyCode())
        if (not self.read_only and not picking and event.keyCode() in (36, 120)
                and self.selected not in (None, self.own_id) and self.on_rename):
            self.on_rename(self.selected)
            return
        if event.keyCode() == 49 and self.cycle_enabled and self.selected not in (None, self.own_id):
            self.toggle_cycle(self.selected)
            return
        if event.keyCode() == 48 and self.selected is not None:
            ordered = self.reading_order()
            backwards = bool(event.modifierFlags() & AppKit.NSEventModifierFlagShift)
            next_index = ordered.index(self.selected) + (-1 if backwards else 1) if self.selected in ordered else 0
            if 0 <= next_index < len(ordered):
                if picking:
                    self._focus_tile(ordered[next_index])
                    self._draw(False)
                else:
                    self.select_tile(ordered[next_index])
                return
            self.keyboard_focus = False
            self._draw(False)
        if vector is not None and self.selected not in self.tiles:
            return
        if self.read_only and vector is not None:
            return
        if vector is not None and not picking and self._locked(self.selected, None):
            return
        if vector is not None and event.modifierFlags() & AppKit.NSEventModifierFlagOption:
            if not self._can_resize(self.selected):
                return
            tile = self.tiles[self.selected]
            long_side = max(tile["w"], tile["h"])
            resized = core_ways.resize_tile(tile, long_side + (vector[0] + vector[1]) * long_side / 8)
            if resized != tile:
                self.tiles[self.selected] = resized
                self._draw(True)
                self._commit_resize(self.selected)
            return
        if vector is None or self.selected is None or self.selected == self.fixed_machine_id:
            objc.super(AtlasCanvas, self).keyDown_(event)
            return
        tile = dict(self.tiles[self.selected])
        tile["x"] += round(tile["w"] / 3) * vector[0]
        tile["y"] += round(tile["h"] / 3) * vector[1]
        self.tiles[self.selected] = tile
        sentence = f"{self.labels.get(self.selected, 'Computer')} moved one third."
        self._draw(True)
        if self.on_layout_change:
            self.on_layout_change(self.tiles, self.selected, snap=False)
        else:
            self.announce(sentence)


class PushStrip(AppKit.NSView):
    """A single accessible resistance slider with live pressure on the same track."""

    HEIGHT = 44.0
    MAXIMUM = MAX_RESISTANCE
    INSET = 18.0
    TRACK_TOP = 11.0
    TRACK_HEIGHT = 5.0
    drawn_focus = False

    def isFlipped(self):
        return True

    @objc.python_method
    def setup(self):
        self.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.minimum_height = self.heightAnchor().constraintEqualToConstant_(self.HEIGHT)
        self.minimum_height.setActive_(True)
        self.setWantsLayer_(True)
        self._value = 120
        self._pressure = 0.0
        self._active_edge = "right"
        self._crossing = False
        self._flash_timer = None
        self.on_change = None
        self.other_name = tr("Other computer")
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilitySliderRole)
        self.setAccessibilityLabel_(tr("Resistance"))
        self.setAccessibilityValue_(self._value)
        self._update_accessibility_description()
        return self

    def acceptsFirstResponder(self):
        return True

    def becomeFirstResponder(self):
        self.setNeedsDisplay_(True)
        return True

    def resignFirstResponder(self):
        self.setNeedsDisplay_(True)
        return True

    @objc.python_method
    def refresh_keyboard_focus(self):
        from widgets import keyboard_focus_visible

        if keyboard_focus_visible(self) != self.drawn_focus:
            self.setNeedsDisplay_(True)

    @objc.python_method
    def set_value(self, value, notify=False):
        value = max(0, min(self.MAXIMUM, int(round(float(value)))))
        if value == self._value:
            return
        self._value = value
        self.setAccessibilityValue_(value)
        self._update_accessibility_description()
        self.setNeedsDisplay_(True)
        if notify and self.on_change is not None:
            self.on_change(value)

    @objc.python_method
    def set_other_name(self, name):
        name = name or tr("Other computer")
        if name != self.other_name:
            self.other_name = name
            self.setNeedsDisplay_(True)

    @objc.python_method
    def peer_label_text(self, width=None):
        width = self.bounds().size.width if width is None else width
        font = theme.font(theme.TYPE["eyebrow"], 600)
        attributes = native_dictionary({AppKit.NSFontAttributeName: font,
                      AppKit.NSForegroundColorAttributeName: theme.colour("ink_3"),
                      AppKit.NSKernAttributeName: 1.45})
        text = AppKit.NSString.stringWithString_(i18n.upper(self.other_name))
        available = max(1.0, width / 2 - 16)
        value = i18n.upper(self.other_name)
        while value and AppKit.NSString.stringWithString_(value + "…").sizeWithAttributes_(attributes).width > available:
            value = value[:-1]
        return value + "…" if value != i18n.upper(self.other_name) else i18n.upper(self.other_name)

    @objc.python_method
    def show(self, fraction, other_name=None):
        other_name = other_name or tr("Other computer")
        self.set_value(float(fraction) * self.MAXIMUM)
        self.set_other_name(other_name)

    @objc.python_method
    def set_pressure(self, pressure, edge=None, crossed=False):
        if self._flash_timer is not None:
            self._flash_timer.invalidate()
            self._flash_timer = None
        self._crossing = bool(crossed)
        if edge:
            self._active_edge = edge
        self._pressure = max(0.0, min(float(pressure), self.MAXIMUM))
        if self._crossing:
            timer = AppKit.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
                0.12, self, "clearCrossingFlash:", None, False
            )
            AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(timer, AppKit.NSRunLoopCommonModes)
            self._flash_timer = timer
        self._update_accessibility_description()
        self.setNeedsDisplay_(True)

    def clearCrossingFlash_(self, _timer):
        self._flash_timer = None
        self._crossing = False
        self._pressure = 0.0
        self._update_accessibility_description()
        self.setNeedsDisplay_(True)

    def accessibilityHelp(self):
        return self._accessibility_description

    def accessibilityPerformIncrement(self):
        self.nudge(1)
        return True

    def accessibilityPerformDecrement(self):
        self.nudge(-1)
        return True

    @objc.python_method
    def _update_accessibility_description(self):
        pressure = int(round(self._pressure))
        if pressure > 0:
            sentence = tr("Current pressure {pressure} of {value} pointer units at the {edge} edge.")
            self._accessibility_description = sentence.format(
                pressure=pressure, value=self._value, edge=tr(core_ways.EDGE_NAMES[self._active_edge]))
        else:
            self._accessibility_description = tr("No push. Current pressure is 0 of {value} pointer units.").format(
                value=self._value)
        self.setAccessibilityHelp_(self._accessibility_description)

    @objc.python_method
    def move_to(self, fraction):
        self.set_value(slider_value(float(fraction)), notify=True)

    @objc.python_method
    def nudge(self, direction, fine=False):
        self.set_value(self._value + direction * (1 if fine else 10), notify=True)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self.set_value(value)

    def mouseDown_(self, event):
        self._drag(event)

    def mouseDragged_(self, event):
        self._drag(event)

    @objc.python_method
    def _drag(self, event):
        self.window().makeFirstResponder_(self)
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        width = self.bounds().size.width
        self.move_to((point.x - self.INSET) / max(1.0, width - 2 * self.INSET))

    def keyDown_(self, event):
        keys = event.charactersIgnoringModifiers()
        steps = {AppKit.NSLeftArrowFunctionKey: -1, AppKit.NSDownArrowFunctionKey: -1,
                 AppKit.NSRightArrowFunctionKey: 1, AppKit.NSUpArrowFunctionKey: 1}
        direction = steps.get(keys[0]) if keys else None
        if direction is None:
            objc.super(PushStrip, self).keyDown_(event)
            return
        self.nudge(direction, fine=bool(event.modifierFlags() & AppKit.NSEventModifierFlagOption))

    def drawRect_(self, _rect):
        from Foundation import NSMakeRect, NSString

        width = self.bounds().size.width
        if width <= 0:
            return
        left = resistance_x(width, 0)
        right = resistance_x(width, self.MAXIMUM)
        span = max(0.0, right - left)

        def color(role):
            theme.colour(role).set()

        def text(value, x, y, w, h, font, role, align="center", kern=None):
            value = str(value)
            attributes = {AppKit.NSFontAttributeName: font,
                          AppKit.NSForegroundColorAttributeName: theme.colour(role)}
            if kern is not None:
                attributes[AppKit.NSKernAttributeName] = kern
            attributes = native_dictionary(attributes)
            drawing = NSString.stringWithString_(value)
            if align in ("left", "right") and drawing.sizeWithAttributes_(attributes).width > w:
                while value and NSString.stringWithString_(value + "…").sizeWithAttributes_(attributes).width > w:
                    value = value[:-1]
                drawing = NSString.stringWithString_(value + "…")
            size = drawing.sizeWithAttributes_(attributes)
            if align == "right":
                x += max(0, w - size.width)
                w = size.width
            elif align == "center":
                x += max(0, (w - size.width) / 2)
                w = size.width
            drawing.drawInRect_withAttributes_(NSMakeRect(x, y, w, h), attributes)

        track = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(left, self.TRACK_TOP, span, self.TRACK_HEIGHT), 3, 3
        )
        color("well")
        track.fill()
        color("ink_3")
        track.setLineWidth_(1.0)
        track.stroke()

        head = resistance_x(width, slider_fraction(self._pressure), maximum=1)
        if self._pressure > 0:
            fill = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(left, self.TRACK_TOP + 0.5, max(0.0, head - left), self.TRACK_HEIGHT - 1), 2.5, 2.5
            )
            color("signal")
            fill.fill()

        thumb_x = resistance_x(width, slider_fraction(self._value), maximum=1)
        from widgets import keyboard_focus_visible
        self.drawn_focus = keyboard_focus_visible(self)
        if self.drawn_focus:
            focus = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(left - 7, self.TRACK_TOP - 5, span + 14, self.TRACK_HEIGHT + 10), 6, 6)
            color("signal")
            focus.stroke()
        thumb = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(thumb_x - 5.5, self.TRACK_TOP + self.TRACK_HEIGHT / 2 - 5.5, 11, 11))
        color("resistance_flash" if self._crossing else "ink")
        thumb.fill()

        font = theme.font(theme.TYPE["note"])
        for word, alignment in ((trc("push distance", "Light"), "left"), (trc("push distance", "Normal"), "center"), (trc("push distance", "Firm"), "right")):
            text(word, left, 23, span, 17, font, "ink_2", align=alignment)

    @property
    def fraction(self):
        return self._value / self.MAXIMUM
