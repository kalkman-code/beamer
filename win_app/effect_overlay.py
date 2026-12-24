"""The crossing effects on this PC: effects.Player's frames replayed into QPainter on one
click-through window, sized each frame to what the effect drew.

effects.py records every effect as operations in desktop points; `replay` turns them into Qt paths,
brushes and pens. The window is today's EdgeGlow pattern: frameless, translucent, input passes
through it, a tool window (so no taskbar button and no Alt-Tab entry), above everything, the
taskbar included, never activated. Its frame timer follows the screen refresh rate while the Player
is busy, and it hides as soon as it is not.

Any exception from an effect or the replay is logged once with the effect's id and turns the new
effects off for the rest of the run; the app then falls back to today's glow.
"""

from __future__ import annotations

import ctypes
import logging
import math
import os
import shutil
import subprocess
import sys
import time

# Qt splits antialiased fills into tiny span jobs and waits on each batch. On Windows the
# worker wake-ups cost more than these narrow strokes; serial fills produce identical pixels.
# Qt caches this process-wide switch on the first paint, before an overlay is ever created.
if sys.platform == "win32":
    os.environ["QT_NO_GUI_THREADPOOL"] = "1"

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QCursor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTransform,
)
from PySide6.QtWidgets import QWidget

import app_config
import edge_glow
from core import effects, design_policy, custom_colours, surprise, shake_effects, cursor_dissolve, portal_debug
from core import return_edge as crossing
from frame_clock import divisor, frame_timer, refresh_rate, start_paced
import theme

LOGGER = logging.getLogger(__name__)

# How long without a pressure update before the push is taken to have stopped and drains on its
# own clock, as EdgeGlow's does.
STALE_SECONDS = 0.08
MARGIN = 2
# canvas's miterLimit is 10 miter lengths, tip to inner corner; Qt measures from the join point in
# pen widths, which is half that.
MITER_LIMIT = 5.0

_CAPS = {"butt": Qt.PenCapStyle.FlatCap, "round": Qt.PenCapStyle.RoundCap, "square": Qt.PenCapStyle.SquareCap}
_JOINS = {"miter": Qt.PenJoinStyle.MiterJoin, "round": Qt.PenJoinStyle.RoundJoin, "bevel": Qt.PenJoinStyle.BevelJoin}
_COMPOSITE = {
    "source-over": QPainter.CompositionMode.CompositionMode_SourceOver,
    "lighter": QPainter.CompositionMode.CompositionMode_Plus,
}


def qcolour(rgba) -> QColor:
    r, g, b, a = rgba
    if 0.0 <= r <= 1.0 and 0.0 <= g <= 1.0 and 0.0 <= b <= 1.0 and 0.0 <= a <= 1.0:
        return QColor.fromRgbF(float(r), float(g), float(b), float(a))
    return QColor.fromRgbF(min(1.0, max(0.0, float(r))), min(1.0, max(0.0, float(g))),
                           min(1.0, max(0.0, float(b))), min(1.0, max(0.0, float(a))))


def qpath(path, rule: str = "nonzero") -> QPainterPath:
    """A recorded path as a QPainterPath. After a close, canvas carries on from the subpath's start;
    Qt starts the next subpath at the origin, so a close not followed by a move gets one."""
    out = QPainterPath()
    out.setFillRule(Qt.FillRule.OddEvenFill if rule == "evenodd" else Qt.FillRule.WindingFill)
    start = None
    closed = False
    for segment in path:
        kind = segment[0]
        if closed and kind != "M" and start is not None:
            out.moveTo(*start)
        closed = False
        if kind == "M":
            start = (segment[1], segment[2])
            out.moveTo(*start)
        elif kind == "L":
            out.lineTo(segment[1], segment[2])
        elif kind == "Q":
            out.quadTo(segment[1], segment[2], segment[3], segment[4])
        elif kind == "C":
            out.cubicTo(segment[1], segment[2], segment[3], segment[4], segment[5], segment[6])
        elif kind == "Z":
            out.closeSubpath()
            closed = True
    return out


def _stops(stops, reverse: bool = False):
    """canvas stops as Qt's: sorted by offset keeping the order they were added, and a stop at
    the same offset as the one before nudged just past it, since Qt keeps only one stop per offset
    and canvas draws a hard edge there. `reverse` mirrors them, for the conic's opposite winding."""
    ordered = [(1.0 - offset if reverse else offset, colour) for offset, colour in stops]
    if reverse:
        ordered.reverse()
    ordered.sort(key=lambda stop: stop[0])
    out = []
    for offset, colour in ordered:
        if out and offset <= out[-1][0]:
            offset = min(1.0, out[-1][0] + 1e-6)
            if offset <= out[-1][0]:
                continue
        out.append((offset, colour))
    return out


def qgradient(gradient):
    """A recorded Gradient as a Qt gradient. Qt's two-circle radial takes the end circle first;
    its conic runs anticlockwise in degrees where canvas's runs clockwise in radians, both from
    three o'clock, so the angle is negated and the stops reversed."""
    g = gradient.geometry
    if gradient.kind == "linear":
        out = QLinearGradient(g[0], g[1], g[2], g[3])
        stops = _stops(gradient.stops)
    elif gradient.kind == "radial":
        out = QRadialGradient(QPointF(g[3], g[4]), g[5], QPointF(g[0], g[1]), g[2])
        stops = _stops(gradient.stops)
    else:
        out = QConicalGradient(g[1], g[2], -math.degrees(g[0]))
        stops = _stops(gradient.stops, reverse=True)
    out.setStops([(offset, qcolour(colour)) for offset, colour in stops])
    return out


def replay(painter, pens) -> None:
    """Draws each Pen's ops in order, inside its display when it names one. Every op sets its own
    opacity and composition and puts the painter back afterwards, so nothing leaks from one op to
    the next. Each Gradient becomes one Qt gradient for the frame, however many ops share it."""
    design_policy.validate_pens(pens)
    made = {}
    solids = {}
    strips = {}
    for pen in pens:
        clip = getattr(pen, "clip", None)
        if clip is not None:
            painter.save()
            painter.setClipRect(QRectF(clip[0], clip[1], clip[2] - clip[0], clip[3] - clip[1]))
        for op in pen.ops:
            paint = op[2]
            if op[0] == 'image':
                from portal_capture_qt import decode_frame
                image = decode_frame(paint)
                if image is not None:
                    painter.save()
                    painter.setOpacity(op[3])
                    aperture = qpath(op[1])
                    if portal_debug.enabled():
                        device = painter.deviceTransform()
                        basis = [device.map(QPointF(*op[5][index:index+2])) for index in (0, 2, 4)]
                        box = device.map(aperture).boundingRect()
                        portal_debug.record('qt', op, [(p.x(), p.y()) for p in basis],
                            (box.x(), box.y(), box.width(), box.height()))
                    painter.setClipPath(aperture, Qt.ClipOperation.IntersectClip)
                    x, y, rx, ry, bx, by = op[5]
                    painter.setWorldTransform(QTransform((rx-x)/paint.width, (ry-y)/paint.width,
                        (bx-x)/paint.height, (by-y)/paint.height, x, y), True)
                    painter.drawImage(QPointF(0, 0), image)
                    painter.restore()
                continue
            if isinstance(paint, effects.Gradient):
                key = id(paint)
                if key not in made:
                    made[key] = QBrush(qgradient(paint))
                brush = made[key]
            else:
                brush = solids.get(paint)
                if brush is None:
                    brush = solids[paint] = QBrush(qcolour(paint))
            painter.save()
            painter.setOpacity(op[3])
            painter.setCompositionMode(_COMPOSITE.get(op[4], _COMPOSITE["source-over"]))
            if op[0] == "fill":
                painter.fillPath(qpath(op[1], op[5]), brush)
            elif op[0] == "masked":
                _fill_masked(painter, qpath(op[1], op[5]), brush, op[6], strips)
            else:
                stroke = QPen(brush, op[5], Qt.PenStyle.SolidLine, _CAPS.get(op[6], Qt.PenCapStyle.FlatCap),
                              _JOINS.get(op[7], Qt.PenJoinStyle.MiterJoin))
                stroke.setMiterLimit(MITER_LIMIT)
                painter.strokePath(qpath(op[1]), stroke)
            painter.restore()
        if clip is not None:
            painter.restore()


def _fill_masked(painter, path, brush, masks, strips) -> None:
    """Fill `path` times every Mask: QPainter has no soft clip, so the fill goes into a layer the
    size of its device box, each Mask is multiplied in as a one pixel strip stretched across it,
    and the layer is drawn with the painter's opacity and composition. All in device pixels.
    `strips` keeps each strip made for the replay, by Mask and span."""
    device = painter.deviceTransform()
    box = device.map(path).boundingRect().toAlignedRect()
    target = painter.device()
    ratio = target.devicePixelRatio()
    box = box.intersected(QRect(0, 0, math.ceil(target.width() * ratio), math.ceil(target.height() * ratio)))
    if painter.hasClipping():
        box = box.intersected(device.mapRect(painter.clipBoundingRect()).toAlignedRect())
    if box.isEmpty():
        return
    layer = QImage(box.width(), box.height(), QImage.Format.Format_ARGB32_Premultiplied)
    layer.fill(0)
    inner = QPainter(layer)
    inner.setRenderHint(QPainter.RenderHint.Antialiasing)
    inner.setTransform(device * QTransform.fromTranslate(-box.left(), -box.top()))
    # Under "lighter" the op's opacity goes into the layer: Qt's Plus with an image source drawn at
    # an opacity below one does not add (0.4 + 0.3 drew 0.57). Source-over keeps the layer opaque,
    # one rounding fewer.
    baked = painter.compositionMode() == QPainter.CompositionMode.CompositionMode_Plus
    if baked:
        inner.setOpacity(painter.opacity())
    inner.fillPath(path, brush)
    inner.setOpacity(1.0)
    inner.resetTransform()
    inner.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    for mask in masks:
        x0, y0, x1, y1 = mask.geometry
        a, b = device.map(QPointF(x0, y0)), device.map(QPointF(x1, y1))
        level = abs(b.x() - a.x()) >= abs(b.y() - a.y())
        key = (id(mask), level, a.x(), a.y(), b.x(), b.y()) + (
            (box.left(), box.width()) if level else (box.top(), box.height()))
        held = strips.get(key)
        if held is None:
            if level:
                values = effects.mask_coverage(mask, a.x(), b.x(), box.left(), box.width())
                width, height = len(values), 1
            else:
                values = effects.mask_coverage(mask, a.y(), b.y(), box.top(), box.height())
                width, height = 1, len(values)
            data = bytes(round(value * 255.0) for value in values)
            # The mask is held with its strip: the key is its id.
            held = strips[key] = (QImage(data, width, height, width, QImage.Format.Format_Alpha8).copy(), mask)
        strip = held[0]
        inner.drawImage(QRectF(0, 0, box.width(), box.height()), strip)
    inner.end()
    painter.setWorldTransform(device.inverted()[0] * painter.worldTransform())
    if baked:
        painter.setOpacity(1.0)
    painter.drawImage(QPointF(box.left(), box.top()), layer)


def union_bounds(pens, pad: float = 0.0):
    """The box round every Pen's bounds grown by `pad`, never past the display a Pen is clipped to,
    or None."""
    boxes = []
    for pen in pens:
        if pen.bounds is None:
            continue
        b = (pen.bounds[0] - pad, pen.bounds[1] - pad, pen.bounds[2] + pad, pen.bounds[3] + pad)
        clip = getattr(pen, "clip", None)
        if clip is not None:
            b = (max(b[0], clip[0]), max(b[1], clip[1]), min(b[2], clip[2]), min(b[3], clip[3]))
        boxes.append(b)
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


REDUCED_MOTION_SECONDS = 5.0
_linux_motion = (False, float("-inf"))


def _linux_reduced_motion() -> bool:
    gnome = ("gsettings", "get", "org.gnome.desktop.interface", "enable-animations")
    kde = (
        ("kreadconfig6", "--file", "kdeglobals", "--group", "KDE", "--key", "AnimationDurationFactor"),
        ("kreadconfig5", "--file", "kdeglobals", "--group", "KDE", "--key", "AnimationDurationFactor"),
    )
    desktop = ":".join((os.environ.get("XDG_CURRENT_DESKTOP", ""),
                        os.environ.get("XDG_SESSION_DESKTOP", ""),
                        os.environ.get("DESKTOP_SESSION", ""))).lower()
    if "kde" in desktop or "plasma" in desktop:
        commands = (*kde, gnome)
    elif "gnome" in desktop or "unity" in desktop:
        commands = (gnome, *kde)
    else:
        commands = (gnome, *kde)
    for command in commands:
        if shutil.which(command[0]) is None:
            continue
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=0.3, check=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            value = result.stdout.strip().lower()
            if value in ("false", "0"):
                return True
            if value in ("true", "1"):
                if "kde" in desktop or "plasma" in desktop or "gnome" in desktop or "unity" in desktop:
                    return False
                continue
    return False


def system_reduced_motion() -> bool:
    """Windows' "Show animations in Windows" switched off."""
    global _linux_motion
    if sys.platform.startswith("linux"):
        reduced, due = _linux_motion
        if time.monotonic() >= due:
            reduced = _linux_reduced_motion()
            _linux_motion = (reduced, time.monotonic() + REDUCED_MOTION_SECONDS)
        return reduced
    if sys.platform != "win32":
        return False
    SPI_GETCLIENTAREAANIMATION = 0x1042
    value = ctypes.c_int(1)
    try:
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(value), 0):
            return not value.value
    except (AttributeError, OSError):
        pass
    return False


system_dark = edge_glow.system_dark


def desktop_box() -> QRect:
    """The bounding box of every display, in Qt's logical coordinates."""
    box = QRect()
    for screen in QGuiApplication.screens():
        box = box.united(screen.geometry())
    return box


def logical_point(x: float, y: float) -> QPointF:
    """A point in Windows' physical desktop pixels, as the receiver and sender place the pointer, in
    Qt's logical coordinates. Qt keeps each screen's top-left where Windows has it and scales
    everything else in the screen by its device pixel ratio."""
    for screen in QGuiApplication.screens():
        g = screen.geometry()
        ratio = screen.devicePixelRatio() or 1.0
        if g.x() <= x < g.x() + g.width() * ratio and g.y() <= y < g.y() + g.height() * ratio:
            return QPointF(g.x() + (x - g.x()) / ratio, g.y() + (y - g.y()) / ratio)
    return QPointF(x, y)


def corner_region(corner: str, edge: str, rects, origin, pointer) -> dict:
    """The effect's region for a push into `corner` of the display the pinned `pointer` is on: the
    corner's own box, as the Mac's engine reports one, relative to the desktop's top-left `origin`."""
    owner = next((r for r in rects if r.x <= pointer[0] < r.x + r.width and r.y <= pointer[1] < r.y + r.height),
                 None) or crossing.owning_monitor(rects, edge)
    vertical, horizontal = corner.split("_")
    size = crossing.CORNER_PX
    x = owner.x if horizontal == "left" else owner.x + owner.width - size
    y = owner.y if vertical == "top" else owner.y + owner.height - size
    return {"kind": "corner", "edge": edge, "corner": corner, "x": float(x - origin[0]), "y": float(y - origin[1]),
            "w": float(size), "h": float(size)}


def edge_region(edge: str, rects, origin, pointer=None, part=None) -> dict:
    """The effect's region for a push through `edge` of this PC: the whole of that edge on the
    display the pinned `pointer` is on, a point deep, relative to the desktop's top-left `origin`.
    That is not always the display at the outermost edge: a shorter display's exposed edge crosses
    too. With no pointer on any display, the one that owns the edge. For Part of the edge, `part`
    cuts it to the third being pushed."""
    owner = next((r for r in rects if pointer is not None and r.x <= pointer[0] < r.x + r.width
                  and r.y <= pointer[1] < r.y + r.height), None) or crossing.owning_monitor(rects, edge)
    owner = edge_glow.part_of_monitor(owner, edge, part)
    ox, oy = origin
    if edge in ("left", "right"):
        x = owner.x if edge == "left" else owner.x + owner.width - 1
        return {"kind": "edge", "edge": edge, "x": float(x - ox), "y": float(owner.y - oy), "w": 1.0, "h": float(owner.height)}
    y = owner.y if edge == "top" else owner.y + owner.height - 1
    return {"kind": "edge", "edge": edge, "x": float(owner.x - ox), "y": float(y - oy), "w": float(owner.width), "h": 1.0}


class EffectOverlay(QWidget):
    """One window for every effect on this PC, departures and arrivals alike."""

    def __init__(self, on_failure=None, fixed_geometry: bool = False,
                 frame_sized_fallback: bool = False) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.failed = False
        self._on_failure = on_failure
        self._fixed_geometry = fixed_geometry
        self._frame_sized_fallback = bool(fixed_geometry and frame_sized_fallback)
        self._using_fixed_geometry = bool(fixed_geometry)
        self._fixed_geometry_ready = False
        self._dirty_rect = QRect()
        self._hide_after_paint = False
        self.player = effects.Player()
        self._surprise_last_style = None
        self._surprise_roll = None
        self._style = None
        self._fx = None
        self._palette = ()
        self._reduced = False
        self._dark = True
        self._desk = QRect()
        self._displays = []
        self._pens = []
        self._offset = (0.0, 0.0)
        self._push = None
        self._shake = None
        self._ticked_at = 0.0
        self._timer = frame_timer(self, self._tick, self)
        self._budget = design_policy.FrameBudget()
        self._generation_elapsed = 0.0
        self._cursor = None
        self._cursor_event = None
        self._cursor_pending_snapshot = None

    def _cursor_lifetime(self):
        if self._cursor is None:
            from platform_parts import desktop
            # The Wayland portal backend can neither read nor hide the system cursor: Dissolve
            # then plays as after a failed capture, without logging a traceback every crossing.
            self._cursor = cursor_dissolve.Lifetime(
                getattr(desktop, "capture_pointer", lambda: None),
                getattr(desktop, "hide_pointer", lambda reason: None),
                getattr(desktop, "show_pointer", lambda reason: None))
        return self._cursor

    def _prepare_cursor(self):
        try:
            self._cursor_pending_snapshot = self._cursor_lifetime().capture()
        except Exception:
            self._cursor_pending_snapshot = None

    def _sync_cursor(self, now):
        event = None
        d, a = self.player.depart, self.player.arrival
        if (d is not None and d["crossed_at"] is not None and self._fx.id == "dissolve"
                and now - d["crossed_at"] < self._fx.depart_seconds * self.player.pace):
            event = ("depart", id(d), d["crossed_at"])
        if a is not None:
            fx = a.get("fx") or self._fx
            if fx.id == "dissolve" and 0 <= now - a["started"] < fx.arrive_seconds * self.player.pace:
                event = ("arrive", id(a), a["started"])
        if event != self._cursor_event:
            if self._cursor is not None:
                self._cursor.finish()
            self._cursor_event = event
            self.player.cursor_snapshot = None
            if event is not None:
                try:
                    self.player.cursor_snapshot = self._cursor_lifetime().begin(self._cursor_pending_snapshot)
                except Exception:
                    LOGGER.exception("Could not capture the pointer for Dissolve")
                self._cursor_pending_snapshot = None
        elif event is not None and self._cursor is not None and not self._cursor.active:
            self.player.cursor_snapshot = None
        if event is not None and self.player.cursor_snapshot is None:
            if event[0] == "depart":
                self.player.depart = None
            else:
                self.player.arrival = None

    def configure(self, style: str, colour: str, length: str = "normal", size: str = "medium",
                  effect_pace: float | None = None, size_fraction: float | None = None,
                  surprise_settings: dict | None = None, surprise_crossing: bool = False) -> None:
        shuffling = bool(surprise_crossing and surprise_settings and any(
            surprise_settings.get(key) for key in
            ("surprise_style", "surprise_colour", "surprise_size", "surprise_length")))
        rolled = self._surprise_roll if self.player.busy and shuffling else None
        if rolled is None:
            self._surprise_roll = None
        palette = app_config.palette_colours(colour)
        if rolled is None and shuffling and not self.player.busy:
            rolled = surprise.roll(surprise_settings, palette, previous_style=self._surprise_last_style)
            if "glow_style" in rolled:
                self._surprise_last_style = rolled["glow_style"]
            if rolled:
                self._surprise_roll = rolled
        if rolled is None:
            rolled = {}
        surprise_choice_rolled = bool(rolled)
        style = rolled.get("glow_style", style)
        if style != self._style:
            if self._cursor is not None:
                self._cursor.finish()
            self._cursor_event = None
            self._cursor_pending_snapshot = None
            self._style = style
            self.player = effects.Player()
            self._push = None
            try:
                # Glow and Beam normally use EdgeGlow; a surprise crossing renders the selected
                # classic style here so its colour and size are part of the same roll.
                self._fx = (effects.effect(style) if style in effects.EFFECT_IDS else
                            effects.CLASSIC[style] if surprise_choice_rolled and style in ("glow", "beam") else
                            effects.LOCATOR)
            except Exception:
                self._fx = None
                self._fail("loading")
                return
        # Read each time, like the colours; a Player already playing keeps the pace it started with.
        if not self.player.busy:
            self.player.pace = rolled.get("effect_pace", effect_pace if effect_pace is not None else effects.pace(length))
            self.player.effect_size = rolled.get("effect_size", size)
            self.player.effect_size_fraction = rolled.get("effect_size_fraction", size_fraction)
        try:
            self._palette = rolled.get("palette", palette)
            if style in ("glow", "beam"):
                self._fx = (effects.CLASSIC[style]
                            if custom_colours.valid(colour) or (surprise_choice_rolled and style in ("glow", "beam"))
                            else effects.LOCATOR)
        except Exception:
            self._fail("loading its colours")

    def push(self, edge: str, pressure: float, crossed: bool, cursor: QPointF | None = None, part=None) -> None:
        """A pressure update from either link, pushing out through `edge` of this PC, or only its
        third `part` for Part of the edge, or into the corner `part` names."""
        if self.failed or self._fx is None:
            return
        now = time.monotonic()
        cursor = QCursor.pos() if cursor is None else cursor
        started = self._start(now, cursor)
        at = self._relative(cursor.x(), cursor.y())
        push = self._push
        if push is None or push["edge"] != edge or push["part"] != part or push["crossed"]:
            if self._fx.id == "dissolve":
                self._prepare_cursor()
            rects = [crossing.Rect(s.geometry().x(), s.geometry().y(), s.geometry().width(), s.geometry().height())
                     for s in QGuiApplication.screens()]
            origin, pointer = (self._desk.x(), self._desk.y()), (cursor.x(), cursor.y())
            if part in crossing.CORNERS:
                region = corner_region(part, edge, rects, origin, pointer)
            else:
                region = edge_region(edge, rects, origin, pointer, part)
            push = self._push = {"edge": edge, "part": part, "region": region, "index": 0, "crossed": False}
        display, at = self._display(at)
        push.update(pressure=max(0.0, min(1.0, pressure)), at=at, updated=now, display=display)
        index = min(3, int(push["pressure"] * 4.0))
        tick = index if index > push["index"] else None
        push["index"] = index
        self.player.push(now, push["region"]["kind"], push["region"], at, 1.0 if crossed else push["pressure"], tick, display)
        if crossed:
            push["crossed"] = True
            self.player.cross(now)
            self._sync_cursor(now)
        if started:
            self._tick()

    def arrive(self, method: str, edge: str, point: QPointF, portal_view=None) -> None:
        """The pointer landed at `point` (logical desktop coordinates) on `edge` of this PC."""
        if self.failed or self._fx is None:
            return
        now = time.monotonic()
        started = self._start(now, point)
        display, at = self._display(self._relative(point.x(), point.y()))
        self.player.arrive(now, method, at, edge, display, portal_view=portal_view)
        self._cursor_pending_snapshot = None
        self._sync_cursor(now)
        if started:
            self._tick()

    def crossed_in(self) -> None:
        """A crossing landed here that EdgeGlow draws, not this window: a switch waiting to play
        gives way to it."""
        if not self.failed:
            self.player.crossed_in(time.monotonic())
            self._sync_cursor(time.monotonic())

    def switched(self, point: QPointF, choice: str = "match") -> None:
        """Input came to this PC without a crossing and the pointer is at `point` (logical desktop
        coordinates); `choice` is the Design page's shortcut_arrival_style."""
        if self.failed or self._fx is None:
            return
        try:
            fx = effects.switch_effect(choice, self._style)
        except Exception:
            self._fail("loading what a switch plays")
            return
        now = time.monotonic()
        self._start(now, point)
        display, at = self._display(self._relative(point.x(), point.y()))
        edge = effects.nearest_edge(at[0] - display[0], at[1] - display[1], display[2], display[3])
        self.player.switched(now, at, edge, fx, display)
        self._cursor_pending_snapshot = None
        self._sync_cursor(now)

    def play_shake(self, style: str, point: QPointF) -> None:
        if self.failed or style not in shake_effects.STYLES or style == "standard":
            return
        if system_reduced_motion():
            return
        now = time.monotonic()
        self._start(now, point)
        self._shake = (style, now, self._relative(point.x(), point.y()))
        self._tick()

    def stop(self) -> None:
        if self._cursor is not None:
            self._cursor.finish()
        self._cursor_event = None
        self._cursor_pending_snapshot = None
        self._portal_peek = None
        self._shake = None
        self.player = effects.Player()
        self._push = None
        self._hide_artwork()

    def _hide_artwork(self) -> None:
        """Stop drawing and hide, keeping the Player: an over-budget crossing stays dark
        while it plays, and its key tells bind() when another one starts."""
        if self._cursor is not None:
            # Later ticks of a dark crossing return early, so a pointer Dissolve hid is shown now.
            self._cursor.finish()
        self._timer.stop()
        self._pens = []
        self._hide_after_paint = False
        if self._using_fixed_geometry and not self._dirty_rect.isNull():
            self.update(self._dirty_rect)
        self._dirty_rect = QRect()
        self.hide()
        self.resize(1, 1)
        design_policy.SURFACES.release(self)

    def _surface_scale(self) -> float:
        return max((screen.devicePixelRatio() for screen in QGuiApplication.screens()), default=1.0)

    def _use_fixed_geometry(self, scale: float) -> bool:
        if not self._fixed_geometry:
            return False
        if not self._frame_sized_fallback:
            return True
        if self._desk.width() <= 0 or self._desk.height() <= 0:
            return False
        try:
            needed = design_policy.surface_bytes(self._desk.width(), self._desk.height(), scale, 2)
        except design_policy.RenderLimit:
            return False
        other = design_policy.SURFACES.used - design_policy.SURFACES.reservations.get(self, 0)
        return other + needed <= design_policy.SURFACE_BYTES

    def _start(self, now: float, point=None) -> bool:
        """Starts the frame timer if it is not running, and says whether it did: the event that
        starts it draws the first frame itself rather than a timer interval later."""
        changed = False
        if point is not None:
            screen = QGuiApplication.screenAt(QPoint(round(point.x()), round(point.y())))
            if screen is not None and screen is not self.screen():
                self.setScreen(screen)
                changed = True
        self._clock_screen = self.screen()
        self._clock_refresh = refresh_rate(self) if divisor() == 1 else 0
        if self._timer.isActive():
            if changed:
                start_paced(self._timer, self)
            return False
        # A crossing whose artwork the budget omitted stays dark; the next one starts afresh.
        if self._budget.omitted and not self._budget.bind(self._clock_refresh, self._budget_key()):
            return False
        if self._budget.rate:
            self._budget.reset()
        # Read once per effect rather than every frame.
        self._reduced = system_reduced_motion()
        self._dark = system_dark()
        self._desk = desktop_box()
        self._displays = [(g.x() - self._desk.x(), g.y() - self._desk.y(), g.width(), g.height())
                          for g in (screen.geometry() for screen in QGuiApplication.screens())]
        self._ticked_at = now
        self._fixed_geometry_ready = False
        if self._using_fixed_geometry and not self._use_fixed_geometry(self._surface_scale()):
            # The desktop grew past the 32 MiB surface ceiling (for example, a HiDPI or
            # second display connected): release any idle desktop-sized surface before
            # falling back to frame-sized surfaces.
            self._using_fixed_geometry = False
            self._dirty_rect = QRect()
            self._hide_after_paint = False
            self.hide()
            self.resize(1, 1)
            design_policy.SURFACES.release(self)
        if self._budget.rate:
            start_paced(self._timer, self)
        return True

    def portal_peek(self, frame, candidate=None, expires_at=None):
        now = time.monotonic()
        self._portal_peek = (frame, candidate, expires_at if expires_at is not None else now+.25) if frame is not None and candidate else None
        if self._portal_peek is not None:
            self._start(now)
        if self._timer.isActive():
            self._tick()

    def portal_arrival(self, view):
        if self.player.arrival is not None and self.player.arrival.get('portal_view') is not None:
            self.player.arrival['portal_view'] = view

    def _display(self, at):
        """The display `at` is on, as (x, y, w, h) relative to the desktop, and `at` kept on it."""
        return effects.display_for(at, self._displays or [(0.0, 0.0, float(self._desk.width()), float(self._desk.height()))])

    def _relative(self, x: float, y: float):
        return (min(max(0.0, x - self._desk.x()), self._desk.width() - 1.0),
                min(max(0.0, y - self._desk.y()), self._desk.height() - 1.0))

    def _drain(self, now: float) -> None:
        """Pressure only arrives while the pointer pushes, so once it stops the push drains on its
        own clock, as the model's does, and the Player is fed the falling value every frame."""
        push = self._push
        elapsed, self._ticked_at = now - self._ticked_at, now
        if push is None or push["crossed"]:
            return
        if now - push["updated"] > STALE_SECONDS:
            push["pressure"] = max(0.0, push["pressure"] - elapsed / crossing.DECAY_SECONDS)
            push["index"] = min(push["index"], int(push["pressure"] * 4.0))
            self.player.push(now, push["region"]["kind"], push["region"], push["at"], push["pressure"], display=push["display"])
            if push["pressure"] <= 0.0:
                self.player.release()
                self._push = None

    def _clear_fixed(self) -> None:
        """Nothing to draw this frame: repaint the last frame's area clear, and once the player is
        done hide the window after that paint lands."""
        dirty, self._dirty_rect = self._dirty_rect, QRect()
        if not dirty.isNull():
            self.update(dirty)
        if not self.player.busy:
            self._timer.stop()
            self._hide_after_paint = not dirty.isNull()
            if dirty.isNull():
                self.hide()

    def _budget_key(self):
        """What the frame budget is for: the display, the effect and this crossing's compositions."""
        arrival = self.player.arrival
        return (id(getattr(self, '_clock_screen', None)), getattr(self._fx, 'id', None),
                id(self.player.depart), id(arrival), getattr(arrival.get('fx') if arrival else None, 'id', None))

    def _tick(self) -> None:
        started = time.perf_counter()
        if not self._budget.rate:
            if self._budget.omitted:
                self._hide_artwork()
            else:
                self.stop()
            return
        limited = self._budget.limit is not None
        if self._budget.bind(getattr(self, '_clock_refresh', 0), self._budget_key()) and limited:
            start_paced(self._timer, self)
        now = time.monotonic()
        try:
            self._drain(now)
            self._sync_cursor(now)
            peek = getattr(self, '_portal_peek', None)
            from core.portal_presentation import player_view
            pens = self.player.frames(now, self._fx, (float(self._desk.width()), float(self._desk.height()), "windows"),
                                      self._palette, self._reduced, self._dark, None,
                                      portal_view=player_view(peek, (self._desk.x(), self._desk.y())))
            if self._shake is not None:
                style, began, point = self._shake
                particle_pen = shake_effects.frame(style, now - began, point,
                                                   dark=self._dark, reduced=self._reduced)
                if particle_pen is None:
                    self._shake = None
                else:
                    pens.append(particle_pen)
            peek = getattr(self, '_portal_peek', None)
            if peek is not None and now < peek[2] and not self.player.busy:
                from core.portal_presentation import pens as portal_pens
                pens += portal_pens(peek[0], peek[1], (self._desk.x(), self._desk.y()), reduced=self._reduced)
        except Exception:
            self._fail("drawing")
            return
        box = union_bounds(pens, MARGIN)
        if box is None:
            self._pens = []
            if self._using_fixed_geometry:
                self._clear_fixed()
                return
            if not self.player.busy:
                self._timer.stop()
                design_policy.SURFACES.release(self)
            self.hide()
            return
        x0 = max(0, math.floor(box[0]))
        y0 = max(0, math.floor(box[1]))
        x1 = min(self._desk.width(), math.ceil(box[2]))
        y1 = min(self._desk.height(), math.ceil(box[3]))
        if x1 <= x0 or y1 <= y0:
            self._pens = []
            if self._using_fixed_geometry:
                self._clear_fixed()
                return
            if not self.player.busy:
                self._timer.stop()
                design_policy.SURFACES.release(self)
            self.hide()
            return
        self._pens = pens
        frame = QRect(self._desk.x() + x0, self._desk.y() + y0, x1 - x0, y1 - y0)
        scale = self._surface_scale()
        use_fixed = self._use_fixed_geometry(scale)
        surface = self._desk if use_fixed else frame
        try:
            design_policy.check_surfaces([(surface.width(), surface.height(), scale, 2)])
            design_policy.SURFACES.reserve(self, [(surface.width(), surface.height(), scale, 2)])
        except design_policy.RenderLimit:
            # This crossing's artwork is omitted; the next crossing binds afresh. A bare rate 0
            # without `omitted` was never reset, so every later crossing stayed dark.
            self._budget.rate = 0
            self._budget.omitted = True
            self._hide_artwork()
            return
        self._generation_elapsed = time.perf_counter() - started
        self._using_fixed_geometry = use_fixed
        if use_fixed:
            current = QRect(x0, y0, x1 - x0, y1 - y0)
            dirty = current.united(self._dirty_rect)
            self._dirty_rect = current
            self._offset = (0.0, 0.0)
            if not self._fixed_geometry_ready:
                # Resizing an ARGB XWayland window exposes uninitialised black pixels.
                self.setGeometry(self._desk)
                self._fixed_geometry_ready = True
            if self.isHidden():
                self.show()
            self._hide_after_paint = False
            edge_glow.keep_on_top(self)
            self.update(dirty)
            return
        self._dirty_rect = QRect()
        self._fixed_geometry_ready = False
        self._hide_after_paint = False
        self._offset = (float(x0), float(y0))
        if frame != self.geometry():
            self.setGeometry(frame)
        if self.isHidden():
            self.show()
        edge_glow.keep_on_top(self)
        self.update()

    @theme.qt_override
    def paintEvent(self, event) -> None:
        started = time.perf_counter()
        if not self._pens and not self._fixed_geometry:
            return
        painter = QPainter(self)
        try:
            if self._fixed_geometry:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
                painter.fillRect(event.rect(), QColor(0, 0, 0, 0))
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(-self._offset[0], -self._offset[1])
            if self._pens:
                replay(painter, self._pens)
        except Exception:
            painter.end()
            self._fail("replaying")
            return
        painter.end()
        if self._pens or self._using_fixed_geometry:
            if self._budget.observe(self._generation_elapsed + time.perf_counter() - started):
                if self._budget.rate:
                    start_paced(self._timer, self, max_rate=self._budget.limit)
                else:
                    self._hide_artwork()
        if self._hide_after_paint:
            self._hide_after_paint = False
            self.hide()

    def _fail(self, doing: str) -> None:
        if not self.failed:
            LOGGER.exception("Crossing effect %s failed while %s; the new effects are off until Beamer restarts", self._style, doing)
        self.failed = True
        self.stop()
        if self._on_failure is not None:
            self._on_failure()
