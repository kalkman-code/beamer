"""The Crossing page's two pictures: the arrangement diagram at the top of Ways in, and the push
strip in Resistance. Geometry is pages_win's, pure and tested; this file only paints it."""

from __future__ import annotations

from core.i18n import N_, tr, trc, trn
from core import crossing_resistance
from core.map_viewport import LOCK_MARGIN, LOCK_SIZE, MapViewport, lock_box, names_top, room
from core import i18n
import math
import sys

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QFontMetrics, QPainter, QPainterPath, QPen, QAccessible, QAccessibleAnnouncementEvent
from PySide6.QtWidgets import QLineEdit, QPushButton, QSlider, QSizePolicy, QToolTip, QWidget

import motion
import pages_win
import theme
import tokens
import widgets
from core import edge_segments, feature_flags, screen_names as core_screen_names, ways

from core.identify_screens import badge_numbers, display_numbers
from core.resistance_strip import MAX_RESISTANCE, resistance_x, slider_fraction, slider_value
from zone_painter import Padlock, padlock_words

OTHER = N_('Other computer')
DASHBOARD_NAME = N_('This computer')
DIRECTION_NAMES = {"left": N_("left"), "right": N_("right"), "top": N_("top"), "bottom": N_("bottom")}
ATLAS_TILE = (160, 100)
SCREEN = (120.0, 75.0)
GAP = 14.0
PAD = 8.0
CAP_ROW = 34.0
NOTE_ROW = 22.0
LIT = 3.0
CORNER = 16.0
# The marks of the machines the page is not showing: there, but not the ones being edited.
QUIET = "ink_3"
QUIET_ALPHA = 0.55
# The clear space centred on each third boundary of the selected machine's seam and tracks.
THIRD_GAP = 2.0
CYCLE_BOX = 16.0
RESIZE_GRIP = 16.0
NAME_ROWS = 28.0
ASSIGNMENT_ROW = 20.0
RESIZE_HELP = N_("Change screen size on the map in Crossing, under Advanced edges.")


def _colour(name: str, alpha: float = 1.0) -> QColor:
    colour = QColor(theme.colour(name))
    colour.setAlphaF(max(0.0, min(1.0, alpha)))
    return colour


def _lit(lead: float, level: float) -> QColor:
    """A mark on this PC's screen: the signal colour for the machine shown, quieter for the rest."""
    lead = max(0.0, min(1.0, lead))
    return _blend(QUIET, "signal", lead, level * (QUIET_ALPHA + (1.0 - QUIET_ALPHA) * lead))


def _blend(quiet: str, strong: str, level: float, alpha: float = 1.0) -> QColor:
    """`quiet` at 0, `strong` at 1, so a machine chosen or left eases between the two."""
    one, two = QColor(theme.colour(quiet)), QColor(theme.colour(strong))
    level = max(0.0, min(1.0, level))
    mixed = QColor.fromRgbF(*(a + (b - a) * level for a, b in zip(one.getRgbF()[:3], two.getRgbF()[:3])))
    mixed.setAlphaF(max(0.0, min(1.0, alpha)))
    return mixed


def _drawn_side(machine: dict, alone: bool) -> str:
    # One machine with no side is drawn on the right, as the one-machine page always drew it.
    return machine.get("side") or ("right" if alone else "")


def _marks(machines, shortcut) -> dict:
    """Each mark the diagram can draw, keyed (kind, machine, detail), at 1 when the settings light it;
    ("lead", machine) at 1 lights its marks in the signal colour, ("named", machine) its name in ink."""
    alone = len(machines) == 1
    marks = {("cap",): 1.0 if shortcut else 0.0}
    for machine in machines:
        key, methods = machine["key"], set(machine["methods"])
        edge = _drawn_side(machine, alone) if machine.get("side") else ""
        for side in pages_win.SIDE_ANGLE:
            marks[("edge", key, side)] = 1.0 if "edge" in methods and side == edge else 0.0
            marks[("track", key, side)] = 1.0 if "part" in methods and side == edge else 0.0
            for part in pages_win.PART_SPANS:
                lit = "part" in methods and side == edge and part in machine["parts"]
                marks[("part", key, side, part)] = 1.0 if lit else 0.0
        for name in pages_win.CORNER_NAMES:
            marks[("corner", key, name)] = 1.0 if "corner" in methods and name == machine["corner"] else 0.0
        marks[("lead", key)] = 1.0 if machine["chosen"] or alone else 0.0
        marks[("named", key)] = 1.0 if machine["chosen"] and not alone else 0.0
    return marks


class ArrangementDiagram(QWidget):
    """This PC's screen in the middle and each paired machine's beside the side it is on, two on one
    side sharing it; on this PC's screen, lit, whatever crosses to each, the chosen machine's in the
    signal colour and the rest quieter; the machines with no side named underneath; the shortcut as a
    key cap below that."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("Arrangement"))
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._state = None
        self._machines: list = []
        # Where each machine's screen is drawn now, by key: [angle, start, end, shown], moving between states.
        self._places: dict = {}
        self._labels: dict = {}
        self._marks = _marks([], False)
        self._unplaced = ""
        self._cap_text = ""

    @theme.qt_override
    def sizeHint(self) -> QSize:
        return QSize(2 * round(SCREEN[0]) + round(GAP) + 2 * round(PAD), self._height())

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        return QSize(2 * round(SCREEN[0]) + round(GAP), self._height())

    def _drawing(self, width: float):
        keys = [key for key, place in self._places.items() if place[3] > 0.001]
        placed = [tuple(self._places[key][:3]) for key in keys]
        available = max(1.0, width - 2 * PAD)
        centre_pc = len(self._machines) > 1
        pc, rects, _height = pages_win.layout_rects(available, PAD, placed, SCREEN, GAP,
                                                    centre_pc=centre_pc)
        bounds_left = min([pc[0], *(rect[0] for rect in rects)])
        bounds_right = max([pc[0] + pc[2], *(rect[0] + rect[2] for rect in rects)])
        scale = available * 0.9 / max(1.0, bounds_right - bounds_left)
        screen = (SCREEN[0] * scale, SCREEN[1] * scale)
        gap = GAP * scale
        pc, rects, height = pages_win.layout_rects(available, PAD, placed, screen, gap,
                                                   centre_pc=centre_pc)
        metrics = QFontMetrics(theme.font(tokens.TYPE["small"], 600))
        needed = max((metrics.boundingRect(QRectF(0, 0, max(1, rect[2] - 8), 10000).toRect(),
                      int(Qt.TextFlag.TextWrapAnywhere), name).height() + 4
                      for rect, name in [(pc, tr(DASHBOARD_NAME)), *[(rect, self._labels.get(key, tr(OTHER)))
                                          for key, rect in zip(keys, rects)]]), default=screen[1])
        if needed > min([pc[3], *(rect[3] for rect in rects)]):
            screen = (screen[0], screen[1] * needed / max(1, min([pc[3], *(rect[3] for rect in rects)])))
            pc, rects, height = pages_win.layout_rects(available, PAD, placed, screen, gap,
                                                     centre_pc=centre_pc)
        return (pc[0] + PAD, pc[1], pc[2], pc[3]), {key: (rect[0] + PAD, *rect[1:]) for key, rect in zip(keys, rects)}, height

    def _height(self, width: int | None = None) -> int:
        _pc, _rects, height = self._drawing(float(width if width is not None else self.width() or 2 * SCREEN[0] + GAP + 2 * PAD))
        return round(PAD + height + PAD + (NOTE_ROW if self._unplaced else 0.0) + CAP_ROW * self._marks[("cap",)])

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        return self._height(width)

    def set_machines(self, machines, key_name, style, shortcut) -> None:
        """Each machine a dict: `key`, `label` ("" for the placeholder of an unpaired PC), `side` (""
        when not placed), `methods`, `parts`, `corner` and `chosen`."""
        machines = [dict(machine, methods=list(machine["methods"]), parts=list(machine["parts"])) for machine in machines]
        state = (repr(machines), key_name, style, shortcut)
        if state == self._state:
            return
        first = self._state is None
        self._state = state
        self._machines = machines
        alone = len(machines) == 1
        self._labels = {machine["key"]: machine["label"] or tr(OTHER) for machine in machines}
        if shortcut:
            self._cap_text = pages_win.trigger_phrase(key_name, style)
        self._unplaced = "" if alone else pages_win.unplaced_line(
            [machine["label"] for machine in machines if not machine.get("side")])
        self.setAccessibleDescription(pages_win.diagram_description(
            [dict(machine, label=self._labels[machine["key"]]) for machine in machines],
            key_name, style, shortcut))
        targets = _marks(machines, shortcut)
        slots = pages_win.side_slots([dict(machine, side=_drawn_side(machine, alone)) for machine in machines])
        ends = {}
        for machine, slot in zip(machines, slots):
            held = self._places.get(machine["key"])
            if slot is None:
                ends[machine["key"]] = list(held[:3]) + [0.0] if held else [0.0, 0.0, 1.0, 0.0]
                continue
            side, start, end = slot
            # A machine already drawn goes round to its new side; one just placed fades in there.
            drawn = held is not None and held[3] > 0.0 and not first
            angle = pages_win.turn_to(held[0], side) if drawn else pages_win.SIDE_ANGLE[side]
            ends[machine["key"]] = [angle, start, end, 1.0]
        for key, held in self._places.items():
            # A machine removed or no longer placed fades where it was.
            ends.setdefault(key, list(held[:3]) + [0.0])
        starts = {}
        for key, end in ends.items():
            held = self._places.get(key)
            starts[key] = list(held) if held is not None and held[3] > 0.0 else end[:3] + [0.0]
        start_marks = dict(self._marks)

        def apply(t):
            self._places = {key: [a + (b - a) * t for a, b in zip(starts[key], end)] for key, end in ends.items()}
            self._marks = {key: start_marks.get(key, 0.0) + (targets.get(key, 0.0) - start_marks.get(key, 0.0)) * t
                           for key in set(targets) | set(start_marks)}
            self.updateGeometry()
            self.update()

        def settle():
            self._places = {key: [end[0] % 360.0, end[1], end[2], end[3]] for key, end in ends.items() if end[3] > 0.0
                            or key in self._labels}
            self._marks = {key: level for key, level in targets.items()}
            self.updateGeometry()
            self.update()

        if first:
            apply(1.0)
            settle()
            return
        motion.animate(self, "arrangement", 0.0, 1.0, apply, settle)

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pc, rects, height = self._drawing(float(self.width()))
        radius = tokens.RADIUS["field"]
        for key, rect in rects.items():
            painter.setOpacity(self._places[key][3])
            named = self._marks.get(("named", key), 0.0)
            self._screen(painter, QRectF(*rect), self._labels.get(key, tr(OTHER)), "panel", _blend("edge", "ink_3", named),
                         _blend("ink_3", "ink", named), radius)
        painter.setOpacity(1.0)
        self._screen(painter, QRectF(*pc), tr(DASHBOARD_NAME), "well", _colour("edge"), _colour("ink_2"), radius)
        # The machines not shown first, so the chosen one's marks lie over theirs where they meet.
        for key, level in sorted(self._marks.items(), key=lambda item: self._marks.get(("lead", item[0][1]), 0.0)
                                 if len(item[0]) > 1 else 0.0):
            if level <= 0.001 or key[0] in ("cap", "lead", "named"):
                continue
            kind, lead = key[0], self._marks.get(("lead", key[1]), 0.0)
            if kind == "edge":
                self._segment(painter, pc, key[2], 0.0, 1.0, level, lead, LIT)
            elif kind == "track":
                self._track(painter, pc, key[2], level)
            elif kind == "part":
                start, end = pages_win.PART_SPANS[key[3]]
                self._segment(painter, pc, key[2], start, end, level, lead, LIT, gap=2.0)
            elif kind == "corner":
                self._corner(painter, pc, key[2], level, lead)
        top = PAD + height + PAD
        if self._unplaced:
            painter.setPen(_colour("ink_3"))
            painter.setFont(theme.fitted_font(tokens.TYPE["note"], height=NOTE_ROW))
            line = QRectF(PAD, top, self.width() - 2 * PAD, NOTE_ROW)
            painter.drawText(line, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                             painter.fontMetrics().elidedText(self._unplaced, Qt.TextElideMode.ElideRight, int(line.width())))
            top += NOTE_ROW
        level = self._marks[("cap",)]
        if level > 0.001 and self._cap_text:
            self._cap(painter, top, level)
        painter.end()


    def _screen(self, painter, rect: QRectF, name, fill, line: QColor, ink: QColor, radius) -> None:
        painter.setPen(QPen(line, 1.0))
        painter.setBrush(_colour(fill))
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        painter.setPen(ink)
        painter.setFont(theme.font(tokens.TYPE["small"], 600))
        metrics = painter.fontMetrics()
        room = rect.adjusted(4, 2, -4, -2)
        wrapped = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWrapAnywhere
        painter.drawText(room, wrapped, name)

    @staticmethod
    def _segment(painter, rect, side, start, end, level, lead, width, gap=0.0) -> None:
        # Grows from its middle as it comes in.
        middle = (start + end) / 2.0
        half = (end - start) / 2.0 * level
        x1, y1, x2, y2 = pages_win.side_segment(rect, side, middle - half, middle + half, inset=width / 2.0 + 1.0)
        if gap and level > 0:
            if x1 == x2:
                y1, y2 = y1 + gap, y2 - gap
            else:
                x1, x2 = x1 + gap, x2 - gap
        pen = QPen(_lit(lead, level), width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def _track(self, painter, rect, side, level) -> None:
        """Part of the edge: the whole side as a dim track, with a divider between the thirds."""
        pen = QPen(_colour("off", level), LIT)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        x1, y1, x2, y2 = pages_win.side_segment(rect, side, 0.5 - 0.5 * level, 0.5 + 0.5 * level, inset=LIT / 2.0 + 1.0)
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        pen = QPen(_colour("edge", level), 1.0)
        painter.setPen(pen)
        for fraction in (1.0 / 3.0, 2.0 / 3.0):
            x1, y1, _x2, _y2 = pages_win.side_segment(rect, side, fraction, fraction, inset=LIT / 2.0 + 1.0)
            if side in ("left", "right"):
                painter.drawLine(QPointF(x1 - 5, y1), QPointF(x1 + 5, y1))
            else:
                painter.drawLine(QPointF(x1, y1 - 5), QPointF(x1, y1 + 5))

    @staticmethod
    def _corner(painter, rect, corner, level, lead) -> None:
        size = CORNER * (0.4 + 0.6 * level)
        x, y, w, h = pages_win.corner_box(rect, corner, size)
        box = QRectF(x, y, w, h).adjusted(2, 2, -2, -2)
        painter.setPen(QPen(_lit(lead, level), 1.5))
        painter.setBrush(_lit(lead, 0.35 * level))
        painter.drawRoundedRect(box, 2, 2)

    def _cap(self, painter, top, level) -> None:
        key, _sep, how = self._cap_text.partition(", ")
        face = theme.mono_font(tokens.TYPE["small"], 700)
        painter.setFont(face)
        metrics = painter.fontMetrics()
        key_w = metrics.horizontalAdvance(key) + 18
        rest = f", {how}"
        body = theme.font(tokens.TYPE["note"])
        painter.setFont(body)
        rest_w = painter.fontMetrics().horizontalAdvance(rest)
        total = key_w + 2 + rest_w
        left = (self.width() - total) / 2.0
        cap = QRectF(left, top + 2 + (1.0 - level) * 6.0, key_w, 24)
        painter.setOpacity(level)
        painter.setPen(QPen(_colour("edge"), 1.0))
        painter.setBrush(_colour("ground"))
        painter.drawRoundedRect(cap.adjusted(0.5, 0.5, -0.5, -0.5), tokens.RADIUS["keycap"], tokens.RADIUS["keycap"])
        painter.setPen(QPen(_colour("edge"), 2.0))
        painter.drawLine(QPointF(cap.left() + 3, cap.bottom() - 1), QPointF(cap.right() - 3, cap.bottom() - 1))
        painter.setPen(_colour("signal"))
        painter.setFont(face)
        painter.drawText(cap.adjusted(0, 0, 0, -2), Qt.AlignmentFlag.AlignCenter, key)
        painter.setPen(_colour("ink_2"))
        painter.setFont(body)
        painter.drawText(QRectF(cap.right() + 2, cap.top(), rest_w + 4, cap.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, rest)
        painter.setOpacity(1.0)


SCREEN_LABEL_SIZES = (tokens.TYPE["note"], 11.0, 10.0)


def fitted_screen_label(label, number, width, *, custom=False):
    """Font and text for a screen tile label, whose row is drawn for Standard text: smaller type, eliding custom names or falling back to number."""
    for size in SCREEN_LABEL_SIZES:
        font = theme.font(size, 600, exact=True)
        if QFontMetrics(font).horizontalAdvance(label) <= width:
            return font, label
    if custom and label:
        font = theme.font(SCREEN_LABEL_SIZES[-1], 600, exact=True)
        return font, QFontMetrics(font).elidedText(label, Qt.TextElideMode.ElideRight, max(1, round(width)))
    return theme.font(tokens.TYPE["note"], 600, exact=True), str(number)


def outcome_for_tile(state, crosses, is_own=False, other_name=""):
    if is_own:
        return ""
    if state in ("between", "set-elsewhere", "set_elsewhere") and other_name:
        return tr("Crosses to {computer}").format(computer=other_name) if state == "between" else tr("Set on {computer}").format(computer=other_name)
    if state in ("between", "set-elsewhere", "set_elsewhere"):
        return tr("Set elsewhere")
    if state == "gap" or not crosses:
        return tr("Drag to touch") if state == "gap" else tr("Edge off")
    return tr("Crosses")


class AtlasCanvas(QWidget):
    """One tile per paired machine, laid out around this screen with shared edge snaps."""

    def __init__(self, parent=None, on_drop=None, on_rename=None, on_leave_out=None, on_cycle=None,
                 on_select=None, on_third=None, on_edit_machine=None):
        super().__init__(parent)
        self.on_drop = on_drop or (lambda *_: None)
        self.on_rename = on_rename or (lambda *_: None)
        self.on_leave_out = on_leave_out or (lambda *_: None)
        self.on_cycle = on_cycle or (lambda *_: None)
        self.on_select = on_select or (lambda *_: None)
        self.on_third = on_third or (lambda *_: None)
        self.on_edit_machine = on_edit_machine or (lambda *_: None)
        self.profile_mode = False
        self.remote = False
        self.read_only = False
        self._profile_press = None
        self._profile_press_point = None
        self.on_announce = None
        self.on_hint = None
        self.on_rename_state = None
        self.on_clear_drawing = None
        self.on_reset_zones = None
        self.on_tool_reset = None
        # (machine, display or None) -> whether the Map's padlock holds that screen, or any of the machine's.
        self.locked_at = None
        self.on_toggle_lock = None
        self.on_easy_click = None
        self.on_screen_rename = None
        self.on_segment_click = None
        self.on_segment_split = None
        self.on_segment_resize = None
        self.on_segment_merge = None
        self.on_segment_focus = None
        self.desktop_edges = lambda: None
        self.easy_mode = True
        self.advanced_edges = False
        self.screen_names = {}
        self.identifying = False
        self.arranging = False
        self.padlocks = {}
        self._padlock_order = []
        self.clear_mode = False
        self.reset_mode = False
        self.desk_zone_document = {"zones": []}
        self._hover_edge = None
        self._active_edge = None
        self._easy_press = None
        self._easy_press_point = None
        self._segment_hover = None
        self._segment_focus = None
        self._segment_press = None
        self._segment_press_point = None
        self._segment_drag = None
        self._segment_hit_cache = {"segments": [], "handles": [], "split": None}
        self.screen_title_rects = {}
        self.footer_pill_rects = {}
        self.screen_label_rects = {}
        self._assignment_rects = []
        self.grid_lines_drawn = 0
        self.setMinimumHeight(268)
        self.setMaximumHeight(268)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        widgets.canvas_accessibility(self)
        self.setMouseTracking(True)
        self.setAccessibleName(tr("Crossing layout"))
        self.setToolTip("")
        self.tiles = {}
        self.viewport = MapViewport()
        self.labels = {}
        self.states = {}
        self.selected = None
        self.own_id = None
        self.shelf_ids = set()
        self.left_out_ids = set()
        self.in_use = {}
        self.cycle = {}
        self.cycle_mode = "last"
        self.capable = set()
        self._drag = None
        self._resizing = False
        self._drag_display = None
        self._display_offset_start = None
        self._dragged_display = False
        self._split_on_release = False
        self._group_on_release = False
        self._keyboard_focus = False
        self._hover = None
        self._third_press = None
        self.corner_marks = []
        self.wrap_marks = []
        self.wrap_label_rects = []
        self.seam_paths = []
        self.ledger_height = False
        self._height_timer = QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.timeout.connect(self._fit_ledger_height)
        self._origin = None
        self._scale = 1.0
        self._bounds = (0, 0, 1, 1)
        self._recentre_colours = None
        self.recentre_button = QPushButton(tr("Recentre"), self)
        self.recentre_button.setFont(theme.font(tokens.TYPE["note"]))
        self.recentre_button.clicked.connect(self.recentre)
        self.recentre_button.setVisible(False)
        self.recentre_button.installEventFilter(self)
        self.rename_edit = QLineEdit(self)
        self.rename_edit.setAccessibleName(tr("Computer name"))
        self.rename_edit.setFont(theme.font(tokens.TYPE["body"]))
        self.rename_edit.setStyleSheet("QLineEdit { border-radius: 4px; padding: 3px 8px; }")
        self._rename_peer = None
        self.rename_edit.setVisible(False)
        self.refresh_fonts()
        self.rename_edit.returnPressed.connect(self._save_rename)
        self.rename_edit.installEventFilter(self)

    def set_clear_mode(self, enabled):
        self.clear_mode = bool(enabled) and not self.read_only
        if self.clear_mode:
            self.reset_mode = False
        self.update()

    def set_reset_mode(self, enabled):
        self.reset_mode = bool(enabled) and not self.read_only
        if self.reset_mode:
            self.set_clear_mode(False)
        self.update()

    def set_desk_zones(self, document):
        document = document or {"zones": []}
        if self.desk_zone_document == document:
            return
        self.desk_zone_document = document
        self.update()

    def set_easy_mode(self, enabled):
        self.easy_mode = bool(enabled)
        if not self.easy_mode:
            self._hover_edge = None
            self._active_edge = None
            self._segment_hover = None
            self._segment_drag = None
            self._segment_press = None
        self._place_padlocks()
        self.update()

    def set_advanced_edges(self, enabled):
        enabled = bool(enabled)
        if enabled == self.advanced_edges:
            return
        self.advanced_edges = enabled
        self._segment_hover = None
        self._segment_drag = None
        self._segment_press = None
        self._segment_press_point = None
        if not self.advanced_edges:
            self._segment_focus = None
        else:
            self._hover_edge = None
            self._active_edge = None
        self.update()

    def set_screen_names(self, names):
        cleaned = dict(names or {})
        if cleaned == self.screen_names:
            return
        self.screen_names = cleaned
        self._place_padlocks()
        self.update()

    def set_segment_focus(self, focus):
        if focus != self._segment_focus:
            self._segment_focus = focus
            if callable(self.on_segment_focus):
                self.on_segment_focus(focus)
            self.update()

    def _screen_name(self, peer, display):
        if peer is None or display is None:
            return ""
        name = self.screen_names.get((peer, str(display)), "")
        return core_screen_names.normalise_name(name)

    def _screen_label(self, peer, display, number=None):
        custom = self._screen_name(peer, display)
        if custom:
            return custom
        if number is None and peer in self.tiles:
            number = display_numbers(self.tiles[peer]).get(str(display), 1)
        return tr("Screen {number}").format(number=number or 1)

    def _touching_spans(self, display, side):
        own_id = self._own_id()
        if own_id not in self.tiles:
            return []
        return edge_segments.touching_spans_for_edge(
            self.tiles, own_id, str(display), side, shelf_ids=self.shelf_ids)

    def _active_peer_ids(self):
        own_id = self._own_id()
        return {peer for peer in self.tiles if peer != own_id and peer not in self.shelf_ids}

    def _segments_for(self, display, side):
        own_id = self._own_id()
        if own_id not in self.tiles:
            return []
        segs = edge_segments.segments_for_edge(
            self.desk_zone_document,
            own_id,
            str(display),
            side,
            touching=self._touching_spans(display, side),
        )
        drag = self._segment_drag
        if drag is not None and drag["display"] == str(display) and drag["side"] == side:
            b_idx = drag["boundary"]
            if 0 <= b_idx < len(segs) - 1:
                segs = [dict(s, span=list(s["span"])) for s in segs]
                pos = drag["position"]
                segs[b_idx]["span"][1] = pos
                segs[b_idx + 1]["span"][0] = pos
        return segs

    @staticmethod
    def _point_on_edge(rect, side, fraction):
        fraction = max(0.0, min(1.0, float(fraction)))
        if side == "left":
            return QPointF(rect.left(), rect.top() + rect.height() * fraction)
        if side == "right":
            return QPointF(rect.right(), rect.top() + rect.height() * fraction)
        if side == "top":
            return QPointF(rect.left() + rect.width() * fraction, rect.top())
        return QPointF(rect.left() + rect.width() * fraction, rect.bottom())

    @staticmethod
    def _fraction_on_edge(rect, side, point):
        if side in ("left", "right"):
            return max(0.0, min(1.0, (point.y() - rect.top()) / max(1.0, rect.height())))
        return max(0.0, min(1.0, (point.x() - rect.left()) / max(1.0, rect.width())))

    def segment_crosses(self, display, side, span):
        edges = self.desktop_edges()
        return edges is None or edges.crosses(str(display), side, span)

    def _kept_edges(self):
        edges = self.desktop_edges()
        if edges is None:
            return []
        return [(display, side, span) for display in self._own_screen_keys()
                for side in ("left", "right", "top", "bottom") for span in edges.kept.get((display, side), ())]

    def _paint_kept_edges(self, painter):
        painter.save()
        for display, side, span in self._kept_edges():
            rect = self._screen_box(self._own_id(), display)
            length = rect.height() if side in ("left", "right") else rect.width()
            low, high = span
            shortest = min(1.0, 8.0 / max(1.0, length))
            if high - low < shortest:
                low, high = (low, low + shortest) if low + shortest <= 1.0 else (high - shortest, high)
            for role, width in (("panel", 7.0), ("ink_3", 4.2)):
                pen = QPen(_colour(role), width)
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setPen(pen)
                painter.drawLine(self._point_on_edge(rect, side, low), self._point_on_edge(rect, side, high))
        painter.restore()

    def _segment_midpoint_global(self, display, side, span):
        own_id = self._own_id()
        if own_id not in self.tiles:
            return self.mapToGlobal(self.rect().center())
        rect = self._screen_box(own_id, display)
        mid = self._point_on_edge(rect, side, (span[0] + span[1]) / 2.0)
        return self.mapToGlobal(mid.toPoint())

    def _segment_nav_items(self):
        items = []
        for display, _rect in self._own_screen_entries():
            for side in ("left", "right", "top", "bottom"):
                segs = self._segments_for(display, side)
                for idx, _seg in enumerate(segs):
                    items.append(("segment", str(display), side, idx))
                    if idx < len(segs) - 1:
                        items.append(("handle", str(display), side, idx))
        return items

    def _segment_accessibility_label(self, key):
        display, side, seg_idx = key
        segs = self._segments_for(display, side)
        if not (0 <= seg_idx < len(segs)):
            return ""
        seg = segs[seg_idx]
        own_id = self._own_id()
        screen_lbl = self._screen_label(own_id, display)
        peer_names = {peer: self.labels.get(peer, tr(OTHER)) for peer in self.tiles}
        kind = seg.get("kind") or edge_segments.segment_kind(
            seg.get("job"), automatic=seg.get("automatic", False), touching_peer=seg.get("touching_peer"))
        if (kind == "action" and not feature_flags.edge_actions_enabled()
                or not self.segment_crosses(display, side, seg["span"])):
            kind = "blocked"
        span_text = edge_segments.format_span_percent(seg["span"])
        edge_name = tr({"left": "Left edge", "right": "Right edge",
                        "top": "Top edge", "bottom": "Bottom edge"}[side])
        if kind == "cross":
            target = (seg.get("job") or {}).get("target") or seg.get("touching_peer") or ""
            job_text = tr("Crosses to {computer}").format(computer=peer_names.get(target, tr(OTHER)))
        elif kind == "action":
            job_text = tr("Runs an action")
        else:
            job_text = tr("Blocked")
        return tr("{screen}, {edge}, segment {index} of {count} ({span}): {job}").format(
            screen=screen_lbl, edge=edge_name, index=seg_idx + 1, count=len(segs),
            span=span_text, job=job_text)

    def _handle_accessibility_label(self, key):
        display, side, boundary_idx = key
        segs = self._segments_for(display, side)
        if not (0 <= boundary_idx < len(segs) - 1):
            return ""
        own_id = self._own_id()
        screen_lbl = self._screen_label(own_id, display)
        edge_name = tr({"left": "Left edge", "right": "Right edge",
                        "top": "Top edge", "bottom": "Bottom edge"}[side])
        pct = round(segs[boundary_idx]["span"][1] * 100)
        return tr("{screen}, {edge}, divider {index} at {percent}%").format(
            screen=screen_lbl, edge=edge_name, index=boundary_idx + 1, percent=pct)

    def _segment_hit_at(self, point):
        if not (self.advanced_edges and self.easy_mode) or self.read_only:
            return None
        split = self._segment_hit_cache.get("split")
        if split is not None:
            if math.hypot(point.x() - split["cx"], point.y() - split["cy"]) <= 10.0:
                return ("split", split["display"], split["side"], split["index"], split["pos"])
        best_handle = None
        for handle in self._segment_hit_cache.get("handles", ()):
            dist = math.hypot(point.x() - handle["cx"], point.y() - handle["cy"])
            if dist <= 10.0 and (best_handle is None or dist < best_handle[0]):
                best_handle = (dist, ("handle", handle["display"], handle["side"], handle["boundary"]))
        if best_handle is not None:
            return best_handle[1]
        best_seg = None
        for seg in self._segment_hit_cache.get("segments", ()):
            x1, y1 = seg["p1"].x(), seg["p1"].y()
            x2, y2 = seg["p2"].x(), seg["p2"].y()
            dx = max(min(x1, x2) - point.x(), 0.0, point.x() - max(x1, x2))
            dy = max(min(y1, y2) - point.y(), 0.0, point.y() - max(y1, y2))
            dist = math.hypot(dx, dy)
            if dist <= 9.0 and (best_seg is None or dist < best_seg[0]):
                best_seg = (dist, ("segment", seg["display"], seg["side"], seg["index"]))
        return best_seg[1] if best_seg is not None else None

    def _paint_advanced_segments(self, painter):
        """Draw granular per-edge segments, interior drag handles, + split trigger, and live % pill."""
        self._segment_hit_cache = {"segments": [], "handles": [], "split": None}
        if not (self.advanced_edges and self.easy_mode):
            return
        own_id = self._own_id()
        if own_id not in self.tiles:
            return
        actions_on = feature_flags.edge_actions_enabled()
        painter.save()
        hovered = self._segment_hover
        focused = self._segment_focus
        drag = self._segment_drag
        split_candidate = None

        for display, rect in self._own_screen_entries():
            disp_str = str(display)
            locked = self._is_screen_locked(own_id, disp_str)
            for side in ("left", "right", "top", "bottom"):
                segs = self._segments_for(disp_str, side)
                vertical = side in ("left", "right")
                edge_len = rect.height() if vertical else rect.width()
                count = len(segs)
                for idx, seg in enumerate(segs):
                    low, high = seg["span"]
                    p1 = self._point_on_edge(rect, side, low)
                    p2 = self._point_on_edge(rect, side, high)
                    # Leave clean visual breathing space around interior drag handles.
                    start_gap = 6.0 if idx > 0 else 2.5
                    end_gap = 6.0 if idx < count - 1 else 2.5
                    seg_px = (high - low) * edge_len
                    if seg_px > start_gap + end_gap + 2.0:
                        if vertical:
                            dp1 = QPointF(p1.x(), p1.y() + start_gap)
                            dp2 = QPointF(p2.x(), p2.y() - end_gap)
                        else:
                            dp1 = QPointF(p1.x() + start_gap, p1.y())
                            dp2 = QPointF(p2.x() - end_gap, p2.y())
                    else:
                        dp1, dp2 = p1, p2
                    kind = seg.get("kind") or edge_segments.segment_kind(
                        seg.get("job"), automatic=seg.get("automatic", False), touching_peer=seg.get("touching_peer"))
                    if (kind == "action" and not actions_on
                            or not self.segment_crosses(disp_str, side, seg["span"])):
                        kind = "blocked"
                    is_active = (
                        (hovered is not None and hovered[0] == "segment"
                         and hovered[1:] == (disp_str, side, idx))
                        or (focused is not None and focused[0] == "segment"
                            and focused[1:] == (disp_str, side, idx))
                    )
                    explicit = not seg.get("automatic", True)
                    should_draw = (kind in ("cross", "action") or explicit or count > 1 or is_active)
                    if should_draw:
                        if kind == "cross":
                            colour = _colour("signal", 1.0 if is_active else 0.92)
                            pen = QPen(colour, 5.5 if is_active else 4.2)
                        elif kind == "action":
                            colour = _colour("amber", 1.0 if is_active else 0.92)
                            pen = QPen(colour, 5.5 if is_active else 4.2)
                        else:
                            colour = _colour("ink_3", 0.95 if is_active else 0.72)
                            pen = QPen(colour, 4.0 if is_active else 3.2)
                            pen.setDashPattern([3.5, 3.0])
                        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                        painter.setPen(pen)
                        painter.drawLine(dp1, dp2)
                    if focused is not None and focused == ("segment", disp_str, side, idx):
                        focus_pen = QPen(_colour("ink"), 1.6)
                        focus_pen.setDashPattern([2.0, 2.0])
                        painter.setPen(focus_pen)
                        if vertical:
                            painter.drawRoundedRect(QRectF(dp1.x() - 4.5, dp1.y() - 1.5, 9.0, max(4.0, dp2.y() - dp1.y() + 3.0)), 3, 3)
                        else:
                            painter.drawRoundedRect(QRectF(dp1.x() - 1.5, dp1.y() - 4.5, max(4.0, dp2.x() - dp1.x() + 3.0), 9.0), 3, 3)

                    self._segment_hit_cache["segments"].append({
                        "display": disp_str, "side": side, "index": idx,
                        "count": count, "span": list(seg["span"]),
                        "p1": p1, "p2": p2,
                    })

                    if (is_active and drag is None and not self.read_only and not locked
                            and (high - low) >= 2 * edge_segments.MIN_SEGMENT_SPAN - 1e-6
                            and count < edge_segments.MAX_SEGMENTS
                            and seg_px >= 24.0):
                        mid = self._point_on_edge(rect, side, (low + high) / 2.0)
                        out_dx = -12.0 if side == "left" else 12.0 if side == "right" else 0.0
                        out_dy = -12.0 if side == "top" else 12.0 if side == "bottom" else 0.0
                        cx = max(10.0, min(self.width() - 10.0, mid.x() + out_dx))
                        cy = max(10.0, min(self.height() - 10.0, mid.y() + out_dy))
                        split_candidate = {
                            "display": disp_str, "side": side, "index": idx,
                            "pos": edge_segments.snap_position((low + high) / 2.0),
                            "cx": cx, "cy": cy,
                        }

                for b_idx in range(count - 1):
                    pos = segs[b_idx]["span"][1]
                    pt = self._point_on_edge(rect, side, pos)
                    is_dragged = (drag is not None and drag["display"] == disp_str
                                  and drag["side"] == side and drag["boundary"] == b_idx)
                    is_hot = (
                        is_dragged
                        or (hovered == ("handle", disp_str, side, b_idx))
                        or (focused == ("handle", disp_str, side, b_idx))
                    )
                    r = 6.2 if is_hot else 5.0
                    painter.setPen(QPen(_colour("signal" if is_hot else "ink_2"), 2.0 if is_hot else 1.5))
                    painter.setBrush(_colour("signal" if is_dragged else "panel"))
                    painter.drawEllipse(pt, r, r)
                    # Subtle inner dot so handles stay clearly legible on both dark & light themes.
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(_colour("ground" if is_dragged else "signal" if is_hot else "ink_2"))
                    painter.drawEllipse(pt, 1.8, 1.8)
                    self._segment_hit_cache["handles"].append({
                        "display": disp_str, "side": side, "boundary": b_idx,
                        "pos": pos, "cx": pt.x(), "cy": pt.y(),
                    })
                    if is_dragged:
                        pill_text = f"{round(pos * 100)}%"
                        painter.setFont(theme.mono_font(tokens.TYPE["small"], 700))
                        fm = painter.fontMetrics()
                        pw = fm.horizontalAdvance(pill_text) + 12.0
                        ph = float(theme.grow_with_text(18))
                        if side == "left":
                            px, py = pt.x() - pw - 10.0, pt.y() - ph / 2.0
                        elif side == "right":
                            px, py = pt.x() + 10.0, pt.y() - ph / 2.0
                        elif side == "top":
                            px, py = pt.x() - pw / 2.0, pt.y() - ph - 10.0
                        else:
                            px, py = pt.x() - pw / 2.0, pt.y() + 10.0
                        px = max(4.0, min(self.width() - pw - 4.0, px))
                        py = max(4.0, min(self.height() - ph - 4.0, py))
                        pill = QRectF(px, py, pw, ph)
                        painter.setPen(QPen(_colour("signal"), 1.2))
                        painter.setBrush(_colour("panel"))
                        painter.drawRoundedRect(pill, ph / 2.0, ph / 2.0)
                        painter.setPen(_colour("ink"))
                        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, pill_text)

        if split_candidate is not None:
            cx, cy = split_candidate["cx"], split_candidate["cy"]
            is_hot_split = hovered is not None and hovered[0] == "split"
            r = 8.0
            painter.setPen(QPen(_colour("signal" if is_hot_split else "edge"), 1.4))
            painter.setBrush(_colour("signal" if is_hot_split else "panel"))
            painter.drawEllipse(QPointF(cx, cy), r, r)
            plus_pen = QPen(_colour("ground" if is_hot_split else "ink"), 1.6)
            plus_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(plus_pen)
            painter.drawLine(QPointF(cx - 3.2, cy), QPointF(cx + 3.2, cy))
            painter.drawLine(QPointF(cx, cy - 3.2), QPointF(cx, cy + 3.2))
            self._segment_hit_cache["split"] = split_candidate
        painter.restore()

    def set_identifying(self, active):
        active = bool(active)
        if active != self.identifying:
            self.identifying = active
            self.update()

    def set_active_edge(self, active):
        if active != self._active_edge:
            self._active_edge = active
            self.update()

    def _screen_box(self, peer, display=None):
        tile = self.tiles[peer]
        if not self._separate_screens(tile) or display is None or display not in (tile.get("displays") or {}):
            return self.tile_rect(peer)
        return self.display_rect(peer, display).adjusted(2, 2, -2, -2)

    def _own_screen_keys(self):
        own_id = self._own_id()
        if own_id not in self.tiles or own_id in self.shelf_ids:
            return []
        tile = self.tiles[own_id]
        if self._separate_screens(tile):
            return [str(frame["display"]) for frame in ways._display_frames(tile)]
        return [str(next(iter(tile.get("displays") or {}), "0"))]

    def _own_screen_entries(self):
        own_id = self._own_id()
        if own_id not in self.tiles or own_id in self.shelf_ids:
            return []
        tile = self.tiles[own_id]
        if self._separate_screens(tile):
            return [(frame["display"], self.display_rect(own_id, frame["display"]).adjusted(2, 2, -2, -2))
                    for frame in ways._display_frames(tile)]
        displays = tile.get("displays") or {}
        key = next(iter(displays), "0")
        return [(str(key), self.tile_rect(own_id))]

    def _easy_edge_at(self, point):
        if (not self.easy_mode or self.read_only
                or self.clear_mode or self.reset_mode):
            return None
        corner_hit = None
        edge_hit = None
        for display, rect in self._own_screen_entries():
            corners = (
                ("top_left", QPointF(rect.left(), rect.top())),
                ("top_right", QPointF(rect.right(), rect.top())),
                ("bottom_left", QPointF(rect.left(), rect.bottom())),
                ("bottom_right", QPointF(rect.right(), rect.bottom())),
            )
            for cname, vertex in corners:
                dist = abs(point.x() - vertex.x()) + abs(point.y() - vertex.y())
                if dist <= 10.0 and (corner_hit is None or dist < corner_hit[0]):
                    corner_hit = (dist, (display, "corner", cname, None))
            if corner_hit is not None:
                continue
            if not rect.adjusted(-3.5, -3.5, 3.5, 3.5).contains(point):
                continue
            for side, dist, signed_in in (
                ("left", abs(point.x() - rect.left()), point.x() - rect.left()),
                ("right", abs(point.x() - rect.right()), rect.right() - point.x()),
                ("top", abs(point.y() - rect.top()), point.y() - rect.top()),
                ("bottom", abs(point.y() - rect.bottom()), rect.bottom() - point.y()),
            ):
                if signed_in < -3.5 or signed_in > 9.0:
                    continue
                if side in ("left", "right"):
                    frac = (point.y() - rect.top()) / max(1.0, rect.height())
                else:
                    frac = (point.x() - rect.left()) / max(1.0, rect.width())
                if -0.02 <= frac <= 1.02:
                    clamped = max(0.0, min(1.0, frac))
                    part = "start" if clamped < 1 / 3 else "middle" if clamped < 2 / 3 else "end"
                    if edge_hit is None or dist < edge_hit[0]:
                        edge_hit = (dist, (display, "edge", side, part))
        if corner_hit is not None:
            return corner_hit[1]
        return edge_hit[1] if edge_hit is not None else None

    def _is_screen_locked(self, machine, display):
        return bool(machine is not None and callable(self.locked_at) and self.locked_at(machine, display))

    def _paint_perimeter_ticks(self, painter):
        """Draw 5 px perimeter ticks on the outer border only while hovering or editing an edge."""
        focus = self._active_edge or self._hover_edge
        if not self.easy_mode or self.advanced_edges or focus is None:
            return
        display, kind, target_id, part = focus
        own_id = self._own_id()
        if own_id not in self.tiles:
            return
        rect = self._screen_box(own_id, display)
        painter.save()
        tick_pen = QPen(_colour("ink_2", 0.75), 1.5)
        tick_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(tick_pen)
        tick_len = 5.0
        if kind == "edge":
            for frac in (1 / 3, 2 / 3):
                if target_id == "left":
                    y = rect.top() + rect.height() * frac
                    painter.drawLine(QPointF(rect.left() - tick_len, y), QPointF(rect.left(), y))
                elif target_id == "right":
                    y = rect.top() + rect.height() * frac
                    painter.drawLine(QPointF(rect.right(), y), QPointF(rect.right() + tick_len, y))
                elif target_id == "top":
                    x = rect.left() + rect.width() * frac
                    painter.drawLine(QPointF(x, rect.top() - tick_len), QPointF(x, rect.top()))
                elif target_id == "bottom":
                    x = rect.left() + rect.width() * frac
                    painter.drawLine(QPointF(x, rect.bottom()), QPointF(x, rect.bottom() + tick_len))
            span = (0.0, 1.0) if part == "whole" else (
                (0.0, 1 / 3) if part == "start" else (1 / 3, 2 / 3) if part == "middle" else (2 / 3, 1.0))
            x1, y1, x2, y2 = pages_win.side_segment(
                (rect.x(), rect.y(), rect.width(), rect.height()), target_id, span[0], span[1], inset=0.0)
            hi = QPen(_colour("signal", 0.9 if self._active_edge else 0.55), 5.0)
            hi.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(hi)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        corners = (
            ("top_left", QPointF(rect.left(), rect.top())),
            ("top_right", QPointF(rect.right(), rect.top())),
            ("bottom_left", QPointF(rect.left(), rect.bottom())),
            ("bottom_right", QPointF(rect.right(), rect.bottom())),
        )
        for cname, vertex in corners:
            active_corner = kind == "corner" and target_id == cname
            r = 4.0 if active_corner else 2.5
            painter.setPen(QPen(_colour("signal" if active_corner else "edge"), 1.4))
            painter.setBrush(_colour("signal" if active_corner else "panel"))
            painter.drawRoundedRect(QRectF(vertex.x() - r, vertex.y() - r, 2 * r, 2 * r), 2, 2)
        painter.restore()

    def _paint_zone_paths(self, painter):
        own_id = self._own_id()
        actions_on = feature_flags.edge_actions_enabled()
        for zone in self.desk_zone_document.get("zones", []):
            peer, display = zone.get("computer"), zone.get("display")
            if (self.advanced_edges and self.easy_mode
                    and peer == own_id and zone.get("shape") != "corner"):
                continue
            if peer not in self.tiles or peer in self.shelf_ids:
                continue
            tile = self.tiles[peer]
            if display is not None and tile.get("displays") and display not in tile["displays"]:
                continue
            rect = self._screen_box(peer, display)
            job = zone.get("job")
            kind = job.get("kind") if isinstance(job, dict) else None
            tone = ("signal" if kind == "cross"
                    else "amber" if (actions_on and kind in ("wrap", "next", "previous", "desktop", "shell"))
                    else "ink_3")
            colour = _colour(tone)
            if zone.get("shape") == "corner":
                cname = zone.get("corner", "")
                edges = self.desktop_edges() if peer == own_id else None
                if edges is not None and not any(edges.corner_crosses(str(key), cname) for key in (
                        [display] if display is not None else [key for key, _rect in self._own_screen_entries()])):
                    colour = _colour("ink_3")
                vertex = {
                    "top_left": QPointF(rect.left(), rect.top()),
                    "top_right": QPointF(rect.right(), rect.top()),
                    "bottom_left": QPointF(rect.left(), rect.bottom()),
                    "bottom_right": QPointF(rect.right(), rect.bottom()),
                }.get(cname)
                if vertex is not None:
                    painter.save()
                    painter.setPen(QPen(_colour("ground"), 1.2))
                    painter.setBrush(colour)
                    painter.drawRoundedRect(QRectF(vertex.x() - 4.5, vertex.y() - 4.5, 9.0, 9.0), 2.5, 2.5)
                    painter.restore()
                continue
            pen = QPen(colour, 5.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            for piece in zone.get("path", []):
                x1, y1, x2, y2 = pages_win.side_segment(
                    (rect.x(), rect.y(), rect.width(), rect.height()), piece["side"], *piece["span"], inset=2.5)
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def set_tiles(self, tiles, labels, states, selected, cycle_mode="last", cycle=None, capable=(), own_id=None,
                  rename_values=None, hide_addresses=False, *, desk_zones=None, advanced_edges=None, screen_names=None):
        # These can change without moving a tile. Apply them before the geometry
        # cache check so a rename or a segment edit also refreshes a stationary map.
        if desk_zones is not None:
            self.set_desk_zones(desk_zones)
        if advanced_edges is not None:
            self.set_advanced_edges(advanced_edges)
        if screen_names is not None:
            self.set_screen_names(screen_names)
        seen = (tiles, labels, states, selected, cycle_mode, cycle, tuple(sorted(capable or ())), own_id,
                rename_values, self.profile_mode, self.remote, self.read_only, hide_addresses, self._kept_edges())
        if seen == getattr(self, "_tiles_seen", None):
            return
        self._tiles_seen = seen
        self.tiles = {key: dict(tile) for key, tile in tiles.items()}
        self.labels = dict(labels)
        self.rename_values = dict(rename_values if rename_values is not None else labels)
        self.states = {key: dict(state) for key, state in states.items()}
        self.selected = selected if selected in tiles else next(iter(tiles), None)
        self.cycle_mode = cycle_mode
        self.cycle = dict(cycle or {})
        self.capable = set(capable)
        self.own_id = own_id
        if (self.remote or self.read_only or hide_addresses != getattr(self, "_hide_addresses", False)) and self._rename_peer is not None:
            self._rename_peer = None
            self.rename_edit.hide()
            self.rename_edit.clear()
            if self.on_rename_state:
                self.on_rename_state(False)
        self._hide_addresses = hide_addresses
        if own_id in self.tiles and not self.remote:
            own_detail = self.states.get(own_id, {}).get("detail") or \
                ("Linux" if sys.platform.startswith("linux") else "Windows")
            self.states.setdefault(own_id, {}).update(
                detail=own_detail, linked=True
            )
        description = [self.labels.get(peer, tr(OTHER)) for peer in self.tiles]
        own_detail = self.states.get(own_id, {}).get("detail", "")
        if own_id in self.tiles and own_detail:
            description.append(own_detail)
        self._set_description(trc("list", "; ").join(description))
        self._geometry()
        self._place_padlocks()
        if self._drag is None:
            self.update()

    def set_arranging(self, arranging):
        self.arranging = bool(arranging)
        if self.arranging:
            self.recentre_button.lower()
        self._place_padlocks()

    def refresh_padlocks(self):
        self._place_padlocks()

    def _padlock_frames(self):
        for peer, tile in self.tiles.items():
            if peer in self.shelf_ids:
                continue
            separate = self._separate_screens(tile)
            for index, display in enumerate(tile.get("displays") or {"0": {}}):
                rect = self._screen_rect(peer, display) if separate else self.tile_rect(peer)
                number = display_numbers(tile).get(display, index + 1)
                yield (peer, str(display)), rect, self.labels.get(peer, tr(OTHER)), number

    def _screen_rect(self, peer, display):
        full = self.display_rect(peer, display)
        inset = min(2, full.width() / 4, full.height() / 4)
        return full.adjusted(inset, inset, -inset, -inset)

    def screen_caption(self, machine, display):
        name = self.labels.get(machine, tr(OTHER))
        return f"{name}, {self._screen_label(machine, display)}" if display else name

    def _shows_lock(self, key):
        if not callable(self.on_toggle_lock):
            return False
        return self._is_screen_locked(*key) if self.read_only else True

    def _names_top(self, key, rect):
        badge_space = 20.0 if rect.height() >= 44 else 0.0
        assigned = key[0] == self._own_id() and getattr(self, "display_peer_labels", {}).get(key[1])
        reserve = ASSIGNMENT_ROW if assigned and rect.width() >= 54 and rect.height() >= 64 else 0
        top, fits = names_top(rect.width(), rect.height() - reserve, NAME_ROWS,
                              badge_space - reserve, self._shows_lock(key))
        return rect.top() + top, fits

    @staticmethod
    def _detail_height(words):
        return min(theme.grow_with_text(16), max(16, words.height() - 48))

    def _lock_rect(self, key, rect):
        peer, foot = key[0], LOCK_MARGIN
        if not self._shows_lock(key):
            return None
        if self._separate_screens(self.tiles[peer]):
            top, fits = self._names_top(key, rect)
            if not fits:
                return None
            below = top + NAME_ROWS
        else:
            below = rect.top() + 31 + self._detail_height(rect)
            if self.states.get(peer, {}).get("legacy"):
                foot = 44
            elif self.in_use.get(peer, True) is False:
                foot = 24
        taken = [number for _, _, number in self._display_number_boxes(peer, self.tile_rect(peer))]
        grip = self._resize_grip_rect(peer)
        if grip is not None:
            taken.append(grip)
        box = lock_box(rect.getRect(), below, foot, [other.getRect() for other in taken])
        return QRectF(*box) if box is not None else None

    def _place_padlocks(self):
        order = []
        for key, rect, machine, number in self._padlock_frames():
            order.append(key)
            button = self.padlocks.get(key)
            if button is None:
                button = self.padlocks[key] = Padlock(self, LOCK_SIZE)
                button.clicked.connect(lambda _checked=False, key=key: self._toggle_padlock(*key))
            locked = self._is_screen_locked(*key)
            name, tip = padlock_words(machine, self._screen_label(key[0], key[1], number), locked)
            button.set_locked(locked)
            if button.accessibleName() != name:
                button.setAccessibleName(name)
                button.setToolTip(tip)
            button.setEnabled(not self.read_only)
            box = self._lock_rect(key, rect)
            if box is not None:
                button.move(round(box.left()), round(box.top()))
            button.setVisible(box is not None)
        for key in set(self.padlocks) - set(order):
            self.padlocks.pop(key).deleteLater()
        if order != self._padlock_order:
            self._padlock_order = order
            previous = self.recentre_button
            for key in order:
                QWidget.setTabOrder(previous, self.padlocks[key])
                previous = self.padlocks[key]

    def _toggle_padlock(self, machine, display):
        if not self.read_only and callable(self.on_toggle_lock):
            self.on_toggle_lock(machine, display)

    def set_left_out(self, peers, in_use=None, dormant=()):
        seen = (set(peers), in_use, set(dormant))
        if seen == getattr(self, "_left_out_seen", None):
            return
        self._left_out_seen = seen
        self.left_out_ids = set(peers)
        self.in_use = dict(in_use or {})
        self.shelf_ids = self.left_out_ids | set(dormant) | {peer for peer, enabled in self.in_use.items() if enabled is False}
        self._geometry()
        self.update()

    def set_cycle(self, peer, enabled):
        if self.remote or self.read_only:
            return
        self.cycle[peer] = bool(enabled)
        self.on_cycle(peer, bool(enabled))
        self.update()

    def put_back(self, peer):
        if not self.remote and not self.read_only:
            self.on_leave_out(peer, False)

    def leave_out(self, peer):
        if not self.remote and not self.read_only:
            self.on_leave_out(peer, True)

    def animate_tile(self, peer, target, done=None):
        current = self.tiles[peer]
        start = (current["x"], current["y"])
        end = (target["x"], target["y"])

        def apply(position):
            self.tiles[peer] = {**current, "x": round(position[0]), "y": round(position[1])}
            self._geometry()
            self.update()

        motion.animate(self, f"tile:{peer}", start, end, apply, done=done)

    def tile_rect(self, peer):
        tile = self.tiles[peer]
        x, y, w, h = (tile[k] for k in ("x", "y", "w", "h"))
        left, top, _width, _height = self._bounds
        return QRectF((x-left)*self._scale + self._origin.x(), (y-top)*self._scale + self._origin.y(),
                      w*self._scale, h*self._scale)

    def display_rect(self, peer, display):
        frame = next(frame for frame in ways._display_frames(self.tiles[peer]) if frame["display"] == display)
        left, top, _width, _height = self._bounds
        return QRectF((frame["x"]-left)*self._scale + self._origin.x(),
                      (frame["y"]-top)*self._scale + self._origin.y(),
                      frame["w"]*self._scale, frame["h"]*self._scale)

    def display_at(self, point):
        for peer in reversed(list(self.tiles)):
            if peer in self.shelf_ids or not self.tiles[peer].get("displays"):
                continue
            for frame in reversed(ways._display_frames(self.tiles[peer])):
                if self.display_rect(peer, frame["display"]).contains(point):
                    return peer, frame["display"]
        return None, None

    def _can_resize(self, peer):
        tile = self.tiles.get(peer)
        state = self.states.get(peer, {})
        if self.advanced_edges and self.easy_mode and peer == self._own_id():
            return False
        return (tile is not None and not self.read_only and not self.profile_mode
                and peer not in self.shelf_ids
                and not any(tile.get(flag) or state.get(flag) for flag in ("left_out", "shelved", "dormant"))
                and tile.get("in_use") is not False and state.get("in_use") is not False
                and (peer == self._own_id() or not tile.get("display_offsets")))

    def _resize_grip_rect(self, peer):
        if not self._can_resize(peer) or peer not in (self.selected, self._hover):
            return None
        rect = self.tile_rect(peer)
        tile = self.tiles[peer]
        if self._separate_screens(tile):
            screens = (self.display_rect(peer, display) for display in tile["displays"])
            rect = max(screens, key=lambda screen: (screen.right(), screen.bottom())).adjusted(2, 2, -2, -2)
        if min(rect.width(), rect.height()) < 2 * RESIZE_GRIP:
            return None
        size = RESIZE_GRIP
        grip = QRectF(rect.right()-size, rect.bottom()-size, size, size)
        for other, tile in self.tiles.items():
            if other == peer or other in self.shelf_ids:
                continue
            for display in tile.get("displays", {}):
                overlap = grip.intersected(self.display_rect(other, display))
                # Scaling a shared edge can leave a numerical-zero overlap.
                if overlap.width() > 1e-6 and overlap.height() > 1e-6:
                    return None
        return grip

    def _resize_at(self, point):
        # An edge third's 5 px band wins over a grip it overlaps: the selected peer's and the
        # hovered tile's corners sit on the end third of a shared side.
        if self._third_segment_at(point) is not None:
            return None
        for peer in reversed(list(self.tiles)):
            if (self._shows_cycle(peer)
                    and self._cycle_hit_rect(self.tile_rect(peer)).contains(point)):
                continue
            grip = self._resize_grip_rect(peer)
            # A tile drawn smaller than the grip has its whole grip inside the band of the side it
            # shares; the hit area keeps the full grip size, reaching out past the corner.
            if grip is not None and QRectF(grip.left(), grip.top(), max(grip.width(), RESIZE_GRIP),
                                               max(grip.height(), RESIZE_GRIP)).contains(point):
                return peer
        return None

    def _geometry(self):
        self._sync_recentre()
        if self._drag:
            return
        visible = {key: tile for key, tile in self.tiles.items() if key not in self.shelf_ids}
        if not visible:
            self.viewport.geometry = None
            self.viewport.reset()
            self._bounds, self._scale = (0, 0, 1, 1), 1.0
            self._origin = QPointF(12, 12)
            return
        frames = [frame for key in sorted(visible) for frame in ways._display_frames(visible[key])]
        cx, cy, width, height, self._scale, ox, oy = self.viewport.fit(
            [(f["x"], f["y"], f["w"], f["h"]) for f in frames], self.width(), self.height(),
            *room(self.width(), self.height()))
        self._bounds = (cx, cy, width, height)
        self._origin = QPointF(ox, oy)

    def fit_map(self):
        self.viewport.reset()
        self._geometry()
        self.update()

    @theme.qt_override
    def wheelEvent(self, event):
        if not self._drag and self._segment_drag is None:
            self._geometry()
            delta = event.pixelDelta().y() / 180 if not event.pixelDelta().isNull() else event.angleDelta().y() / 600
            point = event.position()
            self.viewport.zoom_at(point.x(), point.y(), self.width(), self.height(), delta)
            self._geometry()
            self.update()
        event.accept()

    @theme.qt_override
    def resizeEvent(self, event):
        self._geometry()
        if self.ledger_height:
            self._height_timer.start(0)
        super().resizeEvent(event)

    def _fit_ledger_height(self):
        target = 220 if self.width() < 620 else 260
        if self.minimumHeight() != target or self.maximumHeight() != target:
            self.setFixedHeight(target)
            self.updateGeometry()

    def _recentre_side(self):
        own_id = self._own_id()
        if (own_id not in self.tiles or self.selected not in self.tiles
                or self.selected == own_id or self.selected in self.shelf_ids):
            return None
        own, tile = self.tiles[own_id], self.tiles[self.selected]
        contact = ways._rect_contact(own, tile)
        if contact and contact[0] != "corner":
            return contact[0]
        targets = {side: ways.place_beside({own_id: own, self.selected: tile},
                                          own_id, self.selected, side) for side in ways.EDGES}
        return min(targets, key=lambda side: (targets[side]["x"]-tile["x"])**2
                   + (targets[side]["y"]-tile["y"])**2)

    def _can_recentre(self):
        if self.read_only:
            return False
        side = self._recentre_side()
        if side is None:
            return False
        own_id = self._own_id()
        tile = self.tiles[self.selected]
        centred = ways.place_beside({own_id: self.tiles[own_id], self.selected: tile},
                                    own_id, self.selected, side)
        return (tile["x"], tile["y"]) != (centred["x"], centred["y"])

    def refresh_fonts(self):
        # theme font hook: both controls float over the map at a fixed size.
        self.recentre_button.setFixedSize(theme.widen_with_text(76), theme.grow_with_text(26))
        self.rename_edit.setFixedHeight(theme.grow_with_text(28))
        self.update()

    def _sync_recentre(self):
        button = self.recentre_button
        button.move(self.width()-button.width()-10, 10)
        button.setAccessibleName(tr("Recentre {name}").format(name=self.labels.get(self.selected, tr(OTHER))))
        colours = tuple(theme.colour(name) for name in ("panel", "ink_3", "ink", "edge", "ink_2"))
        if colours != self._recentre_colours:
            panel, ink_3, ink, edge, ink_2 = colours
            button.setStyleSheet(
                f"QPushButton {{ background: {panel}; color: {ink_3};"
                " border: 1px solid transparent; border-radius: 4px; padding: 3px 8px; }"
                f"QPushButton:hover {{ color: {ink}; border-color: {edge}; }}"
                f"QPushButton:focus {{ border-color: {ink_2}; }}")
            self._recentre_colours = colours
        button.setVisible(self._can_recentre())
        if not self.arranging:
            button.raise_()

    def _commit_tile(self, peer, resized=False):
        if self.read_only:
            return
        accepted = self.on_drop({key: dict(tile) for key, tile in self.tiles.items()}, peer) is not False
        if accepted:
            if resized:
                self.announce(tr("{name} resized.").format(name=self.labels.get(peer, tr(OTHER))))
            else:
                self._announce_move(peer)
        self._geometry()
        self.update()

    def recentre(self):
        if self._drag is not None or not self._can_recentre():
            return
        peer = self.selected
        active = {key: tile for key, tile in self.tiles.items() if key not in self.shelf_ids}
        target = ways.place_beside(active, self._own_id(), peer, self._recentre_side())
        self.animate_tile(peer, target, done=lambda: self._commit_tile(peer))

    def snap_preview(self):
        if not self._drag or self._resizing or self._drag == self._own_id() or self._drag_display is not None:
            return None
        tile = self.tiles[self._drag]
        others = {key: value for key, value in self.tiles.items()
                  if key != self._drag and key not in self.shelf_ids}
        radius = 12 / max(self._scale, 0.001)
        snapped = ways.snap_position(tile, self._own_id(), others, radius=radius)
        if ((snapped["x"], snapped["y"]) != (tile["x"], tile["y"])
                and ways.within_snap_radius(tile, snapped, self._own_id(), others, radius)):
            return {**tile, **snapped}
        return None

    def _paint_contact(self, painter, tile, rect, contact, colour="signal", alpha=1.0, breaks=(), screen=None):
        side, start, end = contact
        width = 4.0 if colour == "signal" else 2.0
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(_colour(colour, alpha), width,
                   Qt.PenStyle.SolidLine if colour == "signal" else Qt.PenStyle.DashLine)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        if side == "corner":
            x = self._edge_px(tile, rect, screen or tile, "left" if start.endswith("left") else "right")
            y = self._edge_px(tile, rect, screen or tile, "top" if start.startswith("top") else "bottom")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_colour(colour, alpha))
            painter.drawEllipse(QPointF(x, y), 3.5, 3.5)
        else:
            self._paint_seam(painter, tile, rect, contact, alpha, width, breaks, screen)

    def _paint_seam(self, painter, tile, rect, contact, alpha, width, breaks, screen=None):
        line = self.seam_line(tile, rect, contact, breaks, width, screen)
        if line is None:
            return
        one, two = line
        self.seam_paths.append((contact[0], one, two, alpha, width))
        painter.drawLine(one, two)

    def seam_line(self, tile, rect, contact, breaks=(), width=0.0, screen=None):
        """Pixel endpoints shared by the seam and its ghost track, including corner halos, on the edge
        of `screen` (one of the tile's display frames) or of the tile. An end at one of `breaks`, a third
        boundary in layout units, stops short enough that a round cap of `width` leaves half of THIRD_GAP
        clear; a piece with such an end and no length left is None."""
        side, start, end = contact
        vertical = side in ("left", "right")
        origin = tile["y"] if vertical else tile["x"]
        low = (rect.top() if vertical else rect.left()) + (start - origin) * self._scale
        high = (rect.top() if vertical else rect.left()) + (end - origin) * self._scale
        low_inset = high_inset = min(2.0, max(0.0, (high - low) / 2))
        broken = False
        if any(abs(start - point) < 1e-6 for point in breaks):
            low_inset, broken = THIRD_GAP / 2 + width / 2, True
        if any(abs(end - point) < 1e-6 for point in breaks):
            high_inset, broken = THIRD_GAP / 2 + width / 2, True
        if broken and high - high_inset <= low + low_inset:
            return None
        fixed = self._edge_px(tile, rect, screen or tile, side)
        if tile is self.tiles.get(self._own_id()):
            for peer, state in self.states.items():
                if peer == self._own_id() or peer not in self.tiles or peer in self.shelf_ids:
                    continue
                for corner in state.get("corners", ()):
                    vertex = self._corner_point(peer, corner)
                    across, along = (vertex.x(), vertex.y()) if vertical else (vertex.y(), vertex.x())
                    if abs(across - fixed) > .5:
                        continue
                    if abs(along - low) < 11:
                        low_inset = max(low_inset, along + 11 - low)
                    if abs(along - high) < 11:
                        high_inset = max(high_inset, high - along + 11)
        if high - high_inset <= low + low_inset:
            return None
        return ((QPointF(fixed, low + low_inset), QPointF(fixed, max(low + low_inset, high - high_inset)))
                if vertical else (QPointF(low + low_inset, fixed), QPointF(max(low + low_inset, high - high_inset), fixed)))

    def _edge_px(self, tile, rect, screen, side):
        """Where `screen`'s `side`, in layout units, falls in pixels across `tile`'s `rect`."""
        if side in ("left", "right"):
            return rect.left() + (screen["x"] + (screen["w"] if side == "right" else 0) - tile["x"]) * self._scale
        return rect.top() + (screen["y"] + (screen["h"] if side == "bottom" else 0) - tile["y"]) * self._scale

    def _side_contacts(self, peer):
        """[(screen, contact)]: this machine's display frames that meet `peer`'s along a side, as the
        engine finds them; thirds are measured along `screen`, the pointer's own display."""
        return ways.side_contacts(self.tiles[self._own_id()], self.tiles[peer])

    @staticmethod
    def _lit_at(state, screen, side):
        parts = state.get("lit", state.get("thirds", []))
        edges = state.get("lit_edges")
        if edges is None:
            return parts
        available = edges.get((screen.get("display"), side), edges.get((None, side), ()))
        return [part for part in parts if part in available]

    def _pad_corners(self):
        """Every corner of This PC that carries a pad, whichever machine holds it."""
        return {corner for peer, data in self.states.items()
                if peer in self.tiles and peer not in self.shelf_ids and peer != self._own_id()
                for corner in data.get("corners", ()) if corner in pages_win.CORNER_NAMES}

    @staticmethod
    def _wrap_sides(data):
        """The sides of This PC a machine's wrap-around crosses by now, each once, in map order."""
        sides = {item["side"] if isinstance(item, dict) else item for item in data.get("wraps", ())}
        return [side for side in ways.EDGES if side in sides]

    def wrap_seam(self, rect, side):
        """Pixel endpoints of a wrap-around seam along one of This PC's own sides: inset 2 px at each
        end, or 13 px where a corner pad sits on that vertex, so it stops at the pad's halo."""
        pads = self._pad_corners()
        vertical = side in ("left", "right")
        first, last = (rect.top(), rect.bottom()) if vertical else (rect.left(), rect.right())
        near, far = {"top": ("top_left", "top_right"), "bottom": ("bottom_left", "bottom_right"),
                     "left": ("top_left", "bottom_left"), "right": ("top_right", "bottom_right")}[side]
        low = first + (13 if near in pads else 2)
        high = max(low, last - (13 if far in pads else 2))
        fixed = rect.left() if side == "left" else rect.right() if side == "right" else rect.top() if side == "top" else rect.bottom()
        return (QPointF(fixed, low), QPointF(fixed, high)) if vertical else (QPointF(low, fixed), QPointF(high, fixed))

    @staticmethod
    def _paint_push_arrow(painter, tip, side, colour):
        dx, dy = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}[side]
        pen = QPen(colour, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(tip.x() - dx * 9, tip.y() - dy * 9), tip)
        path = QPainterPath(QPointF(tip.x() - dx * 4 - dy * 4, tip.y() - dy * 4 - dx * 4))
        path.lineTo(tip)
        path.lineTo(QPointF(tip.x() - dx * 4 + dy * 4, tip.y() - dy * 4 + dx * 4))
        painter.drawPath(path)

    def _paint_wrap(self, painter, rect, side, name, kept, alpha, peer=None):
        """A wrap-around side: the seam along This PC's own edge and, inside the tile, where it leads."""
        one, two = self.wrap_seam(rect, side)
        if kept:
            pen = QPen(_colour("signal", .35), 2.0)
            pen.setDashPattern([2.0, 2.5])
        else:
            pen = QPen(_colour("signal", alpha), 4.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(one, two)
        self.seam_paths.append((side, one, two, .35 if kept else alpha, pen.widthF()))
        text = tr("wrap kept, Edge off") if kept else tr("wraps to {name}").format(name=name)
        self.wrap_marks.append((peer, side, text, kept, .35 if kept else alpha))

    def _paint_wrap_labels(self, painter, rect, marks):
        """Each wrap label gets its own row below This PC's name and detail line, so none ever lands on
        them or on another label: a top side's row nearest the name, a bottom side's nearest the
        bottom edge, left and right in between, sharing one row when both fit. Sides that say the
        same thing, as when one machine wraps on several, share one label naming them. Rows that do
        not fit the tile are left out; the seam still shows the side."""
        self.wrap_label_rects = []
        if not marks or rect.height() < 78:
            return
        row_height = theme.grow_with_text(16)
        pitch = row_height + 2
        painter.setFont(theme.font(tokens.TYPE["small"]))
        metrics = painter.fontMetrics()
        order = {"merged": 0, "top": 0, "left": 1, "right": 2, "bottom": 3}
        said = {}
        for side, text, kept, alpha in sorted(marks, key=lambda mark: order[mark[0]]):
            said.setdefault((text, kept), []).append((side, text, kept, alpha))
        labels = []
        for same in said.values():
            side, text, kept, alpha = same[0]
            if len(same) > 1:
                # The sides named, else counted, else the plain words: the seams still show which.
                text = next((option for option in (f"{text} · {trc('list', ', ').join(tr(DIRECTION_NAMES[mark[0]]) for mark in same)}",
                                                   f"{text} · {trn('{count} side', '{count} sides', len(same)).format(count=len(same))}")
                             if metrics.horizontalAdvance(option) <= rect.width() - 24), text)
                side = "merged"
            room = rect.width() - (52 if side in ("left", "right") else 24)
            text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(1, round(room)))
            labels.append((side, text, kept, alpha, metrics.horizontalAdvance(text)))
        rows = []
        for label in sorted(labels, key=lambda label: order[label[0]]):
            if (label[0] == "right" and rows and len(rows[-1]) == 1 and rows[-1][0][0] == "left"
                    and 26 + rows[-1][0][4] + 8 + label[4] + 26 <= rect.width()):
                rows[-1].append(label)
            else:
                rows.append([label])
        first, last = rect.top() + 35 + row_height, rect.bottom() - 6 - row_height
        room = int((last - first) // pitch) + 1 if last >= first else 0
        wanted = {"top": first, "merged": first, "left": rect.center().y() + 10,
                  "right": rect.center().y() + 10, "bottom": last}
        tops = []
        for row in rows[:room]:
            tops.append(max(min(last, wanted[row[0][0]]), tops[-1] + pitch if tops else first))
        for index in range(len(tops) - 1, -1, -1):
            tops[index] = min(tops[index], last if index == len(tops) - 1 else tops[index + 1] - pitch)
        occupied = self._label_obstacles()
        for top, row in zip(tops, rows):
            for side, text, kept, alpha, width in row:
                if not text:
                    continue
                ink = _colour("ink_3", .8) if kept else _colour("signal", alpha)
                x = (rect.left() + 26 if side == "left" else rect.right() - 26 - width if side == "right"
                     else rect.right() - 12 - width)
                box = QRectF(x, top, width + 1, row_height)
                space = box.adjusted(-20 if side == "left" else 0, 0, 20 if side == "right" else 0, 0)
                if any(space.intersects(other) for other in occupied):
                    candidates = {y for other in occupied for y in (other.top() - pitch, other.bottom() + 2)
                                  if rect.top() + 6 <= y <= last}
                    for y in sorted(candidates, key=lambda y: (abs(y - top), y)):
                        space.moveTop(y)
                        if not any(space.intersects(other) for other in occupied):
                            box.moveTop(y)
                            break
                    else:
                        continue
                occupied.append(space)
                if side in ("left", "right"):
                    self._paint_push_arrow(painter, QPointF(rect.left() + 16 if side == "left" else rect.right() - 16,
                                                            box.center().y()), side, ink)
                painter.setFont(theme.font(tokens.TYPE["small"]))
                painter.setPen(ink)
                painter.drawText(box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
                self.wrap_label_rects.append((side, text, box))

    def _third_segment_at(self, point):
        if self.read_only:
            return None
        own_id, peer = self._own_id(), self.selected
        if (own_id not in self.tiles or peer not in self.tiles or peer == own_id
                or peer in self.shelf_ids):
            return None
        own_rect, own = self.tile_rect(own_id), self.tiles[own_id]
        for screen, contact in self._side_contacts(peer):
            side = contact[0]
            edge = self._edge_px(own, own_rect, screen, side)
            for third, _side, low, high in ways.third_stretches(contact, screen):
                if side in ("left", "right"):
                    y1 = own_rect.top() + (low - own["y"]) * self._scale
                    y2 = own_rect.top() + (high - own["y"]) * self._scale
                    hit = abs(point.x() - edge) <= 5 and y1 <= point.y() <= y2
                else:
                    x1 = own_rect.left() + (low - own["x"]) * self._scale
                    x2 = own_rect.left() + (high - own["x"]) * self._scale
                    hit = abs(point.y() - edge) <= 5 and x1 <= point.x() <= x2
                if hit:
                    return peer, third, side
        return None

    def _third_at(self, point):
        corner = self._corner_at(point)
        hit = self._third_segment_at(point)
        if corner is not None and self._at_corner_vertex(point, corner):
            return corner
        if hit is not None:
            return hit[:2]
        if corner is not None and self._resize_at(point) is None:
            return corner
        return None

    def _at_corner_vertex(self, point, corner):
        own_id = self._own_id()
        if own_id not in self.tiles:
            return False
        vertex = self._corner_point(*corner)
        return abs(point.x() - vertex.x()) + abs(point.y() - vertex.y()) <= 2

    def _corner_point(self, peer, corner):
        x, y = ways.corner_vertex(self.tiles[self._own_id()], corner,
                                 self.states.get(peer, {}).get("corner_displays", {}).get(corner))
        left, top, _width, _height = self._bounds
        return QPointF((x - left) * self._scale + self._origin.x(),
                       (y - top) * self._scale + self._origin.y())

    def _corner_at(self, point):
        if self.read_only:
            return None
        own_id = self._own_id()
        if own_id not in self.tiles:
            return None
        candidates = []
        for peer, data in self.states.items():
            if peer not in self.tiles or peer == own_id or peer in self.shelf_ids:
                continue
            for corner in data.get("corner_options", data.get("corners", ())):
                if corner not in ways.CORNERS:
                    continue
                vertex = self._corner_point(peer, corner)
                if abs(point.x() - vertex.x()) + abs(point.y() - vertex.y()) <= 14:
                    candidates.append((peer, corner))
        selected = next((candidate for candidate in candidates if candidate[0] == self.selected), None)
        return selected or (candidates[0] if len(candidates) == 1 else None)

    def _third_tooltip(self, peer, third, side):
        picked = self.states.get(peer, {}).get("thirds", [])
        name = tr(ways.part_names(side)[third])
        return (tr("{third} third: click to leave it out") if third in picked else
                tr("{third} third: click to turn it on")).format(third=name)

    @staticmethod
    def _paint_corner_pad(painter, rect, corner, opacity):
        x = rect.left() if corner.endswith("left") else rect.right()
        y = rect.top() if corner.startswith("top") else rect.bottom()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_colour("ground"))
        painter.drawRoundedRect(QRectF(x - 11, y - 11, 22, 22), 5, 5)
        painter.setBrush(_colour("signal", opacity))
        painter.drawRoundedRect(QRectF(x - 8, y - 8, 16, 16), 4, 4)
        dx = 1 if corner.endswith("left") else -1
        dy = 1 if corner.startswith("top") else -1
        pen = QPen(_colour("ground", opacity), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        # The 7 px bracket centred on the vertex, as in the 16 px pad around it.
        point = QPointF(x - 3.5 * dx, y - 3.5 * dy)
        painter.drawLine(point, QPointF(point.x() + 7 * dx, point.y()))
        painter.drawLine(point, QPointF(point.x(), point.y() + 7 * dy))

    def _paint_third_track(self, painter, own, rect, stretch, breaks=(), screen=None):
        _third, side, low, high = stretch
        pen = QPen(_colour("signal", 0.3), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        self._paint_seam(painter, own, rect, (side, low, high), .3, 2.0, breaks, screen)

    @staticmethod
    def _title_top(rect):
        if rect.height() < 32:
            return rect.top() + 11
        if rect.height() < 44:
            return rect.top() + max(12, rect.height() - 21)
        return rect.top() + (4 if rect.height() < 56 else 7)

    def _shows_cycle(self, peer):
        return (not self.remote and not self.read_only and self.cycle_mode == "ticked"
                and peer != self._own_id() and peer not in self.shelf_ids
                and min(self.tile_rect(peer).width(), self.tile_rect(peer).height()) >= 30)

    @staticmethod
    def _cycle_box(rect):
        """The shortcut-cycle tick: its own column at the right end of the name's line, or in the
        bottom row of a tile 44 to 56pt tall, leaving its corner free for the resize grip."""
        if rect.height() < 32:
            return QRectF(rect.right() - 15, rect.top() + 1, 10, 10)
        if 44 <= rect.height() < 56:
            return QRectF(rect.right() - RESIZE_GRIP - 4 - CYCLE_BOX,
                          rect.bottom() - 4 - CYCLE_BOX, CYCLE_BOX, CYCLE_BOX)
        margin = RESIZE_GRIP + 4 if rect.height() < 44 else 8
        title_half = 10 if rect.height() < 56 else 11
        return QRectF(rect.right() - margin - CYCLE_BOX, AtlasCanvas._title_top(rect) + title_half - CYCLE_BOX/2,
                      CYCLE_BOX, CYCLE_BOX)

    @staticmethod
    def _cycle_hit_rect(rect):
        return AtlasCanvas._cycle_box(rect).adjusted(-4, -4, 4, 4)

    def _title_rect(self, peer, rect):
        words = self._label_frame(peer, rect)
        return self._beside_display_numbers(self._title_without_numbers(peer, words),
                                            [box for _, _, box in self._display_number_boxes(peer, rect)]).intersected(words)

    @staticmethod
    def _separate_screens(tile):
        displays = tile.get("displays")
        return isinstance(displays, dict) and len(displays) > 1

    def _label_frame(self, peer, rect):
        displays = self.tiles[peer].get("displays") or {}
        if len(displays) < 2:
            return rect
        first = min((self.display_rect(peer, display) for display in displays),
                    key=lambda frame: (frame.left(), frame.top()))
        return first.adjusted(2, 2, -2, -2)

    def _screen_rects(self, peer):
        if not self._separate_screens(self.tiles[peer]):
            return [self.tile_rect(peer)]
        return [self.display_rect(peer, frame["display"]).adjusted(2, 2, -2, -2)
                for frame in ways._display_frames(self.tiles[peer])]

    def _tile_contains(self, peer, point):
        if not self._separate_screens(self.tiles[peer]):
            return self.tile_rect(peer).contains(point)
        return any(self.display_rect(peer, frame["display"]).contains(point)
                   for frame in ways._display_frames(self.tiles[peer]))

    def _title_without_numbers(self, peer, rect):
        pad = 12.0 if rect.width() >= 76 else 6.0
        if rect.height() < 32:
            return QRectF(rect.left() + 5, rect.top() + 11,
                          max(1, rect.width() - 10), max(1, rect.height() - 12))
        if not self._shows_cycle(peer):
            return QRectF(rect.left() + pad, self._title_top(rect),
                          max(1, rect.width() - 2 * pad),
                          20 if rect.height() < 56 else 22)
        if 44 <= rect.height() < 56:
            return QRectF(rect.left() + pad, rect.top() + 4,
                          max(1, rect.width() - 2 * pad), 20)
        room = max(8 + CYCLE_BOX + 6, pad)
        label = self.labels.get(peer, tr("an unknown computer"))
        if (rect.height() >= 56 and QFontMetrics(theme.font(tokens.TYPE["body"], 650)).horizontalAdvance(label)
                <= rect.width() - 2*room):
            return QRectF(rect.left()+room, self._title_top(rect), rect.width()-2*room, 22)
        right_edge = self._cycle_box(rect).left() - 6
        return QRectF(rect.left()+pad, self._title_top(rect), max(1, right_edge - rect.left() - pad),
                      20 if rect.height() < 56 else 22)

    def _display_number_boxes(self, peer, rect):
        tile = self.tiles[peer]
        boxes = []
        separate = self._separate_screens(tile)
        for display, number in badge_numbers(tile, identifying=self.identifying).items():
            frame = self.display_rect(peer, display).adjusted(2, 2, -2, -2) if separate else rect
            if frame.height() < 32:
                box = QRectF(frame.left() + 5, frame.top() + 1, 12, 8)
            elif frame.height() < 44:
                box = QRectF(frame.left() + 5, frame.top() + 1, 14, 10)
            elif frame.height() < 56:
                box = QRectF(frame.left() + 5, frame.bottom() - 15, 16, 14)
            else:
                box = QRectF(frame.left() + 6, frame.bottom() - 21, 18, 16)
            if frame.contains(box):
                boxes.append((display, number, box))
        return boxes

    @staticmethod
    def _beside_display_numbers(row, badges):
        spans = [(row.left(), row.right())]
        for badge in badges:
            if badge.bottom() < row.top() or badge.top() > row.bottom():
                continue
            spans = [(a, b) for left, right in spans
                     for a, b in ((left, min(right, badge.left() - 4)),
                                  (max(left, badge.right() + 4), right)) if b > a]
        left, right = max(spans, key=lambda span: span[1] - span[0], default=(row.left(), row.left()))
        return QRectF(left, row.top(), max(0, right - left), row.height())

    @theme.qt_override
    def paintEvent(self, _event):
        self._geometry()
        self._place_padlocks()
        self.display_number_rects = []
        self.seam_paths = []
        self.wrap_marks = []
        self.wrap_label_rects = []
        self.screen_title_rects = {}
        self.footer_pill_rects = {}
        self.screen_label_rects = {}
        self._assignment_rects = []
        self.grid_lines_drawn = 0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(_colour("edge"), 1.0))
        painter.setBrush(_colour("ground"))
        painter.drawRoundedRect(QRectF(0.5, 0.5, self.width()-1, self.height()-1), 4, 4)
        own_id = self._own_id()
        # Paint every backing box first; a later machine's nominal box can contain another display.
        for peer, tile in self.tiles.items():
            if peer in self.shelf_ids or self._separate_screens(tile):
                continue
            is_own = peer == own_id
            inactive = self.in_use.get(peer, True) is False
            painter.setOpacity(0.55 if inactive else 1.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_colour("ground" if inactive else "well" if is_own else "panel"))
            painter.drawRoundedRect(self.tile_rect(peer), tokens.RADIUS["button"], tokens.RADIUS["button"])
        occupied = [self.display_rect(peer, frame["display"]) for peer, tile in self.tiles.items()
                    if peer not in self.shelf_ids for frame in ways._display_frames(tile)]
        for peer, tile in self.tiles.items():
            if peer in self.shelf_ids:
                continue
            rect = self.tile_rect(peer)
            words = self._label_frame(peer, rect)
            state = self.states.get(peer, {}).get("state", "edge")
            chosen = peer == self.selected
            is_own = peer == own_id
            inactive = peer in self.shelf_ids or self.in_use.get(peer, True) is False
            line = "edge" if is_own else "ink_2" if chosen else "amber" if state in ("gap", "between", "set-elsewhere", "overlap") else "edge"
            if self.profile_mode:
                line = "ink_2" if self.remote and is_own else "edge"
            if inactive:
                line = "ink_2" if chosen and not is_own else "rule"
            painter.setOpacity(0.55 if inactive else 1.0)
            outlined = (self.remote and is_own) if self.profile_mode else (chosen and not is_own)
            separate = self._separate_screens(tile)
            pen_style = (Qt.PenStyle.DashLine if (not is_own and state == "gap" and not self.profile_mode)
                         else Qt.PenStyle.SolidLine)
            painter.setPen(QPen(_colour(line), 2.0 if outlined else 1.0, pen_style))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if not separate:
                painter.drawRoundedRect(rect, tokens.RADIUS["button"], tokens.RADIUS["button"])
            displays = tile.get("displays") or {}
            number_boxes = self._display_number_boxes(peer, rect)
            badge_rects = [box for _, _, box in number_boxes]
            all_numbers = display_numbers(tile)
            cluster_rect = QRectF(rect)
            if separate:
                screen_boxes = []
                for screen in ways._display_frames(tile):
                    full = self.display_rect(peer, screen["display"])
                    inset = min(2, full.width() / 4, full.height() / 4)
                    screen_rect = full.adjusted(inset, inset, -inset, -inset)
                    screen_boxes.append((screen["display"], screen_rect))
                    painter.setPen(QPen(_colour(line), 2.0 if outlined else 1.0, pen_style))
                    painter.setBrush(_colour("ground" if inactive else "well" if is_own else "panel"))
                    painter.drawRoundedRect(screen_rect, tokens.RADIUS["button"], tokens.RADIUS["button"])
                    if self._hover == peer and not chosen and not is_own:
                        painter.setPen(QPen(_colour("ink_3"), 1.0))
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawRoundedRect(screen_rect, 4, 4)
                    if screen_rect.width() < 28 or screen_rect.height() < 56:
                        continue
                    pad = 6.0
                    screen_num = all_numbers.get(screen["display"], 1)
                    custom_name = self._screen_name(peer, screen["display"])
                    screen_label = custom_name or tr("Screen {number}").format(number=screen_num)
                    top, _fits = self._names_top((peer, str(screen["display"])), screen_rect)
                    title_rect = QRectF(screen_rect.left() + pad, top,
                                        max(1.0, screen_rect.width() - 2 * pad), 14)
                    painter.setPen(_colour("ink"))
                    painter.setFont(theme.fitted_font(tokens.TYPE["small"], 600, height=title_rect.height()))
                    title = self.labels.get(peer, tr("an unknown computer"))
                    painter.drawText(title_rect, Qt.AlignmentFlag.AlignCenter,
                                     painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight,
                                                                      round(title_rect.width())))
                    label_room = self._beside_display_numbers(title_rect.translated(0, 14), badge_rects)
                    painter.setPen(_colour("ink_2"))
                    font, label = fitted_screen_label(screen_label, screen_num, label_room.width(),
                                                      custom=bool(custom_name))
                    painter.setFont(font)
                    painter.drawText(label_room, Qt.AlignmentFlag.AlignCenter, label)
                    self.screen_title_rects[(peer, str(screen["display"]))] = title_rect
                    self.screen_label_rects[(peer, str(screen["display"]))] = label_room
                    if screen_rect.width() >= 54 and screen_rect.height() >= 64:
                        ownership = getattr(self, "display_peer_labels", {}).get(screen["display"], "") if is_own else ""
                        if ownership:
                            painter.setPen(_colour("ink_2"))
                            assignment = screen_rect.adjusted(26, screen_rect.height() - ASSIGNMENT_ROW, -6, -4)
                            self._assignment_rects.append(assignment)
                            painter.setFont(theme.fitted_font(tokens.TYPE["small"], height=assignment.height()))
                            painter.drawText(assignment,
                                             Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
                                             painter.fontMetrics().elidedText(ownership, Qt.TextElideMode.ElideRight,
                                                                              max(1, round(screen_rect.width() - 32))))
                if screen_boxes:
                    cluster_rect = QRectF(
                        min(r.left() for _, r in screen_boxes),
                        min(r.top() for _, r in screen_boxes),
                        max(r.right() for _, r in screen_boxes) - min(r.left() for _, r in screen_boxes),
                        max(r.bottom() for _, r in screen_boxes) - min(r.top() for _, r in screen_boxes),
                    )
            state_data = self.states.get(peer, {})
            dot_colour = "signal" if state_data.get("linked") else "amber" if state_data.get("legacy") else "ink_3"
            if self.profile_mode:
                dot_colour = "signal" if state_data.get("profile_word") in (tr("Desk"), tr("Own")) else "ink_3"
            title = self.labels.get(peer, tr("an unknown computer"))
            legacy = state_data.get("legacy", False)
            if not separate:
                first_disp = str(next(iter(displays), "0"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_colour(dot_colour))
                # The screen's row grows with the text where the tile has the height to give.
                detail_height = self._detail_height(words)
                if words.height() >= 48 and words.width() >= 54:
                    painter.drawEllipse(QPointF(words.left() + 15, words.top() + 31 + detail_height / 2), 3, 3)
                if self._hover == peer and not chosen and not is_own:
                    painter.setPen(QPen(_colour("ink_3"), 1.0))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRoundedRect(rect, 4, 4)
                painter.setPen(_colour("ink"))
                title_room = self._title_rect(peer, rect)
                painter.setFont(theme.font(10, 650, exact=True) if words.height() < 32 else
                                theme.fitted_font(tokens.TYPE["body"], 650, height=title_room.height(),
                                                  width=title_room.width(), text=title))
                if title_room.width() >= 12 and title_room.height() >= painter.fontMetrics().height():
                    self.screen_title_rects[(peer, first_disp)] = title_room
                    painter.drawText(title_room, Qt.AlignmentFlag.AlignCenter,
                                     painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight,
                                                                      max(1, round(title_room.width()))))
                detail = self._screen_label(peer, first_disp, 1)
                if detail and words.height() >= 48 and words.width() >= 54:
                    painter.setPen(_colour("ink_2"))
                    detail_room = self._beside_display_numbers(
                        QRectF(words.left() + 24, words.top() + 31, max(1, words.width() - 36), detail_height),
                        badge_rects)
                    painter.setFont(theme.fitted_font(tokens.TYPE["note"], height=detail_height,
                                                      width=detail_room.width(), text=detail))
                    self.screen_label_rects[(peer, first_disp)] = detail_room
                    painter.drawText(detail_room,
                                     Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft,
                                     painter.fontMetrics().elidedText(detail, Qt.TextElideMode.ElideRight,
                                                                      max(1, round(detail_room.width()))))
                if legacy and words.height() >= 78:
                    painter.setPen(_colour("amber"))
                    painter.setFont(theme.font(tokens.TYPE["note"]))
                    painter.drawText(words.adjusted(12, words.height() - 42, -12, -12),
                                     Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                                     state_data.get("legacy_label", ""))
                if inactive and words.height() >= 78:
                    label = tr("Left out") if peer in self.shelf_ids else tr("Not in use")
                    painter.setPen(_colour("ink_3"))
                    painter.setFont(theme.font(tokens.TYPE["note"]))
                    painter.drawText(words.adjusted(12, 0, -12, -12),
                                     Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter, label)
            foot = ("" if is_own else tr("Offline") if state_data.get("linked") is False else
                    tr("Blocked") if state_data.get("blocked") else
                    tr("Crosses") if state_data.get("corners") or state_data.get("wraps") else
                    tr("Edge off") if state_data.get("edge_off") else
                    tr("Drag to touch") if state == "gap" else "" if state == "overlap" else
                    outcome_for_tile(state, state_data.get("crosses", is_own), is_own,
                                     state_data.get("other_name", "")))
            if foot and rect.height() >= 32 and (not legacy or self.profile_mode):
                # Status pills sit cleanly below the screen box, outside the perimeter and seam lines.
                pill_font = theme.font(tokens.TYPE["small"], 600)
                painter.setFont(pill_font)
                fm = painter.fontMetrics()
                pill_text = fm.elidedText(foot, Qt.TextElideMode.ElideRight,
                                          max(64, round(cluster_rect.width() + 24)))
                pill_w = fm.horizontalAdvance(pill_text) + 16.0
                pill_h = float(theme.grow_with_text(17))
                pill_y = min(self.height() - pill_h - 3.0, cluster_rect.bottom() + 5.0)
                pill_rect = QRectF(cluster_rect.center().x() - pill_w / 2.0, pill_y, pill_w, pill_h)
                is_cross = foot == tr("Crosses") or foot == "Crosses"
                is_warn = foot in (tr("Drag to touch"), tr("Overlaps"), "Drag to touch", "Overlaps")
                fg = "signal" if is_cross else "amber" if is_warn else "ink_3"
                painter.setPen(QPen(_colour("rule"), 1.0))
                painter.setBrush(_colour("signal_dim") if is_cross else _colour("amber", 0.16) if is_warn else _colour("panel"))
                if QRectF(self.rect()).contains(pill_rect) and not any(pill_rect.intersects(box) for box in occupied):
                    painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)
                    painter.setPen(_colour(fg))
                    painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, pill_text)
                    self.footer_pill_rects[peer] = pill_rect
                    occupied.append(pill_rect)
            for display, number, number_box in number_boxes:
                self.display_number_rects.append((peer, display, number, number_box))
                painter.setPen(QPen(_colour("edge"), 1.0))
                painter.setBrush(_colour("ground"))
                painter.drawRoundedRect(number_box, 3, 3)
                painter.setFont(theme.mono_font(7 if rect.height() < 32 else 8 if rect.height() < 44 else 10, 700, exact=True))
                painter.setPen(_colour("ink"))
                painter.drawText(number_box, Qt.AlignmentFlag.AlignCenter, str(number))
            if self._shows_cycle(peer):
                box = self._cycle_box(rect)
                ticked = bool(self.cycle.get(peer, True))
                painter.setPen(Qt.PenStyle.NoPen if ticked else QPen(_colour("edge"), 1.0))
                painter.setBrush(_colour("ink_2" if ticked else "well"))
                painter.drawRoundedRect(box, 3, 3)
                if ticked:
                    pen = QPen(_colour("ground"), 1.8)
                    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                    painter.setPen(pen)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    tick_scale = box.width() / CYCLE_BOX
                    check = QPainterPath(QPointF(box.left()+4.5*tick_scale, box.top()+8.5*tick_scale))
                    check.lineTo(box.left()+7*tick_scale, box.top()+11*tick_scale)
                    check.lineTo(box.left()+11.5*tick_scale, box.top()+5*tick_scale)
                    painter.drawPath(check)
            painter.setOpacity(1.0)
        own_id = self._own_id()
        advanced = self.advanced_edges and self.easy_mode
        own_rect = self.tile_rect(own_id) if own_id in self.tiles else None
        if own_rect is not None and not advanced:
            own = self.tiles[own_id]
            for peer, tile in self.tiles.items():
                if peer == own_id or peer in self.shelf_ids:
                    continue
                held = self.states.get(peer, {})
                seam_alpha = 1.0 if held.get("linked", True) else .55
                sides = self._side_contacts(peer)
                contact = ways._rect_contact(own, tile)
                # Only a machine reached at a corner alone keeps the corner dot; corners where two
                # displays meet beside a side contact are not marks.
                found = sides or ([(own, contact)] if contact and contact[0] == "corner" else [])
                if not found:
                    continue
                if peer == self.selected and sides and (
                        (held.get("state") in ("edge", "part") or held.get("unpicked"))
                        and held.get("thirds")):
                    for screen, contact in sides:
                        lit_thirds = self._lit_at(held, screen, contact[0])
                        stretches = ways.third_stretches(contact, screen)
                        breaks = [before[3] for before, after in zip(stretches, stretches[1:])
                                  if before[1] == after[1] and abs(before[3] - after[2]) < 1e-6]
                        lit_group = None
                        for stretch in stretches:
                            if stretch[0] in lit_thirds:
                                if (lit_group and lit_group[1] == stretch[1]
                                        and abs(lit_group[3] - stretch[2]) < 1e-6):
                                    lit_group = (lit_group[0], lit_group[1], lit_group[2], stretch[3])
                                else:
                                    if lit_group:
                                        self._paint_contact(painter, own, own_rect,
                                                            (lit_group[1], lit_group[2], lit_group[3]),
                                                            alpha=seam_alpha, breaks=breaks, screen=screen)
                                    lit_group = stretch
                            else:
                                if lit_group:
                                    self._paint_contact(painter, own, own_rect,
                                                        (lit_group[1], lit_group[2], lit_group[3]),
                                                        alpha=seam_alpha, breaks=breaks, screen=screen)
                                    lit_group = None
                                self._paint_third_track(painter, own, own_rect, stretch, breaks, screen)
                        if lit_group:
                            self._paint_contact(painter, own, own_rect,
                                                (lit_group[1], lit_group[2], lit_group[3]),
                                                alpha=seam_alpha, breaks=breaks, screen=screen)
                # The seam is the edge's own mark: a machine reached only by its corner shows the
                # corner bracket and no seam.
                elif (held.get("state") in ("edge", "part", "corner")
                      and held.get("crosses") is not False
                      and set(held.get("methods", ["edge"])) & {"edge", "part"}):
                    for screen, contact in found:
                        parts = self._lit_at(held, screen, contact[0])
                        if not parts and "lit_edges" in held and contact[0] != "corner":
                            continue
                        for stretch in ways.crossing_stretches(contact, screen, parts):
                            self._paint_contact(painter, own, own_rect, stretch, alpha=seam_alpha, screen=screen)
        # Segments replace the contact strokes. Existing wrap routes and active
        # corners still cross, so keep their indicators on both maps.
        if own_rect is not None:
            for peer, data in self.states.items():
                if peer == own_id or peer not in self.tiles or peer in self.shelf_ids:
                    continue
                alpha = (1.0 if data.get("linked", True) else .55) * (1.0 if peer == self.selected else .7)
                name = self.labels.get(peer, tr(OTHER))
                for side in self._wrap_sides(data):
                    self._paint_wrap(painter, own_rect, side, name, False, alpha, peer)
                crossing = set(self._wrap_sides(data))
                for side in data.get("kept_wraps", ()):
                    if side in ways.EDGES and side not in crossing:
                        self._paint_wrap(painter, own_rect, side, name, True, alpha, peer)
            self._paint_wrap_labels(painter, own_rect, [(side, text, kept, alpha)
                                                        for _peer, side, text, kept, alpha in self.wrap_marks])
            self.corner_marks = []
            for peer, data in self.states.items():
                if peer == own_id or peer not in self.tiles or peer in self.shelf_ids:
                    continue
                active = data.get("corners", ())
                corners = active if advanced else data.get("corner_options", active)
                for corner in ways.CORNERS:
                    if corner not in corners:
                        continue
                    opacity = (1.0 if peer == self.selected else 0.55) if corner in active else .22
                    if corner in active:
                        self.corner_marks.append((peer, corner, opacity))
                    vertex = self._corner_point(peer, corner)
                    self._paint_corner_pad(painter, QRectF(vertex, vertex), corner, opacity)
        else:
            self.corner_marks = []
        peers = [peer for peer in self.tiles if peer != own_id and peer not in self.shelf_ids]
        for index, one in enumerate(peers):
            for two in peers[index+1:]:
                if not any(self.states.get(peer, {}).get("state") in ("between", "set-elsewhere")
                           for peer in (one, two)):
                    continue
                contact = ways._rect_contact(self.tiles[one], self.tiles[two])
                if contact and not self.profile_mode:
                    self._paint_contact(painter, self.tiles[one], self.tile_rect(one), contact, "amber")
        snapped = self.snap_preview()
        if snapped is not None:
            left, top, _width, _height = self._bounds
            ghost = QRectF((snapped["x"]-left)*self._scale + self._origin.x(),
                           (snapped["y"]-top)*self._scale + self._origin.y(),
                           snapped["w"]*self._scale, snapped["h"]*self._scale)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(_colour("signal", 0.4), 1.0, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(ghost, tokens.RADIUS["button"], tokens.RADIUS["button"])
            contact = ways._rect_contact(self.tiles[own_id], snapped)
            if contact:
                self._paint_contact(painter, self.tiles[own_id], self.tile_rect(own_id), contact, alpha=0.5)
        for peer in self.tiles:
            grip = self._resize_grip_rect(peer)
            if grip is not None:
                pen = QPen(_colour("ink_2"), 1.5)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                for length in (4, 8):
                    length = min(length, max(1, grip.width()-4))
                    painter.drawLine(QPointF(grip.right()-3-length, grip.bottom()-3),
                                     QPointF(grip.right()-3, grip.bottom()-3-length))
        self._paint_zone_paths(painter)
        self._paint_advanced_segments(painter)
        self._paint_kept_edges(painter)
        self._paint_perimeter_ticks(painter)
        self._paint_resistance(painter)
        if self.hasFocus() and self.selected in self.tiles and self._keyboard_focus:
            painter.setPen(QPen(_colour("ink_2"), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for screen_rect in self._screen_rects(self.selected):
                painter.drawRoundedRect(screen_rect.adjusted(-3, -3, 3, 3), 3, 3)
        painter.end()

    def resistance_segments(self):
        left, top, _width, _height = self._bounds

        def project(point):
            x, y = point
            return ((x - left) * self._scale + self._origin.x(),
                    (y - top) * self._scale + self._origin.y())

        return [(key, project(start), project(end))
                for key, start, end in crossing_resistance.segments(self.tiles, self._own_id(), self.shelf_ids)]

    def _label_obstacles(self):
        return [*self.screen_title_rects.values(), *self.screen_label_rects.values(),
                *self._assignment_rects, *self.footer_pill_rects.values(),
                *(box for _side, _text, box in self.wrap_label_rects),
                *(QRectF(button.geometry()) for button in self.padlocks.values() if button.isVisibleTo(self)),
                *(rect for _peer, _display, _number, rect in self.display_number_rects)]

    def _paint_resistance(self, painter):
        editor = getattr(self, "resistance_editor", None)
        if editor is None or not editor.resistance_editing:
            return
        occupied = self._label_obstacles()
        painter.setFont(theme.font(tokens.TYPE["small"], 600))
        for key, (x1, y1), (x2, y2) in self.resistance_segments():
            painter.setPen(QPen(_colour("signal" if key in editor.resistance_selection else "ink_2"), 2))
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
            value = editor.resistance_value(key)
            label = tr("Off") if value is None else f"{value} px"
            width = painter.fontMetrics().horizontalAdvance(label) + 12
            height = max(18, painter.fontMetrics().height() + 2)
            candidates = [QRectF(x1 + (x2 - x1) * at - width / 2, y1 + (y2 - y1) * at - height / 2, width, height)
                          for at in (0.68, 0.8, 0.55, 0.2)]
            if x1 == x2:
                candidates.extend((QRectF(x1 - width / 2, y1 - height + 4, width, height),
                                   QRectF(x1 - width / 2, y1 - height, width, height),
                                   QRectF(x2 - width / 2, y2, width, height),
                                   QRectF(x1 - width / 2, y1 - 2 * height - 2, width, height),
                                   QRectF(x2 - width / 2, y2 + height + 2, width, height)))
            else:
                candidates.extend(QRectF(x - width / 2, top, width, height)
                                  for x in ((x1 + x2) / 2, x2, x1)
                                  for top in (y1 - 4, y1 - height + 4))
                candidates.extend((QRectF(x1 - width, y1 - height / 2, width, height),
                                   QRectF(x2, y2 - height / 2, width, height)))
            rect = next((choice for choice in candidates if self.rect().contains(choice.toAlignedRect())
                         and not any(choice.intersects(other) for other in occupied)), None)
            if rect is None:
                continue
            occupied.append(rect)
            painter.fillRect(rect, _colour("panel"))
            painter.setPen(_colour("ink"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)

    def _own_id(self):
        return self.own_id or next((peer for peer, label in self.labels.items() if label == tr(DASHBOARD_NAME)), None)

    @theme.qt_override
    def mousePressEvent(self, event):
        point = event.position()
        if self.reset_mode:
            if not self.read_only and event.button() == Qt.MouseButton.LeftButton:
                machine, display = self.display_at(point)
                if (machine is not None and display is not None and self.on_reset_zones
                        and not self._locked(machine, display)):
                    self.on_reset_zones(machine, display)
            event.accept()
            return
        if self.clear_mode:
            if not self.read_only and event.button() == Qt.MouseButton.LeftButton:
                machine, display = self.display_at(point)
                if machine is None:
                    machine = next((peer for peer in reversed(list(self.tiles))
                                    if peer not in self.shelf_ids and self._tile_contains(peer, point)), None)
                if machine is not None and self.on_clear_drawing and not self._locked(machine, display):
                    self.on_clear_drawing(machine)
            event.accept()
            return
        editor = getattr(self, "resistance_editor", None)
        if (editor is not None and editor.resistance_editing and not self.read_only
                and event.button() == Qt.MouseButton.LeftButton):
            key = crossing_resistance.hit(self.resistance_segments(), (point.x(), point.y()))
            if key is not None:
                editor.select_resistance(key, bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
                event.accept()
                return
        if (self.advanced_edges and self.easy_mode and not self.read_only
                and event.button() == Qt.MouseButton.LeftButton):
            seg_hit = self._segment_hit_at(point)
            if seg_hit is not None:
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._keyboard_focus = False
                hit_kind = seg_hit[0]
                if hit_kind == "split":
                    _k, display, side, _seg_idx, pos = seg_hit
                    own_id = self._own_id()
                    if not self._locked(own_id, display) and callable(self.on_segment_split):
                        self.on_segment_split(display, side, pos)
                    event.accept()
                    return
                if hit_kind == "handle":
                    _k, display, side, boundary = seg_hit
                    own_id = self._own_id()
                    if not self._locked(own_id, display):
                        segs = self._segments_for(display, side)
                        if 0 <= boundary < len(segs) - 1:
                            low_lim = segs[boundary]["span"][0] + edge_segments.MIN_SEGMENT_SPAN
                            high_lim = segs[boundary + 1]["span"][1] - edge_segments.MIN_SEGMENT_SPAN
                            self._segment_drag = {
                                "display": display, "side": side, "boundary": boundary,
                                "position": segs[boundary]["span"][1],
                                "low": low_lim, "high": high_lim,
                            }
                            self.set_segment_focus(("handle", display, side, boundary))
                            self.setCursor(Qt.CursorShape.SizeVerCursor if side in ("left", "right")
                                           else Qt.CursorShape.SizeHorCursor)
                            self.update()
                    event.accept()
                    return
                if hit_kind == "segment":
                    _k, display, side, seg_idx = seg_hit
                    self._segment_press = (display, side, seg_idx)
                    self._segment_press_point = QPointF(point)
                    self.set_segment_focus(("segment", display, side, seg_idx))
                    event.accept()
                    return
        if (getattr(self, "easy_mode", False) and event.button() == Qt.MouseButton.LeftButton
                and callable(getattr(self, "on_easy_click", None))):
            easy_hit = self._easy_edge_at(point)
            if easy_hit is not None and not (self.advanced_edges and easy_hit[1] == "edge"):
                self._easy_press = easy_hit
                self._easy_press_point = QPointF(point)
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton:
            machine, display = self.display_at(point)
            if machine is None:
                machine = next((peer for peer in reversed(list(self.tiles))
                                if peer not in self.shelf_ids and not self.tiles[peer].get("displays")
                                and self._tile_contains(peer, point)), None)
            screen_settings = getattr(self, "on_screen_settings", None)
            if screen_settings is not None:
                screen_settings(machine, display)
            # Selecting the fixed screen can leave both the layout and the
            # destination unchanged, so set_tiles may never refresh this text.
            if machine is not None:
                self._set_description(self._selection_message(machine))
        target = self._third_at(point)
        if (target is not None and target[1] in pages_win.CORNER_NAMES
                and self._at_corner_vertex(point, target) and event.button() == Qt.MouseButton.LeftButton):
            self._third_press = target
            event.accept()
            return
        peer = self._resize_at(point)
        if (peer is not None and event.button() == Qt.MouseButton.LeftButton and not self.read_only
                and self._locked(peer, None)):
            event.accept()
            return
        if peer is not None and event.button() == Qt.MouseButton.LeftButton:
            motion.stop(self, f"tile:{peer}")
            self.selected = peer
            self._drag = peer
            self._resizing = True
            self._drag_start = QPointF(point)
            self._tile_start = dict(self.tiles[peer])
            self._profile_press = None
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._keyboard_focus = False
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            if not self.profile_mode and peer != self._own_id():
                self.on_select(peer)
            self.update()
            event.accept()
            return
        if target is not None:
            self._third_press = target
            event.accept()
            return
        display_peer, display = self.display_at(point)
        if self.profile_mode:
            self._profile_press = display_peer or next((peer for peer in reversed(list(self.tiles))
                                        if self._tile_contains(peer, point)), None)
            self._profile_press_point = QPointF(point)
            if self._profile_press is not None and (self.read_only
                                                    or self._profile_press in self.shelf_ids):
                self.selected = self._profile_press
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._keyboard_focus = False
                self.update()
                event.accept()
                return
        if self.read_only:
            event.accept()
            return
        if (display_peer is not None and display_peer not in self.shelf_ids
                and len(self.tiles[display_peer].get("displays") or {}) != 1):
            if (self._shows_cycle(display_peer)
                    and self._cycle_hit_rect(self.tile_rect(display_peer)).contains(point)):
                self._profile_press = None
                self.set_cycle(display_peer, not self.cycle.get(display_peer, True))
                event.accept()
                return
            offsets = self.tiles[display_peer].get("display_offsets", {})
            split = display in offsets
            alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
            if display is not None and self._locked(display_peer, display):
                self.selected = display_peer
                if not self.profile_mode:
                    self.on_select(display_peer)
                self.update()
                event.accept()
                return
            if display is not None:
                motion.stop(self, f"tile:{display_peer}")
                self.selected = display_peer
                self._drag = display_peer
                self._drag_display = display
                self._dragged_display = False
                self._display_offset_start = dict(offsets.get(display, {"x": 0, "y": 0}))
                self._split_on_release = alt and not split
                self._group_on_release = alt and split
                self._drag_start = QPointF(point)
                self._tile_start = dict(self.tiles[display_peer])
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._keyboard_focus = False
                if not self.profile_mode:
                    self.on_select(display_peer)
                self.update()
                event.accept()
                return
        for peer in reversed(list(self.tiles)):
            if peer in self.shelf_ids:
                continue
            rect = self.tile_rect(peer)
            if self._tile_contains(peer, point):
                if peer == self._own_id():
                    self._locked(peer, None)
                    event.accept()
                    return
                if self._shows_cycle(peer) and self._cycle_hit_rect(rect).contains(point):
                    self._profile_press = None
                    self.set_cycle(peer, not self.cycle.get(peer, True))
                    event.accept()
                    return
                if self._locked(peer, None):
                    self.selected = peer
                    if not self.profile_mode:
                        self.on_select(peer)
                    self.update()
                    event.accept()
                    return
                self.selected = peer
                motion.stop(self, f"tile:{peer}")
                self._drag = peer
                self._drag_start = QPointF(point)
                self._tile_start = dict(self.tiles[peer])
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._keyboard_focus = False
                if not self.profile_mode:
                    self.on_select(peer)
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    @theme.qt_override
    def mouseMoveEvent(self, event):
        if self._segment_drag is not None:
            drag = self._segment_drag
            own_id = self._own_id()
            if own_id in self.tiles:
                rect = self._screen_box(own_id, drag["display"])
                raw = self._fraction_on_edge(rect, drag["side"], event.position())
                fine = bool(event.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier))
                snapped = edge_segments.snap_position(raw, free=fine)
                drag["position"] = max(drag["low"], min(drag["high"], snapped))
                self.setCursor(Qt.CursorShape.SizeVerCursor if drag["side"] in ("left", "right")
                               else Qt.CursorShape.SizeHorCursor)
                self.update()
            event.accept()
            return
        if self._drag:
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if self._resizing else Qt.CursorShape.ClosedHandCursor)
            delta = event.position() - self._drag_start
            if self._resizing:
                self.tiles[self._drag] = ways.resize_from_drag(
                    self._tile_start, delta.x()/self._scale, delta.y()/self._scale)
            elif self._drag_display is not None:
                tile = self.tiles[self._drag]
                offsets = dict(tile.get("display_offsets", {}))
                offsets[self._drag_display] = {
                    "x": round(self._display_offset_start["x"] + delta.x()/self._scale),
                    "y": round(self._display_offset_start["y"] + delta.y()/self._scale),
                }
                self.tiles[self._drag] = {**tile, "display_offsets": offsets}
                self._dragged_display = self._dragged_display or not delta.isNull()
            else:
                tile = self.tiles[self._drag]
                self.tiles[self._drag] = {**self._tile_start,
                                          "x": round(self._tile_start["x"] + delta.x()/self._scale),
                                          "y": round(self._tile_start["y"] + delta.y()/self._scale)}
            self._geometry()
            self.update()
            event.accept()
            return
        seg_hit = self._segment_hit_at(event.position()) if (self.advanced_edges and self.easy_mode) else None
        if seg_hit != self._segment_hover:
            self._segment_hover = seg_hit
            self.update()
        easy_edge = None if seg_hit is not None else self._easy_edge_at(event.position())
        if self.advanced_edges and easy_edge is not None and easy_edge[1] == "edge":
            easy_edge = None
        if easy_edge != self._hover_edge:
            self._hover_edge = easy_edge
            self.update()
        third = None if (easy_edge is not None or seg_hit is not None) else self._third_segment_at(event.position())
        hovered, display = self.display_at(event.position())
        if hovered is None:
            hovered = next((peer for peer in reversed(list(self.tiles))
                            if peer not in self.shelf_ids and self._tile_contains(peer, event.position())), None)
        if hovered != self._hover:
            self._hover = hovered
            self.update()
        resize_peer = self._resize_at(event.position())
        if seg_hit is not None:
            if seg_hit[0] == "split":
                self.setToolTip(tr("Split segment"))
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            elif seg_hit[0] == "handle":
                self.setToolTip(tr("Drag to resize"))
                self.setCursor(Qt.CursorShape.SizeVerCursor if seg_hit[2] in ("left", "right")
                               else Qt.CursorShape.SizeHorCursor)
            else:
                self.setToolTip(tr("Click to edit; + to split"))
                self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif easy_edge is not None:
            name = self.labels.get(hovered, "") if hovered else ""
            screen = self._screen_name(hovered, display) if display is not None else ""
            self.setToolTip("\n".join(filter(None, (name, screen, tr("Click to change what this edge or corner does.")))))
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif resize_peer is not None:
            self.setToolTip(self.labels.get(resize_peer, ""))
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif third is not None:
            self.setToolTip(self._third_tooltip(*third))
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            name = self.labels.get(hovered, "") if hovered else ""
            screen = self._screen_name(hovered, display) if display is not None else ""
            self.setToolTip("\n".join(filter(None, (name, screen))))
            can_drag_display = display is not None and self._separate_screens(self.tiles[hovered]) if hovered in self.tiles else False
            self.setCursor(Qt.CursorShape.OpenHandCursor if hovered and (can_drag_display or hovered != self._own_id()) and not self.read_only
                           else Qt.CursorShape.PointingHandCursor if hovered and self.profile_mode
                           else Qt.CursorShape.ArrowCursor)
        if resize_peer is None and hovered and self._shows_cycle(hovered) and self._cycle_hit_rect(self.tile_rect(hovered)).contains(event.position()):
            QToolTip.showText(self.mapToGlobal(event.position().toPoint()), tr("In the shortcut's cycle"), self)
        super().mouseMoveEvent(event)

    @theme.qt_override
    def leaveEvent(self, event):
        self._hover = None
        self._hover_edge = None
        self._segment_hover = None
        if not self._drag and self._segment_drag is None:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()
        super().leaveEvent(event)

    @theme.qt_override
    def contextMenuEvent(self, event):
        if self.read_only or not callable(self.on_toggle_lock):
            return
        if event.reason() == QContextMenuEvent.Reason.Keyboard:
            focused = next((key for key, button in self.padlocks.items() if button.hasFocus()), None)
            if focused is None and self.advanced_edges and self._segment_focus:
                focused = self._own_id(), self._segment_focus[1]
            peer, display = focused or (self.selected if self.selected in self.tiles else self._own_id(), None)
            if peer not in self.tiles or peer in self.shelf_ids:
                return
            displays = self.tiles[peer].get("displays") or {"0": {}}
            if display is None:
                display = next(iter(displays))
            if display not in displays:
                return
            position = self.mapToGlobal(self._screen_box(peer, display).center().toPoint())
        else:
            point, position = QPointF(event.pos()), event.globalPos()
            peer, display = self.display_at(point)
            if peer is None:
                peer = next((key for key in reversed(list(self.tiles))
                             if key not in self.shelf_ids and self._tile_contains(key, point)), None)
        if peer is None or peer in self.shelf_ids:
            return
        tile = self.tiles[peer]
        separate = self._separate_screens(tile)
        if not separate or display is None:
            display = str(next(iter(tile.get("displays") or {"0": {}}), "0"))
        numbers = display_numbers(tile)
        custom_name = self._screen_name(peer, display)
        screen_label = custom_name or (tr("Screen {number}").format(number=numbers.get(display, 1)) if separate else "")
        locked = self._is_screen_locked(peer, display)
        import easy_edge_popover
        menu = easy_edge_popover.build_tile_context_menu(
            self,
            machine_label=self.labels.get(peer, tr(OTHER)),
            screen_label=screen_label,
            locked=locked,
            multi_screen=separate,
            has_custom_name=bool(custom_name),
            can_toggle_lock=not self.read_only,
            on_toggle_lock=lambda m=peer, d=display: self.on_toggle_lock(m, d),
            can_rename=not self.read_only and not self.remote,
            on_rename=(lambda m=peer, d=display: self.on_screen_rename(m, d)) if callable(self.on_screen_rename) else None,
        )
        menu.exec(position)
        event.accept()

    @theme.qt_override
    def mouseReleaseEvent(self, event):
        if self._segment_drag is not None:
            drag, self._segment_drag = self._segment_drag, None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if callable(self.on_segment_resize) and not self.read_only:
                self.on_segment_resize(drag["display"], drag["side"], drag["boundary"], drag["position"])
            self.update()
            event.accept()
            return
        if self._segment_press is not None:
            pressed, start_pt = self._segment_press, self._segment_press_point
            self._segment_press = None
            self._segment_press_point = None
            if (start_pt is not None and (event.position() - start_pt).manhattanLength() <= 8
                    and callable(self.on_segment_click)):
                display, side, seg_idx = pressed
                self.on_segment_click(display, side, seg_idx,
                                      self.mapToGlobal(event.position().toPoint()))
            event.accept()
            return
        if getattr(self, "_easy_press", None) is not None:
            pressed, start_pt = self._easy_press, getattr(self, "_easy_press_point", None)
            self._easy_press = None
            self._easy_press_point = None
            if (start_pt is not None and (event.position() - start_pt).manhattanLength() <= 8
                    and callable(getattr(self, "on_easy_click", None))):
                display, kind, target_id, part = pressed
                self.on_easy_click(display, kind, target_id, part,
                                   self.mapToGlobal(event.position().toPoint()))
            event.accept()
            return
        profile_peer = self._profile_press
        self._profile_press = None
        if (self.profile_mode and profile_peer is not None and self._profile_press_point is not None
                and not self._split_on_release and not self._group_on_release
                and (event.position() - self._profile_press_point).manhattanLength() < 4):
            if self._drag is not None:
                self.tiles[self._drag] = dict(self._tile_start)
                self._geometry()
            self._drag = None
            self._drag_display = None
            self._display_offset_start = None
            self._dragged_display = False
            self._split_on_release = self._group_on_release = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if self.read_only or getattr(self, "on_screen_settings", None) is None:
                self.on_edit_machine(profile_peer)
            self.update()
            event.accept()
            return
        if self._third_press is not None:
            pressed = self._third_press
            self._third_press = None
            if self._third_at(event.position()) == pressed:
                self.on_third(*pressed)
            event.accept()
            return
        peer = self._drag
        if peer:
            resized = self._resizing
            snapped = self.snap_preview()
            display = self._drag_display
            moved_display = self._dragged_display
            split_on_release = self._split_on_release
            group_on_release = self._group_on_release
            self._drag = None
            self._resizing = False
            self._drag_display = None
            self._display_offset_start = None
            self._dragged_display = False
            self._split_on_release = False
            self._group_on_release = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if resized:
                if self.tiles.get(peer) != self._tile_start:
                    self._commit_tile(peer, resized=True)
                event.accept()
                return
            if display is not None and not moved_display and (split_on_release or group_on_release):
                tile = dict(self.tiles[peer])
                offsets = dict(tile.get("display_offsets", {}))
                if split_on_release:
                    offsets[display] = {"x": 0, "y": 0}
                else:
                    offsets.pop(display, None)
                updated = {**tile, "display_offsets": offsets}
                if not offsets:
                    updated.pop("display_offsets", None)
                self.tiles[peer] = updated
                self.on_drop({key: dict(value) for key, value in self.tiles.items()}, peer)
                self.update()
                event.accept()
                return
            if display is not None and not moved_display:
                self.update()
                event.accept()
                return
            if display is not None:
                active = {key: tile for key, tile in self.tiles.items() if key not in self.shelf_ids}
                self.tiles[peer] = ways.snap_display(
                    active, peer, display, radius=12 / max(self._scale, 0.001))
                self._commit_tile(peer)
                self.update()
                event.accept()
                return
            if display is None and not self.remote and event.position().y() > self.height() - 4:
                self.on_leave_out(peer, True)
                self.update()
                event.accept()
                return
            if snapped is not None and snapped != self.tiles[peer]:
                self.animate_tile(peer, snapped, done=lambda: self._commit_tile(peer))
            else:
                self._commit_tile(peer)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @theme.qt_override
    def mouseDoubleClickEvent(self, event):
        if (self.remote or self.read_only
                or self.clear_mode or self.reset_mode):
            event.accept()
            return
        peer = next((key for key in self.tiles if key not in self.shelf_ids
                     and self._tile_contains(key, event.position())), None)
        if peer == self._own_id():
            if self.on_hint:
                self.on_hint(tr('Rename this computer in Computers.'))
            event.accept()
            return
        if peer is not None and peer != self._own_id():
            if self.profile_mode and getattr(self, "on_screen_settings", None) is not None:
                self.on_edit_machine(peer)
            else:
                self.begin_rename(peer)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    @theme.qt_override
    def keyPressEvent(self, event):
        self._keyboard_focus = True
        if (self.clear_mode and not self.read_only and self.selected in self.tiles
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)):
            if self.on_clear_drawing:
                self.on_clear_drawing(self.selected)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self._segment_focus is not None:
            self.set_segment_focus(None)
            event.accept()
            return
        if (self.advanced_edges and self.easy_mode and not self.read_only
                and event.key() == Qt.Key.Key_E
                and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier))):
            items = self._segment_nav_items()
            if items:
                self.set_segment_focus(items[0])
                if items[0][0] == "segment":
                    self.announce(self._segment_accessibility_label(items[0][1:]))
                else:
                    self.announce(self._handle_accessibility_label(items[0][1:]))
            event.accept()
            return
        if self.advanced_edges and self.easy_mode and self._segment_focus is not None:
            key = event.key()
            mods = event.modifiers()
            focus_kind, f_disp, f_side, f_idx = self._segment_focus
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                if focus_kind == "segment" and callable(self.on_segment_click):
                    segs = self._segments_for(f_disp, f_side)
                    if 0 <= f_idx < len(segs):
                        self.on_segment_click(
                            f_disp, f_side, f_idx,
                            self._segment_midpoint_global(f_disp, f_side, segs[f_idx]["span"]),
                        )
                elif focus_kind == "handle":
                    self.announce(self._handle_accessibility_label((f_disp, f_side, f_idx)))
                event.accept()
                return
            if key in (Qt.Key.Key_S, Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                if focus_kind == "segment" and not self.read_only and callable(self.on_segment_split):
                    own_id = self._own_id()
                    segs = self._segments_for(f_disp, f_side)
                    if 0 <= f_idx < len(segs) and not self._locked(own_id, f_disp):
                        span = segs[f_idx]["span"]
                        mid = edge_segments.snap_position((span[0] + span[1]) / 2.0)
                        self.on_segment_split(f_disp, f_side, mid)
                event.accept()
                return
            if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                if not self.read_only and callable(self.on_segment_merge):
                    own_id = self._own_id()
                    segs = self._segments_for(f_disp, f_side)
                    if len(segs) > 1 and not self._locked(own_id, f_disp):
                        boundary = f_idx if focus_kind == "handle" else min(f_idx, len(segs) - 2)
                        self.on_segment_merge(f_disp, f_side, boundary)
                        self.set_segment_focus(("segment", f_disp, f_side, max(0, min(boundary, len(segs) - 2))))
                event.accept()
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
                if focus_kind == "handle":
                    step = edge_segments.FINE_STEP if (mods & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier)) else edge_segments.SNAP_STEP
                    delta = -step if key in (Qt.Key.Key_Up, Qt.Key.Key_Left) else step
                    own_id = self._own_id()
                    segs = self._segments_for(f_disp, f_side)
                    if (0 <= f_idx < len(segs) - 1 and not self.read_only
                            and not self._locked(own_id, f_disp) and callable(self.on_segment_resize)):
                        low_lim = segs[f_idx]["span"][0] + edge_segments.MIN_SEGMENT_SPAN
                        high_lim = segs[f_idx + 1]["span"][1] - edge_segments.MIN_SEGMENT_SPAN
                        new_pos = max(low_lim, min(high_lim, round(segs[f_idx]["span"][1] + delta, 4)))
                        self.on_segment_resize(f_disp, f_side, f_idx, new_pos)
                        self.announce(self._handle_accessibility_label((f_disp, f_side, f_idx)))
                    event.accept()
                    return
                items = self._segment_nav_items()
                if items:
                    idx = items.index(self._segment_focus) if self._segment_focus in items else 0
                    step = -1 if key in (Qt.Key.Key_Up, Qt.Key.Key_Left) else 1
                    nxt = items[(idx + step) % len(items)]
                    self.set_segment_focus(nxt)
                    self.announce(self._segment_accessibility_label(nxt[1:]) if nxt[0] == "segment"
                                  else self._handle_accessibility_label(nxt[1:]))
                event.accept()
                return
        if (self.profile_mode and self.selected in self.tiles
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)):
            self.on_edit_machine(self.selected)
            event.accept()
            return
        if self.read_only:
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_C and not event.modifiers():
            if not self._locked(self.selected, None):
                self.recentre()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_F2, Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.selected is not None:
            self.begin_rename(self.selected)
            event.accept()
            return
        if (event.key() == Qt.Key.Key_Space and self.cycle_mode == "ticked"
                and self.selected in self.tiles and self.selected != self._own_id()):
            self.set_cycle(self.selected, not self.cycle.get(self.selected, True))
            event.accept()
            return
        moves = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                 Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if event.key() in moves and event.modifiers() & Qt.KeyboardModifier.AltModifier:
            if self._can_resize(self.selected) and self._drag is None and not self._locked(self.selected, None):
                peer = self.selected
                motion.stop(self, f"tile:{peer}")
                tile = self.tiles[peer]
                long_side = max(tile["w"], tile["h"])
                dx, dy = moves[event.key()]
                resized = ways.resize_tile(tile, long_side + (dx+dy)*long_side/8)
                if resized != tile:
                    self.tiles[peer] = resized
                    self._commit_tile(peer, resized=True)
            event.accept()
            return
        if event.key() in moves and self.selected in self.shelf_ids:
            event.accept()
            return
        if (event.key() in moves and self.selected in self.tiles and self.selected != self._own_id()
                and self._locked(self.selected, None)):
            event.accept()
            return
        if event.key() in moves and self.selected in self.tiles and self.selected != self._own_id():
            dx, dy = moves[event.key()]
            own = self.tiles[self._own_id()]
            tile = self.tiles[self.selected]
            self.tiles[self.selected] = {**tile, "x": tile["x"] + round(own["w"]/3)*dx,
                                         "y": tile["y"] + round(own["h"]/3)*dy}
            accepted = self.on_drop({key: dict(value) for key, value in self.tiles.items()}, self.selected) is not False
            if accepted:
                self._announce_move(self.selected)
            self._geometry()
            self.update()
            event.accept()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def focusNextPrevChild(self, next):
        if self.advanced_edges and self.easy_mode and self._segment_focus is not None:
            items = self._segment_nav_items()
            if items and self._segment_focus in items:
                idx = items.index(self._segment_focus)
                target = idx + (1 if next else -1)
                if 0 <= target < len(items):
                    nxt = items[target]
                    self.set_segment_focus(nxt)
                    self.announce(self._segment_accessibility_label(nxt[1:]) if nxt[0] == "segment"
                                  else self._handle_accessibility_label(nxt[1:]))
                    self._keyboard_focus = True
                    return True
                self.set_segment_focus(None)
                return super().focusNextPrevChild(next)
        peers = [peer for peer in self.tiles if self.profile_mode or
                 (peer != self._own_id() and peer not in self.shelf_ids)]
        peers.sort(key=lambda peer: (self.tiles[peer]["y"] + self.tiles[peer]["h"] / 2,
                                     self.tiles[peer]["x"] + self.tiles[peer]["w"] / 2))
        rows = []
        for peer in peers:
            tile = self.tiles[peer]
            centre = tile["y"] + tile["h"] / 2
            if not rows or centre - rows[-1][0][0] > min(tile["h"], rows[-1][0][1]) / 2:
                rows.append([])
            rows[-1].append((centre, tile["h"], peer))
        peers = [peer for row in rows for _centre, _height, peer in
                 sorted(row, key=lambda item: self.tiles[item[2]]["x"] + self.tiles[item[2]]["w"] / 2)]
        if not peers:
            return super().focusNextPrevChild(next)
        index = peers.index(self.selected) if self.selected in peers else (-1 if next else len(peers))
        target = index + (1 if next else -1)
        if 0 <= target < len(peers):
            self.selected = peers[target]
            if not self.profile_mode:
                self.on_select(self.selected)
            self.announce(self._selection_message(self.selected))
            self._keyboard_focus = True
            self.update()
            return True
        return super().focusNextPrevChild(next)

    def _announce_move(self, peer):
        own = self.tiles.get(self._own_id())
        contact = ways._rect_contact(own, self.tiles[peer]) if own else None
        tile = self.tiles[peer]
        if contact and contact[0] != "corner":
            side = contact[0]
        elif own:
            dx = tile["x"] + tile["w"] / 2 - own["x"] - own["w"] / 2
            dy = tile["y"] + tile["h"] / 2 - own["y"] - own["h"] / 2
            side = ("left" if dx < 0 else "right") if abs(dx) >= abs(dy) else ("top" if dy < 0 else "bottom")
        else:
            side = "corner"
        state = self.states.get(peer, {})
        position = tr('{side} of This computer').format(side=tr(DIRECTION_NAMES[side])) if side != "corner" else tr('at a corner of This computer')
        part = None
        if own:
            along, start, span = ((tile["y"] + tile["h"] / 2, own["y"], own["h"])
                                  if side in ("left", "right") else
                                  (tile["x"] + tile["w"] / 2, own["x"], own["w"]))
            part = ways.ATLAS_PARTS[min(2, max(0, int((along-start) / (span/3))))]
        parts = state.get("lit") or state.get("thirds", [])
        chosen_part = parts[0] if parts else part
        part_name = pages_win.part_names(side).get(chosen_part, chosen_part) if chosen_part else ""
        detail = tr(", {part} third").format(part=tr(ways.PART_NAMES_LOWER[part_name.lower()])) if part_name else ""
        result = state.get("announcement")
        if not result:
            result = (tr("Blocked") if state.get("blocked") else tr("Crosses.") if state.get("crosses", True)
                      else outcome_for_tile(state.get("state"), False))
        # Translators: {name} is a machine name; {position} is relative to this PC; {detail} optionally names the third crossed.
        message = tr("{name}, {position}{detail}. {result}").format(
            name=self.labels.get(peer, tr(OTHER)), position=position, detail=detail, result=result)
        self.announce(message)

    def _locked(self, machine, display):
        """A locked screen neither moves nor takes zone edits here; say why instead."""
        if machine is None or not callable(self.locked_at) or not self.locked_at(machine, display):
            return False
        shown = any(button.isVisibleTo(self) and key[0] == machine and display in (None, key[1])
                    and self._is_screen_locked(*key) for key, button in self.padlocks.items())
        self.announce(tr("This screen is locked. Unlock it with its padlock on the Map.") if shown else
                      tr("This screen is locked. Right-click it to unlock it."))
        return True

    def _selection_message(self, peer):
        return tr("Selected computer: {name}").format(name=self.labels.get(peer, tr(OTHER)))

    def _set_description(self, message):
        description = [message] if message else []
        if not self.read_only and any(peer not in self.shelf_ids for peer in self.tiles):
            description.append(tr(RESIZE_HELP))
        edge_names = {"left": "Left edge", "right": "Right edge", "top": "Top edge", "bottom": "Bottom edge"}
        description.extend(f"{tr(edge_names[side])} ({edge_segments.format_span_percent(span)}): {tr('Blocked')}"
                           for _display, side, span in self._kept_edges())
        self.setAccessibleDescription(trc("list", "; ").join(description))

    def announce(self, message):
        self._set_description(message)
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, message))
        if self.on_announce:
            self.on_announce(message)

    @theme.qt_override
    def focusInEvent(self, event):
        self._keyboard_focus = event.reason() != Qt.FocusReason.MouseFocusReason
        self.update()
        super().focusInEvent(event)

    def begin_rename(self, peer):
        if self.remote or self.read_only or peer not in self.tiles or peer in self.shelf_ids or peer == self._own_id():
            return
        rect = self.tile_rect(peer).toRect()
        self.selected = peer
        self._rename_peer = peer
        self.rename_edit.setGeometry(rect.adjusted(8, rect.height()//3, -8, -rect.height()//3))
        self.rename_edit.setText(self.rename_values.get(peer, ""))
        self.rename_edit.setVisible(True)
        if self.on_rename_state:
            self.on_rename_state(True)
        self.rename_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.rename_edit.selectAll()

    def _save_rename(self):
        peer, value = self._rename_peer, self.rename_edit.text().strip()[:64]
        self._rename_peer = None
        self.rename_edit.setVisible(False)
        if self.on_rename_state:
            self.on_rename_state(False)
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        if peer and not self.remote and not self.read_only:
            self.on_rename(peer, value)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if (watched is self.recentre_button and event.type() == event.Type.KeyPress
                and event.key() == Qt.Key.Key_C and not event.modifiers()):
            self.recentre()
            return True
        if watched is self.rename_edit and event.type() == event.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.rename_edit.setVisible(False)
            self._rename_peer = None
            if self.on_rename_state:
                self.on_rename_state(False)
            self.setFocus(Qt.FocusReason.OtherFocusReason)
            return True
        if watched is self.rename_edit and event.type() == event.Type.FocusOut and self._rename_peer:
            self._save_rename()
        return super().eventFilter(watched, event)



class PushStrip(QSlider):
    """The Crossing page's one Resistance slider, with its live pressure drawn on the same scale."""

    HEIGHT = 44
    INSET = 18.0
    TRACK_TOP = 11.0
    TRACK_HEIGHT = 5.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(0, MAX_RESISTANCE)
        self.setSingleStep(10)
        self.setPageStep(50)
        self.setAccessibleName(tr("Resistance"))
        self.setMinimumHeight(self.HEIGHT)
        self.setMaximumHeight(self.HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._other = tr(OTHER)
        self._active_edge = "right"
        self._pressure = 0.0
        self._crossing = False
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(120)
        self._flash_timer.timeout.connect(self._clear_crossing_flash)
        self._update_accessibility_description()
        self.valueChanged.connect(self._update_value_description)

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        return QSize(160, self.HEIGHT)

    def set_other_name(self, name: str) -> None:
        name = name or tr(OTHER)
        if name != self._other:
            self._other = name
            self.update()

    def peer_label_text(self) -> str:
        metrics = QFontMetrics(theme.font(tokens.TYPE["eyebrow"], 600))
        return metrics.elidedText(i18n.upper(self._other), Qt.TextElideMode.ElideRight,
                                  max(1, round(self.width() / 2 - 16)))

    def set_edge(self, edge: str) -> None:
        if edge:
            self._active_edge = edge
            self._update_accessibility_description()

    def set_value(self, value: int) -> None:
        self.setValue(int(value))

    def set_pressure(self, pressure: float, edge: str | None = None, crossed: bool = False) -> None:
        self._flash_timer.stop()
        self._crossing = bool(crossed)
        if edge:
            self._active_edge = edge
        self._pressure = min(float(MAX_RESISTANCE), max(0.0, float(pressure)))
        if self._crossing:
            self._flash_timer.start()
        self._update_accessibility_description()
        self.update()

    def _clear_crossing_flash(self) -> None:
        self._crossing = False
        self._pressure = 0.0
        self._update_accessibility_description()
        self.update()

    def _update_value_description(self, _value: int) -> None:
        self._update_accessibility_description()
        self.update()

    def _update_accessibility_description(self) -> None:
        pressure = int(round(self._pressure))
        threshold = self.value()
        edge = tr(DIRECTION_NAMES[self._active_edge])
        description = (tr("Current pressure {pressure} of {threshold} pointer units at the {edge} edge.").format(
            pressure=pressure, threshold=threshold, edge=edge) if pressure > 0 else
            tr("No push. Current pressure is 0 of {threshold} pointer units.").format(threshold=threshold))
        self.setAccessibleDescription(description)

    @theme.qt_override
    def keyPressEvent(self, event) -> None:
        steps = {Qt.Key.Key_Left: -1, Qt.Key.Key_Down: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: 1}
        direction = steps.get(event.key())
        if direction is not None and event.modifiers() & Qt.KeyboardModifier.AltModifier:
            self.setValue(self.value() + direction)
            event.accept()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self._move_to(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    @theme.qt_override
    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown():
            self._move_to(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    @theme.qt_override
    def mouseReleaseEvent(self, event) -> None:
        if self.isSliderDown() and event.button() == Qt.MouseButton.LeftButton:
            self._move_to(event.position().x())
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _move_to(self, x: float) -> None:
        fraction = (float(x) - self.INSET) / max(1.0, self.width() - 2 * self.INSET)
        self.setValue(slider_value(fraction))

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        left = resistance_x(self.width(), 0)
        right = resistance_x(self.width(), MAX_RESISTANCE)
        span = right - left
        track = QRectF(left, self.TRACK_TOP, span, self.TRACK_HEIGHT)
        painter.setPen(QPen(_colour("ink_3"), 1.0))
        painter.setBrush(_colour("well"))
        painter.drawRoundedRect(track, 3, 3)

        head = resistance_x(self.width(), slider_fraction(self._pressure), maximum=1)
        if self._pressure > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_colour("signal"))
            painter.drawRoundedRect(QRectF(left, self.TRACK_TOP + 0.5, max(0.0, head - left),
                                           self.TRACK_HEIGHT - 1), 2.5, 2.5)

        thumb_x = resistance_x(self.width(), slider_fraction(self.value()), maximum=1)
        if self.hasFocus():
            painter.setPen(QPen(_colour("signal"), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-7, -5, 7, 5), 6, 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_colour("resistance_flash" if self._crossing else "ink"))
        painter.drawEllipse(QPointF(thumb_x, track.center().y()), 5.5, 5.5)

        labels = QRectF(left, 23, span, min(self.HEIGHT - 23, theme.grow_with_text(17)))
        painter.setFont(theme.fitted_font(tokens.TYPE["note"], height=labels.height()))
        painter.setPen(_colour("ink_2"))
        for word, alignment in ((trc("push distance", "Light"), Qt.AlignmentFlag.AlignLeft),
                                (trc("push distance", "Normal"), Qt.AlignmentFlag.AlignHCenter),
                                (trc("push distance", "Firm"), Qt.AlignmentFlag.AlignRight)):
            painter.drawText(labels, alignment | Qt.AlignmentFlag.AlignVCenter, word)
        painter.end()
