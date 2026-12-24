"""Paint and inspect the active shared desk's display zones."""

from __future__ import annotations

import uuid
import sys
from itertools import groupby
from math import ceil

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent, QColor, QFontMetrics, QPainter, QPainterPath, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import QBoxLayout, QComboBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QPushButton, QSpinBox, QStyle, QStyleOptionComboBox, QToolButton, QVBoxLayout, QWidget

import pages_win
import theme
import widgets
import platform_parts
import shell_windows
from core.i18n import N_, tr
import action_gate
from core import desk_zones, drawn, feature_flags, local_actions, return_edge, shell_targets
from core.row_descriptions import STATE_PILL_SIZE


_JOB_TONES = {"cross": "signal", "wrap": "amber", "next": "ink_2",
              "previous": "ink_2", "desktop": "ink_2", "hold": "ink_2"}
def _job_value(kind, target=None, number=None, shell=None):
    if kind == "hold":
        return None
    if kind == "cross":
        return {"kind": kind, "target": target}
    if kind == "desktop":
        return {"kind": kind, "number": number}
    if kind == "shell":
        return {"kind": kind, "shell": shell}
    return {"kind": kind}


def _job_key(job):
    if job is None:
        return None
    if job.get("kind") == "cross":
        return ("cross", job.get("target"))
    if job.get("kind") == "desktop":
        return ("desktop", job.get("number"))
    if job.get("kind") == "shell":
        return ("shell", shell_targets.option(job["shell"]))
    return (job.get("kind"),)


def _zone_tone(job):
    job = action_gate.shown_job(job)
    return _JOB_TONES.get((job or {}).get("kind", "hold"), "fault")


def _edge_label(side):
    return {"left": tr("Left edge"), "right": tr("Right edge"),
            "top": tr("Top edge"), "bottom": tr("Bottom edge")}[side]


def _zone_summary(zone):
    if zone.get("shape") == "corner":
        return _corner_label(zone["corner"])
    pieces = []
    for part in zone.get("path", []):
        low, high = part["span"]
        pieces.append(tr("{side} {start}–{end}%").format(
            side=_edge_label(part["side"]), start=round(low * 100), end=round(high * 100)))
    return tr(" · ").join(pieces)


def _corner_label(corner):
    return tr({"top_left": N_("Top-left corner"), "top_right": N_("Top-right corner"),
               "bottom_left": N_("Bottom-left corner"), "bottom_right": N_("Bottom-right corner")}[corner])


def _job_label(job, labels):
    if job is not None and action_gate.hidden_kind(job.get("kind")):
        return tr("Keep pointer here")
    if job is None:
        return tr("Off")
    kind = job["kind"]
    if kind == "blocked":
        return tr("Cannot cross")
    if kind == "cross":
        return tr("Cross to {computer}").format(computer=labels.get(job["target"], job["target"]))
    if kind == "wrap":
        return tr("Wrap round")
    if kind == "next":
        return tr("Next desktop")
    if kind == "previous":
        return tr("Previous desktop")
    if kind == "desktop":
        return tr("Desktop {number}").format(number=job["number"])
    if kind == "shell":
        return tr("Existing terminal window")
    return tr("Hold")


def _shell_platform():
    return "wayland" if platform_parts.WAYLAND else "windows" if sys.platform == "win32" else sys.platform


class _JobChoice(QComboBox):
    aboutToShow = Signal()

    @theme.qt_override
    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.rect = QRect(0, 0, 100, 100)
        field = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, self)
        metrics = self.fontMetrics()
        text_width = max((metrics.horizontalAdvance(self.itemText(index))
                          for index in range(self.count())), default=0)
        hint.setWidth(max(hint.width(), text_width + 100 - field.width() + 2))
        return hint

    @theme.qt_override
    def showPopup(self):
        self.aboutToShow.emit()
        super().showPopup()


# Inset past the edge and corner hit bands, so a padlock never takes an edge stroke.
PADLOCK_SIZE = 22
PADLOCK_INSET = 14
SCREEN_LABEL_INSET = 12


def padlock_words(machine, screen, locked):
    """The padlock's accessible name and tooltip for one screen tile."""
    if locked:
        return (tr("Unlock {screen} on {machine}").format(screen=screen, machine=machine),
                tr("{screen} on {machine} is locked: its zones and position cannot change. Click to unlock.").format(
                    screen=screen, machine=machine))
    return (tr("Lock {screen} on {machine}").format(screen=screen, machine=machine),
            tr("Lock {screen} on {machine} so its zones and position cannot change.").format(
                screen=screen, machine=machine))


class Padlock(QToolButton):
    """One screen tile's padlock: a closed lock when locked, an open one when not."""

    def __init__(self, parent=None, size=PADLOCK_SIZE):
        super().__init__(parent)
        self.locked = False
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoRaise(True)

    def set_locked(self, locked):
        if self.locked != bool(locked):
            self.locked = bool(locked)
            self.update()

    @theme.qt_override
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus():
            painter.setPen(QPen(QColor(theme.colour("signal")), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)
        if self.underMouse() or self.hasFocus():
            painter.setPen(Qt.PenStyle.NoPen)
            hover = QColor(theme.colour("ink"))
            hover.setAlphaF(.08)
            painter.setBrush(hover)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)
        tone = QColor(theme.colour("ink" if self.locked else "ink_3"))
        if not self.isEnabled():
            tone.setAlphaF(.4)
        painter.setPen(QPen(tone, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        scale = self.width() / PADLOCK_SIZE
        painter.translate((self.width() - 14 * scale) / 2, (self.height() - 16 * scale) / 2)
        painter.scale(scale, scale)
        shackle = QPainterPath()
        if self.locked:
            shackle.moveTo(3.5, 7)
            shackle.lineTo(3.5, 4.5)
            shackle.arcTo(QRectF(3.5, 0.8, 7, 7), 180, -180)
            shackle.lineTo(10.5, 7)
        else:
            shackle.moveTo(3.5, 7)
            shackle.lineTo(3.5, 4.5)
            shackle.arcTo(QRectF(3.5, 0.8, 7, 7), 180, -180)
            shackle.lineTo(10.5, 3)
        painter.drawPath(shackle)
        painter.setBrush(tone if self.locked else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(1, 7, 12, 8), 2, 2)
        painter.end()


class ZoneCanvas(QWidget):
    padlockToggled = Signal(str, str)
    pathFinished = Signal(list)
    edgeSelected = Signal(object)
    displaySelected = Signal(str, str)
    clearRequested = Signal()
    clearDrawingRequested = Signal(str)
    applyRequested = Signal()
    removeRequested = Signal()
    featureEdited = Signal(str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(216)
        self.setAccessibleName(tr("Screen edge, corners and notch"))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        widgets.canvas_accessibility(self)
        self.zones = []
        self.notch_span = None
        self.width_px = 1920
        self.height_px = 1080
        self.painting = False
        self.erasing = False
        self.tool = "select"
        self.on_tool_reset = None
        self.selected_zone = None
        self.selected_part = None
        self.selected_feature = None
        self.runtime_paths = []
        self.runtime_routes = []
        self.corners = set()
        self.notch_on = False
        self.notch_job = None
        self.display_label = ""
        self._gesture = None
        self.atlas = {}
        self._map_frames = []
        self._map_captions = {}
        self.document = desk_zones.empty()
        self.local = self.computer = self.display = ""
        self.labels = {}
        self.read_only = False
        # The selected screen's padlock; each tile reads its own through screen_locked().
        self.locked = False
        self.padlocks = {}
        self._lock_reader = lambda computer, display: False
        self._keyboard_target = None
        self._describe_selection()

    def set_display(self, width, height, zones, notch_span=None):
        self.width_px = max(1, int(width or 1920))
        self.height_px = max(1, int(height or 1080))
        self.zones = list(zones or ())
        self.notch_span = notch_span
        if self.selected_zone not in {zone["id"] for zone in self.zones}:
            self.selected_zone = None
        self._describe_selection()
        self.update()

    def set_tool(self, tool):
        if self.tool == tool:
            return
        self.tool = tool
        self.painting, self.erasing = tool in ("paint", "draw"), tool == "erase"
        self._gesture = None
        self.setCursor(Qt.CursorShape.ArrowCursor if tool == "select" else Qt.CursorShape.CrossCursor)
        self._describe_selection()
        self.update()

    def _keyboard_targets(self):
        targets = [("part", side, third) for side in ("top", "right", "bottom", "left")
                   for third in range(3)]
        targets.extend(("feature", corner) for corner in desk_zones.CORNERS)
        if self.notch_span:
            targets.append(("feature", "notch"))
        targets.extend(("zone", zone["id"]) for zone in self.zones)
        return targets

    def _describe_selection(self, *, announce=False):
        zone = next((zone for zone in self.zones if zone["id"] == self.selected_zone), None)
        if zone:
            selected = _zone_summary(zone)
        elif self.selected_feature:
            selected = tr("Notch") if self.selected_feature == "notch" else _corner_label(self.selected_feature)
        elif self.selected_part:
            selected = tr("{edge}, {start} to {end} percent").format(
                edge=_edge_label(self.selected_part["side"]),
                start=f"{self.selected_part['span'][0] * 100:.6g}",
                end=f"{self.selected_part['span'][1] * 100:.6g}")
        else:
            selected = tr("No selection")
        description = tr("{display}. {selection}. Arrows choose an edge third, corner or saved zone. "
                         "Page Up and Page Down choose a display. Tab reaches the action controls. "
                         "For a precise edge range, Tab to Zone start and Zone end, then Apply range.").format(
                             display=self.display_label, selection=selected)
        if self.read_only:
            description += " " + tr("Read-only.")
        elif self.tool == "redraw":
            description += " " + tr("Redraw: drag from a zone to draw its new shape; it keeps its job.")
        elif self.tool == "clear-drawing":
            description += " " + tr("Clear: click a computer to remove its drawn crossing path.")
        else:
            description += " " + tr("Enter applies the selected action. In Erase mode, Enter removes the selection. "
                                     "In Reset mode, Enter resets this display to automatic crossings.")
        self.setAccessibleDescription(description)
        if announce:
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, description))

    def _select_keyboard_target(self, target):
        self._keyboard_target = target
        self.selected_zone = self.selected_part = self.selected_feature = None
        if target[0] == "part":
            self.selected_part = {"side": target[1], "span": [target[2] / 3, (target[2] + 1) / 3]}
        elif target[0] == "feature":
            zone = next((zone for zone in self.zones if zone.get("corner") == target[1]), None)
            if zone:
                self.selected_zone = zone["id"]
            else:
                self.selected_feature = target[1]
        else:
            self.selected_zone = target[1]
        self.edgeSelected.emit(self.selected_zone)
        self._describe_selection(announce=True)
        self.update()

    @theme.qt_override
    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            displays = [(computer, display) for computer, display, *_rest in self.map_frames()]
            current = (self.computer, self.display)
            if displays:
                index = displays.index(current) if current in displays else 0
                self.displaySelected.emit(*displays[(index + (1 if key == Qt.Key.Key_PageDown else -1)) % len(displays)])
                self._keyboard_target = None
                self._describe_selection(announce=True)
            event.accept()
            return
        targets = self._keyboard_targets()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down,
                   Qt.Key.Key_Home, Qt.Key.Key_End):
            if key in (Qt.Key.Key_Home, Qt.Key.Key_End):
                index = 0 if key == Qt.Key.Key_Home else len(targets) - 1
            elif self._keyboard_target not in targets:
                index = 0
            else:
                delta = -1 if key in (Qt.Key.Key_Left, Qt.Key.Key_Up) else 1
                index = (targets.index(self._keyboard_target) + delta) % len(targets)
            self._select_keyboard_target(targets[index])
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not self.read_only and not self.locked and self.tool != "redraw":
                if self.tool == "clear":
                    self.clearRequested.emit()
                elif self.tool == "clear-drawing":
                    self.clearDrawingRequested.emit(self.computer)
                elif self.selected_zone or self.selected_part or self.selected_feature:
                    (self.removeRequested if self.erasing else self.applyRequested).emit()
                self._describe_selection(announce=True)
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.clear_selection()
            self._keyboard_target = None
            self.set_tool("select")
            if self.on_tool_reset:
                self.on_tool_reset()
            self._describe_selection(announce=True)
            event.accept()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._describe_selection()
        self.update()

    @theme.qt_override
    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()

    def map_frames(self):
        return self._map_frames

    def _build_map_frames(self):
        from core.editor_displays import layout
        screen_labels = {}
        screen_caption = tr('Screen {number}')
        for computer, tile in self.atlas.items():
            displays = tile.get("displays") or {"0": {}}
            numbers = tile.get("display_numbers") or {key: index + 1 for index, key in enumerate(
                sorted(displays, key=lambda key: (displays[key].get("y", 0), displays[key].get("x", 0), key)))}
            for display in displays:
                key = str(display)
                screen_labels[computer, key] = screen_caption.format(number=numbers.get(key, 1))
        metrics = QFontMetrics(theme.font(theme.TYPE['note'], 600), self)
        minimum = 2 * SCREEN_LABEL_INSET + max((
            max(metrics.horizontalAdvance(text), metrics.boundingRect(text).width())
            for text in screen_labels.values()), default=0)
        return [
            (computer, display, f"{self.labels.get(computer, computer)}\n{screen_labels[computer, display]}",
             QRectF(*rect))
            for computer, display, rect in layout(self.atlas, self.local, self.width(),
                                                   compact=True, minimum_caption_width=minimum)
        ]

    def screen_locked(self, computer, display):
        return bool(self._lock_reader(computer, display))

    @staticmethod
    def _padlock_origin(rect):
        # Leave the edge hit targets clear when the screen has no room for an inset lock.
        minimum = 2 * PADLOCK_INSET + PADLOCK_SIZE
        if min(rect.width(), rect.height()) < minimum:
            return QPoint(round(rect.center().x() - PADLOCK_SIZE / 2),
                          ceil(rect.bottom() + PADLOCK_INSET))
        return QPoint(round(rect.right() - PADLOCK_INSET - PADLOCK_SIZE),
                      round(rect.top() + PADLOCK_INSET))

    def place_padlocks(self):
        """One padlock button in the top-right corner of every screen tile."""
        seen = set()
        for computer, display, label, rect in self.map_frames():
            key = (computer, display)
            seen.add(key)
            button = self.padlocks.get(key)
            if button is None:
                button = self.padlocks[key] = Padlock(self)
                button.clicked.connect(lambda _checked=False, key=key: self._padlock_clicked(*key))
            locked = self.screen_locked(computer, display)
            machine, screen = label.rsplit('\n', 1)
            name, tip = padlock_words(machine, screen, locked)
            button.set_locked(locked)
            button.setAccessibleName(name)
            button.setToolTip(tip)
            button.setEnabled(not self.read_only)
            button.move(self._padlock_origin(rect))
            button.show()
            button.raise_()
        for key in [key for key in self.padlocks if key not in seen]:
            self.padlocks.pop(key).deleteLater()

    def _padlock_clicked(self, computer, display):
        if self.read_only:
            return
        self._gesture = None
        self.padlockToggled.emit(computer, display)

    def set_atlas(self, context, document):
        self._lock_reader = context.get("screen_locked") or (lambda computer, display: False)
        self.atlas = context.get("atlas", {})
        self.local = context.get("settings", {}).get("machine_id", "")
        self.computer, self.display = context.get("computer", ""), context.get("display", "")
        self.labels, self.document = context.get("labels", {}), document
        self.read_only = bool(context.get("read_only"))
        self.locked = self.screen_locked(self.computer, self.display)
        self._describe_selection()
        self._fit_map()

    def _fit_map(self):
        self._map_frames = []
        self._map_captions = {}
        offset = 0
        height = 0
        machine_font = theme.font(theme.TYPE['small'], 600)
        screen_font = theme.font(theme.TYPE['note'], 600)
        status_font = theme.font(theme.TYPE['small'])
        screen_metrics = QFontMetrics(screen_font, self)
        option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)

        def caption(text, font, x, y, width):
            layout = QTextLayout(text, font, self)
            layout.setTextOption(option)
            layout.beginLayout()
            height = 0
            line = layout.createLine()
            while line.isValid():
                line.setLineWidth(width)
                line.setPosition(QPointF(0, height))
                height += line.height()
                line = layout.createLine()
            layout.endLayout()
            return layout, QPointF(x - width / 2, y), height

        for _, tiles in groupby(self._build_map_frames(), lambda tile: round(tile[3].center().y(), 4)):
            row = list(tiles)
            room = (row[1][3].center().x() - row[0][3].center().x() - 8
                    if len(row) > 1 else self.width() - 32)
            extra = 0
            for computer, display, label, rect in row:
                rect.translate(0, offset)
                machine, screen = label.rsplit('\n', 1)
                centre = rect.center()
                bottom = rect.bottom()
                lock = self._padlock_origin(rect)
                machine_y = max(bottom + 10, lock.y() + PADLOCK_SIZE + 4)
                machine_caption = caption(machine, machine_font, centre.x(), machine_y, room)
                next_line = machine_y + machine_caption[2] + 4
                screen_room = rect.width() - 2 * SCREEN_LABEL_INSET
                screen_height = screen_metrics.height()
                screen_width = max(screen_metrics.horizontalAdvance(screen),
                                   screen_metrics.boundingRect(screen).width())
                screen_bounds = QRectF(centre.x() - screen_width / 2, centre.y() - screen_height / 2,
                                       screen_width, screen_height)
                lock_bounds = QRectF(lock.x(), lock.y(), PADLOCK_SIZE, PADLOCK_SIZE)
                clears_lock = not screen_bounds.intersects(lock_bounds.adjusted(-4, -4, 4, 4))
                if screen_width <= screen_room and screen_height <= rect.height() - 8 and clears_lock:
                    screen_caption = caption(screen, screen_font, centre.x(),
                                             centre.y() - screen_height / 2, screen_room)
                else:
                    screen_caption = caption(screen, screen_font, centre.x(), next_line, room)
                    next_line += screen_caption[2] + 4
                if self.atlas[computer].get('linked') is False:
                    status = tr('Offline')
                elif (computer, display) == (self.computer, self.display):
                    status = tr('Locked') if self.screen_locked(computer, display) else tr('Editing')
                else:
                    status = tr('Click to select')
                status_y = max(bottom + 30, next_line)
                status_caption = caption(status, status_font, centre.x(), status_y, room)
                extension = max(0, ceil(status_y + status_caption[2] - bottom) - 48)
                extra = max(extra, extension)
                height = max(height, ceil(bottom + 56 + extension))
                self._map_frames.append((computer, display, label, rect))
                self._map_captions[computer, display] = machine_caption, screen_caption, status_caption
            # Each row clears the tallest caption above it, including names wrapped within a word.
            offset += extra
        height = height or 216
        if self.height() != height:
            self.setFixedHeight(height)
        self.place_padlocks()
        self.update()

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_map()

    def _screen_rect(self):
        selected = next((rect for computer, display, _label, rect in self.map_frames()
                         if (computer, display) == (self.computer, self.display)), None)
        if selected is not None:
            return selected
        return QRectF(20, 34, max(40, self.width() - 40), 148)

    def _edge_point(self, point):
        rect = self._screen_rect()
        x, y = point.x(), point.y()
        if not rect.adjusted(-12, -12, 12, 12).contains(point):
            return None
        distances = ((abs(y - rect.top()), "top", (x - rect.left()) / rect.width()),
                     (abs(x - rect.right()), "right", (y - rect.top()) / rect.height()),
                     (abs(y - rect.bottom()), "bottom", (x - rect.left()) / rect.width()),
                     (abs(x - rect.left()), "left", (y - rect.top()) / rect.height()))
        distance, side, fraction = min(distances)
        return (side, min(1.0, max(0.0, fraction))) if distance <= 12 else None

    def selected_ids(self):
        selected = next((zone for zone in self.zones if zone["id"] == self.selected_zone), None)
        if selected is None:
            return set()
        found, paths = {selected["id"]}, list(selected["path"])
        changed = True
        while changed:
            changed = False
            for zone in self.zones:
                if zone["id"] in found or any(zone.get(key) != selected.get(key)
                                             for key in ("computer", "display", "job")):
                    continue
                if any(one["side"] == two["side"] and one["span"][0] <= two["span"][1] + 1e-9
                       and two["span"][0] <= one["span"][1] + 1e-9
                       for one in paths for two in zone["path"]):
                    found.add(zone["id"])
                    paths.extend(zone["path"])
                    changed = True
        return found

    def _zone_at(self, side, fraction):
        return next((zone for zone in reversed(self.zones)
                     if any(piece["side"] == side and piece["span"][0] <= fraction <= piece["span"][1]
                            for piece in zone["path"])), None)

    def clear_selection(self):
        self.selected_zone = self.selected_part = self.selected_feature = None
        self._gesture = None
        self._keyboard_target = None
        self.edgeSelected.emit(None)
        self._describe_selection()
        self.update()

    def _select_at(self, point, side, fraction):
        rect = self._screen_rect()
        self._keyboard_target = None
        self.selected_zone = self.selected_part = self.selected_feature = None
        if self.notch_span and abs(point.x() - rect.center().x()) <= 12 and abs(point.y() - rect.top()) <= 10:
            self.selected_feature = "notch"
        else:
            corner = next((name for name in desk_zones.CORNERS
                           if abs(point.x() - (rect.left() if name.endswith("left") else rect.right())) <= 9
                           and abs(point.y() - (rect.top() if name.startswith("top") else rect.bottom())) <= 9), None)
            zone = next((zone for zone in self.zones if zone.get("corner") == corner), None) if corner else None
            zone = zone or self._zone_at(side, fraction)
            if zone:
                self.selected_zone = zone["id"]
            elif corner:
                self.selected_feature = corner
            else:
                start = min(2, int(fraction * 3)) / 3
                self.selected_part = {"side": side, "span": [start, start + 1 / 3]}
        self.edgeSelected.emit(self.selected_zone)
        self._describe_selection(announce=True)
        self.update()

    def _feature_at(self, point):
        rect = self._screen_rect()
        if self.notch_span and abs(point.x() - rect.center().x()) <= 12 and abs(point.y() - rect.top()) <= 10:
            return "notch"
        return next((name for name in desk_zones.CORNERS
                     if abs(point.x() - (rect.left() if name.endswith("left") else rect.right())) <= 9
                     and abs(point.y() - (rect.top() if name.startswith("top") else rect.bottom())) <= 9), None)

    @theme.qt_override
    def mousePressEvent(self, event):
        if not self.isEnabled():
            return
        if event.button() == Qt.MouseButton.LeftButton:
            selected = next(((computer, display) for computer, display, _label, rect in self.map_frames()
                             if rect.adjusted(-10, -10, 10, 10).contains(event.position())), None)
            if self.tool == "clear-drawing":
                if selected is not None and not self.read_only and not self.screen_locked(*selected):
                    self.setFocus(Qt.FocusReason.MouseFocusReason)
                    self.clearDrawingRequested.emit(selected[0])
                event.accept()
                return
            if selected is not None:
                self.displaySelected.emit(*selected)
                self.locked = self.screen_locked(*selected)
            if self.read_only:
                return
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            # A locked screen keeps Select only: it can pick a zone but never paint, erase or reshape one.
            if self.locked and self.tool != "select":
                self.set_tool("select")
                if self.on_tool_reset:
                    self.on_tool_reset()
            if self.tool == "clear" and selected is not None:
                self.clearRequested.emit()
                event.accept()
                return
            first = self._edge_point(event.position())
            if first is not None:
                rect = self._screen_rect()
                stroke = drawn.Stroke(rect.width(), rect.height())
                stroke.begin(event.position().x() - rect.left(), event.position().y() - rect.top())
                zone = self._zone_at(*first) if self.tool == "redraw" else None
                self._gesture = dict(start=first, end=first[1], origin=event.position(),
                                     moved=False, stroke=stroke, redraw_zone=zone)
                event.accept()
                return
            self.clear_selection()
        super().mousePressEvent(event)

    @theme.qt_override
    def mouseMoveEvent(self, event):
        if self._gesture is not None:
            rect, point, gesture = self._screen_rect(), event.position(), self._gesture
            origin = gesture["origin"]
            # Locked: a drag stays a click, so Select can pick a zone but never reshape one.
            gesture["moved"] |= not self.locked and abs(point.x() - origin.x()) + abs(point.y() - origin.y()) >= 4
            gesture["stroke"].move(point.x() - rect.left(), point.y() - rect.top())
            gesture["end"] = max(0, min(1, (point.y() - rect.top()) / rect.height()
                if gesture["start"][0] in ("left", "right") else (point.x() - rect.left()) / rect.width()))
            event.accept()
            self.update()
            return
        super().mouseMoveEvent(event)

    @theme.qt_override
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._gesture is not None:
            self.mouseMoveEvent(event)
            gesture = self._gesture
            if self.tool == "redraw":
                if not gesture["moved"]:
                    self._gesture = None
                    event.accept()
                    return
                if gesture["redraw_zone"] is None:
                    self._gesture = None
                    self.update()
                    self.pathFinished.emit([])
                    event.accept()
                    return
                self._last_redraw_zone_id = gesture["redraw_zone"]["id"]
            if self.tool == "select" and not gesture["moved"]:
                self._gesture = None
                self._select_at(gesture["origin"], *gesture["start"])
                event.accept()
                return
            if not gesture["moved"]:
                feature = self._feature_at(gesture["origin"])
                if feature:
                    self._gesture = None
                    self.featureEdited.emit(feature, self.erasing)
                    event.accept()
                    return
            path = self._gesture_path()
            if not path and self.tool in ("paint", "draw", "erase"):
                zone = self._zone_at(*gesture["start"])
                start = min(2, int(gesture["start"][1] * 3)) / 3
                path = zone["path"] if zone and self.erasing else [{"side": gesture["start"][0], "span": [start, start + 1 / 3]}]
            self._gesture = None
            self.update()
            if path:
                self.pathFinished.emit(path)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _gesture_path(self):
        if self._gesture is None:
            return []
        gesture = self._gesture
        if self.tool in ("select", "draw", "redraw"):
            if self.tool == "select" and not gesture["moved"]:
                return []
            stroke = gesture["stroke"]
            return drawn.path(stroke.width, stroke.height, stroke.start, stroke.travel)
        low, high = sorted((gesture["start"][1], gesture["end"]))
        return [{"side": gesture["start"][0], "span": [low, high]}] if high - low > .002 else []

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if widgets.focus_ring_visible(self):
            painter.setPen(QPen(QColor(theme.colour("signal")), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.rect().adjusted(1, 1, -2, -2))
        frames = self.map_frames()
        if frames:
            for computer, display, label, rect in frames:
                selected = (computer, display) == (self.computer, self.display)
                offline = self.atlas[computer].get("linked") is False
                painter.setPen(QPen(QColor(theme.colour("signal" if selected else "edge")),
                                    1.5 if selected else 1))
                painter.setBrush(QColor(theme.colour("well")))
                painter.drawRoundedRect(rect, 6, 6)
                painter.setPen(Qt.PenStyle.NoPen)
                panel = QColor(theme.colour("panel"))
                if offline:
                    panel.setAlphaF(.45)
                painter.setBrush(panel)
                painter.drawRoundedRect(rect.adjusted(4, 4, -4, -4), 3, 3)
                for zone in self.document["zones"]:
                    if zone["computer"] == computer and zone["display"] in (None, display):
                        painter.setPen(QPen(QColor(theme.colour(_zone_tone(zone["job"]))), 5))
                        for piece in zone["path"]:
                            self._draw_piece(painter, rect, piece["side"], piece["span"])
                if selected:
                    self._paint_selected(painter, rect, compact=True)
                else:
                    for corner in desk_zones.CORNERS:
                        zone = next((zone for zone in self.document["zones"]
                                     if zone["computer"] == computer and zone["display"] in (None, display)
                                     and zone.get("corner") == corner), None)
                        if zone:
                            self._paint_corner(painter, rect, corner, _zone_tone(zone["job"]))
                    metadata = (self.atlas[computer].get("displays") or {}).get(display, {})
                    if metadata.get("notch_span"):
                        notch = next((row["job"] for row in self.document["notches"]
                                      if row["computer"] == computer and row["display"] in (None, display)), None)
                        painter.setBrush(QColor(theme.colour("signal" if notch and notch.get("kind") == "cross" else "edge")))
                        painter.drawRoundedRect(QRectF(rect.center().x() - 8, rect.top() + 1, 16, 3), 1.5, 1.5)
                painter.setPen(QColor(theme.colour("ink_3" if offline else "ink_2")))
                for caption, position, _height in self._map_captions[computer, display]:
                    caption.draw(painter, position)
            painter.end()
            return
        rect = self._screen_rect()
        painter.setPen(QPen(QColor(theme.colour("ink_3")), 1.5))
        painter.setBrush(QColor(theme.colour("well")))
        painter.drawRoundedRect(rect, 6, 6)
        self._paint_selected(painter, rect)
        painter.end()

    def _paint_selected(self, painter, rect, compact=False):
        painter.setPen(QPen(QColor(theme.colour("signal")), 4))
        for piece in self.runtime_paths:
            self._draw_piece(painter, rect, piece["side"], piece["span"])
        if self.selected_part and self.selected_zone is None:
            painter.setPen(QPen(QColor(theme.colour("ink")), 7))
            self._draw_piece(painter, rect, self.selected_part["side"], self.selected_part["span"])
        selected = self.selected_ids()
        for zone in self.zones:
            if zone["id"] in selected:
                painter.setPen(QPen(QColor(theme.colour("ink")), 10))
                for piece in zone["path"]:
                    self._draw_piece(painter, rect, piece["side"], piece["span"])
        for zone in self.zones:
            colour = QColor(theme.colour(_zone_tone(zone.get("job"))))
            pen = QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            for piece in zone.get("path", []):
                self._draw_piece(painter, rect, piece["side"], piece["span"])
        for corner in desk_zones.CORNERS:
            zone = next((zone for zone in self.zones if zone.get("corner") == corner), None)
            tone = _zone_tone(zone["job"]) if zone else "signal" if corner in self.corners else "edge"
            self._paint_corner(painter, rect, corner, tone)
        if self.notch_span:
            painter.setPen(Qt.PenStyle.NoPen)
            tone = "ink_2" if self.notch_job == {"kind": "blocked"} else "signal" if self.notch_on else "edge"
            painter.setBrush(QColor(theme.colour(tone)))
            painter.drawRoundedRect(QRectF(rect.center().x() - 8, rect.top() + 1, 16, 3), 1.5, 1.5)
        if self._gesture:
            painter.setPen(QPen(QColor(theme.colour("ink_2" if self.erasing else "signal")), 6,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for piece in self._gesture_path():
                self._draw_piece(painter, rect, piece["side"], piece["span"])
        painter.setPen(QColor(theme.colour("ink_3")))
        painter.setFont(theme.font(theme.TYPE["small"]))
        if not compact:
            painter.setFont(theme.fitted_font(theme.TYPE["small"], height=18))
            painter.drawText(QRectF(rect.left(), 8, rect.width(), 18), Qt.AlignmentFlag.AlignCenter, tr("Top"))
            painter.drawText(QRectF(rect.left(), rect.bottom() + 8, rect.width(), 18), Qt.AlignmentFlag.AlignCenter, tr("Bottom"))
            painter.drawText(rect.adjusted(12, 0, -12, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, tr("Left"))
            painter.drawText(rect.adjusted(12, 0, -12, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, tr("Right"))
        empty = not (self.zones or self.runtime_paths or self.corners or self.notch_on)
        if not compact:
            painter.setPen(QColor(theme.colour("ink_2")))
            painter.setFont(theme.font(theme.TYPE["note"], 600))
            text_rect = QRectF(rect.left() + 76,
                               rect.center().y() - (32 if empty else 12),
                               max(40, rect.width() - 152), 36)
            label = painter.fontMetrics().elidedText(self.display_label, Qt.TextElideMode.ElideMiddle,
                                                     round(text_rect.width()))
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, label)
            if empty:
                painter.setFont(theme.font(theme.TYPE["small"]))
                painter.drawText(text_rect.translated(0, 36), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                                 tr('No zones on this screen'))

    @staticmethod
    def _paint_corner(painter, rect, corner, tone):
        x = rect.left() if corner.endswith("left") else rect.right()
        y = rect.top() if corner.startswith("top") else rect.bottom()
        dx = 1 if corner.endswith("left") else -1
        dy = 1 if corner.startswith("top") else -1
        pen = QPen(QColor(theme.colour(tone)), 2, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath(QPointF(x, y + dy * 7))
        path.lineTo(x, y)
        path.lineTo(x + dx * 7, y)
        painter.drawPath(path)

    @staticmethod
    def _draw_piece(painter, rect, side, span):
        low, high = span
        if side == "top":
            a, b = QPointF(rect.left() + low * rect.width(), rect.top()), QPointF(rect.left() + high * rect.width(), rect.top())
        elif side == "right":
            a, b = QPointF(rect.right(), rect.top() + low * rect.height()), QPointF(rect.right(), rect.top() + high * rect.height())
        elif side == "bottom":
            a, b = QPointF(rect.left() + low * rect.width(), rect.bottom()), QPointF(rect.left() + high * rect.width(), rect.bottom())
        else:
            a, b = QPointF(rect.left(), rect.top() + low * rect.height()), QPointF(rect.left(), rect.top() + high * rect.height())
        painter.drawLine(a, b)

class PaintedZoneEditor(QWidget):
    refreshed = Signal()

    def __init__(self, parent, context, save_document):
        super().__init__(parent)
        self.context = context
        self.save_document = save_document
        self._mode = "select"
        self._settings = None
        self._machine = ""
        self._display = ""
        self._targets = []
        self._labels = {}
        self._shell_targets = {}
        self._shell_windows = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        self.heading = widgets.label(tr("Choose an action, then drag along an edge."), "body", wrap=True)
        outer.addWidget(self.heading)

        selection = self.selection_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        selection.setSpacing(8)
        self.selection_label = widgets.label(tr("Action for new zones"), "note", wrap=True)
        selection.addWidget(self.selection_label)
        self.display = QComboBox()
        self.display.setAccessibleName(tr('Screen to paint'))
        # Before a screen is known the closed popup was a blank box.
        self.display.setPlaceholderText(tr("No screen available"))
        # The row no longer stacks, so a long screen name must not set the card's least width.
        self.display.setMinimumContentsLength(12)
        self.display.currentIndexChanged.connect(self.refresh)
        # The same shape as the action row under it: caption, then the choice, from the leading edge.
        screen_row = QHBoxLayout()
        screen_row.setSpacing(8)
        screen_caption = widgets.label(tr('Screen'), "note")
        screen_caption.setBuddy(self.display)
        self.display.setProperty("setting_caption", screen_caption.text())
        screen_row.addWidget(screen_caption)
        screen_row.addWidget(self.display)
        screen_row.addStretch(1)
        outer.addLayout(screen_row)
        self.job = _JobChoice()
        self.job.setMaxVisibleItems(8)
        self.job.setStyleSheet("QComboBox { combobox-popup: 0; }")
        self.job.aboutToShow.connect(self._refresh_shell_choices)
        self.job.setAccessibleName(tr('New zone action'))
        self.job.currentIndexChanged.connect(self._job_changed)
        self.target = QComboBox()
        self.target.setAccessibleName(tr("Computer to cross to"))
        self.target.currentIndexChanged.connect(self._action_changed)
        self.number = QSpinBox()
        self.number.setRange(1, 16)
        self.number.setAccessibleName(tr("Desktop number"))
        self.number.valueChanged.connect(self._action_changed)
        for combo in (self.job, self.target):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
            # Full screen the choice stops at a row choice's width, or its longest item if wider.
            widgets.cap_choice_to_contents(combo, STATE_PILL_SIZE[0])
        # The choices fill first, up to their caps; only the room past them goes to the spacer.
        selection.addWidget(self.job, 100)
        selection.addWidget(self.target, 100)
        selection.addWidget(self.number)
        selection.addStretch(1)
        self.new_zone = QPushButton(tr("Start a new zone"))
        self.new_zone.setToolTip(tr("Clears the current selection. Choose an action and then drag along the screen edge."))
        self.new_zone.clicked.connect(lambda: self.canvas.clear_selection())
        self.new_zone.hide()
        self.remove_zone = QPushButton(tr("Remove zone"))
        self.remove_zone.clicked.connect(self._remove_selection)
        self.remove_zone.hide()
        outer.addLayout(selection)
        actions = QHBoxLayout()
        actions.addWidget(self.new_zone)
        actions.addWidget(self.remove_zone)
        actions.addStretch(1)
        outer.addLayout(actions)
        self.desktop_note = widgets.label(
            tr("Desktop zones use this computer's configured, checked desktop shortcut."),
            "note", wrap=True)
        self.desktop_note.hide()
        outer.addWidget(self.desktop_note)
        self.shell_note = widgets.label("", "note", wrap=True)
        self.shell_note.hide()
        outer.addWidget(self.shell_note)

        self.canvas = ZoneCanvas(self)
        self.canvas.on_tool_reset = lambda: self._set_mode("select")
        self.canvas.pathFinished.connect(self._path_finished)
        self.canvas.edgeSelected.connect(self._selection_changed)
        self.canvas.displaySelected.connect(self._select_display)
        self.canvas.clearRequested.connect(self.clear_display)
        self.canvas.clearDrawingRequested.connect(self._clear_drawing)
        self.canvas.applyRequested.connect(self._action_changed)
        self.canvas.removeRequested.connect(self._remove_selection)
        self.canvas.featureEdited.connect(self._feature_edited)
        outer.addWidget(self.canvas)
        self.key = widgets.label("", "note", wrap=True)
        outer.addWidget(self.key)
        self.precision_controls = QWidget()
        self.precision_layout = QVBoxLayout(self.precision_controls)
        self.precision_layout.setContentsMargins(0, 0, 0, 0)
        self.range_start = QDoubleSpinBox()
        self.range_end = QDoubleSpinBox()
        for control, caption in ((self.range_start, N_("Zone start (%)")),
                                 (self.range_end, N_("Zone end (%)"))):
            control.setRange(0, 100)
            control.setDecimals(6)
            control.setSingleStep(1)
            control.setSuffix(" %")
            control.setAccessibleName(tr(caption))
            control.setAccessibleDescription(tr("Position along the selected edge, from 0 to 100 percent."))
            self.precision_layout.addWidget(widgets.FormRow(widgets.label(tr(caption), "key"), control))
        self.apply_range = QPushButton(tr("Apply range"))
        self.apply_range.setAccessibleDescription(tr("Apply the selected action between the start and end positions."))
        self.apply_range.clicked.connect(self._apply_range)
        self.precision_layout.addWidget(self.apply_range)
        self.precision_controls.hide()
        outer.addWidget(self.precision_controls)

        self.notch_row = QWidget()
        notch_layout = QHBoxLayout(self.notch_row)
        notch_layout.setContentsMargins(0, 0, 0, 0)
        notch_layout.addWidget(widgets.label(tr("Notch action"), "key"))
        self.notch = QComboBox()
        self.notch.setAccessibleName(tr("Notch crossing state"))
        self.notch.currentIndexChanged.connect(self._notch_changed)
        notch_layout.addWidget(self.notch, 1)
        outer.addWidget(self.notch_row)
        self.notch_note = widgets.label(
            tr('The notch marker is separate from painted zones. Its physical position comes from the screen owner.'),
            "note", wrap=True)
        outer.addWidget(self.notch_note)
        self.notch_row.hide()
        self.notch_note.hide()

        self.error = widgets.label("", "note-amber", wrap=True)
        self.error.hide()
        outer.addWidget(self.error)
        self.zone_rows = QWidget(self)
        self.zone_rows.setProperty("vernier", "plain")
        self.zone_grid = QGridLayout(self.zone_rows)
        self.zone_grid.setContentsMargins(0, 0, 0, 0)
        self.zone_grid.setHorizontalSpacing(12)
        self.zone_grid.setVerticalSpacing(8)
        self.zone_grid.setColumnStretch(0, 2)
        self.zone_grid.setColumnStretch(1, 1)
        outer.insertWidget(outer.indexOf(self.key), self.zone_rows)
        self.zone_rows.hide()
        self._selection_context = None

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_actions()

    def _fit_actions(self):
        controls = [control for control in (self.selection_label, self.job, self.target, self.number)
                    if not control.isHidden()]
        required = sum(max(control.minimumSizeHint().width(), control.sizeHint().width())
                       for control in controls) + self.selection_layout.spacing() * max(0, len(controls) - 1)
        stacked = self.width() < required
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        if self.selection_layout.direction() != direction:
            self.selection_layout.setDirection(direction)
            self.selection_layout.setStretch(1, 0 if stacked else 100)
            self.selection_layout.setStretch(2, 0 if stacked else 100)
            self.selection_layout.setStretch(4, 0 if stacked else 1)
            self.updateGeometry()

    def _set_mode(self, mode):
        self._mode = mode
        self.canvas.set_tool(mode)
        self.heading.setText(tr("Redraw: drag from a zone to draw its new shape; it keeps its job.")
                             if mode == "redraw" else
                             tr("Connect this computer to edit its edges.") if self.canvas.read_only else
                             tr("Choose an action, then drag along an edge."))
        self._selection_changed()

    def _clear_drawing(self, computer):
        clear = self.context().get("clear_drawing_from_map")
        if clear is not None:
            clear(computer)

    def _select_display(self, computer, display):
        context = self.context()
        if computer != self._machine:
            select = context.get("select_computer")
            if select is None:
                return
            select(computer)
            self.refresh_context()
        if computer != self._machine:
            return
        index = next((i for i in range(self.display.count()) if self.display.itemData(i)[0] == display), -1)
        if index >= 0:
            self.display.setCurrentIndex(index)

    def clear_display(self):
        if self.context().get("read_only"):
            return
        document = self._document(self.context().get("settings") or self._settings)
        displays = [self.display.itemData(i)[0] for i in range(self.display.count())]
        self.canvas.clear_selection()
        self._commit(desk_zones.reset_display(document, self._machine, self._display, displays))

    def _refresh_context(self):
        context = self.context()
        self._settings = context.get("settings") or {}
        self._machine = context.get("computer") or self._settings.get("machine_id", "")
        self._targets = list(context.get("targets", ()))
        self._labels = dict(context.get("labels", {}))
        read_only = bool(context.get("read_only"))
        for control in (self.job, self.target, self.number, self.remove_zone, self.notch):
            control.setEnabled(not read_only)
        if read_only:
            self.canvas.clear_selection()
        if self._mode == "redraw":
            self.heading.setText(tr("Redraw: drag from a zone to draw its new shape; it keeps its job."))
        elif read_only:
            self.heading.setText(tr("Connect this computer to edit its edges."))
        elif self._mode != "clear-drawing":
            self.heading.setText(tr("Choose an action, then drag along an edge."))
        displays = list(context.get("displays", ()))
        prior = self.display.currentData()
        prior_id = prior[0] if prior else ""
        self.display.blockSignals(True)
        self.display.clear()
        selected_index = 0
        for ident, label, width, height, notch_span in displays:
            self.display.addItem(f"{label} · {width} × {height}",
                                 (str(ident), int(width or 1920), int(height or 1080), notch_span))
            if str(ident) == str(prior_id):
                selected_index = self.display.count() - 1
        self.display.setCurrentIndex(selected_index if displays else -1)
        self.display.blockSignals(False)
        self._display = self.display.currentData()[0] if self.display.currentData() else ""
        previous_job, previous_target = self.job.currentData(), self.target.currentData()
        self.job.blockSignals(True)
        self.job.clear()
        for kind, label in (("hold", N_("Hold")), ("cross", N_("Cross to a computer")),
                            ("wrap", N_("Wrap round")), ("next", N_("Next desktop")),
                            ("previous", N_("Previous desktop")), ("desktop", N_("Go to desktop…"))):
            if feature_flags.BEAM_ENABLED or kind in ("hold", "cross"):
                self.job.addItem(tr(label), kind)
        self.job.blockSignals(False)
        self.target.blockSignals(True)
        self.target.clear()
        for target in self._targets:
            self.target.addItem(self._labels.get(target, target), target)
        self.target.blockSignals(False)
        self.job.blockSignals(True)
        self.target.blockSignals(True)
        self.job.setCurrentIndex(max(0, self.job.findData(previous_job)))
        self.target.setCurrentIndex(max(0, self.target.findData(previous_target)))
        self.job.blockSignals(False)
        self.target.blockSignals(False)
        self.target.setVisible(self.job.currentData() == "cross")
        self.number.setVisible(self.job.currentData() == "desktop")
        self.target.setEnabled(bool(self._targets) and not read_only)
        self._refresh_shell_choices(enumerate_windows=False)
        self.job.blockSignals(True)
        self.job.setCurrentIndex(max(0, self.job.findData(previous_job)))
        self.job.blockSignals(False)
        self._setting_action = True
        try:
            self._job_changed()
        finally:
            self._setting_action = False
        self.canvas.setEnabled(bool(displays))
        self.refresh()

    def refresh_context(self):
        self._settings = None
        self._refresh_context()

    def refresh(self, *_args):
        if self._settings is None:
            self._refresh_context()
            return
        context = self.context()
        settings = context.get("settings") or self._settings
        document = self._document(settings)
        selected = self.display.currentData()
        if not selected:
            self.zone_rows.setVisible(False)
            self.notch_row.setVisible(False)
            self.key.hide()
            self.canvas.set_display(1920, 1080, [])
            self.canvas.set_atlas(dict(context, display=""), document)
            self.refreshed.emit()
            return
        display, width, height, notch_span = selected
        self._display = display
        if self._selection_context != (self._machine, display):
            self._selection_context = self._machine, display
            self.canvas.clear_selection()
        zones = [zone for zone in document["zones"]
                 if zone["computer"] == self._machine and zone["display"] in (None, display)]
        self.canvas.set_display(width, height, zones, notch_span)
        self.canvas.display_label = self.display.currentText()
        self.canvas.runtime_paths = list(context.get("runtime_paths", []))
        self.canvas.runtime_routes = list(context.get("runtime_routes", []))
        runtime_zones = [zone for zone in context.get("runtime_zones", [])
                         if not zone.get("off") and zone.get("display") in (None, display)]
        for zone in context.get("runtime_zones", []):
            side = zone.get("side")
            if (zone.get("off") or return_edge.is_hold_zone(zone) or side not in desk_zones.EDGES
                    or zone.get("display") not in (None, display) or zone.get("kind") not in ("edge", "part")):
                continue
            if "contact_span" in zone and return_edge.normalise_contact_span(zone.get("contact_span")) is None:
                continue
            spans = ([drawn.third_span(part) for part in zone.get("parts", [])]
                     if zone["kind"] == "part" and not zone.get("contact_span")
                     else [zone.get("contact_span", [0, 1])])
            spans = [list(checked) for span in spans
                     if (checked := return_edge.normalise_contact_span(span)) is not None]
            if not spans:
                continue
            path = [{"side": side, "span": span} for span in spans]
            self.canvas.runtime_paths.extend(path)
            if zone.get("peer"):
                self.canvas.runtime_routes.append({"job": {"kind": "cross", "target": zone["peer"]}, "path": path})
        self.canvas.corners = set(context.get("corners", ())) | {
            zone["corner"] for zone in runtime_zones if zone.get("kind") == "corner" and zone.get("corner")}
        self.canvas.notch_on = bool(context.get("notch_on")) or any(zone.get("kind") == "notch" for zone in runtime_zones)
        self._refresh_notch(document, display)
        self.canvas.set_atlas(dict(context, display=display), document)
        self.canvas.notch_job = self.notch.currentData()
        self.canvas.notch_on |= bool(self.canvas.notch_job and self.canvas.notch_job.get("kind") == "cross")
        jobs = []
        notches = [row for row in document["notches"] if row["computer"] == self._machine
                   and row["display"] in (None, display) and row["job"] is not None]
        for zone in [*zones, *self.canvas.runtime_routes, *notches]:
            if zone.get("job") not in jobs:
                jobs.append(zone.get("job"))
        self.key.setText(" · ".join(_job_label(job, self._labels) if job else tr("Keep pointer here") for job in jobs))
        self.key.setVisible(bool(jobs))
        self._refresh_zone_table(zones, notches)
        self._selection_changed()
        self.refreshed.emit()

    def _refresh_zone_table(self, zones, notches):
        while self.zone_grid.count():
            widget = widgets.take_widget(self.zone_grid)
            widget.hide()
            widget.deleteLater()
        entries = [(tr("Area"), tr("Action"), tr("State"))]
        for zone in [*zones, *self.canvas.runtime_routes, *notches]:
            job = zone.get("job")
            area = _zone_summary(zone) if "path" in zone or zone.get("shape") == "corner" else tr("Notch")
            entries.append((area, _job_label(job, self._labels) if job else tr("Keep pointer here"),
                            tr("Held") if job is None or job.get("kind") == "blocked" else tr("On")))
        self.table_cells = []
        pill_width = None
        for row, values in enumerate(entries):
            cells = []
            for column, text in enumerate(values):
                label = widgets.label(text, "note", wrap=column != 2)
                label.setMinimumWidth(0)
                if column == 2:
                    if pill_width is None:
                        # The State column fits its widest word, as on the Mac: "Состояние" overflowed 56.
                        metrics = label.fontMetrics()
                        pill_width = max(56, max(metrics.horizontalAdvance(state) for *_, state in entries) + 14)
                    label.setFixedSize(pill_width, 28)
                    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    if row:
                        # The heading of the column is a word, not a state.
                        label.setProperty("vernier", "well")
                self.zone_grid.addWidget(label, row, column)
                cells.append(label)
            self.table_cells.append(cells)
        self.key.hide()
        self.zone_rows.setVisible(len(entries) > 1)

    def _document(self, settings):
        desk = settings.get("crossing_desk", {})
        active = desk.get("active", {}).get("value")
        profile = desk.get("profiles", {}).get(active, {})
        register = profile.get("zones", {}) if isinstance(profile, dict) else {}
        return desk_zones.normalise(register.get("value") if isinstance(register, dict) else None)

    def _feature_edited(self, feature, erase):
        if self.canvas.read_only:
            return
        settings = self.context().get("settings") or self._settings
        document = self._document(settings)
        job = None if erase else self._selected_job()
        if not erase and self._job_unusable(job, settings):
            return
        if feature == "notch":
            if job is not None and job.get("kind") != "cross":
                self.canvas.selected_feature = "notch"
                self._selection_changed()
                return
            document = desk_zones.set_notch(document, self._machine, self._display,
                                            job or {"kind": "blocked"})
        else:
            document = desk_zones.paint_corner(document, self._machine, self._display,
                                               feature, job, zone_id="qt-zone-" + uuid.uuid4().hex)
        self._commit(document)

    def _commit(self, document):
        if self.context().get("read_only"):
            return
        if not desk_zones.validate(document):
            self.error.setText(tr("That change overlaps another zone. Choose a different stretch."))
            self.error.show()
            return
        if self.save_document(document) is False:
            self.error.setText(tr("These zone changes could not be saved."))
            self.error.show()
            return
        self.error.hide()

    def _selected_job(self):
        kind = self.job.currentData()
        if isinstance(kind, str) and kind.startswith("shell:"):
            target = self._shell_targets.get(kind)
            return _job_value("shell", shell=target) if target else None
        if kind == "cross":
            target = self.target.currentData()
            if not target:
                return None
            return _job_value(kind, target=target)
        if kind == "desktop":
            return _job_value(kind, number=self.number.value())
        return _job_value(kind)

    def _job_unusable(self, job, settings):
        if self.job.currentData() == "cross" and job is None:
            return True
        if (job or {}).get("kind") == "shell" and (
                self._machine != settings.get("machine_id") or local_actions.shell_unavailable_reason(
                    job["shell"], platform=_shell_platform(), windows=self._shell_windows)):
            self._refresh_shell_note()
            return True
        return False

    def _path_finished(self, path):
        if not self.isEnabled():
            return
        if self._mode == "redraw" and not path:
            self.error.setText(tr("Start on a zone to redraw it."))
            self.error.show()
            return
        context = self.context()
        settings = context.get("settings") or self._settings
        document = self._document(settings)
        selected = self.display.currentData()
        if not selected:
            return
        if self._mode == "redraw":
            zone_id = getattr(self.canvas, "_last_redraw_zone_id", None)
            replaced = next((zone for zone in document["zones"] if zone["id"] == zone_id
                             and zone["computer"] == self._machine and zone["display"] in (None, self._display)), None)
            if replaced is None:
                self.error.setText(tr("Start on a zone to redraw it."))
                self.error.show()
                return
            document["zones"] = [zone for zone in document["zones"] if zone["id"] != zone_id]
            job = replaced.get("job")
            display, width, _height, notch_span = selected
            try:
                updated = pages_win.paint_zone(document, self._machine, replaced["display"], path, job,
                    zone_id=zone_id, notch_span=notch_span,
                    display_width_px=width if notch_span else None)
                self._commit(updated)
            except (TypeError, ValueError) as exc:
                self.error.setText(tr("The zone could not be changed: {reason}").format(reason=str(exc)))
                self.error.show()
            return
        job = self._selected_job()
        if self._mode != "erase" and self._job_unusable(job, settings):
            return
        display, width, _height, notch_span = selected
        try:
            # Hold geometry masks automatic routes; deleting paint would revive them.
            updated = pages_win.paint_zone(document, self._machine, display, path,
                None if self._mode == "erase" else job, zone_id="qt-zone-" + uuid.uuid4().hex,
                notch_span=notch_span, display_width_px=width if notch_span else None)
            self._commit(updated)
        except (TypeError, ValueError) as exc:
            self.error.setText(tr("The zone could not be changed: {reason}").format(reason=str(exc)))
            self.error.show()

    def _refresh_notch(self, document, display):
        current = next((row["job"] for row in document["notches"]
                        if row["computer"] == self._machine and row["display"] == display), None)
        self.notch.blockSignals(True)
        self.notch.clear()
        self.notch.addItem(tr("Off"), None)
        self.notch.addItem(tr("Cannot cross"), {"kind": "blocked"})
        for target in self._targets:
            self.notch.addItem(tr("Cross to {computer}").format(
                computer=self._labels.get(target, target)), {"kind": "cross", "target": target})
        index = next((i for i in range(self.notch.count()) if self.notch.itemData(i) == current), 0)
        self.notch.setCurrentIndex(index)
        self.notch.blockSignals(False)
        self.notch.setEnabled(bool(self.display.currentData()) and not self.context().get("read_only"))
        if current == {"kind": "blocked"}:
            state_note = tr("Cannot cross: this setting holds the notch closed.")
        elif current and current.get("kind") == "cross":
            state_note = tr("Crosses to {computer}. The notch remains separate from painted edges.").format(
                computer=self._labels.get(current["target"], current["target"]))
        else:
            state_note = tr("The notch marker is separate from painted zones.")
        notch_span = self.display.currentData()[3] if self.display.currentData() else None
        geometry_note = (tr("Paint leaves a 4 px gap around this screen's notch.") if notch_span else
                         tr('This screen has not supplied its physical notch position.'))
        self.notch_note.setText(f"{state_note} {geometry_note}")

    def _notch_changed(self, index):
        if index < 0 or not self.display.currentData():
            return
        selected = self.display.currentData()
        display = selected[0]
        job = self.notch.itemData(index)
        document = self._document(self.context().get("settings") or self._settings)
        try:
            self._commit(desk_zones.set_notch(document, self._machine, display, job))
        except ValueError as exc:
            self.error.setText(tr("The notch state could not be saved: {reason}").format(reason=str(exc)))
            self.error.show()

    def _job_changed(self, *_args):
        self.target.setVisible(self.job.currentData() == "cross")
        self.number.setVisible(self.job.currentData() == "desktop")
        self.desktop_note.setVisible(self.job.currentData() == "desktop")
        self._fit_actions()
        self._refresh_shell_note()
        self._action_changed()

    def _refresh_shell_choices(self, *, enumerate_windows=True):
        context = self.context()
        settings = context.get("settings") or self._settings or {}
        # Live window discovery belongs to Local actions, never the zone action picker.
        self._shell_windows = None
        document = self._document(settings)
        saved = [{"action": "shell", "shell": zone["job"]["shell"]}
                 for zone in document["zones"] if (zone.get("job") or {}).get("kind") == "shell"
                 and zone["computer"] == self._machine]
        self._shell_targets, _choices = shell_targets.choices([], saved)
        selected = self.job.currentData()
        self.job.blockSignals(True)
        for index in reversed(range(self.job.count())):
            if str(self.job.itemData(index)).startswith("shell:"):
                self.job.removeItem(index)
        selected_zone = next((zone for zone in document["zones"]
                              if zone["id"] == self.canvas.selected_zone), None)
        selected_job = (selected_zone or {}).get("job") or {}
        if selected_job.get("kind") == "shell" and feature_flags.BEAM_ENABLED:
            self.job.addItem(tr("Existing terminal window"), shell_targets.option(selected_job["shell"]))
        self.job.setCurrentIndex(max(0, self.job.findData(selected)))
        self.job.blockSignals(False)
        self._refresh_shell_note()
        self._fit_actions()

    def _refresh_shell_note(self):
        if not hasattr(self, "shell_note"):
            return
        target = self._shell_targets.get(self.job.currentData())
        local = self._machine == ((self.context().get("settings") or self._settings or {}).get("machine_id"))
        reason = local_actions.shell_unavailable_reason(target,
            platform=_shell_platform(),
            windows=self._shell_windows) if target else "wayland" if platform_parts.WAYLAND else None
        notes = {"invalid_target": N_("Select an existing terminal window."),
                 "wayland": N_("Selecting a terminal window is unavailable on Wayland."),
                 "unsupported_platform": N_("Selecting a terminal window is unavailable on this platform."),
                 "different_platform": N_("This window belongs to another platform. Select a local terminal window."),
                 "window_unavailable": N_("This window is unavailable. Select its window again after restarting Beamer or reopening the terminal.")}
        text = tr("Terminal windows can only be selected on this computer's own map.") if target and not local else (
            tr(notes[reason]) if reason else tr("Switch to this existing terminal window. Beamer does not run a command.") if target else "")
        self.shell_note.setText(text)
        self.shell_note.setVisible(bool(text))

    def _selection_changed(self, *_args):
        canvas = self.canvas
        self._refresh_shell_choices(enumerate_windows=False)
        zone = next((zone for zone in canvas.zones if zone["id"] == canvas.selected_zone), None)
        feature, part = canvas.selected_feature, canvas.selected_part
        selected = bool(zone or feature or part)
        self.precision_controls.setVisible(
            bool(part) and not canvas.read_only and self._mode not in ("clear", "clear-drawing"))
        if part:
            self.range_start.setValue(part["span"][0] * 100)
            self.range_end.setValue(part["span"][1] * 100)
        self.new_zone.setVisible(selected)
        self.remove_zone.setVisible(selected)
        self.remove_zone.setText(tr("Remove zone") if zone or feature else tr("Block here"))
        label = tr("Action for new zones")
        job = None
        if zone:
            label = _zone_summary(zone)
            job = zone.get("job")
        elif feature == "notch":
            label = tr("Notch")
            job = self.notch.currentData()
        elif feature:
            label = _corner_label(feature)
        elif part:
            label = _edge_label(part["side"])
            route = next((route for route in canvas.runtime_routes
                          if any(piece["side"] == part["side"]
                                 and piece["span"][0] < part["span"][1]
                                 and part["span"][0] < piece["span"][1] for piece in route["path"])), None)
            job = route.get("job") if route else None
        job = action_gate.shown_job(job)
        self.selection_label.setText(tr("Action for selected zone") if selected else label)
        self.job.setAccessibleName(self.selection_label.text())
        for index in range(self.job.count()):
            kind = self.job.itemData(index)
            self.job.model().item(index).setEnabled(feature != "notch" or kind in ("hold", "cross"))
        if selected:
            self._setting_action = True
            try:
                kind = shell_targets.option(job["shell"]) if (job or {}).get("kind") == "shell" else (job or {}).get("kind", "hold")
                self.job.setCurrentIndex(max(0, self.job.findData(kind)))
                if kind == "cross":
                    target = job["target"]
                    index = self.target.findData(target)
                    if index < 0:
                        self.target.addItem(self._labels.get(target, target), target)
                        index = self.target.count() - 1
                    self.target.setCurrentIndex(index)
                elif kind == "desktop":
                    self.number.setValue(job["number"])
            finally:
                self._setting_action = False
            self._refresh_shell_note()
        self._fit_actions()

    def _apply_range(self):
        part = self.canvas.selected_part
        if not part or self.canvas.read_only or self._mode == "clear":
            return
        start, end = self.range_start.value() / 100, self.range_end.value() / 100
        if start >= end:
            self.error.setText(tr("Zone end must be after zone start."))
            self.error.show()
            return
        self.canvas.selected_part = {"side": part["side"], "span": [start, end]}
        self._path_finished([self.canvas.selected_part])
        self.canvas._describe_selection(announce=True)

    def _action_changed(self, *_args):
        if getattr(self, "_setting_action", False) or not self.isEnabled() or not hasattr(self, "canvas"):
            return
        canvas = self.canvas
        document = self._document(self.context().get("settings") or self._settings)
        job = self._selected_job()
        if (job or {}).get("kind") == "shell":
            settings = self.context().get("settings") or self._settings or {}
            if self._machine != settings.get("machine_id"):
                return
            reason = local_actions.shell_unavailable_reason(job["shell"],
                platform=_shell_platform(), windows=self._shell_windows)
            if reason:
                self._refresh_shell_note()
                return
        if self.job.currentData() == "cross" and job is None:
            return
        if canvas.selected_feature == "notch":
            if job is not None and job.get("kind") != "cross":
                return
            self._commit(desk_zones.set_notch(document, self._machine, self._display,
                                             job if job else {"kind": "blocked"}))
        elif canvas.selected_zone:
            ids = canvas.selected_ids()
            for zone in document["zones"]:
                if zone["id"] in ids:
                    zone["job"] = job
            self._commit(document)
        elif canvas.selected_feature:
            self._feature_edited(canvas.selected_feature, False)
        elif canvas.selected_part:
            self._path_finished([canvas.selected_part])

    def _remove_selection(self):
        if not self.isEnabled():
            return
        canvas = self.canvas
        document = self._document(self.context().get("settings") or self._settings)
        if canvas.selected_feature == "notch":
            self._commit(desk_zones.set_notch(document, self._machine, self._display, None))
        elif canvas.selected_zone:
            ids = canvas.selected_ids()
            document["zones"] = [zone for zone in document["zones"] if zone["id"] not in ids]
            self._commit(document)
        elif canvas.selected_feature:
            corner = canvas.selected_feature
            document["zones"].append({"id": "qt-zone-" + uuid.uuid4().hex, "computer": self._machine,
                "display": self._display, "shape": "corner", "corner": corner,
                "edge": corner.split("_")[0], "path": [], "job": None})
            self._commit(document)
        elif canvas.selected_part:
            prior = self._mode
            self._mode = "erase"
            try:
                self._path_finished([canvas.selected_part])
            finally:
                self._mode = prior
        canvas.clear_selection()



    def _remove_zone(self, zone_id):
        document = self._document(self.context().get("settings") or self._settings)
        updated = desk_zones.normalise({"version": desk_zones.VERSION,
            "zones": [zone for zone in document["zones"] if zone["id"] != zone_id],
            "notches": document["notches"]})
        self._commit(updated)
