"""Hardware display identities from the desktop portal, without pixel capture."""

import ctypes as c
import hashlib
import re
import sys


class _Luid(c.Structure):
    _fields_ = [("low", c.c_uint32), ("high", c.c_int32)]


class _Source(c.Structure):
    _fields_ = [("adapter", _Luid), ("id", c.c_uint32), ("mode", c.c_uint32), ("statusFlags", c.c_uint32)]


class _Target(c.Structure):
    _fields_ = [("adapter", _Luid), ("id", c.c_uint32), ("mode", c.c_uint32),
               ("outputTechnology", c.c_uint32), ("rotation", c.c_uint32), ("scaling", c.c_uint32),
               ("refreshNumerator", c.c_uint32), ("refreshDenominator", c.c_uint32),
               ("scanLineOrdering", c.c_uint32), ("targetAvailable", c.c_int32), ("statusFlags", c.c_uint32)]


class _Path(c.Structure):
    _fields_ = [("source", _Source), ("target", _Target), ("flags", c.c_uint32)]


class _SourceMode(c.Structure):
    _fields_ = [("width", c.c_uint32), ("height", c.c_uint32), ("pixelFormat", c.c_uint32),
               ("x", c.c_int32), ("y", c.c_int32)]


class _ModeData(c.Union):
    _fields_ = [("source", _SourceMode), ("targetStorage", c.c_uint64 * 6)]


class _Mode(c.Structure):
    _fields_ = [("infoType", c.c_uint32), ("id", c.c_uint32), ("adapter", _Luid), ("data", _ModeData)]


class _Header(c.Structure):
    _fields_ = [("type", c.c_uint32), ("size", c.c_uint32), ("adapter", _Luid), ("id", c.c_uint32)]


class _SourceName(c.Structure):
    _fields_ = [("header", _Header), ("name", c.c_uint16 * 32)]


class _TargetName(c.Structure):
    _fields_ = [("header", _Header), ("flags", c.c_uint32), ("outputTechnology", c.c_uint32),
               ("manufacturer", c.c_uint16), ("product", c.c_uint16), ("connector", c.c_uint32),
               ("friendly", c.c_uint16 * 64), ("path", c.c_uint16 * 128)]


def _text(units):
    return bytes(units).decode("utf-16-le").split("\0", 1)[0]


def _windows_displays(user32=None):
    user32 = user32 or c.WinDLL("user32")
    user32.GetDisplayConfigBufferSizes.argtypes = [c.c_uint32, c.POINTER(c.c_uint32), c.POINTER(c.c_uint32)]
    user32.GetDisplayConfigBufferSizes.restype = c.c_int32
    user32.QueryDisplayConfig.argtypes = [c.c_uint32, c.POINTER(c.c_uint32), c.POINTER(_Path),
                                         c.POINTER(c.c_uint32), c.POINTER(_Mode), c.c_void_p]
    user32.QueryDisplayConfig.restype = c.c_int32
    user32.DisplayConfigGetDeviceInfo.argtypes = [c.c_void_p]
    user32.DisplayConfigGetDeviceInfo.restype = c.c_int32
    path_count, mode_count = c.c_uint32(), c.c_uint32()
    # QDC_ONLY_ACTIVE_PATHS, without virtual mode packing: source.mode is a full mode index.
    for _attempt in range(2):
        if user32.GetDisplayConfigBufferSizes(2, c.byref(path_count), c.byref(mode_count)):
            return []
        if not 0 < path_count.value <= 64 or not 0 < mode_count.value <= 128:
            return []
        paths, modes = (_Path * path_count.value)(), (_Mode * mode_count.value)()
        result = user32.QueryDisplayConfig(2, c.byref(path_count), paths, c.byref(mode_count), modes, None)
        if result == 122:
            continue
        if result:
            return []
        break
    else:
        return []
    displays = []
    # Known direct hardware connectors only. Miracast, indirect wired/virtual and OTHER fail closed.
    hardware = {0, 4, 5, 6, 10, 11, 12, 13, 18, 0x80000000}
    for path in paths[:path_count.value]:
        source, target = path.source, path.target
        if (not path.flags & 1 or not source.statusFlags & 1 or not target.targetAvailable
                or target.statusFlags != 1 or target.outputTechnology not in hardware
                or source.mode >= mode_count.value):
            continue
        mode = modes[source.mode]
        if (mode.infoType != 1 or mode.id != source.id
                or (mode.adapter.low, mode.adapter.high) != (source.adapter.low, source.adapter.high)):
            continue
        name, monitor = _SourceName(), _TargetName()
        name.header = _Header(1, c.sizeof(name), source.adapter, source.id)
        monitor.header = _Header(2, c.sizeof(monitor), target.adapter, target.id)
        if (user32.DisplayConfigGetDeviceInfo(c.byref(name))
                or user32.DisplayConfigGetDeviceInfo(c.byref(monitor))
                or monitor.outputTechnology != target.outputTechnology or not monitor.flags & 4):
            continue
        gdi, device = _text(name.name), _text(monitor.path)
        rect = mode.data.source
        if not gdi or not device or not 0 < rect.width <= 16384 or not 0 < rect.height <= 16384:
            continue
        identity = f"{target.adapter.low}:{target.adapter.high}:{target.id}:{device}"
        displays.append((gdi, identity, (rect.x, rect.y, rect.width, rect.height)))
    return displays


def physical_edid(connector, edid):
    return bool(re.fullmatch(r"(?:eDP|DP|DisplayPort|HDMI(?:-A)?|DVI(?:-[DI])?|LVDS|VGA)(?:-?\d+)+", connector)
                and type(edid) is bytes and 128 <= len(edid) <= 32768 and len(edid) % 128 == 0
                and edid[:8] == b"\x00\xff\xff\xff\xff\xff\xff\x00"
                and all(sum(edid[index:index + 128]) % 256 == 0 for index in range(0, len(edid), 128)))


def _x11_displays():
    import desktop_x11
    displays = []
    with desktop_x11._session() as conn:
        if not conn.display.has_extension("RANDR"):
            return []
        resources = conn.root.xrandr_get_screen_resources_current()
        for monitor in conn.root.xrandr_get_monitors(is_active=True).monitors:
            if len(monitor.outputs) != 1:
                continue
            output = monitor.outputs[0]
            info = conn.display.xrandr_get_output_info(output, resources.config_timestamp)
            if info.connection != 0 or not info.crtc:
                continue
            name = info.name.decode("ascii") if isinstance(info.name, bytes) else str(info.name)
            prop = conn.display.xrandr_get_output_property(
                output, conn.display.intern_atom("EDID"), 0, 0, 8192, False, False)
            edid = bytes(prop.value) if prop is not None else b""
            if not physical_edid(name, edid):
                continue
            identity = f"{output}:{hashlib.sha256(edid).hexdigest()}"
            displays.append((name, identity, (monitor.x, monitor.y, monitor.width_in_pixels, monitor.height_in_pixels)))
    return displays


def physical_displays():
    try:
        if sys.platform == "win32":
            return _windows_displays()
        if sys.platform.startswith("linux"):
            return _x11_displays()
    except Exception:
        pass
    return []
