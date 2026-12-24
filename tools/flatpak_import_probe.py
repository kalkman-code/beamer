"""Import the installed Linux app without creating a window or reading settings."""
import ctypes
import ctypes.util
import importlib
import os
from pathlib import Path

ROOT = Path("/app/share/beamer")
WINDOWS_ONLY = {
    "autostart_win", "capture_win", "clipboard_win", "desktop_win", "drop_helper_ipc",
    "drop_helper_main", "file_drag_win", "firewall_win", "input_injector",
    "secure_desktop_win", "secure_service_host", "secure_store_acl", "secure_worker",
    "secure_approval_win", "secure_service_keys",
    "touchpad_injector", "unlock_win",
}
names = ["core"] + sorted(f"core.{p.stem}" for p in (ROOT / "core").glob("*.py") if p.stem != "__init__")
names += sorted(p.stem for p in (ROOT / "win_app").glob("*.py") if p.stem not in WINDOWS_ONLY)
for name in names:
    module = importlib.import_module(name)
    path = Path(module.__file__).resolve()
    if not path.is_relative_to(ROOT):
        raise RuntimeError(f"{name} loaded outside the installed app: {path}")
    print(f"ok {name} {path}", flush=True)
import libei
libei._load()
print("ok native ei production loader", flush=True)
import xkb_x11
xkb_x11._load()
print("ok native xkbcommon, xkbcommon-x11, xcb production loader", flush=True)
import platform_parts
from PySide6.QtCore import qVersion
import PySide6
from headless_viewer import NativeViewer
viewer = NativeViewer()
print(f"ok native viewer; Qt {qVersion()}, PySide {PySide6.__version__}", flush=True)
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QPainter
from core.portal_peek import Frame
from core.portal_presentation import pens
from effect_overlay import qpath, replay
image = QImage(160, 96, QImage.Format.Format_RGB32)
image.fill(0xff557799)
buffer = QBuffer()
buffer.open(QIODevice.OpenModeFlag.WriteOnly)
if not image.save(buffer, "JPEG"):
    raise RuntimeError("Portal JPEG encoder is unavailable")
frame = Frame(bytes(buffer.data()), 160, 96, "jpeg")
candidate = dict(screen=(0, 0, 1000, 600), point=(0, 300), edge="left")
layers = pens(frame, candidate)
canvas = QImage(1000, 600, QImage.Format.Format_ARGB32)
canvas.fill(0)
painter = QPainter(canvas)
try:
    replay(painter, layers)
finally:
    painter.end()
op = next(op for layer in layers for op in layer.ops if op[0] == "image")
centre = qpath(op[1]).boundingRect().center()
colour = canvas.pixelColor(round(centre.x()), round(centre.y()))
if colour.alpha() == 0 or abs(colour.red() - 85) > 8:
    raise RuntimeError("Portal view did not render its synthetic frame")
print("ok portal view: synthetic JPEG decoded and painted in memory", flush=True)
expected = "x11" if os.environ.get("XDG_SESSION_TYPE") == "x11" else "wayland"
if platform_parts.WAYLAND != (expected == "wayland"):
    raise RuntimeError(f"Wrong platform back ends for {expected}")
print(f"passed: {len(names)} installed modules, 4 native libraries, {expected} back ends", flush=True)
