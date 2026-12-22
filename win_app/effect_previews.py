"""The Design page's pictures of the crossing styles: a still for each tile at the place the page's
Show at chooses, played on from while the pointer is over it, drawn from effects.preview_scene, the
same loop the Mac's Design page plays, replayed by the overlay's own `replay`."""

from __future__ import annotations

import logging
import time
import math

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

import edge_glow
from core import effects, design_policy, shake_effects
from core import custom_colours
from core.i18n import N_, tr
from frame_clock import PREVIEW_MAX_RATE, frame_interval_ms, frame_timer, start_paced
import motion
import theme
import tokens
from effect_overlay import replay, system_reduced_motion

LOGGER = logging.getLogger(__name__)

# One effect layer, reused while the preview's size holds, rather than a new image every frame.
_LAYERS = {}
_SHADOWS = {}
class _SurfaceCache:
    pass


_SURFACE_CACHE = _SurfaceCache()
STILL_HEIGHT = 56
# Marked here, translated when drawn, so a language chosen after import still applies.
_SCREEN_NAMES = {"mac": N_("This PC"), "windows": N_("Paired screen")}
# A specimen tile: the share of each side its marks fade over, how far below them their shadow
# falls and how much darker than the card it is (QColor.darker), and the seam tick's length, in px.
FEATHER = 0.1
SHADOW_DROP = 1.0
SHADOW_DEPTH = 125
SEAM_TICK = 10
# A pointer passing over tiles on its way elsewhere leaves the tiles it crosses still.
HOVER_INTENT_S = 0.1


def _still_view_rect(*args, **kwargs) -> QRectF:
    view = effects.still_view(*args, **kwargs)
    return QRectF(view) if isinstance(view, QRectF) else QRectF(*view)


class DesignPreviewFrame(QWidget):
    def __init__(self, *pictures):
        super().__init__()
        self.pictures = pictures

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        height = max(1, round(self.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
        for picture in self.pictures:
            if picture.height() != height:
                picture.setFixedHeight(height)


class ShakeStill(QWidget):
    """A sample of the native shake overlay, rendered by its production particle function."""

    def __init__(self, style: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.animation = style
        self.playing_since = None
        self._frame_budget = design_policy.FrameBudget(preview=True)
        self.setFixedHeight(180)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_style(self, style: str) -> None:
        if self.animation != style:
            self.animation = style
            self.update()

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.colour("well")))
        elapsed = (min(max(0.0, time.monotonic() - self.playing_since), shake_effects.DURATION - 0.01)
                   if self.playing_since is not None and not system_reduced_motion() else 0.35)
        pen = shake_effects.frame(self.animation, elapsed, (self.width() / 2, self.height() / 2),
                                  dark=theme.is_dark())
        if pen is not None:
            replay(painter, [pen])
        painter.translate(self.width() / 2, self.height() / 2)
        painter.setPen(QPen(QColor("#ffffff"), 1.0))
        painter.setBrush(QColor("#111111"))
        painter.drawPath(_pointer_path(10.0))
        painter.end()


def on_screen(widget: QWidget) -> bool:
    """Whether any of `widget` can be seen: shown in a window that is not minimised, and not
    scrolled out of its page."""
    return widget.isVisible() and not widget.window().isMinimized() and not widget.visibleRegion().isEmpty()


def _pointer_path(size: float) -> QPainterPath:
    """An arrow pointer `size` tall with its tip at the origin."""
    path = QPainterPath()
    for index, (x, y) in enumerate(effects.PREVIEW_POINTER):
        (path.lineTo if index else path.moveTo)(x * size, y * size)
    path.closeSubpath()
    return path


def paint_scene(painter: QPainter, rect: QRectF, view: QRectF, scene: dict, pointer_size: float, labels: bool) -> None:
    """Draws the `view` part of a preview_scene (in scene points) into `rect`, scaled to fit and
    centred: the screens, then the pens, then the pointer, then the notch, the order the scene
    asks for."""
    scale = min(rect.width() / view.width(), rect.height() / view.height())
    width, height = view.width(), view.height()
    left = rect.x() + (rect.width() - width * scale) / 2.0
    top = rect.y() + (rect.height() - height * scale) / 2.0
    ratio = painter.device().devicePixelRatioF() if painter.device() is not None else 1.0
    size = (int(width * scale * ratio) + 1, int(height * scale * ratio) + 1, ratio)
    design_policy.check_surfaces([(size[0], size[1], 1.0, 4)])
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    local_transform = painter.transform()
    painter.setClipRect(QRectF(left, top, width * scale, height * scale))
    painter.translate(left, top)
    painter.scale(scale, scale)
    painter.translate(-view.x(), -view.y())
    radius = tokens.RADIUS["field"] / scale
    seam = scene.get("seam")
    if seam is None and len(scene["screens"]) == 2:
        first, second = scene["screens"]
        seam = ((first[0] + first[2], first[1], first[0] + first[2], first[1] + first[3])
                if first[1] == second[1] else
                (first[0], max(first[1], second[1]), first[0] + first[2], max(first[1], second[1])))
    for x, y, w, h, os_name in scene["screens"]:
        crossing = len(scene["screens"]) == 2
        if crossing:
            painter.setPen(QPen(QColor(theme.colour("edge")), 2.0 / scale))
            fill = "well" if os_name == "mac" else ("rule" if theme.is_dark() else "well")
            painter.setBrush(QColor(theme.colour(fill)))
            path = _monitor_path((x, y, w, h), view, seam, tokens.RADIUS["field"] * 4)
            if path is not None:
                painter.drawPath(path)
        else:
            painter.setPen(QPen(QColor(theme.colour("rule")), 1.0 / scale))
            ground = theme.colour("ground") if "seam" in scene else effects.PREVIEW_TILE_GROUND
            painter.setBrush(QColor(ground))
            screen = QRectF(x, y, w, h)
        if not labels and not crossing:
            screen = screen.intersected(view).adjusted(1 / scale, 1 / scale, -1 / scale, -1 / scale)
        if not crossing:
            painter.drawRoundedRect(screen, radius, radius)
        if labels:
            painter.setPen(QColor(theme.colour("ink_3")))
            painter.setFont(theme.eyebrow_font())
            shown = QRectF(x, y, w, h).intersected(view)
            painter.save()
            painter.translate(shown.x(), shown.y())
            painter.scale(1.0 / scale, 1.0 / scale)
            # The notch and its effect fill the screen's top edge, so the name sits at the lower
            # left as it does for Edge.
            caption = QRectF(10, shown.height() * scale - 26, shown.width() * scale - 20, 18)
            painter.drawText(caption, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft,
                             tr(_SCREEN_NAMES[os_name]) if os_name in _SCREEN_NAMES else "")
            painter.restore()
    if seam is not None:
        _paint_scene_seam(painter, seam, view, scale)
    if scene["notch"] is not None:
        _paint_notch(painter, scene)
    # The effects draw on their own layer, as the overlay does over the desktop, so "lighter"
    # adds to the effect's own light rather than to the screens drawn under it.
    if not scene["pens"]:
        _paint_pointer(painter, scene, scale, pointer_size)
        painter.restore()
        return
    layer = _LAYERS.get(size)
    if layer is None:
        design_policy.SURFACES.reserve(_SURFACE_CACHE, [(size[0], size[1], 1.0, 2)])
        _LAYERS.clear()
        _SHADOWS.clear()
        layer = _LAYERS[size] = QImage(size[0], size[1], QImage.Format.Format_ARGB32_Premultiplied)
        layer.setDevicePixelRatio(ratio)
    layer.fill(Qt.GlobalColor.transparent)
    layer_painter = QPainter(layer)
    layer_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    layer_painter.scale(scale, scale)
    layer_painter.translate(-view.x(), -view.y())
    try:
        replay(layer_painter, scene["pens"])
    finally:
        layer_painter.end()
    painter.save()
    painter.setTransform(local_transform)
    painter.translate(left, top)
    if "seam" in scene:
        _feather(layer, width * scale, height * scale)
        painter.drawImage(0, SHADOW_DROP, _shadow(layer))
    painter.drawImage(0, 0, layer)
    if scene.get("seam") is not None:
        painter.translate(-left, -top)
        _paint_seam_tick(painter, scene["seam"], view, scale, QPointF(left, top))
    painter.restore()
    _paint_pointer(painter, scene, scale, pointer_size)
    painter.restore()


def _monitor_path(screen, view, seam, radius):
    x, y, width, height = screen[:4]
    left, top, right, bottom = x, y, x + width, y + height
    radius = min(radius, (right - left) / 4, (bottom - top) / 4)
    rounded = {"top_left": True, "top_right": True, "bottom_right": True, "bottom_left": True}
    if seam is not None:
        x0, y0, x1, y1 = seam
        if x0 == x1:
            if abs(right - x0) < 0.01:
                rounded["top_right"] = rounded["bottom_right"] = False
            elif abs(left - x0) < 0.01:
                rounded["top_left"] = rounded["bottom_left"] = False
        elif abs(top - y0) < 0.01 and abs(top - y1) < 0.01:
            rounded["top_left"] = rounded["top_right"] = False
        elif abs(bottom - y0) < 0.01 and abs(bottom - y1) < 0.01:
            rounded["bottom_left"] = rounded["bottom_right"] = False

    path = QPainterPath()
    path.moveTo(left + (radius if rounded["top_left"] else 0), top)
    path.lineTo(right - (radius if rounded["top_right"] else 0), top)
    if rounded["top_right"]:
        path.quadTo(right, top, right, top + radius)
    path.lineTo(right, bottom - (radius if rounded["bottom_right"] else 0))
    if rounded["bottom_right"]:
        path.quadTo(right, bottom, right - radius, bottom)
    path.lineTo(left + (radius if rounded["bottom_left"] else 0), bottom)
    if rounded["bottom_left"]:
        path.quadTo(left, bottom, left, bottom - radius)
    path.lineTo(left, top + (radius if rounded["top_left"] else 0))
    if rounded["top_left"]:
        path.quadTo(left, top, left + radius, top)
    path.closeSubpath()
    return path


def _feather(layer: QImage, width: float, height: float) -> None:
    """Fades `layer` out over FEATHER of each side, so a specimen whose marks run past its view
    thins away into the card rather than stopping at a cut edge."""
    painter = QPainter(layer)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    for end in (QPointF(width, 0), QPointF(0, height)):
        ramp = QLinearGradient(QPointF(0, 0), end)
        ramp.setColorAt(0.0, QColor(0, 0, 0, 0))
        ramp.setColorAt(FEATHER, QColor(0, 0, 0, 255))
        ramp.setColorAt(1.0 - FEATHER, QColor(0, 0, 0, 255))
        ramp.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(QRectF(0, 0, width, height), ramp)
    painter.end()


def _shadow(layer: QImage) -> QImage:
    """The faint shadow a specimen casts on its card: the marks' shape, softened by a pixel, in the
    card colour taken a step down, so the marks lift off the card in Light. On the near-black Dark
    card it all but vanishes, as additive light needs nothing under it."""
    key = (layer.width(), layer.height(), layer.devicePixelRatio())
    shadow = _SHADOWS.get(key)
    if shadow is None:
        _SHADOWS.clear()
        shadow = _SHADOWS[key] = QImage(layer.size(), QImage.Format.Format_ARGB32_Premultiplied)
        shadow.setDevicePixelRatio(layer.devicePixelRatio())
    shadow.fill(Qt.GlobalColor.transparent)
    painter = QPainter(shadow)
    painter.setOpacity(0.35)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (0, 0)):
        painter.drawImage(QPointF(dx * 0.75, dy * 0.75), layer)
    painter.setOpacity(1.0)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(shadow.rect(), QColor(theme.colour("ground")).darker(SHADOW_DEPTH))
    painter.end()
    return shadow


def _paint_seam_tick(painter: QPainter, seam, view: QRectF, scale: float, origin: QPointF) -> None:
    """The crossing as one short rule where the seam leaves the bottom of the view (the left, for
    the notch's level seam), in the card's quietest ink, on whole pixels so it stays a hairline."""
    x0, y0, x1, _y1 = seam
    painter.setPen(QPen(QColor(theme.colour("ink_2")), 1.0))
    if x0 == x1:
        x = math.floor(origin.x() + (x0 - view.x()) * scale) + 0.5
        bottom = math.floor(origin.y() + view.height() * scale)
        painter.drawLine(QPointF(x, bottom - SEAM_TICK), QPointF(x, bottom - 1))
    else:
        y = math.floor(origin.y() + (y0 - view.y()) * scale) + 0.5
        left = math.ceil(origin.x())
        painter.drawLine(QPointF(left, y), QPointF(left + SEAM_TICK - 1, y))


def _paint_scene_seam(painter: QPainter, seam, view: QRectF, scale: float) -> None:
    """Draw the monitor boundary through the visible part of the crossing seam, in the monitor
    frames' own edge colour and width (as on the Mac): the 1.5.x quiet rule, painted over both
    frames, hid the boundary in the light palette, so the two monitors read as one panel."""
    x0, y0, x1, y1 = seam
    painter.setPen(QPen(QColor(theme.colour("edge")), 2.0 / scale))
    # A 2 px pen is centred on a pixel boundary so it fills two whole pixels; centred on a pixel
    # (the 1 px rule's snap) it smeared antialiased over three.
    if x0 == x1:
        x = view.x() + round((x0 - view.x()) * scale) / scale
        top, bottom = max(view.y(), min(y0, y1)), min(view.bottom(), max(y0, y1))
        if bottom > top:
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))
    else:
        y = view.y() + round((y0 - view.y()) * scale) / scale
        left, right = max(view.x(), min(x0, x1)), min(view.right(), max(x0, x1))
        if right > left:
            painter.drawLine(QPointF(left, y), QPointF(right, y))


def _paint_pointer(painter: QPainter, scene: dict, scale: float, pointer_size: float) -> None:
    if scene["pointer"] is not None:
        px, py, _os = scene["pointer"]
        painter.save()
        painter.translate(px, py)
        painter.scale(1.0 / scale, 1.0 / scale)
        arrow = _pointer_path(pointer_size)
        painter.setPen(QPen(QColor("#000000"), 1.2 * pointer_size / 18.0,
                            Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QColor("#ffffff"))
        painter.drawPath(arrow)
        painter.restore()


def _paint_notch(painter: QPainter, scene: dict) -> None:
    nx, ny, nw, nh, nr = scene["notch"]
    notch = QPainterPath()
    notch.addRoundedRect(QRectF(nx, ny - nr, nw, nh + nr), nr, nr)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#000000"))
    painter.drawPath(notch)


class EffectStill(QWidget):
    """A crossing tile holds its canonical mid-crossing frame, then plays the full timeline on hover."""

    def __init__(self, effect_id: str, palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.effect_id = effect_id
        self.palette = (custom_colours.Palette(palette, palette.angle)
                        if getattr(palette, "angle", None) is not None else tuple(palette))
        self.place = "edge"
        self.pace = 1.0
        self.effect_size = "medium"
        self.effect_size_fraction = None
        self._image = None
        self._still_failed = False
        self.playing_since = None
        self._frame_budget = design_policy.FrameBudget(preview=True)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.destroyed.connect(lambda: design_policy.SURFACES.release(self))

    @theme.qt_override
    def hideEvent(self, event):
        self.playing_since = None
        self._image = None
        design_policy.SURFACES.release(self)
        super().hideEvent(event)

    @theme.qt_override
    def hasHeightForWidth(self) -> bool:
        return True

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        return max(1, round(width / 2))

    @theme.qt_override
    def sizeHint(self):
        return QSize(STILL_HEIGHT * 2, STILL_HEIGHT)

    def set_palette(self, palette) -> None:
        angle = getattr(palette, "angle", None)
        old_angle = getattr(self.palette, "angle", None)
        if tuple(palette) != tuple(self.palette) or angle != old_angle:
            self.palette = custom_colours.Palette(palette, angle) if angle is not None else tuple(palette)
            self._image = None
            self.update()

    def set_place(self, place: str) -> None:
        if place != self.place:
            self.place = place
            self._image = None
            self.update()

    def set_pace(self, pace: float) -> None:
        # The still is the same frame of the effect at every Length (effects.still_time), so its
        # picture stands; only playing it reads the pace, and redrawing every tile at each step of
        # the slider was most of the page's lag.
        self.pace = pace

    def set_effect_size(self, size: str, fraction: float | None = None) -> None:
        if (size, fraction) != (self.effect_size, self.effect_size_fraction):
            self.effect_size = size
            self.effect_size_fraction = fraction
            self._image = None
            self.update()

    def refresh_colours(self) -> None:
        # A cached image, not a live paint: without this an appearance switch leaves it showing
        # the old palette until something else invalidates the cache.
        self._image = None

    def _stop_preview(self) -> None:
        self._frame_budget.rate = 0
        self.playing_since = None
        self._image = None
        design_policy.SURFACES.release(self)

    def _resolved_switch_effect(self):
        key = (self.effect_id, self.crossing_style)
        if key != getattr(self, '_switch_effect_key', None):
            self._switch_effect_value = effects.switch_effect(self.effect_id, self.crossing_style)
            self._switch_effect_key = key
        return self._switch_effect_value

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        started = time.perf_counter()
        if self._still_failed:
            return
        # Exhausted playback keeps the bounded resting specimen available.
        elapsed = (None if self.playing_since is None or not self._frame_budget.rate
                   else time.monotonic() - self.playing_since)
        reduced = system_reduced_motion()
        live = elapsed is not None and elapsed >= 0.0 and not reduced
        t = effects.preview_time(self._still_time(), elapsed, reduced=reduced,
                                 switch=isinstance(self, SwitchStill) or getattr(self, "switching", False))
        if live:
            try:
                surfaces = [(self.width(), self.height(), self.devicePixelRatioF(), 1)]
                if self._image is not None:
                    surfaces.append((self._image.width(), self._image.height(), 1.0, 1))
                design_policy.SURFACES.reserve(self, surfaces)
            except design_policy.RenderLimit:
                self._stop_preview()
                self.update()
                return
            painter = QPainter(self)
            try:
                self._paint_still(painter, t, still=False)
            except design_policy.RenderLimit:
                self._frame_budget.rate = 0
            except Exception:
                LOGGER.exception("Could not draw crossing effect %s", self.effect_id)
                self._frame_budget.rate = 0
            finally:
                painter.end()
            if self._frame_budget.rate:
                self._frame_budget.observe(time.perf_counter() - started)
            if not self._frame_budget.rate:
                self._stop_preview()
                self.update()
                return
            return
        ratio = self.devicePixelRatioF()
        size = QSize(math.ceil(self.width() * ratio), math.ceil(self.height() * ratio))
        try:
            design_policy.check_surfaces([(size.width(), size.height(), 1.0, 4)])
            surfaces = [(size.width(), size.height(), 1.0, 2)]
            if self._image is not None and self._image.size() != size:
                surfaces.append((self._image.width(), self._image.height(), 1.0, 1))
            design_policy.SURFACES.reserve(self, surfaces)
        except design_policy.RenderLimit:
            self._still_failed = True
            self._stop_preview()
            return
        if self._image is None or self._image.size() != size or self._image.devicePixelRatio() != ratio:
            self._image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
            design_policy.SURFACES.reserve(self, [(size.width(), size.height(), 1.0, 2)])
            self._image.setDevicePixelRatio(ratio)
            self._image.fill(Qt.GlobalColor.transparent)
            image_painter = QPainter(self._image)
            try:
                self._paint_still(image_painter, t, still=True)
            except design_policy.RenderLimit:
                self._still_failed = True
                self._frame_budget.rate = 0
            except Exception:
                LOGGER.exception("Could not draw the still of crossing effect %s", self.effect_id)
                self._still_failed = True
                self._frame_budget.rate = 0
            finally:
                image_painter.end()
            if self._still_failed:
                self._stop_preview()
                return
        painter = QPainter(self)
        painter.drawImage(0, 0, self._image)
        painter.end()

    def _paint_still(self, painter: QPainter, t: float, still: bool = False) -> None:
        view = _still_view_rect(self.effect_id, self.place, self.effect_size, self.pace,
                                self.effect_size_fraction, resting=still)
        scene = effects.preview_still_scene(effects.preview_effect(self.effect_id), t, self.place, self.palette,
                                            system_reduced_motion(), theme.is_dark(), self.pace, self.effect_size,
                                            live=not still, view_width=view.width(),
                                            effect_size_fraction=self.effect_size_fraction, halves=still,
                                            view_scale=min(self.width() / view.width(), self.height() / view.height()))
        paint_scene(painter, QRectF(self.rect()), view, scene, 11.0, labels=False)

    def _still_time(self) -> float:
        return effects.still_time(self.effect_id, self.place, self.effect_size, self.pace,
                                  self.effect_size_fraction)


class SwitchStill(EffectStill):
    """A Switch tile's picture: what a switch plays for `choice` beside the crossing style, round a
    still pointer, part-way through."""

    def __init__(self, choice: str, crossing_style: str, palette, parent: QWidget | None = None) -> None:
        super().__init__(choice, palette, parent)
        self.crossing_style = crossing_style

    def set_crossing_style(self, style: str) -> None:
        if style != self.crossing_style:
            self.crossing_style = style
            self._image = None
            self.update()

    def _paint_still(self, painter: QPainter, t: float, still: bool = False) -> None:
        fx = self._resolved_switch_effect()
        view = _still_view_rect(fx, "switch", self.effect_size, self.pace,
                                self.effect_size_fraction, resting=still)
        scene = effects.preview_still_scene(fx, t, "switch", self.palette, reduced=system_reduced_motion(),
                                            dark=theme.is_dark(), pace=self.pace, effect_size=self.effect_size,
                                            live=not still, view_width=view.width(),
                                            effect_size_fraction=self.effect_size_fraction,
                                            view_scale=min(self.width() / view.width(), self.height() / view.height()))
        paint_scene(painter, QRectF(self.rect()), view, scene, 11.0, labels=False)

    def _still_time(self) -> float:
        return effects.still_time(self._resolved_switch_effect(), "switch",
                                  self.effect_size, self.pace, self.effect_size_fraction)


class LibraryPreview(EffectStill):
    """The full crossing stage, or a local specimen for a catalogue tile."""
    def __init__(self, effect_id, palette, parent=None, *, specimen=False):
        super().__init__(effect_id, palette, parent)
        self.specimen = specimen
        self.switching = False
        self.crossing_style = effect_id
        self.setFixedHeight(180)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @theme.qt_override
    def hasHeightForWidth(self):
        return False

    def set_effect(self, effect_id, crossing_style, switching):
        if (effect_id, crossing_style, switching) != (self.effect_id, self.crossing_style, self.switching):
            self.effect_id, self.crossing_style, self.switching = effect_id, crossing_style, switching
            self._image = None
            self._still_failed = False
            self.update()

    def _paint_still(self, painter, t, still=False):
        if not self.switching and self.place == "notch" and self.effect_id in ("glow", "beam"):
            self._paint_notch_specimen(painter, t, still)
            return
        if self.specimen:
            paint = SwitchStill._paint_still if self.switching else EffectStill._paint_still
            paint(self, painter, t, still)
            return
        if self.switching:
            fx = self._resolved_switch_effect()
            place = "switch"
        else:
            fx = effects.preview_effect(self.effect_id)
            place = self.place
        view = _still_view_rect(fx, place, self.effect_size, self.pace,
                                self.effect_size_fraction, resting=still)
        view = self._stage_view(painter, view)
        scene = effects.preview_still_scene(
            fx, t, place, self.palette, reduced=system_reduced_motion(), dark=theme.is_dark(),
            pace=self.pace, effect_size=self.effect_size, live=not still, view_width=view.width(),
            effect_size_fraction=self.effect_size_fraction, halves=still,
            view_scale=min(self.width() / view.width(), self.height() / view.height()))
        paint_scene(painter, QRectF(self.rect()), view, scene, 11.0, labels=not self.specimen)

    def _stage_view(self, painter, view):
        if self.specimen:
            return view
        painter.fillRect(self.rect(), QColor(theme.colour("well")))
        # Reveal more of each screen on a wide window while keeping the effect's own proportions.
        extra = max(0, self.width() * view.height() / max(1, self.height()) - view.width()) / 2
        return view.adjusted(-extra, 0, extra, 0)

    def _paint_notch_specimen(self, painter, t, still):
        # Classic notch feedback is macOS-owned. This is a preview specimen, using the same
        # 185 × 32 notch and 10-point side / 9-point depth growth, never a Windows overlay.
        view = _still_view_rect(self.effect_id, self.place, self.effect_size, self.pace,
                                self.effect_size_fraction, resting=still)
        view = self._stage_view(painter, view)
        sample_time = max(t, effects._P_CROSS + 0.25) if still else t
        scene = effects.preview_scene(effects.preview_effect(self.effect_id), sample_time, "notch", self.palette,
                                           reduced=system_reduced_motion(), dark=theme.is_dark(),
                                           pace=self.pace, effect_size=self.effect_size,
                                           effect_size_fraction=self.effect_size_fraction)
        nx, ny, nw, nh, nr = scene["notch"]
        pen = effects.Pen()
        gradient = pen.createLinearGradient(nx, ny, nx + nw, ny + nh)
        for index, colour in enumerate(self.palette):
            gradient.addColorStop(index / max(1, len(self.palette) - 1), colour)
        pen.strokeStyle = gradient
        pen.lineWidth = 18.0 if self.effect_id == "glow" else 4.0
        pen.globalAlpha = 1.0 if still else .75 + .25 * math.cos(t * 3)
        effects.round_rect(pen, nx - 5, ny - nr, nw + 10, nh + nr + 4.5, nr + 4.5)
        pen.stroke()
        pen = effects._clipped(pen, scene["screens"][0][:4])
        if pen is not None:
            pen.on_pc = False
            scene["pens"].append(pen)
        paint_scene(painter, QRectF(self.rect()), view, scene, 11.0, labels=not self.specimen)
        scale = min(self.width() / view.width(), self.height() / view.height())
        left = (self.width() - view.width() * scale) / 2 - view.x() * scale
        top = (self.height() - view.height() * scale) / 2 - view.y() * scale
        x, y, width, height, radius = scene["notch"]
        notch = QRectF(left + x * scale, top + y * scale, width * scale, height * scale)
        path = QPainterPath()
        path.addRoundedRect(notch.adjusted(-2, -2, 2, 2), radius * scale + 2, radius * scale + 2)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.effect_id == "glow":
            for line_width, alpha in ((12, 45), (7, 100), (3, 240)):
                colour = QColor(self.palette[0])
                colour.setAlpha(alpha)
                painter.setPen(QPen(colour, line_width))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
        else:
            base = QColor(self.palette[0])
            base.setAlpha(200)
            painter.setPen(QPen(base, 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            phase = (sample_time - effects._P_CROSS) / effects.PREVIEW_LOOP_S % 1.0
            beam = QPainterPath()
            beam.moveTo(notch.left() + notch.width() * phase, notch.bottom() - 1)
            beam.lineTo(min(notch.right(), notch.left() + notch.width() * (phase + .3)), notch.bottom() - 1)
            painter.setPen(QPen(QColor(self.palette[-1]), 6, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap))
            painter.drawPath(beam)
        painter.restore()

    def _still_time(self):
        return SwitchStill._still_time(self) if self.switching else super()._still_time()


class TileHover(QObject):
    """The one tile under the pointer plays its animation and settles back to its still when the
    pointer leaves; under Reduce Motion it keeps its still. An effect's still plays on from the
    frame it shows, and Glow and Beam from their held push, so a tile starts without a jump."""

    def __init__(self, loop: edge_glow.PreviewLoop, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.loop = loop
        self._pictures: dict = {}
        self.current = None
        self._timer = frame_timer(self, self._tick, max_rate=PREVIEW_MAX_RATE)

    def track(self, tile: QWidget, picture: QWidget) -> None:
        self._pictures[tile] = picture
        tile.installEventFilter(self)

    @theme.qt_override
    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Enter and watched in self._pictures:
            self.enter(self._pictures[watched])
        elif kind == QEvent.Type.Leave and watched in self._pictures and self._pictures[watched] is self.current:
            self.stop()
        return False

    def enter(self, picture: QWidget, *, immediate=False) -> None:
        if picture is self.current:
            return
        self.stop()
        self.current = picture
        budget = getattr(picture, "_frame_budget", None)
        if budget is not None:
            budget.reset()
        if system_reduced_motion():
            return
        if isinstance(picture, edge_glow.GlowPreview):
            self.loop.hover(picture)
            return
        picture.playing_since = time.monotonic() + (0 if immediate else HOVER_INTENT_S)
        if immediate:
            picture.update()
        start_paced(self._timer, picture, PREVIEW_MAX_RATE)

    def stop(self) -> None:
        picture, self.current = self.current, None
        self._timer.stop()
        if picture is None:
            return
        played = (self.loop.hovered is picture and self.loop.playing(picture)) or (
            getattr(picture, "playing_since", None) is not None and time.monotonic() > picture.playing_since
        )
        shot = motion.snapshot(picture) if played else None
        if isinstance(picture, edge_glow.GlowPreview):
            self.loop.hover(None)
        else:
            picture.playing_since = None
            picture.update()
        motion.fade_from(picture, shot)

    def _tick(self) -> None:
        budget = getattr(self.current, "_frame_budget", None)
        if budget is not None and not budget.rate:
            self._timer.stop()
            return
        if budget is not None:
            interval = frame_interval_ms(self.current, budget.rate)
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)
        if self.current is not None and on_screen(self.current):
            self.current.update()
        else:
            self.stop()
