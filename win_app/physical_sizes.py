"""Physical monitor dimensions, read only during the GUI's display refresh."""

import re
import sys

from core.physical_displays import millimetres, measured_map


def edid_size(edid):
    if (type(edid) is not bytes or len(edid) < 128
            or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00" or sum(edid[:128]) % 256):
        return None
    return millimetres(edid[21] * 10, edid[22] * 10)


def windows_size(screen_name, *, devices=None, read_edid=None):
    if devices is None:
        import desktop_win
        device = desktop_win.monitor_device(screen_name)
        if device is None:
            return None
        devices = device.DeviceID
    match = re.fullmatch(r"\\\\\?\\DISPLAY#([^#\\]+)#([^#\\]+)#\{[0-9A-Fa-f-]+\}", devices, re.I)
    if match is None:
        return None
    path = "SYSTEM\\CurrentControlSet\\Enum\\DISPLAY\\" + match[1] + "\\" + match[2] + "\\Device Parameters"
    try:
        if read_edid is not None:
            edid = read_edid(path)
        else:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                edid, kind = winreg.QueryValueEx(key, "EDID")
                if kind != winreg.REG_BINARY:
                    return None
        return edid_size(edid)
    except OSError:
        return None


def measure(rectangles, *, screens=None, platform=None, wayland=False, stable_ids=None):
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtCore import QThread

    if len(rectangles) > 16 or any(rect.width <= 0 or rect.height <= 0 for rect in rectangles.values()):
        return {}
    app = QGuiApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        return measured_map(rectangles, {}, {}, stable_ids=stable_ids) if stable_ids else rectangles
    screens = app.screens() if screens is None else screens
    platform = sys.platform if platform is None else platform
    found, pixels = {}, {}
    resolved_ids = dict(stable_ids) if isinstance(stable_ids, dict) else {}
    wayland_names = [getattr(s, "name", lambda: "")() for s in screens] if wayland else []
    for index, screen in enumerate(screens):
        geometry = screen.geometry()
        # Qt retains native screen origins on Windows while scaling their sizes. X11 can
        # scale both; portal keys already follow the cached Qt screen order.
        candidates = [str(index)] if wayland and str(index) in rectangles else []
        for key, rect in rectangles.items():
            if wayland:
                break
            for factor in (1.0, screen.devicePixelRatio()):
                origin_factor = 1.0 if platform == "win32" else factor
                expected = (round(geometry.x()*origin_factor), round(geometry.y()*origin_factor),
                            round(geometry.width()*factor), round(geometry.height()*factor))
                if (rect.x, rect.y, rect.width, rect.height) == expected:
                    candidates.append(key)
                    break
        if len(candidates) != 1:
            continue
        if wayland:
            ratio = screen.devicePixelRatio()
            pixels[candidates[0]] = (round(geometry.width() * ratio), round(geometry.height() * ratio))
            connector = wayland_names[index] if index < len(wayland_names) else ""
            if (candidates[0] not in resolved_ids and isinstance(connector, str)
                    and connector and wayland_names.count(connector) == 1):
                resolved_ids[candidates[0]] = f"wayland:{connector}"
        if platform == "win32":
            size = windows_size(screen.name())
        else:
            physical = screen.physicalSize()
            size = millimetres(physical.width(), physical.height())
        if size is not None:
            if (geometry.width() > geometry.height()) != (size[0] > size[1]):
                size = size[1], size[0]
            found[candidates[0]] = size
    return measured_map(rectangles, found, pixels, stable_ids=resolved_ids or None)
