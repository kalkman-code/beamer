"""Bounded Wayland virtual input connection; no portal, root or uinput device.

The small protocol subset is specified by wlr-virtual-pointer-unstable-v1 and
virtual-keyboard-unstable-v1. Only advertised version-one objects are bound.
One owner serialises requests and drains display errors before each roundtrip.
"""

import array
import math
import os
import select
import socket
import struct
import tempfile
import time


def _uint(value):
    if type(value) is not int or not 0 <= value <= 0xffffffff:
        raise ValueError('Wayland unsigned value is outside its range')
    return struct.pack('=I', value)


def _fixed(value):
    value = float(value)
    if not math.isfinite(value) or not -0x800000 <= value < 0x800000:
        raise ValueError('Wayland fixed-point value is outside its range')
    return struct.pack('=i', round(value * 256))


def _string(value):
    data = value.encode('utf-8') + b'\0'
    return _uint(len(data)) + data + b'\0' * (-len(data) % 4)


class Connection:
    def __init__(self, sock=None):
        self.socket = sock
        self.registry = self.pointer = None
        self._next_id = 2
        self._buffer = b''
        self._globals = {}
        self._bound = set()
        self._callbacks = set()
        self._keyboards = set()
        self._scroll_carry = [0., 0.]
        try:
            if self.socket is None:
                name = os.environ.get('WAYLAND_DISPLAY', 'wayland-0')
                if not os.path.isabs(name):
                    runtime = os.environ.get('XDG_RUNTIME_DIR')
                    if not runtime:
                        raise RuntimeError('No Wayland runtime directory')
                    name = os.path.join(runtime, name)
                self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.socket.settimeout(2)
                self.socket.connect(name)
            self.socket.settimeout(2)
            self.registry = self._id()
            self._send(1, 1, _uint(self.registry))
            self.roundtrip()
            required = (('wl_seat', 'seat'),
                        ('zwlr_virtual_pointer_manager_v1', 'virtual pointer'),
                        ('zwp_virtual_keyboard_manager_v1', 'virtual keyboard'))
            for interface, description in required:
                if interface not in self._globals:
                    raise RuntimeError(f'This Wayland desktop has no {description} protocol')
            self.seat = self._bind('wl_seat')
            self.pointer_manager = self._bind('zwlr_virtual_pointer_manager_v1')
            self.keyboard_manager = self._bind('zwp_virtual_keyboard_manager_v1')
            self.pointer = self._id()
            self._send(self.pointer_manager, 0, _uint(self.seat) + _uint(self.pointer))
            self.roundtrip()
        except Exception:
            self.close()
            raise

    def _id(self):
        if self._next_id >= 0xff000000:
            raise RuntimeError('Wayland input connection exhausted its object IDs')
        result = self._next_id
        self._next_id += 1
        return result

    def _send(self, obj, opcode, body=b'', fd=None):
        if self.socket is None:
            raise RuntimeError('Wayland input connection is closed')
        size = len(body) + 8
        if size > 65535:
            raise ValueError('Wayland input request is too large')
        data = struct.pack('=II', obj, (size << 16) | opcode) + body
        if fd is None:
            self.socket.sendall(data)
        else:
            sent = self.socket.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                                 array.array('i', [fd]))])
            if sent < len(data):
                self.socket.sendall(data[sent:])

    def _bind(self, interface):
        name, version = self._globals[interface]
        if version < 1:
            raise RuntimeError('Wayland virtual input protocol has no supported version')
        result = self._id()
        self._send(self.registry, 0, _uint(name) + _string(interface) + _uint(1) + _uint(result))
        self._bound.add(name)
        return result

    def _events(self):
        while len(self._buffer) >= 8:
            obj, word = struct.unpack_from('=II', self._buffer)
            size, opcode = word >> 16, word & 0xffff
            if size < 8 or size % 4:
                raise RuntimeError('Malformed Wayland event')
            if len(self._buffer) < size:
                return
            body, self._buffer = self._buffer[8:size], self._buffer[size:]
            if obj == 1 and opcode == 0:
                raise RuntimeError('The Wayland compositor refused virtual input')
            if obj == self.registry and opcode == 0:
                if len(body) < 12:
                    raise RuntimeError('Malformed Wayland registry event')
                name, length = struct.unpack_from('=II', body)
                end = 8 + length
                padded = 8 + ((length + 3) & ~3)
                if not length or len(body) != padded + 4 or body[end - 1] != 0:
                    raise RuntimeError('Malformed Wayland interface name')
                interface = body[8:end - 1].decode('utf-8')
                version, = struct.unpack_from('=I', body, padded)
                self._globals.setdefault(interface, (name, version))
            elif obj == self.registry and opcode == 1:
                name, = struct.unpack('=I', body)
                if name in self._bound:
                    raise RuntimeError('The Wayland compositor removed a virtual input interface')
            elif obj in self._callbacks and opcode == 0:
                self._callbacks.remove(obj)

    def drain(self):
        self._events()
        while self.socket and select.select([self.socket], [], [], 0)[0]:
            data = self.socket.recv(65536)
            if not data:
                raise RuntimeError('The Wayland input connection ended')
            self._buffer += data
            if len(self._buffer) > 65536:
                raise RuntimeError('Wayland event buffer exceeded its limit')
            self._events()

    def roundtrip(self):
        callback = self._id()
        self._callbacks.add(callback)
        self._send(1, 0, _uint(callback))
        deadline = time.monotonic() + 2
        while callback in self._callbacks:
            self.drain()
            if callback not in self._callbacks:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.socket], [], [], remaining)[0]:
                raise RuntimeError('The Wayland compositor did not answer virtual input setup')

    @staticmethod
    def stamp():
        return _uint(int(time.monotonic() * 1000) & 0xffffffff)

    def keyboard(self, keymap):
        data = keymap.encode('utf-8') + b'\0'
        if len(data) > 1024 * 1024:
            raise ValueError('Virtual keyboard keymap is too large')
        keyboard = self._id()
        self._send(self.keyboard_manager, 0, _uint(self.seat) + _uint(keyboard))
        with tempfile.TemporaryFile() as stream:
            stream.write(data)
            stream.flush()
            stream.seek(0)
            self._send(keyboard, 0, _uint(1) + _uint(len(data)), fd=stream.fileno())
        self._keyboards.add(keyboard)
        return keyboard

    def key(self, keyboard, code, down):
        self._send(keyboard, 1, self.stamp() + _uint(code) + _uint(int(bool(down))))

    def modifiers(self, keyboard, depressed, locked=0):
        self._send(keyboard, 2, _uint(depressed) + _uint(0) + _uint(locked) + _uint(0))

    def destroy_keyboard(self, keyboard):
        if keyboard in self._keyboards:
            self._send(keyboard, 3)
            self._keyboards.remove(keyboard)

    def motion(self, dx, dy):
        data = self.stamp() + _fixed(dx) + _fixed(dy)
        self._send(self.pointer, 0, data)
        self._send(self.pointer, 4)

    def absolute(self, x, y, bounds):
        left, top, width, height = bounds
        px = min(max(round(x - left), 0), max(width - 1, 0))
        py = min(max(round(y - top), 0), max(height - 1, 0))
        data = self.stamp() + b''.join(_uint(v) for v in (px, py, max(width, 1), max(height, 1)))
        self._send(self.pointer, 1, data)
        self._send(self.pointer, 4)

    def button(self, code, down):
        self._send(self.pointer, 2, self.stamp() + _uint(code) + _uint(int(bool(down))))
        self._send(self.pointer, 4)

    def scroll(self, dy, dx, mode, phase=0, momentum=0):
        values = (-float(dy), -float(dx))
        for axis, value in enumerate(values):
            fixed = _fixed(value if mode == 'pixel' else value * 40)
            if mode == 'pixel' and value:
                self._send(self.pointer, 3, self.stamp() + _uint(axis) + fixed)
                self._send(self.pointer, 5, _uint(1))
            elif mode != 'pixel':
                self._scroll_carry[axis] += value
                steps = int(self._scroll_carry[axis])
                self._scroll_carry[axis] -= steps
                if steps:
                    self._send(self.pointer, 7, self.stamp() + _uint(axis) + _fixed(steps * 40) +
                               struct.pack('=i', steps))
                    self._send(self.pointer, 5, _uint(0))
            if phase in (4, 8) or momentum == 3:
                self._send(self.pointer, 6, self.stamp() + _uint(axis))
        self._send(self.pointer, 4)

    def close(self):
        if self.socket is not None:
            try:
                for keyboard in tuple(self._keyboards):
                    self.destroy_keyboard(keyboard)
                if self.pointer:
                    self._send(self.pointer, 8)
            except (OSError, RuntimeError):
                pass
            finally:
                self.socket.close()
                self.socket = None
