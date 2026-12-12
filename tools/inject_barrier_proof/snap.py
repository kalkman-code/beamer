"""One PNG of a private headless mutter's monitor, through its ScreenCast API and a private PipeWire.

No session manager runs (it would watch the machine's real audio and Bluetooth), so the screen-cast
stream is linked to the capture by hand with pw-link. The pointer is drawn into the picture.
"""
import subprocess
import time

from gi.repository import Gio, GLib

SC = "org.gnome.Mutter.ScreenCast"
SC_PATH = "/org/gnome/Mutter/ScreenCast"


def _call(bus, path, iface, method, args=None, reply=None):
    return bus.call_sync(SC, path, iface, method, args, GLib.VariantType(reply) if reply else None,
                         Gio.DBusCallFlags.NONE, 5000, None)


def _ports(flag):
    out = subprocess.run(["pw-link", flag], capture_output=True, text=True, timeout=5).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def snap(bus, path, timeout=10.0):
    (session,) = _call(bus, SC_PATH, SC, "CreateSession", GLib.Variant("(a{sv})", ({},)), "(o)").unpack()
    try:
        (stream,) = _call(bus, session, SC + ".Session", "RecordMonitor",
                          GLib.Variant("(sa{sv})", ("", {"cursor-mode": GLib.Variant("u", 1)})), "(o)").unpack()
        nodes = []
        sub = bus.signal_subscribe(SC, SC + ".Stream", "PipeWireStreamAdded", stream, None,
                                   Gio.DBusSignalFlags.NONE, lambda *a: nodes.append(a[5].unpack()[0]))
        _call(bus, session, SC + ".Session", "Start")
        end = time.monotonic() + 5
        while not nodes and time.monotonic() < end:
            time.sleep(0.05)
        bus.signal_unsubscribe(sub)
        if not nodes:
            return "no PipeWire stream from mutter"
        outputs_before = set(_ports("-o"))
        inputs_before = set(_ports("-i"))
        grab = subprocess.Popen(["gst-launch-1.0", "-q", "pipewiresrc", f"path={nodes[0]}", "num-buffers=1",
                                 "always-copy=true", "!", "videoconvert", "!", "pngenc", "!", "filesink",
                                 f"location={path}"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        end = time.monotonic() + timeout
        linked = False
        while grab.poll() is None and time.monotonic() < end:
            if not linked:
                ins = [p for p in _ports("-i") if p not in inputs_before]
                outs = [p for p in _ports("-o") if p not in outputs_before] or [p for p in _ports("-o") if "screen" in p.lower() or "mutter" in p.lower() or "meta" in p.lower()]
                if ins and outs:
                    subprocess.run(["pw-link", outs[0], ins[0]], capture_output=True, timeout=5)
                    linked = True
            time.sleep(0.1)
        if grab.poll() is None:
            grab.terminate()
            grab.wait(5)
            return f"capture timed out (linked {linked}); ports out {_ports('-o')} in {_ports('-i')}"
        return "ok" if grab.returncode == 0 else f"gst exit {grab.returncode}: {grab.stdout.read()[-400:]}"
    finally:
        try:
            _call(bus, session, SC + ".Session", "Stop")
        except GLib.Error:
            pass
