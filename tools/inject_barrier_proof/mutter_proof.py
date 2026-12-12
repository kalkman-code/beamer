"""Does mutter stop and capture *injected* pointer motion at an InputCapture barrier?

Runs inside `dbus-run-session` with a nested `mutter --headless --virtual-monitor 1600x900`.
Talks to mutter's own org.gnome.Mutter.InputCapture and org.gnome.Mutter.RemoteDesktop, which
prompt nobody. Prints one line per step and a final VERDICT line.
"""
import os
import sys
import time
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "win_app"))
import libei  # noqa: E402  Beamer's own libei wrapper, the route its injection takes

BUS = Gio.bus_get_sync(Gio.BusType.SESSION)
IC_NAME, IC_PATH = "org.gnome.Mutter.InputCapture", "/org/gnome/Mutter/InputCapture"
RD_NAME, RD_PATH = "org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop"
loop = GLib.MainLoop()
seen = {"activated": None}


def call(name, path, iface, method, args=None, reply="()"):
    return BUS.call_sync(name, path, iface, method, args, GLib.VariantType(reply),
                         Gio.DBusCallFlags.NONE, 5000, None).unpack()


def introspect(name, path):
    xml = call(name, path, "org.freedesktop.DBus.Introspectable", "Introspect", None, "(s)")[0]
    return Gio.DBusNodeInfo.new_for_xml(xml)


def methods(node, iface):
    info = node.lookup_interface(iface)
    return {m.name: [a.signature for a in m.in_args] for m in info.methods} if info else {}


def pump(seconds):
    end = time.monotonic() + seconds
    ctx = GLib.MainContext.default()
    while time.monotonic() < end:
        ctx.iteration(False)
        time.sleep(0.005)


def main():
    ic = introspect(IC_NAME, IC_PATH)
    print("InputCapture methods:", methods(ic, "org.gnome.Mutter.InputCapture"))
    (session_path,) = call(IC_NAME, IC_PATH, "org.gnome.Mutter.InputCapture", "CreateSession",
                           GLib.Variant("(u)", (3,)), "(o)")
    print("capture session", session_path)
    sess = introspect(IC_NAME, session_path)
    sm = methods(sess, "org.gnome.Mutter.InputCapture.Session")
    print("capture session methods:", sm)

    def on_signal(_conn, _sender, _path, _iface, signal, params):
        print("signal", signal, params.unpack())
        if signal == "Activated":
            seen["activated"] = params.unpack()

    BUS.signal_subscribe(IC_NAME, "org.gnome.Mutter.InputCapture.Session", None, session_path, None,
                         Gio.DBusSignalFlags.NONE, on_signal)
    zones = call(IC_NAME, session_path, "org.gnome.Mutter.InputCapture.Session", "GetZones", None, "(ua(uuii))")
    print("zones", zones)
    serial, regions = zones
    width, height, x0, y0 = regions[0]
    right = x0 + width
    barrier = (right, y0, right, y0 + height - 1)
    added = call(IC_NAME, session_path, "org.gnome.Mutter.InputCapture.Session", "AddBarrier",
                 GLib.Variant("(u(iiii))", (serial, barrier)), "(u)")
    print("barrier", barrier, "->", added)
    call(IC_NAME, session_path, "org.gnome.Mutter.InputCapture.Session", "Enable")
    print("capture enabled")

    (rd_path,) = call(RD_NAME, RD_PATH, "org.gnome.Mutter.RemoteDesktop", "CreateSession", None, "(o)")
    print("remote desktop session", rd_path)
    call(RD_NAME, rd_path, "org.gnome.Mutter.RemoteDesktop.Session", "Start")
    print("remote desktop started")
    pump(0.5)
    if os.environ.get("VIA") == "eis":
        return push_through_eis(rd_path)
    # Push right well past the monitor: if barriers apply to this virtual device, capture starts.
    for _ in range(200):
        call(RD_NAME, rd_path, "org.gnome.Mutter.RemoteDesktop.Session", "NotifyPointerMotionRelative",
             GLib.Variant("(dd)", (float(os.environ.get("DX", "20")), 0.0)))
        pump(0.01)
        if seen["activated"] is not None:
            break
    pump(1.0)
    print("VERDICT", "barrier captured injected motion" if seen["activated"] is not None
          else "no Activated: injected motion was not captured at the barrier")
    try:
        call(RD_NAME, rd_path, "org.gnome.Mutter.RemoteDesktop.Session", "Stop")
        call(IC_NAME, session_path, "org.gnome.Mutter.InputCapture.Session", "Close")
    except GLib.Error as exc:
        print("teardown", exc.message)
    return 0


def push_through_eis(rd_path):
    """Beamer's own route: ConnectToEIS on the remote desktop session, then libei as a sender."""
    reply, fds = BUS.call_with_unix_fd_list_sync(
        RD_NAME, rd_path, "org.gnome.Mutter.RemoteDesktop.Session", "ConnectToEIS",
        GLib.Variant("(a{sv})", ({},)), GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, 5000, None, None)
    fd = fds.get(reply.unpack()[0])
    ctx = libei.Context(fd, sender=True, name="Beamer proof")
    pointer, sequence = None, 1
    deadline = time.monotonic() + 5
    while pointer is None and time.monotonic() < deadline:
        pump(0.02)
        for event in ctx.events():
            print("ei", event[0], *(event[2:] if len(event) > 2 else ()))
            if event[0] == "device_resumed" and event[1].has(libei.CAP_POINTER):
                pointer = event[1]
    if pointer is None:
        print("VERDICT inconclusive: no EIS pointer device")
        return 1
    ctx.start(pointer, sequence)
    dx = float(os.environ.get("DX", "20"))
    for _ in range(200):
        ctx.motion(pointer, dx, 0.0)
        ctx.frame(pointer)
        ctx.events()
        pump(0.01)
        if seen["activated"] is not None:
            break
    pump(1.0)
    print("VERDICT", "barrier captured EIS-injected motion" if seen["activated"] is not None
          else "no Activated: EIS-injected motion was not captured at the barrier")
    return 0


if __name__ == "__main__":
    sys.exit(main())
