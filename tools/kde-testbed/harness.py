"""Drives Beamer's real KDE capture path (capture_portal.Hooks) against the nested KWin and logs what the portal does.
usage: harness.py <seconds> <model...>   models: right left top bottom, right:start,middle (thirds), corner:top_right"""
import logging, os, sys, time
sys.path[:0] = [os.environ["B_SRC"] + "/win_app", os.environ["B_SRC"]]
logging.basicConfig(level=logging.DEBUG, format="%(asctime)s.%(msecs)03d %(levelname)s %(name)s %(message)s", datefmt="%H:%M:%S")
for noisy in ("asyncio",): logging.getLogger(noisy).setLevel(logging.INFO)
import capture_portal, linux_desktop
from core import return_edge as re_

def model(spec):
    if spec.startswith("corner:"):
        v, h = spec.split(":")[1].split("_")[::-1] if False else (None, None)
        raise SystemExit("corner specs not wired")
    edge, _, parts = spec.partition(":")
    return re_.PartEdge(edge, parts.split(",")) if parts else re_.ReturnEdge(edge)

models = [model(s) for s in sys.argv[2:]]
print("desktop:", linux_desktop.desktop(), flush=True)
t0 = time.monotonic()
def on_motion(dx, dy): print(f"{time.monotonic()-t0:7.2f} MOTION {dx:.1f},{dy:.1f}", flush=True)
def on_mouse(msg, x, y, data): print(f"{time.monotonic()-t0:7.2f} MOUSE {msg} {x},{y} {data}", flush=True)
def on_key(name, down, vk, us): print(f"{time.monotonic()-t0:7.2f} KEY {name} {'down' if down else 'up'} {vk}", flush=True)
h = capture_portal.Hooks(on_key, on_mouse, on_motion)
h.barriers_from(lambda: models)
h.grab_while(lambda: os.path.exists(os.environ["B_SRC"] + "/../away"))
h.on_home = lambda: print("HOME (desktop ended capture)", flush=True)
h.on_failure = lambda e: print("FAILURE", repr(e), flush=True)
h.on_permission = lambda s, d, r: print("PERMISSION", s, d, r, flush=True)
h.start()
print("started", flush=True)
end = t0 + float(sys.argv[1])
while time.monotonic() < end:
    time.sleep(0.2)
    if os.path.exists(os.environ["B_SRC"] + "/../release-now"): h._session and None; break
h.stop()
print("stopped", flush=True)
