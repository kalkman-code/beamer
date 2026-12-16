"""Run crossing windows on XWayland when the compositor permits edge overlays."""

from __future__ import annotations

import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time


def _pack_view(view):
    if view is None:
        return None
    import base64
    frame, deadline = view
    now = time.monotonic()
    if now >= deadline:
        return None
    return dict(sent_at=now, expires_at=deadline, remaining=min(.6, deadline-now), message=dict(type='portal_peek',
        data=dict(kind='frame', token='0'*32, generation=1, image=base64.b64encode(frame.data).decode('ascii'),
                  width=frame.width, height=frame.height, codec=frame.codec)))


def _unpack_view(payload):
    if not isinstance(payload, dict):
        return None
    from core.portal_wire import read
    from core.portal_peek import Frame
    import base64
    import math
    now = time.monotonic()
    sent, remaining, expires_at = payload.get('sent_at'), payload.get('remaining'), payload.get('expires_at')
    if (type(sent) not in (float, int) or type(remaining) not in (float, int)
            or type(expires_at) not in (float, int) or not math.isfinite(expires_at)
            or not math.isfinite(sent) or not math.isfinite(remaining)
            or not 0 < remaining <= .6 or sent > now):
        return None
    # Both processes use the host's monotonic clock; queued time consumes the original lease.
    deadline = min(expires_at, sent+remaining)
    clean = read(payload.get('message'))
    if now >= deadline or clean is None or clean['data'].get('kind') != 'frame':
        return None
    data = clean['data']
    return Frame(base64.b64decode(data['image']), data['width'], data['height'], data['codec']), deadline


def available(wayland, environ):
    return bool(wayland and environ.get("DISPLAY"))


def mapped_point(x, y, source, target):
    """Map a desktop point by fraction between the source and helper desktop bounds."""
    sx, sy, sw, sh = source
    return (target.x() + (x - sx) * target.width() / sw,
            target.y() + (y - sy) * target.height() / sh)


def dispatch(command, overlay, glow, target, point_factory=None, identifier=None):
    op = command["op"]
    if op in ("effect_configure", "glow_configure", "shake"):
        # The helper is its own process: the Design page's Frame rate reaches its clocks only here.
        import frame_clock
        frame_clock.set_divisor(command.get("divisor", 1))
    if op == 'portal_peek':
        view = _unpack_view(command.get('view'))
        candidate = command.get('candidate')
        if view is None or not isinstance(candidate, dict):
            overlay.portal_peek(None)
        else:
            candidate = dict(candidate)
            candidate['point'] = mapped_point(*candidate['point'], command['desk'], target)
            sx, sy, w, h = candidate['screen']
            p0 = mapped_point(sx, sy, command['desk'], target)
            p1 = mapped_point(sx+w, sy+h, command['desk'], target)
            candidate['screen'] = (*p0, p1[0]-p0[0], p1[1]-p0[1])
            overlay.portal_peek(view[0], candidate, expires_at=view[1])
    elif op == 'portal_arrival':
        overlay.portal_arrival(_unpack_view(command.get('view')))
    elif op == "identify_screens":
        from core.return_edge import Rect
        identifier.show({key: Rect(*rect) for key, rect in command["displays"].items()},
                        dark=command["dark"])
    elif op == "effect_configure":
        overlay.configure(command["style"], command["colour"], command["length"], command["size"],
                          command.get("effect_pace"), command.get("size_fraction"),
                          command.get("surprise_settings"), command.get("surprise_crossing", False))
    elif op == "push":
        if "x" in command:
            point = mapped_point(command["x"], command["y"], command["desk"], target)
            if point_factory is not None:
                point = point_factory(*point)
            overlay.push(command["edge"], command["pressure"], command["crossed"], cursor=point,
                         part=command.get("part"))
        else:
            overlay.push(command["edge"], command["pressure"], command["crossed"], part=command.get("part"))
    elif op == "arrive":
        point = mapped_point(command["x"], command["y"], command["desk"], target)
        if point_factory is not None:
            point = point_factory(*point)
        view = _unpack_view(command.get('view'))
        if view is None:
            overlay.arrive(command["method"], command["edge"], point)
        else:
            overlay.arrive(command["method"], command["edge"], point, portal_view=view)
    elif op == "crossed_in":
        overlay.crossed_in()
    elif op == "switched":
        point = mapped_point(command["x"], command["y"], command["desk"], target)
        if point_factory is not None:
            point = point_factory(*point)
        overlay.switched(point, command["choice"])
    elif op == "shake":
        point = mapped_point(command["x"], command["y"], command["desk"], target)
        if point_factory is not None:
            point = point_factory(*point)
        overlay.play_shake(command["style"], point)
    elif op == "glow_configure":
        glow.configure(command["style"], command["colour"], command["length"], command["size"],
                       command.get("effect_pace"), command.get("size_fraction"))
    elif op == "glow_pressure":
        owner = command.get("owner")
        if owner is not None:
            from core.return_edge import Rect

            owner = Rect(*owner)
        glow.set_pressure(command["edge"], command["pressure"], command["crossed"], command.get("part"), owner)
    elif op == "stop":
        overlay.stop()
        glow.hide()
    return True


class EffectOverlayX11Proxy:
    def __init__(self, on_failure=None, popen=subprocess.Popen):
        self._on_failure = on_failure
        self._popen = popen
        self._process = None
        self._reader = None
        self._timer = None
        self._failed = False
        self._effect_ready = False
        self._showing = False
        self._pending = False

    @property
    def failed(self):
        self.check_process()
        return self._failed

    @property
    def effect_ready(self):
        return self._effect_ready

    def configure(self, style, colour, length="normal", size="medium", effect_pace=None, size_fraction=None,
                  surprise_settings=None, surprise_crossing=False):
        self._effect_ready = bool(style)
        import frame_clock
        self._send("effect_configure", style=style, colour=colour, length=length, size=size,
                   effect_pace=effect_pace, size_fraction=size_fraction, surprise_settings=surprise_settings,
                   surprise_crossing=surprise_crossing, divisor=frame_clock.divisor())

    def configure_glow(self, style, colour, length="normal", size="medium", effect_pace=None, size_fraction=None):
        import frame_clock
        self._send("glow_configure", style=style, colour=colour, length=length, size=size,
                   effect_pace=effect_pace, size_fraction=size_fraction, divisor=frame_clock.divisor())

    def portal_peek(self, frame, candidate=None, desk=None, expires_at=None):
        view = _pack_view((frame, expires_at if expires_at is not None else time.monotonic()+.25)) if frame is not None and candidate else None
        if view is None and self._process is None:
            return
        candidate = {k:v for k,v in candidate.items() if k != 'peer'} if candidate else None
        self._send('portal_peek', view=view, candidate=candidate,
                   desk=[desk.x(), desk.y(), desk.width(), desk.height()] if desk is not None else None)

    def portal_arrival(self, view):
        if self._process is not None:
            self._send('portal_arrival', view=_pack_view(view))

    def push(self, edge, pressure, crossed, cursor=None, part=None, desk=None):
        self._showing = bool(pressure > 0.0 or crossed)
        values = {"edge": edge, "pressure": pressure, "crossed": crossed, "part": part}
        if cursor is not None:
            values.update(x=cursor.x(), y=cursor.y(),
                          desk=[desk.x(), desk.y(), desk.width(), desk.height()])
        self._send("push", **values)

    def set_pressure(self, edge, pressure, crossed, part=None, owner=None):
        self._showing = bool(pressure > 0.0 or crossed)
        values = {"edge": edge, "pressure": pressure, "crossed": crossed, "part": part}
        if owner is not None:
            values["owner"] = [owner.x, owner.y, owner.width, owner.height]
        self._send("glow_pressure", **values)

    def arrive(self, method, edge, x, y, desk, portal_view=None):
        self._showing = True
        values = dict(method=method, edge=edge, x=x, y=y, desk=desk)
        if portal_view is not None:
            values['view'] = _pack_view(portal_view)
        self._send("arrive", **values)

    def crossed_in(self):
        self._showing = True
        self._send("crossed_in")

    def switched(self, x, y, desk, choice="match"):
        self._showing = True
        self._send("switched", x=x, y=y, desk=desk, choice=choice)

    def play_shake(self, style, x, y, desk):
        import frame_clock
        self._showing = True
        self._send("shake", style=style, x=x, y=y, desk=desk, divisor=frame_clock.divisor())

    def hide(self):
        self.stop()

    def identify_screens(self, displays, dark):
        self._send("identify_screens", displays={key: [rect.x, rect.y, rect.width, rect.height]
                                                for key, rect in displays.items()}, dark=dark)

    def stop(self):
        # Hides both windows and keeps the helper: _hide_crossing runs on every settings change
        # and departure, and a new helper costs a Python and Qt start. It exits when this
        # process closes its stdin, at quit.
        self._showing = False
        self._pending = False
        if self._process is not None:
            self._send("stop")
        self._update_timer()

    def _ensure_timer(self):
        if self._timer is None:
            try:
                from PySide6.QtWidgets import QApplication

                app = QApplication.instance()
            except ImportError:
                app = None
            if app is not None:
                from PySide6.QtCore import QTimer

                self._timer = QTimer()
                self._timer.setInterval(100)
                self._timer.timeout.connect(self._on_timer)
        return self._timer

    def _update_timer(self):
        timer = self._ensure_timer()
        if timer is None:
            return
        # Fast while something shows or a change is pending; slow while the helper idles, so one that
        # dies or fails at start is still noticed before the next crossing.
        busy = self._showing or self._pending
        should_run = not self._failed and (busy or self._process is not None)
        interval = 100 if busy else 1000
        if timer.interval() != interval:
            timer.setInterval(interval)
        if should_run and not timer.isActive():
            timer.start()
        elif not should_run and timer.isActive():
            timer.stop()

    def _on_timer(self):
        self.check_process()
        self._pending = False
        self._update_timer()

    def check_process(self):
        process = self._process
        if process is None:
            return
        if process.stdout is not None:
            try:
                ready, _, _ = select.select([process.stdout], [], [], 0)
                if ready:
                    line = process.stdout.readline()
                    if line.startswith("failed "):
                        self._fail()
            except (OSError, ValueError):
                pass
        if process.poll() is not None:
            self._fail()

    def _send(self, op, check=True, **values):
        if self._failed:
            return
        if self._process is None:
            try:
                env = dict(os.environ, QT_QPA_PLATFORM="xcb")
                self._process = self._popen(
                    [sys.executable, str(Path(__file__).with_name("effect_overlay_x11.py"))],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, bufsize=1, env=env,
                )
                self._ensure_timer()
            except OSError:
                self._fail()
                return
        if check:
            self.check_process()
        if self._failed:
            return
        if op != "stop":
            self._pending = True
        try:
            self._process.stdin.write(json.dumps({"op": op, **values}, separators=(",", ":")) + "\n")
            self._process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            self._fail()
        self._update_timer()

    def _fail(self):
        if self._failed:
            return
        self._failed = True
        self._showing = False
        self._pending = False
        if self._timer is not None:
            self._timer.stop()
        process, self._process = self._process, None
        if process is not None:
            try:
                process.stdin.close()
            except (AttributeError, OSError, ValueError):
                pass
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        if self._on_failure is not None:
            self._on_failure()


def create_overlays(on_failure=None, environ=None):
    from PySide6.QtCore import QRect, Qt
    from edge_glow import EdgeGlow
    from effect_overlay import EffectOverlay
    import linux_desktop

    class MappedOverlay(EffectOverlay):
        def _clear_fixed(self):
            # GNOME shows each map of a desktop-sized window as a dash flash (72bb448bc), so there
            # the cleared surface stays mapped. Elsewhere it unmaps between crossings: a mapped idle
            # surface left Hyprland drawing an overlay over the desktop (#51).
            dirty, self._dirty_rect = self._dirty_rect, QRect()
            self._hide_after_paint = False
            if not dirty.isNull():
                self.update(dirty)
            if not self.player.busy:
                self._timer.stop()

    keep_mapped = linux_desktop.desktop(environ) == "gnome"
    # Keep a fixed desktop-sized surface when it fits the 32 MiB policy ceiling so XWayland
    # does not flash black on per-frame resizes, and fall back to frame-sized surfaces on
    # HiDPI or multi-monitor desktops over ~4.19 Mpx instead of leaving crossings dark.
    overlay = (MappedOverlay if keep_mapped else EffectOverlay)(
        on_failure=on_failure, fixed_geometry=True, frame_sized_fallback=True,
    )
    glow = EdgeGlow()
    for widget in (overlay, glow):
        # Identify an overlay rather than a utility window to the shell; the bypass
        # hint alone still leaves Qt's utility window type on the X surface.
        widget.setWindowFlags((widget.windowFlags() & ~Qt.WindowType.WindowType_Mask)
                              | Qt.WindowType.ToolTip | Qt.WindowType.X11BypassWindowManagerHint)
    return overlay, glow


def run_helper():
    from PySide6.QtCore import QPointF, QSocketNotifier
    from PySide6.QtWidgets import QApplication
    from effect_overlay import desktop_box
    from identify_screens_qt import ScreenIdentifier
    from core import portal_debug
    import theme

    if portal_debug.enabled():
        from app_config import default_config_path
        portal_debug.file_sink(default_config_path().with_name('portal-image-x11.log'))
    app = QApplication(sys.argv)
    theme.init_fonts()
    identifier = ScreenIdentifier()
    overlay, glow = create_overlays(on_failure=lambda: print("failed effect", flush=True))
    box = desktop_box()
    notifier = QSocketNotifier(0, QSocketNotifier.Type.Read)
    pending = bytearray()

    def read_input():
        try:
            data = os.read(0, 65536)
        except OSError:
            data = b""
        if not data:
            # End of input stays readable, so the notifier would fire until the loop exits.
            notifier.setEnabled(False)
            app.quit()
            return
        pending.extend(data)
        while b"\n" in pending:
            line, _, rest = pending.partition(b"\n")
            pending[:] = rest
            try:
                if not dispatch(json.loads(line), overlay, glow, box, QPointF, identifier):
                    app.quit()
                    return
            except Exception as exc:
                print(f"failed {type(exc).__name__}", flush=True)
                app.quit()
                return

    notifier.activated.connect(read_input)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_helper())
