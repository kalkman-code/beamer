"""Does a full-screen GNOME Connections window stop Beamer's Wayland capture? Real mutter, real app.

SaifAqqad, PR71 comment 19-11-2026 03:57 GMT: "when there is a full screen app (in my case the gnome
connections app) it seems it'll stop moving the cursor to the other device unless i do it the
other way (other device to gnome, and then back)".

Runs inside run_fullscreen_capture.sh: a private headless mutter, a private Xvnc for Connections to
show, and Beamer's real capture_portal.Hooks behind nan_capture_proof's mutter portal bus. A
RemoteDesktop EIS pointer is the hand on the mouse. Each case pushes the pointer into the
right-edge barrier and records whether mutter activates capture:
  A  no window
  B  Connections full screen and showing the VNC desktop, pointer over it, no click
  C  the same after a click inside the remote desktop
  D  after input came back from the other device (Release with a cursor position)
  E, F the same full-screen window, pushing along the edge's two ends (y=0 and y=899); "EEE" repeats
argv: <beamer source tree> <case list, default ABCD; "AAA" repeats A>. Prints one line per step and a VERDICT line.
"""
import ctypes
import json
import os
import subprocess
import sys
import time

import nan_capture_proof as base
from nan_capture_proof import BUS, GLib, Gio, RD, RD_NAME, libei, portal, pump_until, say

import capture_portal  # noqa: E402  (base put the source tree on sys.path)
from snap import snap  # noqa: E402
from core import return_edge  # noqa: E402

BTN_LEFT = 0x110
REMOTE = os.environ.get("PROOF_VNC_DISPLAY", ":57")


class Remote:
    """The VNC desktop's own pointer, read from its X server: proof that Connections forwards moves."""

    def __init__(self):
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XDefaultRootWindow.restype = ctypes.c_ulong
        self.x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self.display = self.x11.XOpenDisplay(REMOTE.encode())
        if not self.display:
            raise SystemExit(f"VERDICT INCONCLUSIVE: cannot open the VNC desktop {REMOTE}")
        self.root = self.x11.XDefaultRootWindow(self.display)
        # A coloured remote desktop, so a screenshot shows it filling the monitor.
        self.x11.XSetWindowBackground.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
        self.x11.XClearWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.x11.XFlush.argtypes = [ctypes.c_void_p]
        self.x11.XSetWindowBackground(self.display, self.root, 0x2E7D6A)
        self.x11.XClearWindow(self.display, self.root)
        self.x11.XFlush(self.display)

    def pointer(self):
        root, child = ctypes.c_ulong(), ctypes.c_ulong()
        rx, ry, wx, wy, mask = (ctypes.c_int() for _ in range(5))
        self.x11.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong] + [ctypes.c_void_p] * 7
        self.x11.XQueryPointer(self.display, self.root, ctypes.byref(root), ctypes.byref(child),
                               ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy),
                               ctypes.byref(mask))
        return rx.value, ry.value


class Hand(base.Hand):
    """mutter's RemoteDesktop EIS devices: relative pointer, button, absolute pointer."""

    def _find(self):
        self.devices = getattr(self, "devices", [])
        for event in self.ctx.events():
            if event[0] == "device_resumed":
                self.devices.append(event[1])
                if event[1].has(libei.CAP_POINTER) and self.pointer is None:
                    self.pointer = event[1]
        return self.pointer is not None and len(self.devices) >= 2

    def with_cap(self, cap):
        return next((d for d in self.devices if d.has(cap)), None)

    def click(self):
        device = self.with_cap(libei.CAP_BUTTON) or self.pointer
        self.sequence += 1
        self.ctx.start(device, self.sequence)
        for down in (True, False):
            self.ctx.button(device, BTN_LEFT, down)
            self.ctx.frame(device)
            self.ctx.events()
            time.sleep(0.05)

    def place(self, x, y):
        device = self.with_cap(libei.CAP_POINTER_ABSOLUTE)
        self.sequence += 1
        self.ctx.start(device, self.sequence)
        # mutter can drop the first absolute frame after the relative device was in use: send twice.
        for _ in range(2):
            self.ctx.absolute(device, x, y)
            self.ctx.frame(device)
            self.ctx.events()
            time.sleep(0.05)


ARMED = {"take": False}


def on_motion(dx, dy):
    """The "Mac": takes the input after two captured motions, but only while an attempt is armed.
    nan_capture_proof's stand-in never resets its count, so a motion still in flight after home()
    took the input again and nothing let go (seen once, 19-11-2026)."""
    state = base.state
    if state["away"]:
        state["remote"].append((dx, dy))
    elif ARMED["take"]:
        state["pushes"] += 1
        if state["pushes"] >= 2:
            state["away"] = True
            ARMED["take"] = False


def attempt(hand, remote, label, pushes=80):
    """Push right; True if mutter activated capture and Beamer took the input away."""
    state = base.state
    state["pushes"], state["away"] = 0, False
    ARMED["take"] = True
    before = remote.pointer()
    activated = base.events.count("Activated")
    hand.begin()
    for _ in range(pushes):
        hand.move(25.0, 0.0)
        time.sleep(0.01)
        if base.hooks._away:
            break
    pump_until(lambda: base.hooks._away, 1)
    ARMED["take"] = False
    after = remote.pointer()
    crossed = bool(base.hooks._away) and base.events.count("Activated") > activated
    if not crossed:
        say(f"  {label}: local pointer {local_pointer()}, capture enabled {base.hooks._session and base.hooks._session.enabled},"
            f" portal calls so far {base.bus.calls}")
    say(f"{label}: {'CROSSED' if crossed else 'DID NOT CROSS'}; Activated signals {base.events.count('Activated') - activated};"
        f" VNC desktop pointer {before} -> {after}")
    return crossed


HOME_FAILURES = []


def home(label):
    """The other device gives the input back, as Beamer does: Release with a cursor position."""
    base.state["away"] = False
    ok = pump_until(lambda: base.hooks._activation is None and not base.hooks._away, 4)
    time.sleep(1.2)
    say(f"{label}: input came home" if ok else f"{label}: FAILED to come home")
    if not ok:
        HOME_FAILURES.append(label)
    return ok


SHELL = os.environ.get("PROOF_COMPOSITOR") == "gnome-shell"


def shell_eval(script):
    """gnome-shell's Eval, open only because this private shell runs in unsafe mode."""
    ok, result = BUS.call_sync("org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell", "Eval",
                               GLib.Variant("(s)", (script,)), GLib.VariantType("(bs)"),
                               Gio.DBusCallFlags.NONE, 5000, None).unpack()
    return result if ok else f"error: {result}"


def focus_window():
    if not SHELL:
        return "(plain mutter: no window query)"
    return shell_eval("(() => { const w = global.display.focus_window; return w ? JSON.stringify({title: w.get_title(), "
                      "app: w.get_wm_class(), fullscreen: w.is_fullscreen(), frame: (r => [r.x, r.y, r.width, r.height])"
                      "(w.get_frame_rect())}) : 'none'; })()")


def local_pointer():
    return shell_eval("JSON.stringify(global.get_pointer().slice(0, 2))") if SHELL else "(plain mutter)"


def shot(name):
    path = os.path.join(os.environ["PROOF_LOGS"], f"{name}.png")
    if SHELL:
        try:
            ok, _ = BUS.call_sync("org.gnome.Shell.Screenshot", "/org/gnome/Shell/Screenshot", "org.gnome.Shell.Screenshot",
                                  "Screenshot", GLib.Variant("(bbs)", (True, False, path)), GLib.VariantType("(bs)"),
                                  Gio.DBusCallFlags.NONE, 10000, None).unpack()
            result = "ok" if ok else "refused"
        except GLib.Error as exc:
            result = exc.message
    else:
        result = snap(BUS, path)
    say(f"  screenshot {name}.png:", result)


def start_connections(uri, log):
    env = dict(os.environ, GDK_BACKEND="wayland", WAYLAND_DISPLAY=os.environ["PROOF_WAYLAND"],
               GSETTINGS_BACKEND="keyfile", NO_AT_BRIDGE="1")
    env.pop("DISPLAY", None)
    return subprocess.Popen(["gnome-connections", "--fullscreen", uri], env=env,
                            stdout=log, stderr=subprocess.STDOUT)


def main():
    cases = sys.argv[2] if len(sys.argv) > 2 else "ABCD"
    import threading
    threading.Thread(target=base.glib_loop, daemon=True).start()
    say("source", base.SRC, "at", os.environ.get("PROOF_SOURCE_SHA", "(SHA not given)"))
    base.bus = bus = base.MutterPortalBus()
    hooks = capture_portal.Hooks(lambda *a: True, lambda *a: True, on_motion, connect=lambda: bus,
                                 tokens=portal.TokenStore("linux160-harness", base=os.environ.get("XDG_STATE_HOME")))
    base.hooks = hooks
    hooks.grab_while(lambda: base.state["away"])
    hooks.barriers_from(lambda: [return_edge.ReturnEdge("right")])
    hooks.on_failure = base.on_failure
    hooks.start()
    if not pump_until(lambda: "Enable" in bus.calls, 5):
        say("VERDICT INCONCLUSIVE: capture never enabled; calls", bus.calls)
        return 2
    say("capture enabled on mutter; barriers", sorted(bus.ids.items()))
    hand = Hand()
    say("EIS devices:", [(d.name if hasattr(d, "name") else "?", [c for c in libei.CAPS if d.has(c)]) for d in hand.devices])
    remote = Remote()
    results = {}
    if SHELL:
        # The shell starts in the Overview, where the pointer meets thumbnails, not windows.
        say("shell: leave the Overview:", shell_eval("Main.overview.hide(); Main.overview.visible"))
        time.sleep(2.0)
        say("shell: Overview visible:", shell_eval("Main.overview.visible"))
    app = None
    log = open(os.path.join(os.environ["PROOF_LOGS"], "connections.log"), "w")
    try:
        for round_ in range(cases.count("A")):
            # Repeat A ("AAAA") to see whether a crossing with no window is ever missed.
            name = "A no window" + (f" #{round_ + 1}" if round_ else "")
            hand.place(800.0, 450.0)
            results[name] = attempt(hand, remote, name)
            home("A")
        app = start_connections(os.environ["PROOF_VNC_URI"], log)
        time.sleep(float(os.environ.get("PROOF_APP_WAIT", "8")))
        say("Connections running:", app.poll() is None)
        if SHELL:
            say("shell: leave the Overview, activate Connections:", shell_eval(
                "Main.overview.hide(); const w = global.get_window_actors().map(a => a.meta_window)"
                ".find(w => w.get_wm_class() === 'org.gnome.Connections'); if (w) Main.activateWindow(w); !!w"))
            time.sleep(2.0)
            say("shell: Overview visible:", shell_eval("Main.overview.visible"))
        focus = focus_window()
        say("focus window:", focus)
        if SHELL:
            # Only the shell can say the window is full screen; plain mutter proves it fills the monitor.
            try:
                state = json.loads(json.loads(focus))
            except (TypeError, ValueError):
                state = {}
            results["shell: Connections is the focus window, full screen, 0,0 1600x900"] = (
                state.get("app") == "org.gnome.Connections" and state.get("fullscreen") is True
                and state.get("frame") == [0, 0, 1600, 900])
        shot("1-connections-started")
        if SHELL:
            # The shell asks once whether Connections may inhibit shortcuts; a user who keeps using
            # it has answered. PROOF_INHIBIT=deny answers the other way.
            answer = os.environ.get("PROOF_INHIBIT", "allow")
            hand.place(899.0 if answer == "allow" else 700.0, 517.0)
            time.sleep(0.3)
            hand.click()
            time.sleep(1.0)
            say(f"shell: answered {answer} to the shortcut-inhibit dialog; modal now:",
                shell_eval("Main.modalCount"))
        # Full screen with scaling maps the 1600x900 monitor onto the 1280x720 desktop at 0.8.
        mapping = []
        # Not the top rows: there the pointer reveals Connections' own full-screen header bar.
        for x, y in ((40.0, 450.0), (800.0, 300.0), (1560.0, 860.0)):
            # A pointer that arrives with the window under it is an enter, which gtk-vnc does not
            # forward: move once more so the last position is a motion.
            hand.place(x - 10.0, y)
            hand.place(x, y)
            time.sleep(0.4)
            mapping.append(((x, y), remote.pointer()))
        say("monitor point -> VNC desktop pointer:", mapping)
        shot("2-after-mapping")
        results["Connections fills the monitor with the remote desktop (0.8 scale)"] = all(
            abs(rx - 0.8 * x) <= 8 and abs(ry - 0.8 * y) <= 8 for (x, y), (rx, ry) in mapping)
        if "B" in cases:
            hand.place(800.0, 450.0)
            hand.begin()
            for _ in range(5):
                hand.move(-20.0, 0.0)
                time.sleep(0.05)
            moved = remote.pointer()
            say("B: VNC desktop pointer after moves over Connections:", moved)
            results["B full screen, no click"] = attempt(hand, remote, "B full screen, no click")
            shot("3-case-B")
            if results["B full screen, no click"]:
                home("B")
        if "C" in cases:
            hand.place(800.0, 450.0)
            hand.click()
            time.sleep(0.3)
            results["C full screen, after click"] = attempt(hand, remote, "C full screen, after click")
            shot("4-case-C")
            if results["C full screen, after click"]:
                home("C")
        if "D" in cases:
            # The other device crosses back: Beamer's receiver places the pointer absolutely.
            hand.place(1500.0, 450.0)
            time.sleep(0.3)
            results["D after input came in"] = attempt(hand, remote, "D after input came in")
            if results["D after input came in"]:
                home("D")
        for case, y in (("E", 0.0), ("F", 899.0)):
            # The barrier runs the whole edge, y 0 to 899: push right along its two ends.
            for round_ in range(cases.count(case)):  # "EEEE" repeats E
                name = f"{case} full screen, pushing along y={int(y)}" + (f" #{round_ + 1}" if round_ else "")
                hand.place(1500.0, y)
                time.sleep(0.2)
                say(f"{case}: local pointer before the push {local_pointer()}")
                results[name] = attempt(hand, remote, name)
                if results[name]:
                    home(case)
        say("focus window at the end:", focus_window())
        say("Connections still running:", app.poll() is None)
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
            try:
                app.wait(5)
            except subprocess.TimeoutExpired:
                app.kill()
        hooks.stop()
        try:
            BUS.call_sync(RD_NAME, hand.path, RD + ".Session", "Stop", None, None, Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error:
            pass
    say("mutter signals:", dict(__import__("collections").Counter(base.events)))
    say("failures:", base.state["failures"])
    results["every crossing came home"] = not HOME_FAILURES
    say("RESULTS", results)
    blocked = [name for name, ok in results.items() if not ok]
    ran = "".join(sorted(set(cases)))
    say("VERDICT", f"CROSSES in every case run ({ran}, {len(results)} checks)" if not blocked
        else f"BLOCKED in {blocked}")
    return 0 if not blocked else 1


if __name__ == "__main__":
    sys.exit(main())
