"""Persistent native Copy destinations, including proven XWayland placement."""
from PySide6.QtCore import Qt, QTimer, QRectF
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget, QLabel, QPushButton, QHBoxLayout

from core import pinned_portal
from core.fx_two_portals import BLUE, ORANGE
from core.i18n import tr
from phone_zone_qt import displays, local_regular_paths
import theme

_WAYLAND_PLACEMENT = False


def placement_available(platform=None):
    backend = (platform or QApplication.platformName()).lower()
    return backend in ("windows", "xcb") or backend.startswith('wayland') and _WAYLAND_PLACEMENT


def xwayland_candidate():
    from pinned_portal_x11 import environment_available
    return QApplication.platformName().lower().startswith('wayland') and environment_available()


def create_target(policy, config, hide):
    if xwayland_candidate():
        from pinned_portal_x11 import PinnedPortalProxy
        def support(value):
            global _WAYLAND_PLACEMENT
            _WAYLAND_PLACEMENT = value
        return PinnedPortalProxy(policy, config, hide, on_support=support)
    return PinnedPortalTarget(policy, config, hide)


def _tab_qpath(rect, edge, radius=6.0):
    x = float(rect.x())
    y = float(rect.y())
    w = float(rect.width())
    h = float(rect.height())
    r = max(0.0, min(float(radius), w / 2.0, h / 2.0))
    tl = r if edge in ("right", "bottom") else 0.0
    tr_r = r if edge in ("left", "bottom") else 0.0
    br = r if edge in ("left", "top") else 0.0
    bl = r if edge in ("right", "top") else 0.0

    path = QPainterPath()
    path.moveTo(x + tl, y)
    path.lineTo(x + w - tr_r, y)
    if tr_r > 0:
        path.arcTo(QRectF(x + w - 2.0 * tr_r, y, 2.0 * tr_r, 2.0 * tr_r), 90.0, -90.0)
    path.lineTo(x + w, y + h - br)
    if br > 0:
        path.arcTo(QRectF(x + w - 2.0 * br, y + h - 2.0 * br, 2.0 * br, 2.0 * br), 0.0, -90.0)
    path.lineTo(x + bl, y + h)
    if bl > 0:
        path.arcTo(QRectF(x, y + h - 2.0 * bl, 2.0 * bl, 2.0 * bl), 270.0, -90.0)
    path.lineTo(x, y + tl)
    if tl > 0:
        path.arcTo(QRectF(x, y, 2.0 * tl, 2.0 * tl), 180.0, -90.0)
    path.closeSubpath()
    return path


class _Portal(QWidget):
    def __init__(self, adapter):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.adapter = adapter
        self.setObjectName("pinned_portal")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(10, 0, 4, 0)
        self._layout.setSpacing(4)
        self.label = QLabel(self)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setMinimumWidth(0)
        self.label.setWordWrap(True)
        self.label.setStyleSheet("color: transparent; background: transparent;")
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._layout.addWidget(self.label, 1)
        self.hide_button = QPushButton(tr("Hide"), self)
        self.hide_button.setAccessibleName(tr("Hide pinned portal"))
        self.hide_button.setMinimumSize(44, 44)
        self.hide_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide_button.setStyleSheet(
            "QPushButton { color: #efeee6; background: transparent; border: none; font-size: 11px; font-weight: 500; }"
        )
        self.hide_button.clicked.connect(adapter.hide)
        self._layout.addWidget(self.hide_button)

    @theme.qt_override
    def enterEvent(self, event):
        set_hovered = getattr(self.adapter, "set_hovered", None)
        if callable(set_hovered):
            set_hovered(True)
        super().enterEvent(event)

    @theme.qt_override
    def leaveEvent(self, event):
        set_hovered = getattr(self.adapter, "set_hovered", None)
        if callable(set_hovered):
            set_hovered(False)
        super().leaveEvent(event)

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        # Alpha-zero corners of a layered Windows surface pass native drop hit testing through.
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect())
        width = float(rect.width())
        height = float(rect.height())
        edge = getattr(self.adapter, "edge", "right")
        state = getattr(self.adapter, "state_name", "ready")
        arrival = bool(getattr(self.adapter, "arrival", False) or state == "arrival")
        unavailable = not arrival and state in ("unavailable", "refused")
        active = bool(getattr(self.adapter, "candidate", False) or getattr(self.adapter, "hovered", False))

        spine = float(pinned_portal.SPINE_WIDTH)
        well_w = float(getattr(self.adapter, "well_width", pinned_portal.ACTION_WELL_WIDTH))
        spine_left = spine if edge == "left" else 0.0
        spine_right = spine if edge == "right" else 0.0
        spine_top = spine if edge == "top" else 0.0
        spine_bottom = spine if edge == "bottom" else 0.0

        painter.save()
        clip_path = _tab_qpath(rect, edge, pinned_portal.CORNER_RADIUS)
        painter.setClipPath(clip_path)

        bg_hex = "#20140a" if arrival else ("#181c1e" if active else "#141614")
        painter.fillRect(rect, QColor(bg_hex))

        well_x = max(spine_left, width - spine_right - well_w)
        inner_h = max(0.0, height - spine_top - spine_bottom)
        painter.fillRect(QRectF(well_x, spine_top, well_w, inner_h), QColor("#1a1c18"))
        painter.fillRect(QRectF(well_x, spine_top, 1.0, inner_h), QColor("#2a2b26"))

        if arrival:
            spine_fill, spine_seam = ORANGE, "#ffb34c"
        elif unavailable:
            spine_fill, spine_seam = "#f2b544", "#f2b544"
        elif active:
            spine_fill, spine_seam = "#5fd4f4", "#5fd4f4"
        else:
            spine_fill, spine_seam = BLUE, "#5fd4f4"

        if edge == "left":
            painter.fillRect(QRectF(0.0, 0.0, spine, height), QColor(spine_fill))
            painter.fillRect(QRectF(spine - 1.0, 0.0, 1.0, height), QColor(spine_seam))
        elif edge == "top":
            painter.fillRect(QRectF(0.0, 0.0, width, spine), QColor(spine_fill))
            painter.fillRect(QRectF(0.0, spine - 1.0, width, 1.0), QColor(spine_seam))
        elif edge == "bottom":
            painter.fillRect(QRectF(0.0, height - spine, width, spine), QColor(spine_fill))
            painter.fillRect(QRectF(0.0, height - spine, width, 1.0), QColor(spine_seam))
        else:
            painter.fillRect(QRectF(width - spine, 0.0, spine, height), QColor(spine_fill))
            painter.fillRect(QRectF(width - spine, 0.0, 1.0, height), QColor(spine_seam))

        painter.restore()

        if arrival:
            border_hex = "#ffb34c"
        elif unavailable:
            border_hex = "#f2b544"
        elif active:
            border_hex = "#5fd4f4"
        else:
            border_hex = "#6e6f66"
        border_path = _tab_qpath(
            rect.adjusted(0.5, 0.5, -0.5, -0.5),
            edge,
            max(0.0, pinned_portal.CORNER_RADIUS - 0.5),
        )
        painter.setPen(QPen(QColor(border_hex), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(border_path)

        cap_w = max(34.0, well_w - 12.0)
        cap_h = 24.0
        cap_rect = QRectF(
            well_x + (well_w - cap_w) / 2.0,
            spine_top + (inner_h - cap_h) / 2.0,
            cap_w,
            cap_h,
        )
        painter.setBrush(QColor("#272924" if active else "#1f201c"))
        painter.setPen(QPen(QColor("#efeee6" if active else "#6e6f66"), 1.0))
        painter.drawRoundedRect(cap_rect, 4.0, 4.0)

        body_x = spine_left + 10.0
        body_w = max(0.0, well_x - body_x - 8.0)
        center_y = spine_top + inner_h / 2.0
        led_y = center_y - 8.0

        if unavailable:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#f2b544"), 1.5))
            painter.drawEllipse(QRectF(body_x + 0.5, led_y - 3.5, 7.0, 7.0))
            status_colour = QColor("#f2b544")
        else:
            status_colour = QColor("#ffb34c" if arrival else "#5fd4f4")
            painter.setBrush(status_colour)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(body_x, led_y - 3.0, 6.0, 6.0))

        status_str = str(getattr(self.adapter, "status_text", "") or tr("Drop files to"))
        status_font = QFont(self.font())
        status_font.setPixelSize(11)
        status_font.setWeight(QFont.Weight.Medium)
        painter.setFont(status_font)
        painter.setPen(status_colour)
        status_metrics = QFontMetricsF(status_font)
        elided_status = status_metrics.elidedText(
            status_str, Qt.TextElideMode.ElideRight, max(1.0, body_w - 11.0))
        painter.drawText(
            QRectF(body_x + 11.0, center_y - 16.0, max(0.0, body_w - 11.0), 15.0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_status,
        )

        peer_name = str(getattr(self.adapter, "peer_name", "") or self.label.text() or "")
        name_font = QFont(self.font())
        name_font.setWeight(QFont.Weight.DemiBold)
        for px in (13, 12, 11, 10, 9):
            name_font.setPixelSize(px)
            if QFontMetricsF(name_font).horizontalAdvance(peer_name) <= max(1.0, body_w):
                break
        painter.setFont(name_font)
        painter.setPen(QColor("#b9bab0" if unavailable else "#efeee6"))
        painter.drawText(
            QRectF(body_x, center_y, body_w, 17.0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            peer_name,
        )

    @theme.qt_override
    def dragEnterEvent(self, event):
        has_files = event.mimeData().hasUrls()
        copy = bool(event.possibleActions() & Qt.DropAction.CopyAction)
        result = self.adapter.policy.enter(copy=copy) if has_files else self.adapter.policy.leave()
        if has_files and copy and result["state"] == "candidate" and placement_available():
            self.adapter.candidate = True
            self.adapter.paint(result)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            self.adapter.clear_candidate()
            event.ignore()

    @theme.qt_override
    def dragMoveEvent(self, event):
        if (self.adapter.candidate and event.possibleActions() & Qt.DropAction.CopyAction
                and self.adapter.policy.status()["state"] == "ready"):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            self.adapter.clear_candidate()
            event.ignore()

    @theme.qt_override
    def dragLeaveEvent(self, event):
        self.adapter.clear_candidate()
        self.adapter.refresh()
        event.accept()

    @theme.qt_override
    def dropEvent(self, event):
        candidate, self.adapter.candidate = self.adapter.candidate, False
        if not candidate or not placement_available() or not event.possibleActions() & Qt.DropAction.CopyAction:
            self.adapter.clear_candidate()
            event.ignore()
            return
        result = self.adapter.policy.drop(local_regular_paths(event.mimeData()), copy=True)
        self.adapter.receipt_timer.start(2500)
        self.adapter.paint(result)
        if result["state"] == "sent":
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()


class PinnedPortalTarget:
    def __init__(self, policy, config, hide):
        self.policy, self._config, self._hide = policy, config, hide
        self.candidate = False
        self.arrival = False
        self.hovered = False
        self.state_name = "hidden"
        self.status_text = ""
        self.peer_name = ""
        self.edge = "right"
        self.well_width = pinned_portal.ACTION_WELL_WIDTH
        self.current_rect = None
        self._pointer_point = None
        self._baseline_mouse = None
        self.current_opacity = pinned_portal.DEFAULT_IDLE_OPACITY / 100.0
        self.unavailable_reason = ""
        self._session_ids, self._session_refs = {}, {}
        self._last_config = None
        self.target = _Portal(self)
        self.receipt_timer = QTimer(self.target)
        self.receipt_timer.setSingleShot(True)
        self.receipt_timer.timeout.connect(self._end_receipt)
        self.proximity_timer = QTimer(self.target)
        self.proximity_timer.setInterval(60)
        self.proximity_timer.timeout.connect(self._tick_proximity)

    def screens(self):
        return displays(self._session_ids, self._session_refs)

    def _active_visual(self):
        return bool(self.candidate or self.arrival or self.hovered or self.receipt_timer.isActive())

    def _apply_opacity(self):
        config = self.policy.config()
        self.current_opacity = pinned_portal.proximity_opacity(
            config, self.current_rect, self._pointer_point, active=self._active_visual())
        self.target.setWindowOpacity(self.current_opacity)
        return self.current_opacity

    def update_proximity(self, pointer=None):
        self._pointer_point = pointer
        return self._apply_opacity()

    def set_hovered(self, hovered):
        self.hovered = bool(hovered)
        if not self.hovered:
            self._pointer_point = None
        self._apply_opacity()
        self.target.update()

    def _tick_proximity(self):
        if not self.target.isVisible():
            return
        try:
            pos = QCursor.pos()
            point = (float(pos.x()), float(pos.y()))
        except Exception:
            return
        if self._baseline_mouse is not None and point == self._baseline_mouse and self._pointer_point is None:
            return
        self._baseline_mouse = None
        self.update_proximity(point)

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
        label = name if state == "ready" else decision.get("text", name)
        self.target.label.setText(label)
        self.target.setAccessibleName(tr("Pinned portal to {name}").format(name=name))
        self.target.setToolTip(decision.get("text", ""))
        self._apply_opacity()
        self.target.update()

    def clear_candidate(self):
        self.candidate = False
        self.policy.invalidate()
        self._apply_opacity()

    def refresh(self):
        config = self.policy.config()
        if config != self._last_config:
            self.clear_candidate()
            self._last_config = config
            self.arrival = False
            self.receipt_timer.stop()
        if not placement_available():
            self.unavailable_reason = tr("Pinned portals are unavailable on this Wayland desktop.")
            self.clear_candidate()
            self.proximity_timer.stop()
            self.target.hide()
            return
        self.unavailable_reason = ""
        status = self.policy.status()
        if status["state"] == "hidden" and not (self.arrival and config["receive_enabled"]):
            self.clear_candidate()
            self.proximity_timer.stop()
            self.target.hide()
            return
        if status["state"] != "ready":
            self.clear_candidate()
        name = status.get("name", "")
        try:
            rect = pinned_portal.geometry(config, self.screens(), name=name)
        except (TypeError, ValueError, KeyError):
            self.clear_candidate()
            self.proximity_timer.stop()
            self.target.hide()
            return
        rounded_rect = tuple(round(value) for value in rect)
        self.current_rect = rounded_rect
        self.edge = pinned_portal.edge_of(config["position"])
        spine = int(pinned_portal.SPINE_WIDTH)
        self.target._layout.setContentsMargins(
            10 + (spine if self.edge == "left" else 0),
            spine if self.edge == "top" else 0,
            2 + (spine if self.edge == "right" else 0),
            spine if self.edge == "bottom" else 0,
        )
        self.target.setGeometry(*rounded_rect)
        if not self.receipt_timer.isActive():
            self.paint(status)
        else:
            self._apply_opacity()
        self.target.show()
        if not self.proximity_timer.isActive():
            try:
                pos = QCursor.pos()
                self._baseline_mouse = (float(pos.x()), float(pos.y()))
            except Exception:
                self._baseline_mouse = None
            self.proximity_timer.start()

    def hide(self):
        self.clear_candidate()
        self.arrival = False
        self.hovered = False
        self._pointer_point = None
        self.receipt_timer.stop()
        self.proximity_timer.stop()
        self.target.hide()
        self._hide()

    def received(self, snapshots):
        arrival = self.policy.received(snapshots)
        if arrival and placement_available():
            self.refresh()
            self.arrival = True
            self.refresh()
            self.receipt_timer.start(2500)
            self.paint(arrival)
        return arrival

    def _end_receipt(self):
        self.arrival = False
        self.refresh()

    def close(self):
        self.clear_candidate()
        self.receipt_timer.stop()
        self.proximity_timer.stop()
        self.target.close()
