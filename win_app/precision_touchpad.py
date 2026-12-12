"""Background PTP contact capture. Promotion deduplication needs native qualification.

Raw HID contacts are not Windows' interpreted gesture stream. The recogniser below has
its own optional, bounded inertia; it does not label mouse-wheel messages as touchpad input.
"""

import ctypes as c
from dataclasses import dataclass
import math
import struct
import sys
import time

MAX_RAW_BYTES = 65536
MAX_CONTACTS = 5
MAX_DEVICES = 16
HID_SUCCESS = 0x00110000
WM_TIMER = 0x0113
TIMER_ID = 0xBEA4


class RAWINPUTHEADER(c.Structure):
    _fields_ = [('dwType', c.c_uint32), ('dwSize', c.c_uint32),
                ('hDevice', c.c_void_p), ('wParam', c.c_size_t)]


class RAWINPUTDEVICE(c.Structure):
    _fields_ = [('usUsagePage', c.c_uint16), ('usUsage', c.c_uint16),
                ('dwFlags', c.c_uint32), ('hwndTarget', c.c_void_p)]


class INPUT_MESSAGE_SOURCE(c.Structure):
    _fields_ = [('deviceType', c.c_uint32), ('originId', c.c_uint32)]


class HIDP_CAPS(c.Structure):
    _fields_ = [('Usage', c.c_uint16), ('UsagePage', c.c_uint16),
                ('InputReportByteLength', c.c_uint16), ('OutputReportByteLength', c.c_uint16),
                ('FeatureReportByteLength', c.c_uint16), ('Reserved', c.c_uint16 * 17),
                ('NumberLinkCollectionNodes', c.c_uint16), ('NumberInputButtonCaps', c.c_uint16),
                ('NumberInputValueCaps', c.c_uint16), ('NumberInputDataIndices', c.c_uint16),
                ('NumberOutputButtonCaps', c.c_uint16), ('NumberOutputValueCaps', c.c_uint16),
                ('NumberOutputDataIndices', c.c_uint16), ('NumberFeatureButtonCaps', c.c_uint16),
                ('NumberFeatureValueCaps', c.c_uint16), ('NumberFeatureDataIndices', c.c_uint16)]


class HIDP_VALUE_CAPS(c.Structure):
    _fields_ = [('UsagePage', c.c_uint16), ('ReportID', c.c_uint8), ('IsAlias', c.c_uint8),
                ('BitField', c.c_uint16), ('LinkCollection', c.c_uint16),
                ('LinkUsage', c.c_uint16), ('LinkUsagePage', c.c_uint16),
                ('IsRange', c.c_uint8), ('IsStringRange', c.c_uint8),
                ('IsDesignatorRange', c.c_uint8), ('IsAbsolute', c.c_uint8),
                ('HasNull', c.c_uint8), ('Reserved', c.c_uint8),
                ('BitSize', c.c_uint16), ('ReportCount', c.c_uint16), ('Reserved2', c.c_uint16 * 5),
                ('UnitsExp', c.c_uint32), ('Units', c.c_uint32),
                ('LogicalMin', c.c_int32), ('LogicalMax', c.c_int32),
                ('PhysicalMin', c.c_int32), ('PhysicalMax', c.c_int32), ('Usages', c.c_uint16 * 8)]


@dataclass(frozen=True)
class Contact:
    ident: int
    x: float
    y: float
    down: bool
    confident: bool


@dataclass(frozen=True)
class Scroll:
    dy: float
    dx: float
    phase: int = 0
    momentum: int = 0


def hid_reports(data):
    size = c.sizeof(RAWINPUTHEADER)
    if not isinstance(data, bytes) or not size + 8 <= len(data) <= MAX_RAW_BYTES:
        return None
    header = RAWINPUTHEADER.from_buffer_copy(data)
    if header.dwType != 2 or header.dwSize != len(data) or not header.hDevice:
        return None
    report_size, count = struct.unpack_from('<II', data, size)
    if not 1 <= report_size <= 4096 or not 1 <= count <= 64 or size + 8 + report_size * count != len(data):
        return None
    return header.hDevice, [data[offset:offset + report_size]
                            for offset in range(size + 8, len(data), report_size)]


class ContactFrames:
    def __init__(self):
        self.scan = None
        self.expected = 0
        self.contacts = {}

    def add(self, scan, count, contacts):
        if not isinstance(count, int) or isinstance(count, bool) or not 0 <= count <= MAX_CONTACTS:
            self.scan, self.expected, self.contacts = None, 0, {}
            return None
        if scan != self.scan or count:
            self.scan, self.expected, self.contacts = scan, count, {}
        if not count and not self.expected:
            return [] if not contacts or all(not contact.down for contact in contacts) else None
        for contact in contacts:
            if len(self.contacts) == self.expected and not contact.down:
                continue
            if contact.ident in self.contacts or len(self.contacts) >= self.expected:
                self.scan, self.expected, self.contacts = None, 0, {}
                return None
            self.contacts[contact.ident] = contact
        if len(self.contacts) != self.expected:
            return None
        result = list(self.contacts.values())
        self.expected, self.contacts = 0, {}
        return result


class ScrollRecognizer:
    def __init__(self, *, enabled=True, reverse=False, inertia=False):
        self.enabled, self.reverse, self.inertia = enabled, reverse, inertia
        self.previous = None
        self.began = False
        self.velocity = (0., 0.)
        self.momentum = None

    def cancel(self):
        result = [Scroll(0, 0, 8)] if self.began else []
        if self.momentum is not None:
            result.append(Scroll(0, 0, 0, 3))
        self.previous, self.began, self.momentum = None, False, None
        self.velocity = (0., 0.)
        return result

    def feed(self, contacts, now):
        if not self.enabled or not math.isfinite(now):
            return self.cancel()
        active = [contact for contact in contacts if contact.down]
        if (len(active) > 2 or any(not contact.confident for contact in active)
                or any(not math.isfinite(v) for contact in active for v in (contact.x, contact.y))):
            return self.cancel()
        if len(active) != 2:
            result = [Scroll(0, 0, 4)] if self.began else []
            if active and self.momentum is not None:
                result.append(Scroll(0, 0, 0, 3))
                self.momentum = None
            if (not active and self.began and self.inertia and self.previous is not None
                    and 0 <= now - self.previous[3] <= .05):
                vx, vy = self.velocity
                if math.hypot(vx, vy) >= 20:
                    self.momentum = [now, now, vx, vy, False]
            self.previous, self.began = None, False
            return result
        result = []
        if self.momentum is not None:
            result.append(Scroll(0, 0, 0, 3))
            self.momentum = None
        ids = tuple(sorted(contact.ident for contact in active))
        x, y = sum(contact.x for contact in active) / 2, sum(contact.y for contact in active) / 2
        previous = self.previous
        self.previous = (ids, x, y, now)
        if previous is None:
            return result
        old_ids, px, py, last = previous
        dt = now - last
        dx, dy = x - px, -(y - py)
        if ids != old_ids or not 0 < dt <= .2 or math.hypot(dx, dy) > 100:
            result.extend(self.cancel())
            return result
        if self.reverse:
            dx, dy = -dx, -dy
        if not dx and not dy:
            return result
        self.velocity = (max(-2000., min(2000., dx / dt)), max(-2000., min(2000., dy / dt)))
        result.append(Scroll(dy, dx, 2 if self.began else 1))
        self.began = True
        return result

    def tick(self, now):
        if self.previous is not None and now - self.previous[3] > .2:
            return self.cancel()
        state = self.momentum
        if state is None:
            return []
        began, last, vx, vy, sent = state
        dt = now - last
        if not math.isfinite(now) or dt <= 0:
            return []
        if now - began > 1 or dt > .1 or math.hypot(vx, vy) < 5:
            self.momentum = None
            return [Scroll(0, 0, 0, 3)] if sent else []
        decay = math.exp(-8 * dt)
        self.momentum = [began, now, vx * decay, vy * decay, True]
        return [Scroll(vy * (1 - decay) / 8, vx * (1 - decay) / 8, 0, 2 if sent else 1)]


def touchpad_settings():
    if sys.platform != 'win32':
        return True, False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\PrecisionTouchPad') as key:
            values = []
            for name, default in (('PanEnabled', 1), ('ScrollDirection', 0)):
                try:
                    value, kind = winreg.QueryValueEx(key, name)
                    values.append(bool(value) if kind == winreg.REG_DWORD else bool(default))
                except OSError:
                    values.append(bool(default))
            return tuple(values)
    except OSError:
        return True, False


def axis_scale(cap):
    exponent = cap.UnitsExp & 15
    if exponent >= 8:
        exponent -= 16
    unit_mm = {0x11: 10., 0x13: 25.4}.get(cap.Units)
    logical = cap.LogicalMax - cap.LogicalMin
    physical = cap.PhysicalMax - cap.PhysicalMin
    if unit_mm is None or logical <= 0 or physical <= 0:
        raise ValueError('Touchpad axis has no usable physical units')
    mm_per_count = physical * unit_mm * 10 ** exponent / logical
    if not 0 < mm_per_count <= 10:
        raise ValueError('Touchpad axis physical scale is out of range')
    return mm_per_count * 96 / 25.4


class NativeTouchpad:
    def __init__(self, user32=None, hid=None):
        bind_native = user32 is None
        if user32 is None:
            if sys.platform != 'win32':
                raise RuntimeError('Raw precision touchpad input requires Windows')
            user32 = c.WinDLL('user32', use_last_error=True)
            hid = c.WinDLL('hid', use_last_error=True)
        self.user32, self.hid = user32, hid
        self.devices = {}
        if bind_native:
            user32.GetRawInputData.argtypes = [c.c_void_p, c.c_uint32, c.c_void_p, c.POINTER(c.c_uint32), c.c_uint32]
            user32.GetRawInputDeviceInfoW.argtypes = [c.c_void_p, c.c_uint32, c.c_void_p, c.POINTER(c.c_uint32)]
            # Both return UINT and signal failure with (UINT)-1; the default c_int would read it as -1.
            user32.GetRawInputData.restype = c.c_uint32
            user32.GetRawInputDeviceInfoW.restype = c.c_uint32
            user32.RegisterRawInputDevices.argtypes = [c.POINTER(RAWINPUTDEVICE), c.c_uint32, c.c_uint32]
            user32.SetTimer.argtypes = [c.c_void_p, c.c_size_t, c.c_uint32, c.c_void_p]
            user32.SetTimer.restype = c.c_size_t
            user32.KillTimer.argtypes = [c.c_void_p, c.c_size_t]
            if hasattr(user32, 'GetCurrentInputMessageSource'):
                user32.GetCurrentInputMessageSource.argtypes = [c.POINTER(INPUT_MESSAGE_SOURCE)]
            hid.HidP_GetCaps.argtypes = [c.c_void_p, c.POINTER(HIDP_CAPS)]
            hid.HidP_GetValueCaps.argtypes = [c.c_int, c.POINTER(HIDP_VALUE_CAPS), c.POINTER(c.c_uint16), c.c_void_p]
            hid.HidP_GetUsageValue.argtypes = [c.c_int, c.c_uint16, c.c_uint16, c.c_uint16,
                                             c.POINTER(c.c_uint32), c.c_void_p, c.c_void_p, c.c_uint32]
            hid.HidP_GetUsages.argtypes = [c.c_int, c.c_uint16, c.c_uint16, c.POINTER(c.c_uint16),
                                         c.POINTER(c.c_uint32), c.c_void_p, c.c_void_p, c.c_uint32]

    def register(self, window):
        device = RAWINPUTDEVICE(0x0D, 0x05, 0x00000100, window)
        if not self.user32.RegisterRawInputDevices(c.byref(device), 1, c.sizeof(device)):
            raise OSError('Could not register precision touchpad raw input')

    def promoted(self, message, x, y, mouse_data):
        if message not in (0x020A, 0x020E):
            return False
        identify = getattr(self.user32, 'GetCurrentInputMessageSource', None)
        if identify is None:
            return False
        source = INPUT_MESSAGE_SOURCE()
        # An unavailable or mouse-labelled source is not proof of touchpad promotion.
        return bool(identify(c.byref(source)) and source.deviceType == 0x10 and source.originId in (1, 4))

    def unregister(self):
        device = RAWINPUTDEVICE(0x0D, 0x05, 0x00000001, None)
        if not self.user32.RegisterRawInputDevices(c.byref(device), 1, c.sizeof(device)):
            raise OSError('Could not unregister precision touchpad raw input')
        self.devices.clear()

    def _descriptor(self, device):
        if device in self.devices:
            return self.devices[device]
        size = c.c_uint32()
        self.user32.GetRawInputDeviceInfoW(device, 0x20000005, None, c.byref(size))
        if not 1 <= size.value <= MAX_RAW_BYTES:
            raise ValueError('Invalid touchpad descriptor size')
        preparsed = c.create_string_buffer(size.value)
        allocated = size.value
        result = self.user32.GetRawInputDeviceInfoW(device, 0x20000005, preparsed, c.byref(size))
        if result == 0xFFFFFFFF or size.value > allocated:
            raise ValueError('Could not read touchpad descriptor')
        caps = HIDP_CAPS()
        if self.hid.HidP_GetCaps(preparsed, c.byref(caps)) != HID_SUCCESS:
            raise ValueError('Invalid touchpad capabilities')
        if (caps.UsagePage, caps.Usage) != (0x0D, 0x05) or not 1 <= caps.NumberInputValueCaps <= 256:
            raise ValueError('Raw device is not a supported precision touchpad')
        count = c.c_uint16(caps.NumberInputValueCaps)
        values = (HIDP_VALUE_CAPS * count.value)()
        if self.hid.HidP_GetValueCaps(0, values, c.byref(count), preparsed) != HID_SUCCESS or count.value > len(values):
            raise ValueError('Could not read touchpad value capabilities')
        groups = {}
        for cap in values[:count.value]:
            low, high = (cap.Usages[0], cap.Usages[1]) if cap.IsRange else (cap.Usages[0], cap.Usages[0])
            for page, usage in ((1, 0x30), (1, 0x31), (0x0D, 0x51)):
                if cap.UsagePage == page and low <= usage <= high and cap.LinkCollection:
                    groups.setdefault(cap.LinkCollection, {})[(page, usage)] = cap
        if not 1 <= len(groups) <= MAX_CONTACTS or any(len(group) != 3 for group in groups.values()):
            raise ValueError('Incomplete touchpad contact descriptors')
        for group in groups.values():
            axis_scale(group[(1, 0x30)])
            axis_scale(group[(1, 0x31)])
        descriptor = (preparsed, groups, ContactFrames())
        if len(self.devices) >= MAX_DEVICES:
            self.devices.pop(next(iter(self.devices)))
        self.devices[device] = descriptor
        return descriptor

    def _value(self, preparsed, report, page, collection, usage):
        value = c.c_uint32()
        status = self.hid.HidP_GetUsageValue(0, page, collection, usage, c.byref(value),
                                           preparsed, report, len(report))
        return value.value if status == HID_SUCCESS else None

    def read(self, lparam):
        self.last_read_failed = False
        size = c.c_uint32()
        self.user32.GetRawInputData(lparam, 0x10000003, None, c.byref(size), c.sizeof(RAWINPUTHEADER))
        if not c.sizeof(RAWINPUTHEADER) + 8 <= size.value <= MAX_RAW_BYTES:
            self.last_read_failed = True
            return []
        raw = c.create_string_buffer(size.value)
        read = self.user32.GetRawInputData(lparam, 0x10000003, raw, c.byref(size), c.sizeof(RAWINPUTHEADER))
        if read == 0xFFFFFFFF or read != size.value:
            self.last_read_failed = True
            return []
        header = RAWINPUTHEADER.from_buffer_copy(raw.raw)
        if header.dwType != 2:
            return []
        packet = hid_reports(raw.raw[:size.value])
        if packet is None:
            self.last_read_failed = True
            return []
        device, reports = packet
        try:
            preparsed, groups, frames = self._descriptor(device)
            output = []
            for report in reports:
                count = self._value(preparsed, report, 0x0D, 0, 0x54)
                scan = self._value(preparsed, report, 0x0D, 0, 0x56)
                if count is None or scan is None:
                    self.last_read_failed = True
                    continue
                contacts = []
                for collection, group in groups.items():
                    ident = self._value(preparsed, report, 0x0D, collection, 0x51)
                    x = self._value(preparsed, report, 1, collection, 0x30)
                    y = self._value(preparsed, report, 1, collection, 0x31)
                    if None in (ident, x, y):
                        continue
                    usages, length = (c.c_uint16 * 32)(), c.c_uint32(32)
                    status = self.hid.HidP_GetUsages(0, 0x0D, collection, usages, c.byref(length),
                                                   preparsed, report, len(report))
                    if status != HID_SUCCESS or length.value > len(usages):
                        self.last_read_failed = True
                        continue
                    xc, yc = group[(1, 0x30)], group[(1, 0x31)]
                    if not xc.LogicalMin <= x <= xc.LogicalMax or not yc.LogicalMin <= y <= yc.LogicalMax:
                        raise ValueError('Touchpad contact outside its descriptor range')
                    active = set(usages[:length.value])
                    contacts.append(Contact(ident, x * axis_scale(xc), y * axis_scale(yc),
                                            0x42 in active, 0x47 in active))
                frame = frames.add(scan, count, contacts)
                if count and not contacts:
                    self.last_read_failed = True
                if frame is not None:
                    output.append((device, frame, scan))
            return output
        except (OSError, ValueError):
            self.last_read_failed = True
            return []


class TouchpadSource:
    def __init__(self, native, emit, *, qualified=False, promoted=None, allowed=lambda: True, clock=time.monotonic):
        self.native, self.emit, self.qualified = native, emit, qualified
        self.promoted = promoted if promoted is not None else getattr(native, 'promoted', None)
        self.allowed, self.clock = allowed, clock
        self.recognisers = {}
        self.scan_times = {}
        self.forwarded = set()
        self.frame_times = {}

    def start(self, window):
        self.native.register(window)
        if not self.native.user32.SetTimer(window, TIMER_ID, 16, None):
            self.native.unregister()
            raise OSError('Could not start precision touchpad inertia timer')

    def stop(self, window):
        self.native.user32.KillTimer(window, TIMER_ID)
        try:
            for recogniser in self.recognisers.values():
                for event in recogniser.cancel():
                    if self.sends:
                        self.emit(event)
        finally:
            self.recognisers.clear()
            self.scan_times.clear()
            self.forwarded.clear()
            self.frame_times.clear()
            self.native.unregister()

    @property
    def sends(self):
        return self.qualified and self.promoted is not None and self.allowed()

    def deliver(self, device, contacts, now):
        if device not in self.recognisers:
            if len(self.recognisers) >= MAX_DEVICES:
                return
            enabled, reverse = touchpad_settings()
            self.recognisers[device] = ScrollRecognizer(enabled=enabled, reverse=reverse, inertia=True)
        recogniser = self.recognisers[device]
        self.frame_times[device] = self.clock()
        events = recogniser.feed(contacts, now)
        if self.sends:
            for event in events:
                if self.emit(event) is False:
                    self.forwarded.discard(device)
                    recogniser.cancel()
                    break
                self.forwarded.add(device)
        else:
            recogniser.cancel()
            self.forwarded.discard(device)

    def read(self, lparam):
        frames = self.native.read(lparam)
        if getattr(self.native, 'last_read_failed', False):
            for recogniser in self.recognisers.values():
                for event in recogniser.cancel():
                    if self.sends:
                        self.emit(event)
            self.forwarded.clear()
            return
        for device, contacts, scan in frames:
            now = self.clock()
            previous = self.scan_times.get(device)
            if previous is not None:
                old_scan, old_time = previous
                elapsed = ((scan - old_scan) & 0xFFFF) / 10000
                sampled = old_time + elapsed
                if 0 < elapsed <= .2 and abs(sampled - now) <= .2:
                    now = sampled
            if device in self.scan_times or len(self.scan_times) < MAX_DEVICES:
                self.scan_times[device] = scan, now
            self.deliver(device, contacts, now)

    def tick(self):
        for recogniser in self.recognisers.values():
            for event in recogniser.tick(self.clock()) if self.sends else recogniser.cancel():
                if self.sends:
                    self.emit(event)

    def consume_wheel(self, message, x, y, mouse_data):
        now = self.clock()
        replacing = any(device in self.forwarded and (
            recogniser.began and 0 <= now - self.frame_times.get(device, -math.inf) <= .2
            or recogniser.momentum is not None and 0 <= now - recogniser.momentum[0] <= 1)
            for device, recogniser in self.recognisers.items())
        return bool(self.sends and replacing and message in (0x020A, 0x020E)
                    and self.promoted(message, x, y, mouse_data))
