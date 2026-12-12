"""A generation-bound XWayland drop surface; its parent alone authorises file offers."""
import json
import os
from pathlib import Path
import secrets
import select
import subprocess
import sys
import time

if __name__ == '__main__' and not getattr(sys, 'frozen', False):
    sys.path.append(str(Path(__file__).resolve().parents[1]))

from core import phone_zone, pinned_portal
from core.i18n import tr


MAX_MESSAGE = 512 * 1024
MAX_COMMAND = 8192
SESSION_ENV = 'BEAMER_PINNED_PORTAL_SESSION'


def environment_available(environ=None):
    env = os.environ if environ is None else environ
    desktops = str(env.get('XDG_CURRENT_DESKTOP', '')).upper().split(':')
    return bool(env.get('DISPLAY') and any(name in ('GNOME', 'KDE') for name in desktops))


def server_placement(window_id, rect, screen, *, connect=None):
    """Require X server pixels and translated origin to match the requested logical workarea."""
    connection = None
    try:
        if connect is None:
            from Xlib import display
            connect = display.Display
        connection = connect()
        connection.sync()
        root = connection.screen().root
        window = connection.create_resource_object('window', int(window_id))
        geometry, attributes = window.get_geometry(), window.get_attributes()
        origin = root.translate_coords(window, 0, 0)
        if ([origin.x, origin.y, geometry.width, geometry.height] != rect
                or attributes.map_state != 2 or not attributes.override_redirect):
            return False
        root_geometry = root.get_geometry()
        monitors = [[0, 0, root_geometry.width, root_geometry.height]]
        if connection.has_extension('RANDR'):
            found = root.xrandr_get_monitors(is_active=True).monitors
            if found:
                monitors = [[item.x, item.y, item.width_in_pixels, item.height_in_pixels] for item in found]
        def property_values(name):
            item = root.get_full_property(connection.intern_atom(name), 0)
            return list(item.value) if item is not None else None
        workareas = property_values('_NET_WORKAREA')
        desktop = property_values('_NET_CURRENT_DESKTOP')
        workspace = desktop[0] if desktop and type(desktop[0]) is int else 0
        if workareas is not None:
            offset = workspace*4
            if offset < 0 or len(workareas) < offset+4:
                return False
            wx, wy, ww, wh = workareas[offset:offset+4]
            if ww <= 0 or wh <= 0:
                return False
            monitors = [[max(x, wx), max(y, wy),
                max(0, min(x+w, wx+ww)-max(x, wx)),
                max(0, min(y+h, wy+wh)-max(y, wy))] for x, y, w, h in monitors]
        if screen not in monitors:
            return False
        x, y, w, h = rect
        sx, sy, sw, sh = screen
        return sx <= x and sy <= y and x+w <= sx+sw and y+h <= sy+sh
    except Exception:
        return False
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


class PinnedPortalProxy:
    def __init__(self, policy, config, hide, *, screens=None, send=None, environ=None,
                 on_support=None, popen=subprocess.Popen):
        self.policy, self._config, self._hide = policy, config, hide
        self._screens, self._send_override = screens, send
        self._env = dict(os.environ if environ is None else environ)
        self._on_support = on_support or (lambda _value: None)
        self._popen, self._process = popen, None
        self.session, self.generation = secrets.token_hex(16), 0
        self.supported = False
        self.unavailable_reason = tr('Checking XWayland portal placement.')
        self._signature, self._bound_config = None, None
        self._expected, self._screen = None, None
        self._candidate = False
        self._last_drop = 0
        self._pending = bytearray()
        self._failed = self._closed = False
        self._arrival, self._arrival_until = None, 0
        self._sent_at = 0
        self._session_ids, self._session_refs = {}, {}

    def screens(self):
        if self._screens is not None:
            return self._screens()
        from phone_zone_qt import displays
        return displays(self._session_ids, self._session_refs)

    def _support(self, value):
        self.supported = value is True
        self._on_support(self.supported)

    def refresh(self):
        self.poll()
        if self._closed or self._failed:
            return
        if not environment_available(self._env):
            self._fail(tr('Pinned portals need GNOME or KDE with XWayland available.'))
            return
        config, state = self.policy.config(), self.policy.status()
        if self._arrival is not None and time.monotonic() >= self._arrival_until:
            self._arrival = None
        displays = self.screens()
        try:
            screen, _fallback = phone_zone.selection(config, displays)
            rect = [round(value) for value in pinned_portal.geometry(config, displays, name=state.get('name', ''))]
            screen_rect = [round(value) for value in screen['rect']]
        except (KeyError, TypeError, ValueError):
            self._fail(tr('The selected screen is unavailable.'))
            return
        signature = (config, state['state'], state.get('name', ''), rect, screen_rect, self._arrival)
        if signature == self._signature:
            if not self.supported and time.monotonic()-self._sent_at > 2:
                self._fail(tr('This desktop did not confirm absolute portal placement.'))
            return
        self._signature = signature
        self._bound_config = dict(config)
        self._expected, self._screen = rect, screen_rect
        self.generation += 1
        self._candidate = False
        self.policy.invalidate()
        self._support(False)
        self._sent_at = time.monotonic()
        decision = self._arrival or state
        self._send('configure', rect=rect, screen=screen_rect,
            visible=state['state'] != 'hidden' or self._arrival is not None,
            ready=state['state'] == 'ready', arrival=self._arrival is not None,
            name=state.get('name', ''), text=decision.get('text', ''),
            position=config.get('position', 'right'),
            idle_opacity=config.get('idle_opacity', pinned_portal.DEFAULT_IDLE_OPACITY))

    def handle(self, message):
        if (not isinstance(message, dict) or message.get('session') != self.session
                or type(message.get('generation')) is not int or message['generation'] != self.generation
                or self._closed or self._failed):
            return
        op = message.get('op')
        if op == 'placed':
            valid = (message.get('ok') is True and message.get('rect') == self._expected
                     and message.get('screen') == self._screen)
            self._support(valid)
            self.unavailable_reason = '' if valid else tr('This desktop cannot place the portal on the selected screen.')
            return
        if op == 'hide':
            self.hide()
            return
        if not self.supported or self.policy.config() != self._bound_config:
            self._candidate = False
            self.policy.invalidate()
            return
        if op == 'enter':
            decision = self.policy.enter(copy=message.get('copy') is True)
            self._candidate = decision['state'] == 'candidate'
        elif op == 'leave':
            self._candidate = False
            self.policy.leave()
        elif op == 'drop':
            drop_id = message.get('drop_id')
            if type(drop_id) is not int or not 0 < drop_id <= 2 ** 53 - 1 or drop_id <= self._last_drop:
                return
            self._last_drop = drop_id
            candidate, self._candidate = self._candidate, False
            paths = message.get('paths')
            valid = (candidate and message.get('copy') is True and type(paths) is list
                and 0 < len(paths) <= 1024 and all(type(path) is str and 0 < len(path) <= 32768
                    and '\x00' not in path and os.path.isabs(path) for path in paths))
            if valid:
                decision = self.policy.drop(paths, copy=True)
            else:
                self.policy.invalidate()
                decision = dict(state='refused', text=tr('Drop the files again when the destination computer is ready.'))
            self._send('result', drop_id=drop_id, decision=decision)

    def received(self, snapshots):
        decision = self.policy.received(snapshots)
        if decision is not None:
            self._arrival, self._arrival_until = decision, time.monotonic()+2.5
            self.refresh()
        return decision

    def hide(self):
        self._candidate = False
        self._arrival = None
        self.policy.invalidate()
        self._hide()
        self._signature = None
        self.refresh()

    def _send(self, op, **values):
        message = dict(op=op, session=self.session, generation=self.generation, **values)
        if self._send_override is not None:
            self._send_override(message)
            return
        if self._process is None:
            env = dict(self._env, QT_QPA_PLATFORM='xcb')
            env[SESSION_ENV] = self.session
            command = ([sys.executable, '--pinned-portal-helper'] if getattr(sys, 'frozen', False) else
                       [sys.executable, str(Path(__file__).resolve())])
            try:
                self._process = self._popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, env=env, bufsize=0)
                os.set_blocking(self._process.stdin.fileno(), False)
                os.set_blocking(self._process.stdout.fileno(), False)
            except (OSError, ValueError):
                self._fail(tr('The XWayland portal helper could not start.'))
                return
        raw = (json.dumps(message, ensure_ascii=True, separators=(',', ':'))+'\n').encode('utf-8')
        if len(raw) > MAX_COMMAND:
            self._fail(tr('The portal request was too large.'))
            return
        try:
            if os.write(self._process.stdin.fileno(), raw) != len(raw):
                self._fail(tr('The XWayland portal helper stopped accepting requests.'))
        except (OSError, ValueError):
            self._fail(tr('The XWayland portal helper stopped.'))

    def poll(self):
        process = self._process
        if process is None:
            return
        try:
            while select.select([process.stdout], [], [], 0)[0]:
                raw = os.read(process.stdout.fileno(), 65536)
                if not raw:
                    self._fail(tr('The XWayland portal helper stopped.'))
                    return
                self._pending.extend(raw)
                if len(self._pending) > MAX_MESSAGE:
                    self._fail(tr('The portal response was too large.'))
                    return
                while b'\n' in self._pending:
                    line, _, rest = self._pending.partition(b'\n')
                    self._pending[:] = rest
                    self.handle(json.loads(line))
            if process.poll() is not None:
                self._fail(tr('The XWayland portal helper stopped.'))
        except (OSError, ValueError, TypeError):
            self._fail(tr('The XWayland portal helper returned an invalid response.'))

    def _fail(self, reason):
        self._failed = True
        self.unavailable_reason = reason
        self._support(False)
        self.policy.invalidate()
        self._pending.clear()
        self._close_process()

    def _close_process(self):
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()
        except (OSError, ValueError):
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=.25)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=.25)
                except subprocess.TimeoutExpired:
                    pass
        process.stdout.close()

    def close(self):
        self._closed = True
        self.policy.invalidate()
        self._pending.clear()
        self._support(False)
        self._close_process()


class _RemotePolicy:
    def __init__(self, helper):
        self.helper = helper

    def status(self):
        h = self.helper
        return dict(state='ready' if h.command.get('ready') else 'unavailable',
                    name=h.command.get('name', ''), text=h.command.get('text', ''))

    def config(self):
        return dict(receive_enabled=False)

    def enter(self, copy=True):
        state = self.status()
        if copy and state['state'] == 'ready':
            self.helper.emit('enter', copy=True)
            return dict(state, state='candidate')
        return state

    def invalidate(self):
        pass

    def leave(self):
        self.helper.emit('leave')
        return self.status()

    def drop(self, paths, copy=True):
        from PySide6.QtCore import QEventLoop, QTimer
        h = self.helper
        h.drop_id += 1
        h.result = None
        loop = QEventLoop()
        h.wait_loop = loop
        h.emit('drop', copy=copy is True, drop_id=h.drop_id, paths=[str(path) for path in paths])
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(1200)
        if h.result is None:
            loop.exec()
        timer.stop()
        h.wait_loop = None
        return h.result or dict(state='refused', text=tr('Beamer did not accept this drop. Try again.'))


class HelperTarget:
    def __init__(self, send, session):
        from PySide6.QtCore import Qt, QTimer
        from pinned_portal_qt import _Portal
        self.send, self.session = send, session
        self.generation, self.drop_id = 0, 0
        self.command, self.result, self.wait_loop = {}, None, None
        self.candidate = self.arrival = False
        self.policy = _RemotePolicy(self)
        self.target = _Portal(self)
        self.target.setWindowFlags(self.target.windowFlags() | Qt.WindowType.X11BypassWindowManagerHint)
        self.receipt_timer = QTimer(self.target)
        self.receipt_timer.setSingleShot(True)
        self.receipt_timer.timeout.connect(self.refresh)

    def emit(self, op, **values):
        self.send(dict(op=op, session=self.session, generation=self.generation, **values))

    def paint(self, decision):
        name = self.command.get('name', '') or decision.get('name', '')
        state = decision.get('state', 'ready')
        self.state_name = state
        self.peer_name = name
        self.status_text = tr('Drop files to') if state in ('ready', 'candidate') else (decision.get('text') or name)
        self.target.label.setText(decision.get('text') or decision.get('name', ''))
        self.target.setAccessibleName(tr('Pinned portal to {name}').format(name=name))
        self.target.update()

    def clear_candidate(self):
        self.candidate = False
        self.emit('leave')

    def configure(self, command):
        from PySide6.QtCore import QPoint, Qt, QTimer
        from PySide6.QtWidgets import QApplication
        if (command.get('session') != self.session or type(command.get('generation')) is not int
                or command['generation'] < self.generation):
            return
        rect, screen = command.get('rect'), command.get('screen')
        max_width = max(width for width, _height in phone_zone.SIZES.values())
        max_height = max(height for _width, height in phone_zone.SIZES.values())
        if (not _rect(rect) or not _rect(screen) or rect[2] < 44 or rect[3] < 44
                or rect[2] > max_width or rect[3] > max_height):
            return
        self.command, self.generation = command, command['generation']
        self.candidate = False
        self.arrival = command.get('arrival') is True
        self.edge = pinned_portal.edge_of(command.get('position', 'right'))
        self.target.hide()
        self.target.setWindowFlag(Qt.WindowType.WindowTransparentForInput, True)
        self.target.setWindowOpacity(0)
        self.target.setGeometry(*rect)
        self.target.show()
        self.paint(self.policy.status())
        generation = self.generation
        def prove():
            if generation != self.generation:
                return
            matching_screen = any([r.x(), r.y(), r.width(), r.height()] == screen
                for r in (item.availableGeometry() for item in QApplication.screens()))
            actual = self.target.geometry()
            origin = self.target.mapToGlobal(QPoint(0, 0))
            placed = (QApplication.platformName() == 'xcb' and matching_screen
                and [actual.x(), actual.y(), actual.width(), actual.height()] == rect
                and [origin.x(), origin.y()] == rect[:2]
                and server_placement(int(self.target.winId()), rect, screen))
            self.target.hide()
            if placed and command.get('visible') is True:
                idle_alpha = pinned_portal.normalise_idle_opacity(
                    command.get('idle_opacity', pinned_portal.DEFAULT_IDLE_OPACITY)) / 100.0
                self.target.setWindowOpacity(1.0 if self.arrival else idle_alpha)
                self.target.setWindowFlag(Qt.WindowType.WindowTransparentForInput, False)
                self.target.show()
                # Changing input flags may replace Qt's native window; prove the final one too.
                def final_proof():
                    if generation != self.generation:
                        return
                    valid = server_placement(int(self.target.winId()), rect, screen)
                    self.emit('placed', ok=valid, rect=rect, screen=screen, window=int(self.target.winId()))
                    if not valid:
                        self.target.hide()
                QTimer.singleShot(30, final_proof)
            else:
                self.emit('placed', ok=placed, rect=rect, screen=screen, window=int(self.target.winId()))
        QTimer.singleShot(30, prove)

    def reply(self, command):
        if (command.get('session') == self.session and command.get('generation') == self.generation
                and command.get('drop_id') == self.drop_id and type(command.get('decision')) is dict):
            decision = command['decision']
            if decision.get('state') in ('sent', 'refused'):
                self.result = decision
                if self.wait_loop is not None:
                    self.wait_loop.quit()

    def refresh(self):
        self.paint(self.policy.status())

    def hide(self):
        self.candidate = False
        self.target.hide()
        self.emit('hide')

    def close(self):
        self.receipt_timer.stop()
        if self.wait_loop is not None:
            self.wait_loop.quit()
        self.target.close()


def _rect(value):
    return (type(value) is list and len(value) == 4 and all(type(item) is int and abs(item) <= 65536 for item in value)
            and value[2] > 0 and value[3] > 0)


def run_helper():
    from PySide6.QtCore import QSocketNotifier
    from PySide6.QtWidgets import QApplication
    session = os.environ.pop(SESSION_ENV, '')
    if len(session) != 32 or any(char not in '0123456789abcdef' for char in session):
        return 2
    app = QApplication(sys.argv)
    if QApplication.platformName() != 'xcb':
        return 2
    def send(message):
        raw = json.dumps(message, ensure_ascii=True, separators=(',', ':'))+'\n'
        if len(raw) > MAX_MESSAGE:
            app.quit()
            return
        sys.stdout.write(raw)
        sys.stdout.flush()
    helper = HelperTarget(send, session)
    notifier = QSocketNotifier(0, QSocketNotifier.Type.Read)
    pending = bytearray()
    def read():
        try:
            data = os.read(0, 65536)
            if not data:
                notifier.setEnabled(False)
                app.quit()
                return
            pending.extend(data)
            if len(pending) > MAX_MESSAGE:
                app.quit()
                return
            while b'\n' in pending:
                line, _, rest = pending.partition(b'\n')
                pending[:] = rest
                command = json.loads(line)
                if not isinstance(command, dict) or command.get('session') != session:
                    app.quit()
                    return
                if command.get('op') == 'configure':
                    helper.configure(command)
                elif command.get('op') == 'result':
                    helper.reply(command)
        except (OSError, ValueError, TypeError):
            app.quit()
    notifier.activated.connect(read)
    app.aboutToQuit.connect(helper.close)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(run_helper())
