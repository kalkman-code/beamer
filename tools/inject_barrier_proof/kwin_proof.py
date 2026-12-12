"""Does KWin capture EIS-injected motion at an InputCapture barrier? Nested kwin_wayland --virtual,
its own org.kde.KWin.EIS interfaces (no portal, no dialog). DX, BARRIER_X and MODE from the environment:
MODE=relative pushes with the relative pointer, MODE=absolute as Beamer 1.5.10's shortcut did (absolute
positions held on the display), MODE=beamer as 1.5.11's (one absolute place, then relative steps)."""
import os
import sys
import time
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "win_app"))
import libei  # noqa: E402  Beamer's own libei wrapper, the route its injection takes

BUS = Gio.bus_get_sync(Gio.BusType.SESSION)
KWIN = "org.kde.KWin"
seen = {"activated": None}


def call(path, iface, method, args=None, reply="()"):
    return BUS.call_sync(KWIN, path, iface, method, args, GLib.VariantType(reply),
                         Gio.DBusCallFlags.NONE, 5000, None).unpack()


def pump(seconds):
    end = time.monotonic() + seconds
    ctx = GLib.MainContext.default()
    while time.monotonic() < end:
        ctx.iteration(False)
        time.sleep(0.005)


def main():
    (capture,) = call("/org/kde/KWin/EIS/InputCapture", "org.kde.KWin.EIS.InputCaptureManager",
                      "addInputCapture", GLib.Variant("(u)", (3,)), "(o)")
    print("capture", capture)

    def on_signal(_c, _s, _p, _i, signal, params):
        print("signal", signal, params.unpack())
        if signal == "activated":
            seen["activated"] = params.unpack()

    BUS.signal_subscribe(KWIN, "org.kde.KWin.EIS.InputCapture", None, capture, None,
                         Gio.DBusSignalFlags.NONE, on_signal)
    # KWin triggers on a barrier on the last pixel column; one at x = width never fires.
    x = int(os.environ.get("BARRIER_X", "1599"))
    call(capture, "org.kde.KWin.EIS.InputCapture", "enable",
         GLib.Variant("(a(u(ii)(ii)))", ([(1, (x, 0), (x, 899))],)))
    print("enabled with barrier at x =", x)

    reply, fds = BUS.call_with_unix_fd_list_sync(
        KWIN, "/org/kde/KWin/EIS/RemoteDesktop", "org.kde.KWin.EIS.RemoteDesktop", "connectToEIS",
        GLib.Variant("(i)", (63,)), GLib.VariantType("(hi)"), Gio.DBusCallFlags.NONE, 5000, None, None)
    handle, cookie = reply.unpack()
    ctx = libei.Context(fds.get(handle), sender=True, name="Beamer proof")
    mode = os.environ.get("MODE", "relative")
    pointer = absolute = None
    deadline = time.monotonic() + 5
    while (pointer is None or absolute is None) and time.monotonic() < deadline:
        pump(0.02)
        for event in ctx.events():
            print("ei", event[0])
            if event[0] == "device_resumed" and event[1].has(libei.CAP_POINTER):
                pointer = event[1]
            if event[0] == "device_resumed" and event[1].has(libei.CAP_POINTER_ABSOLUTE):
                absolute = event[1]
    print("devices: relative", pointer is not None, "absolute", absolute is not None)
    if pointer is None or absolute is None:
        print("VERDICT inconclusive: KWin did not offer both pointer devices")
        return 1
    ctx.start(pointer, 1)
    ctx.start(absolute, 2)
    dx = float(os.environ.get("DX", "24"))
    start = x - 4
    if mode != "relative":
        ctx.absolute(absolute, float(start), 450.0)
        ctx.frame(absolute)
        pump(0.05)
    # From mid-screen (relative) the pointer needs more steps to reach the barrier.
    for step in range(1, 200 if mode == "relative" else 7):
        if mode == "absolute":
            ctx.absolute(absolute, float(min(start + dx * step, x)), 450.0)
            ctx.frame(absolute)
        else:
            ctx.motion(pointer, dx, 0.0)
            ctx.frame(pointer)
        ctx.events()
        pump(0.02)
        if seen["activated"] is not None:
            break
    pump(1.0)
    print("VERDICT", mode, "barrier captured EIS-injected motion" if seen["activated"] is not None
          else "no activated: EIS-injected motion was not captured at the barrier")
    return 0


if __name__ == "__main__":
    sys.exit(main())
