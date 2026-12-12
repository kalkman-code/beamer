"""Does a NaN move stop Beamer's Wayland capture? Real mutter, real libei, real capture_portal.Hooks.

PR71 (Saif Alaqqad, 05-11-2026): mutter sometimes sends a motion with a NaN delta while input
changes hands, and one NaN used to end capture for good. This drives the Hooks of the source tree
given as argv[1] against a private headless mutter (run_nan_capture.sh), with nothing on any real
display:

- `MutterPortalBus` stands in for xdg-desktop-portal-gnome: it turns Beamer's InputCapture portal
  calls into calls on mutter's own org.gnome.Mutter.InputCapture, which asks nobody, and mutter's
  signals back into the portal's. Everything above it (Hooks, _Session, libei receiver) is Beamer's.
- A RemoteDesktop EIS pointer (Beamer's libei wrapper as a sender) is the hand on the mouse: it
  pushes into the right-edge barrier, so mutter itself activates the capture.
- The "Mac" is the sender stand-in: it takes the input away after two pushes, as the zone model
  does, and brings it home when told.

Forced NaNs, each followed by ordinary moves that must still arrive:
  B1 a NaN delta sent through mutter (whether mutter forwards it is recorded),
  B2 a NaN delta spliced into the libei receiver's events while input is away,
  D  a NaN cursor_position on mutter's Activated and a NaN delta spliced in ahead of it.
Then a third plain crossing. Prints one line per step and a final VERDICT line.
"""
import collections
import logging
import math
import os
import sys
import threading
import time

from gi.repository import Gio, GLib

SRC = os.path.abspath(sys.argv[1])
for sub in ("win_app", ""):
    sys.path.insert(0, os.path.join(SRC, sub))

import capture_portal  # noqa: E402
import desktop_portal  # noqa: E402
import libei  # noqa: E402
import portal  # noqa: E402
from core import return_edge  # noqa: E402

NAN = float("nan")
IC_NAME, IC_PATH, IC = "org.gnome.Mutter.InputCapture", "/org/gnome/Mutter/InputCapture", "org.gnome.Mutter.InputCapture"
ICS = IC + ".Session"
RD_NAME, RD_PATH, RD = "org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop", "org.gnome.Mutter.RemoteDesktop"
HANDLE = "/org/freedesktop/portal/desktop/session/1_99/pr71"
BUS = Gio.bus_get_sync(Gio.BusType.SESSION)

records = []


class Recorder(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())


logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="  log %(levelname)s %(name)s: %(message)s")
logging.getLogger().addHandler(Recorder())


def say(*parts):
    print(*parts, flush=True)


def vardict(values):
    return {key: ("v", value) for key, value in values.items()}


def gvariant(key, value):
    if key == "cursor_position":
        return GLib.Variant("(dd)", (float(value[0]), float(value[1])))
    if key == "activation_id":
        return GLib.Variant("u", int(value))
    raise KeyError(key)


class MutterPortalBus:
    """Beamer's portal bus seam (portal.JeepneyBus's contract), answered by mutter's own API."""

    def __init__(self):
        self.unique_name = ":1.99"
        self.closed = False
        self.session = None
        self.ids = {}  # mutter's barrier id: Beamer's
        self.force_nan_position = False
        self.calls = []
        self._signals = collections.deque()
        self._lock = threading.Lock()
        self._read, self._write = os.pipe()
        self._subscription = None

    def _icall(self, path, iface, method, args=None, reply="()"):
        try:
            return BUS.call_sync(IC_NAME, path, iface, method, args, GLib.VariantType(reply),
                                 Gio.DBusCallFlags.NONE, 5000, None).unpack()
        except GLib.Error as exc:
            raise portal.PortalError(f"{method}: {exc.message}") from exc

    def _respond(self, body):
        options = next(item for item in body if isinstance(item, dict))
        token = options["handle_token"][1]
        sender = self.unique_name.lstrip(":").replace(".", "_")
        return f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

    def emit(self, path, interface, member, body):
        with self._lock:
            self._signals.append(("signal", path, interface, member, body))
        os.write(self._write, b"x")

    def call(self, path, interface, method, signature, body):
        if self.closed:
            raise portal.PortalError("the connection is closed")
        self.calls.append(method)
        if interface == portal.PROPERTIES and method == "Get":
            return (("u", 1),)
        if interface == portal.SESSION and method == "Close":
            self._icall(self.session, ICS, "Close")
            return ()
        if method == "CreateSession":
            request = self._respond(body)
            (self.session,) = self._icall(IC_PATH, IC, "CreateSession", GLib.Variant("(u)", (3,)), "(o)")
            self._subscription = BUS.signal_subscribe(IC_NAME, ICS, None, self.session, None,
                                                      Gio.DBusSignalFlags.NONE, self._on_signal)
            self.emit(request, portal.REQUEST, "Response", (0, vardict({"session_handle": HANDLE, "capabilities": 3})))
            return (request,)
        if method == "GetZones":
            request = self._respond(body)
            serial, regions = self._icall(self.session, ICS, "GetZones", None, "(ua(uuii))")
            self.emit(request, portal.REQUEST, "Response", (0, vardict({"zones": [tuple(r) for r in regions], "zone_set": serial})))
            return (request,)
        if method == "SetPointerBarriers":
            request = self._respond(body)
            listed, zone_set = body[2], body[3]
            self._icall(self.session, ICS, "ClearBarriers")
            self.ids, failed = {}, []
            for barrier in listed:
                ours, position = barrier["barrier_id"][1], tuple(barrier["position"][1])
                try:
                    (theirs,) = self._icall(self.session, ICS, "AddBarrier", GLib.Variant("(u(iiii))", (zone_set, position)), "(u)")
                    self.ids[theirs] = ours
                except portal.PortalError as exc:
                    say("  mutter refused barrier", ours, position, exc)
                    failed.append(ours)
            self.emit(request, portal.REQUEST, "Response", (0, vardict({"failed_barriers": failed})))
            return (request,)
        if method in ("Enable", "Disable"):
            self._icall(self.session, ICS, method)
            return ()
        if method == "Release":
            options = {key: gvariant(key, value[1]) for key, value in body[1].items() if key == "cursor_position"}
            self._icall(self.session, ICS, "Release", GLib.Variant("(a{sv})", (options,)))
            return ()
        if method == "ConnectToEIS":
            reply, fds = BUS.call_with_unix_fd_list_sync(IC_NAME, self.session, ICS, "ConnectToEIS", None,
                                                         GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, 5000, None, None)
            return (fds.get(reply.unpack()[0]),)
        raise portal.PortalError(f"{interface}.{method} is not in this harness")

    def _on_signal(self, _conn, _sender, _path, _iface, member, params):
        args = params.unpack()
        if member == "Activated":
            barrier, activation, point = args
            if self.force_nan_position:
                self.force_nan_position = False
                say("  forced: Activated cursor_position", point, "-> (nan, nan)")
                point = (NAN, NAN)
            options = {"activation_id": activation, "cursor_position": tuple(point), "barrier_id": self.ids.get(barrier, 0)}
        elif member == "Deactivated":
            options = {"activation_id": args[0]}
        elif member == "ZonesChanged":
            options = {}
        elif member == "Disabled":
            options = {}
        else:
            return
        events.append(member)
        self.emit(portal.OBJECT_PATH, capture_portal.INTERFACE, member, (HANDLE, vardict(options)))

    def receive(self, timeout):
        with self._lock:
            found = list(self._signals)
            self._signals.clear()
        if not found and timeout > 0:
            time.sleep(min(timeout, 0.01))
        return found

    def fileno(self):
        return self._read

    def abort(self):
        self.closed = True

    def close(self):
        if self._subscription is not None:
            BUS.signal_unsubscribe(self._subscription)
        self.closed = True


class Splicer:
    """The real libei receiver, with forced NaN events put among its events when asked."""

    def __init__(self, inner):
        self.inner = inner
        self.pointer = None
        self.now = 0  # NaN motions to put in on the next read
        self.after_start = False  # one NaN motion right after the next pointer start
        self.spliced = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def events(self):
        out = []
        for event in self.inner.events():
            out.append(event)
            if event[0] in ("motion", "start") and len(event) > 1 and event[1].has(libei.CAP_POINTER):
                self.pointer = event[1]
            if event[0] == "start" and self.after_start and self.pointer is event[1]:
                self.after_start = False
                out.append(("motion", self.pointer, 10.0, NAN))
                self.spliced.append(("after start", hooks._activation is None))
        if self.now and self.pointer is not None:
            for _ in range(self.now):
                out.extend([("motion", self.pointer, NAN, 1.0), ("frame", self.pointer, 0)])
            self.spliced.append(("now", self.now))
            self.now = 0
        return out


events = []
state = {"away": False, "pushes": 0, "remote": [], "failures": [], "homes": 0}


def on_motion(dx, dy):
    if state["away"]:
        state["remote"].append((dx, dy))
    else:
        state["pushes"] += 1
        if state["pushes"] >= 2:
            state["away"] = True


def on_failure(exc):
    state["failures"].append(repr(exc))


def pump_until(condition, seconds, step=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if step is not None:
            step()
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class Hand:
    """mutter's RemoteDesktop EIS pointer, through Beamer's libei sender."""

    def __init__(self):
        (path,) = BUS.call_sync(RD_NAME, RD_PATH, RD, "CreateSession", None, GLib.VariantType("(o)"),
                                Gio.DBusCallFlags.NONE, 5000, None).unpack()
        BUS.call_sync(RD_NAME, path, RD + ".Session", "Start", None, None, Gio.DBusCallFlags.NONE, 5000, None)
        reply, fds = BUS.call_with_unix_fd_list_sync(RD_NAME, path, RD + ".Session", "ConnectToEIS",
                                                     GLib.Variant("(a{sv})", ({},)), GLib.VariantType("(h)"),
                                                     Gio.DBusCallFlags.NONE, 5000, None, None)
        self.path = path
        self.ctx = libei.Context(fds.get(reply.unpack()[0]), sender=True, name="PR71 hand")
        self.pointer, self.sequence = None, 0
        pump_until(self._find, 5)
        if self.pointer is None:
            raise SystemExit("VERDICT INCONCLUSIVE: no EIS pointer device from mutter's RemoteDesktop")

    def _find(self):
        for event in self.ctx.events():
            if event[0] == "device_resumed" and event[1].has(libei.CAP_POINTER) and self.pointer is None:
                self.pointer = event[1]
        return self.pointer is not None

    def begin(self):
        self.sequence += 1
        self.ctx.start(self.pointer, self.sequence)

    def move(self, dx, dy):
        self.ctx.motion(self.pointer, dx, dy)
        self.ctx.frame(self.pointer)
        self.ctx.events()


def glib_loop():
    GLib.MainLoop().run()


def cross(hand, label, nan_position=False, nan_early=False):
    state["pushes"] = 0
    if nan_position:
        bus.force_nan_position = True
    if nan_early:
        splicer.after_start = True
    hand.begin()
    ok = pump_until(lambda: state["away"] and hooks._away, 6, step=lambda: hand.move(25.0, 0.0))
    say(f"{label}: crossed to the Mac" if ok else f"{label}: FAILED to cross (pushes {state['pushes']}, activation {hooks._activation})")
    return ok


def moves_arrive(hand, label, count=3):
    before = len(state["remote"])
    for _ in range(count):
        hand.move(4.0, 1.0)
        time.sleep(0.03)
    pump_until(lambda: len(state["remote"]) - before >= count, 2)
    got = state["remote"][before:]
    finite = all(math.isfinite(x) and math.isfinite(y) for x, y in got)
    ok = len(got) >= count and finite
    say(f"{label}: {len(got)} of {count} later moves reached the Mac, all finite: {finite}")
    return ok


def come_home(label):
    state["away"] = False
    ok = pump_until(lambda: hooks._activation is None and not hooks._away, 4)
    say(f"{label}: input came home, capture released" if ok else f"{label}: FAILED to come home (activation {hooks._activation})")
    time.sleep(1.2)  # GNOME's Disabled after a release, and the barriers placed again
    return ok


def alive():
    thread = hooks._thread
    return thread is not None and thread.is_alive() and not hooks._stopping.is_set()


def main():
    global hooks, bus, splicer
    threading.Thread(target=glib_loop, daemon=True).start()
    say("source", SRC)
    bus = MutterPortalBus()
    splicer = None

    def ei_factory(fd):
        global splicer
        splicer = Splicer(capture_portal._ei_receiver(fd))
        return splicer

    hooks = capture_portal.Hooks(lambda *a: True, lambda *a: True, on_motion, connect=lambda: bus, ei=ei_factory,
                                 tokens=portal.TokenStore("pr71-harness", base=os.environ.get("XDG_STATE_HOME")))
    hooks.grab_while(lambda: state["away"])
    hooks.barriers_from(lambda: [return_edge.ReturnEdge("right")])
    hooks.on_home = lambda: state.__setitem__("homes", state["homes"] + 1)
    hooks.on_failure = on_failure
    hooks.start()
    if not pump_until(lambda: "Enable" in bus.calls, 5):
        say("VERDICT INCONCLUSIVE: the capture session was never enabled; calls", bus.calls)
        return 2
    say("capture enabled on mutter; barriers", sorted(bus.ids.items()))
    hand = Hand()
    results = {}

    results["A cross"] = cross(hand, "A")
    results["A moves"] = moves_arrive(hand, "A")

    seen = len(records)
    hand.move(NAN, 0.0)
    time.sleep(0.2)
    # Dropped with a warning (fixed) or failing as it is read (before the fix): either way it arrived.
    forwarded = any("not a number" in message or "could not be read" in message for message in records[seen:])
    say(f"B1: a NaN delta sent through mutter; mutter forwarded it to the capture: {forwarded}")
    results["B1 moves"] = moves_arrive(hand, "B1")

    splicer.now = 2
    hand.move(4.0, 1.0)
    time.sleep(0.2)
    say("B2: NaN deltas spliced into the libei events while away:", splicer.spliced)
    results["B2 moves"] = moves_arrive(hand, "B2")
    results["B alive"] = alive()
    results["C home"] = come_home("C")

    results["D cross"] = cross(hand, "D", nan_position=True, nan_early=True)
    say("D: spliced", splicer.spliced[-1:], "(True means it arrived before the activation)")
    results["D moves"] = moves_arrive(hand, "D")
    results["D home"] = come_home("D")

    results["E cross"] = cross(hand, "E")
    results["E moves"] = moves_arrive(hand, "E")
    results["E home"] = come_home("E")

    stopped = [message for message in records if "capture stopped" in message]
    results["thread alive"] = alive()
    results["no failure"] = not state["failures"] and not stopped
    say("mutter signals:", collections.Counter(events))
    say("failures:", state["failures"], "| 'capture stopped' log lines:", len(stopped))
    hooks.stop()
    try:
        BUS.call_sync(RD_NAME, hand.path, RD + ".Session", "Stop", None, None, Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error:
        pass
    failed = [name for name, ok in results.items() if not ok]
    say("RESULTS", results)
    say("VERDICT", "PASS: no forced NaN stopped capture" if not failed else f"FAIL: {failed}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
