"""One local-action runtime for physical and received input on the viewed computer."""

import copy
import logging
import shlex
import threading
import time

from core import feature_flags, screen_names, shell_targets, virtual_desktops, ways, server_ssh

LOGGER = logging.getLogger(__name__)


def action_displays(stable, indexed, tile=None):
    """Keep native keys first for pointer lookups. Only alias unambiguous map screens."""
    shown = dict(stable)
    for index, rect in indexed.items():
        matches = [key for key, screen in stable.items() if screen == rect]
        if index in shown or len(matches) != 1:
            continue
        expected = screen_names.hardware_id(tile, index)
        if not expected or expected == matches[0]:
            shown[index] = rect
    return shown


def display_aliases(displays):
    """Fold numeric map keys into the same physical choice in the action editor."""
    return {index: key for index, rect in displays.items() if index.isdecimal()
            for key, screen in displays.items() if not key.isdecimal() and screen == rect}


def shell_unavailable_reason(target, *, platform, windows=None):
    """Return a reason code or None for a local, identified terminal window.

    The picker supplies its current window snapshot to detect stale/ambiguous identities.
    Dispatch leaves that observation to the native adapter, which must check again before
    activation. Codes are translated by the UI; this function never queries or focuses the OS.
    """
    if shell_targets.normalise(target) is None:
        return "invalid_target"
    if platform in ("wayland", "linux_wayland"):
        return "wayland"
    native = {"mac": "mac", "macos": "mac", "windows": "windows", "win": "windows",
              "linux": "x11", "linux_x11": "x11", "x11": "x11"}.get(platform)
    if native is None:
        return "unsupported_platform"
    if target["platform"] != native:
        return "different_platform"
    if windows is not None and sum(shell_targets.matches(target, row) for row in windows) != 1:
        return "window_unavailable"
    return None


def ssh_unavailable_reason(target, *, platform, flatpak=False, which=None):
    """Return invalid_target, no_terminal, or None without starting a process."""
    try:
        argv, _flags = server_ssh.launch_argv(target, platform=platform, flatpak=flatpak,
                                              **({"which": which} if which is not None else {}))
    except (server_ssh.SSHError, TypeError):
        return "invalid_target"
    return "no_terminal" if argv is None else None


def inject_chord(inject_key, chord):
    """Use the existing tagged injector and release only keys this request attempted."""
    if not chord or not ways.valid_jump_key(chord):
        raise ValueError("Desktop shortcut is not configured")
    owned = []
    failure = None
    try:
        for key in chord.split("+"):
            # An injector may insert a key before raising, so its release is owned too.
            owned.append(key)
            inject_key(key, True)
    except Exception as exc:
        failure = exc
    finally:
        for key in reversed(owned):
            try:
                inject_key(key, False)
            except Exception as exc:
                if failure is None:
                    failure = exc
                LOGGER.exception("Could not release a local desktop shortcut key")
    if failure is not None:
        raise failure


class Runtime:
    """Adapters supply fresh state; the app's existing timer calls tick without sleeping.

    `motion` returns (consumed, suppress_all_edges). A guarded arrival still permits ordinary
    movement but must bypass every machine/seam action. Backend callbacks marshal UI work to
    their own main thread. `accepted` is a request result, never a desktop-arrival assertion.
    """

    STATE_MAX_AGE = 1.0
    WARM_SECONDS = 2.0

    def __init__(self, backend, config=None, *, platform="mac", clock=time.monotonic,
                 on_activity=None, ssh_launcher=None, ssh_flatpak=False, ssh_which=None,
                 ssh_notice=None):
        self.backend = backend
        self.platform = platform
        self.engine = virtual_desktops.Engine(config, platform=platform, clock=clock)
        self._clock = clock
        self._lock = threading.RLock()
        self._last_activity = None
        self.on_activity = on_activity
        self.ssh_launcher = ssh_launcher
        self.ssh_flatpak = ssh_flatpak
        self.ssh_which = ssh_which
        self.ssh_notice = ssh_notice
        self._ssh_last = {}
        self._held = ()
        self._queued = None
        self._command_guard = None
        self._observed = None
        self._saved = copy.deepcopy(self.engine.config)
        self.last_decision = virtual_desktops.Decision()

    @property
    def enabled(self):
        with self._lock:
            return ((self.engine.config["accept_remote"] and feature_flags.BEAM_ENABLED)
                    or self._queued is not None
                    or any(row["enabled"] and feature_flags.action_runs(row["action"])
                           for row in self.engine.config["actions"]))

    def needs_clock(self):
        """Keep polling only while real input is warm or an action needs servicing."""
        with self._lock:
            return self.enabled and (
                self._queued is not None or self.engine.busy()
                or self._last_activity is not None
                and self._clock() - self._last_activity < self.WARM_SECONDS)

    def note_activity(self):
        """Input that never reaches motion(), such as an X11 absolute pointer, still warms the clock."""
        with self._lock:
            notify = self._record_activity() if self.enabled else None
        if notify is not None:
            notify()

    def _record_activity(self):
        callback = self.on_activity if not self.needs_clock() else None
        self._last_activity = self._clock()
        return callback

    @property
    def config(self):
        with self._lock:
            return copy.deepcopy(self.engine.config)

    def replace(self, config):
        with self._lock:
            cleaned = virtual_desktops.normalise(config, platform=self.platform)
            if cleaned != self.engine.config:
                self.engine.cancel()
                self.engine.config = cleaned
                self._saved = copy.deepcopy(cleaned)
                self._observed = None
                self._queued = None
                self._command_guard = None
                self.last_decision = virtual_desktops.Decision()

    def invalidate(self):
        """Drop the cached desktop state so the next move reads the backend afresh."""
        with self._lock:
            self._observed = None

    def cancel(self):
        with self._lock:
            self.engine.cancel()
            self._queued = None
            self._command_guard = None
            self.last_decision = virtual_desktops.Decision()

    def request_active(self, request_id):
        with self._lock:
            if not self.engine.request_active(request_id):
                return False
            if self._command_guard is not None:
                guarded_id, allowed = self._command_guard
                if request_id == guarded_id:
                    try:
                        if allowed():
                            return True
                    except Exception:
                        LOGGER.exception("Could not confirm desktop action permission")
                    self.engine.cancel()
                    self._command_guard = None
                    return False
            return True

    def complete(self, request_id, status):
        with self._lock:
            pending = self.engine._pending
            if status != "queued" and self._command_guard and self._command_guard[0] == request_id:
                self._command_guard = None
            try:
                traversal = self.engine._traversal
                if traversal is not None and traversal.request_id == request_id:
                    state = dict(self.backend.state())
                    state.pop("remote_hotkey_allowed", None)
                    if isinstance(self._held, dict):
                        state["buttons"] = bool(state.get("buttons") or any(
                            kind == "button" for kind, _name in self._held))
                        state["modifiers"] = bool(state.get("modifiers") or any(
                            kind == "key" for kind, _name in self._held))
                    checked = self.engine.feed(self.backend.displays(), self.backend.pointer(),
                                               0, 0, **state)
                    if checked.kind == "failed_unknown":
                        self.last_decision = checked
                        self._feedback(checked)
                        return checked
                result = self.engine.complete(request_id, status)
                if result.position is not None and result.kind in ("accepted", "observed"):
                    self.backend.place(result.position)
            except Exception:
                self.engine.cancel()
                LOGGER.exception("Local desktop completion failed; cancelling its landing")
                result = virtual_desktops.Decision(
                    "failed_unknown", pending[1].action if pending is not None else None,
                    request_id=request_id, suppress_all=True)
            if result.kind != "pass":
                self.last_decision = result
                self._feedback(result)
            return result

    def tick(self):
        with self._lock:
            self._service_queue()
        return self.motion(0, 0, self._held, refresh=True)

    def queue_hotkey(self, chord):
        """Queue one enabled, unambiguous local binding until physical input is released."""
        with self._lock:
            if (not feature_flags.BEAM_ENABLED or not ways.valid_jump_key(chord)
                    or self._queued is not None):
                return False
            config = self.engine.config
            matches = [row for row in config["actions"] if row["enabled"] and not row.get("conflict")
                       and row["shape"] == "hotkey" and row["hotkey"] == chord]
            if (chord in config["shortcuts"].values()
                    or chord in config["numbered_shortcuts"].values() or len(matches) != 1):
                return False
            guard = None
            peer = matches[0].get("peer")
            if peer:
                session = self.backend.remote_session(peer)
                if session is None:
                    return False
                guard = lambda: self.backend.remote_session(peer) is session
            notify = self._record_activity()
            self._queued = self._clock() + 2, matches[0], chord, guard
        if notify is not None:
            notify()
        return True

    def command(self, action, desktop=None, *, allowed=None):
        """Queue an opt-in remote symbolic request for the display under this pointer."""
        with self._lock:
            if (not feature_flags.BEAM_ENABLED or not self.engine.config["accept_remote"]
                    or self._queued is not None
                    or action not in ("next", "previous", "desktop")
                    or action == "desktop" and (type(desktop) is not int or not 1 <= desktop <= 16)
                    or action != "desktop" and desktop is not None
                    or allowed is not None and (not callable(allowed) or not allowed())):
                return False
            row = dict(id="command", action=action, shape="hotkey", enabled=True)
            if action == "desktop":
                row["desktop"] = desktop
            notify = self._record_activity()
            self._queued = self._clock() + 2, row, None, allowed
        if notify is not None:
            notify()
        return True

    def _service_queue(self):
        if self._queued is None:
            return
        deadline, row, chord, allowed = self._queued
        if self._clock() >= deadline:
            self._queued = None
            return
        try:
            if allowed is not None and not allowed():
                self._queued = None
                return
            state = dict(self.backend.state())
            remote_hotkey_allowed = state.pop("remote_hotkey_allowed", False)
            if ((state.get("paused") and not (row.get("peer") and remote_hotkey_allowed))
                    or state.get("locked") or state.get("permission") is False):
                self._queued = None
                self.engine.cancel()
                return
            if row.get("peer") and remote_hotkey_allowed:
                state["paused"] = False
            if state.get("buttons") or state.get("modifiers"):
                return
            released = getattr(self.backend, "hotkey_released", None)
            if chord is not None and callable(released) and not released(chord):
                return
            displays, pointer = self.backend.displays(), self.backend.pointer()
            if "display" not in row:
                row = dict(row)
                row["display"] = next((key for key, rect in displays.items()
                                       if rect.x <= pointer[0] <= rect.right
                                       and rect.y <= pointer[1] <= rect.bottom), "")
            result = self.engine.trigger(row, displays, pointer, **state)
            if result.kind == "pass" and self.engine._pending is not None:
                return
            self._queued = None
            # AppKit posts the switch to the main thread. Keep checking the
            # original permission and connection until the native post.
            self._command_guard = ((result.request_id, allowed)
                                   if result.kind == "switch" and allowed is not None else None)
            self.last_decision = result
            self._feedback(result)
            if self._command_guard is None or self.request_active(result.request_id):
                self._dispatch(result)
        except Exception:
            self._queued = None
            self.engine.cancel()
            LOGGER.exception("Queued desktop action failed")

    def _dispatch(self, result):
        if result.kind not in ("switch", "machine"):
            return
        if result.action.get("action") == "ssh":
            now = self._clock()
            identity = result.action["id"]
            if now - self._ssh_last.get(identity, float("-inf")) < 10:
                self.complete(result.request_id, "accepted")
                return
            self._ssh_last[identity] = now
            label = result.action["ssh"].get("alias") or "{user}@{host}".format(
                user=result.action["ssh"].get("user", ""), host=result.action["ssh"].get("host", ""))
            if self.ssh_launcher is None:
                self.complete(result.request_id, "unsupported")
                return
            argv, flags = server_ssh.launch_argv(result.action["ssh"], platform=self.platform,
                                                 flatpak=self.ssh_flatpak,
                                                 **({"which": self.ssh_which} if self.ssh_which is not None else {}))
            if self.ssh_flatpak and self.ssh_notice is not None:
                # xdg-open existing says nothing about an ssh: handler, and its result arrives
                # later through the portal, so the command is always copied as well.
                target = result.action["ssh"]
                command = (["ssh", target["alias"]] if "alias" in target else
                           server_ssh.ssh_arguments(target))
                self.ssh_notice("copied", shlex.join(command))
            if argv is None:
                if not self.ssh_flatpak and self.ssh_notice is not None:
                    self.ssh_notice("failed", label)
                self.complete(result.request_id, "unsupported")
                return
            try:
                status = self.ssh_launcher(argv, flags)
            except Exception:
                LOGGER.exception("Could not start the local SSH terminal")
                if self.ssh_notice is not None:
                    self.ssh_notice("failed", label)
                status = "failed_unknown"
            self.complete(result.request_id, status)
            return
        if (result.action.get("action") == "shell"
                and shell_unavailable_reason(result.action.get("shell"), platform=self.platform)):
            self.complete(result.request_id, "unsupported")
            return
        operation = (getattr(self.backend, "remote", None) if result.peer and result.kind == "switch"
                     else self.backend.switch if result.kind == "switch"
                     else getattr(self.backend, "handoff", None))
        status = operation(result) if operation is not None else "unsupported"
        self.complete(result.request_id, status)

    def _motion_state(self, displays, held, refresh=False):
        """backend.state() reads the OS (3 ms for the Mac permission check alone), and motion runs
        inside the event tap and the hook. The timer thread's tick() refreshes it; a move re-reads it
        itself only when the topology changed or the cache is older than STATE_MAX_AGE, including
        the first move after an idle spell.
        Buttons and modifiers stay live where the backend can say so."""
        now = self._clock()
        topology = tuple(sorted(displays.items()))
        cached = self._observed
        if (refresh or cached is None or cached[0] != topology
                or not 0 <= now - cached[1] < self.STATE_MAX_AGE):
            cached = self._observed = topology, now, dict(self.backend.state())
        state = dict(cached[2])
        state.pop("remote_hotkey_allowed", None)
        physical = getattr(self.backend, "physical_held", None)
        if callable(physical):
            buttons, modifiers = physical()
            state["buttons"], state["modifiers"] = bool(buttons), bool(modifiers)
        if isinstance(held, dict):
            state["buttons"] = bool(state.get("buttons") or any(
                kind == "button" for kind, _name in held))
            state["modifiers"] = bool(state.get("modifiers") or any(
                kind == "key" for kind, _name in held))
        return state

    def motion(self, dx, dy, held=(), *, pointer=None, refresh=False):
        with self._lock:
            self._held = held
            if not self.enabled:
                self.last_decision = virtual_desktops.Decision()
                return False, False
            notify = self._record_activity() if dx or dy or pointer is not None else None
            try:
                displays = self.backend.displays()
                state = self._motion_state(displays, held, refresh)
                result = self.engine.feed(displays,
                                          self.backend.pointer() if pointer is None else pointer,
                                          dx, dy, **state)
                if self.engine.config != self._saved:
                    self._saved = copy.deepcopy(self.engine.config)
                    self.backend.save(copy.deepcopy(self._saved))
                self.last_decision = result
                consumed = result.kind in ("hold", "cue", "wrap", "switch", "machine")
                if result.position is not None and result.kind in ("hold", "cue", "wrap", "switch"):
                    self.backend.place(result.position)
                self._feedback(result)
                self._dispatch(result)
                outcome = consumed, result.suppress_all
            except Exception:
                self.engine.cancel()
                LOGGER.exception("Local desktop action failed; keeping input on this computer")
                self.last_decision = virtual_desktops.Decision("failed_unknown", suppress_all=True)
                self._feedback(self.last_decision)
                outcome = False, True
        if notify is not None:
            notify()
        return outcome

    def _feedback(self, result):
        try:
            self.backend.feedback(result)
        except Exception:
            LOGGER.exception("Could not report a local desktop action")
