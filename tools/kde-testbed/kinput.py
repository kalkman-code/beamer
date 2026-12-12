#!/usr/bin/env python3
"""Inject input into the nested KWin session (needs KWIN_WAYLAND_NO_PERMISSION_CHECKS=1 on that KWin).
  kinput.py move X Y | click X Y [left|right] | key EVDEV_CODE [down|up|tap] | type TEXT | rel DX DY
"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "pyproto"))
from pywayland.client import Display
from fake_input import OrgKdeKwinFakeInput

state = {}
def on_global(reg, gid, iface, ver):
    if iface == "org_kde_kwin_fake_input":
        state["fi"] = reg.bind(gid, OrgKdeKwinFakeInput, min(ver, 6))

d = Display("kde-test"); d.connect()
reg = d.get_registry(); reg.dispatcher["global"] = on_global
d.roundtrip(); d.roundtrip()
fi = state["fi"]; fi.authenticate("kinput", "nested test bed")
BTN = {"left": 0x110, "right": 0x111, "middle": 0x112}
KEYS = {c: k for k, c in enumerate("1234567890", 2)}
KEYS.update({c: k for c, k in zip("qwertyuiop", range(16, 26))})
KEYS.update({c: k for c, k in zip("asdfghjkl", range(30, 39))})
KEYS.update({c: k for c, k in zip("zxcvbnm", range(44, 51))})
KEYS.update({" ": 57, "\n": 28})
def flush(): d.flush(); d.roundtrip()
a = sys.argv[1:]
if a[0] == "move":
    fi.pointer_motion_absolute(float(a[1]), float(a[2]))
elif a[0] == "rel":
    fi.pointer_motion(float(a[1]), float(a[2]))
elif a[0] == "click":
    fi.pointer_motion_absolute(float(a[1]), float(a[2])); flush(); time.sleep(0.2)
    b = BTN[a[3] if len(a) > 3 else "left"]; fi.button(b, 1); flush(); time.sleep(0.08); fi.button(b, 0)
elif a[0] == "key":
    code = int(a[1]); mode = a[2] if len(a) > 2 else "tap"
    if mode in ("down", "tap"): fi.keyboard_key(code, 1); flush()
    if mode == "tap": time.sleep(0.05)
    if mode in ("up", "tap"): fi.keyboard_key(code, 0)
elif a[0] == "type":
    for ch in a[1]:
        fi.keyboard_key(KEYS[ch], 1); flush(); time.sleep(0.03); fi.keyboard_key(KEYS[ch], 0); flush(); time.sleep(0.03)
flush(); d.disconnect()
