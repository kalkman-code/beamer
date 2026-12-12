"""Optional native virtual controllers; never installs drivers or changes device permissions."""

import ctypes as c
import os
import struct
import sys

from core.gamepad import Report, read_report


def _checked(report):
    if not isinstance(report, Report) or read_report(report.as_dict()) is None:
        raise ValueError('Invalid gamepad report')
    return report


class XUSBReport(c.Structure):
    _fields_ = [('buttons', c.c_uint16), ('lt', c.c_uint8), ('rt', c.c_uint8),
                ('lx', c.c_int16), ('ly', c.c_int16), ('rx', c.c_int16), ('ry', c.c_int16)]


class WindowsGamepad:
    def __init__(self, *, library=None):
        # Secure Windows loader defaults exclude the working folder and PATH.
        self.library = library or c.CDLL('ViGEmClient.dll', winmode=0x00001000)
        self.client, self.target, self.attached, self.connected = None, None, False, False
        signatures = {
            'alloc': ([], c.c_void_p), 'connect': ([c.c_void_p], c.c_uint32),
            'target_x360_alloc': ([], c.c_void_p),
            'target_add': ([c.c_void_p, c.c_void_p], c.c_uint32),
            'target_x360_update': ([c.c_void_p, c.c_void_p, XUSBReport], c.c_uint32),
            'target_remove': ([c.c_void_p, c.c_void_p], c.c_uint32),
            'target_free': ([c.c_void_p], None), 'disconnect': ([c.c_void_p], None),
            'free': ([c.c_void_p], None),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.library, 'vigem_' + name)
            function.argtypes, function.restype = args, result
        try:
            self.client = self.library.vigem_alloc()
            if not self.client:
                raise OSError('ViGEm client allocation failed')
            self._check(self.library.vigem_connect(self.client))
            self.connected = True
            self.target = self.library.vigem_target_x360_alloc()
            if not self.target:
                raise OSError('ViGEm controller allocation failed')
            self._check(self.library.vigem_target_add(self.client, self.target))
            self.attached = True
        except Exception:
            self.close()
            raise

    @staticmethod
    def _check(result):
        if result != 0x20000000:
            raise OSError('ViGEm operation failed: 0x%08x' % result)

    def update(self, report):
        report = _checked(report)
        if not self.attached:
            raise OSError('ViGEm controller is closed')
        native = XUSBReport(report.buttons, report.lt, report.rt,
                            report.lx, report.ly, report.rx, report.ry)
        self._check(self.library.vigem_target_x360_update(self.client, self.target, native))

    def close(self):
        client, target, attached, connected = self.client, self.target, self.attached, self.connected
        self.client = self.target = None
        self.attached = self.connected = False
        try:
            if attached:
                self.library.vigem_target_remove(client, target)
        finally:
            try:
                if target:
                    self.library.vigem_target_free(target)
            finally:
                try:
                    if connected:
                        self.library.vigem_disconnect(client)
                finally:
                    if client:
                        self.library.vigem_free(client)


_BUTTONS = ((0x1000, 0x130), (0x2000, 0x131), (0x4000, 0x134), (0x8000, 0x133),
            (0x0100, 0x136), (0x0200, 0x137), (0x0020, 0x13A), (0x0010, 0x13B),
            (0x0400, 0x13C), (0x0040, 0x13D), (0x0080, 0x13E))
_AXES = ((0, -32768, 32767), (1, -32768, 32767), (2, 0, 255),
         (3, -32768, 32767), (4, -32768, 32767), (5, 0, 255), (16, -1, 1), (17, -1, 1))


class LinuxGamepad:
    def __init__(self, *, ioctl=None):
        if ioctl is None:
            import fcntl
            ioctl = fcntl.ioctl
        self._ioctl, self.fd, self.created = ioctl, None, False
        try:
            self.fd = os.open('/dev/uinput', os.O_WRONLY | getattr(os, 'O_NONBLOCK', 0)
                              | getattr(os, 'O_CLOEXEC', 0))
            for event in (1, 3):
                self._ioctl(self.fd, 0x40045564, event)  # UI_SET_EVBIT
            for _bit, button in _BUTTONS:
                self._ioctl(self.fd, 0x40045565, button)  # UI_SET_KEYBIT
            for axis, minimum, maximum in _AXES:
                self._ioctl(self.fd, 0x40045567, axis)  # UI_SET_ABSBIT
                self._ioctl(self.fd, 0x401C5504,
                            struct.pack('@H2xiiiiii', axis, 0, minimum, maximum, 0, 0, 0))
            self._ioctl(self.fd, 0x405C5503,
                        struct.pack('@HHHH80sI', 3, 0x045E, 0x028E, 1, b'Beamer virtual gamepad', 0))
            self._ioctl(self.fd, 0x5501)
            self.created = True
        except Exception:
            self.close()
            raise

    def update(self, report):
        report = _checked(report)
        if not self.created:
            raise OSError('uinput controller is closed')
        events = [(1, code, int(bool(report.buttons & bit))) for bit, code in _BUTTONS]
        # XInput's vertical sticks increase upwards; evdev axes increase downwards.
        axes = (report.lx, max(-32768, min(32767, -report.ly)), report.lt,
                report.rx, max(-32768, min(32767, -report.ry)), report.rt,
                int(bool(report.buttons & 8)) - int(bool(report.buttons & 4)),
                int(bool(report.buttons & 2)) - int(bool(report.buttons & 1)))
        events.extend((3, code, value) for (code, _low, _high), value in zip(_AXES, axes))
        events.append((0, 0, 0))
        payload = b''.join(struct.pack('@llHHi', 0, 0, kind, code, value)
                           for kind, code, value in events)
        while payload:
            written = os.write(self.fd, payload)
            if written <= 0:
                raise OSError('uinput report write failed')
            payload = payload[written:]

    def close(self):
        fd, created = self.fd, self.created
        self.fd, self.created = None, False
        if fd is not None:
            try:
                if created:
                    self._ioctl(fd, 0x5502)
            finally:
                os.close(fd)


def create_backend():
    if sys.platform == 'win32':
        return WindowsGamepad()
    if sys.platform.startswith('linux'):
        return LinuxGamepad()
    raise OSError('Virtual gamepad input is unavailable on this platform')
