import array
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import wayland_virtual
from core.tests import waiting


def message(obj, opcode, body=b''):
    return struct.pack('=II', obj, ((len(body) + 8) << 16) | opcode) + body


def string(text):
    data = text.encode() + b'\0'
    return struct.pack('=I', len(data)) + data + b'\0' * (-len(data) % 4)


class Compositor:
    def __init__(self, keyboard=True):
        self.client, self.server = socket.socketpair()
        self.requests = []
        self.keymaps = []
        self.error = None
        self.keyboard = keyboard
        self.keyboard_manager = None
        self.keyboards = set()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        buffer = b''
        fds = []
        try:
            while True:
                data, ancillary, _, _ = self.server.recvmsg(65536, socket.CMSG_SPACE(16))
                if not data:
                    return
                for level, kind, content in ancillary:
                    if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                        received = array.array('i')
                        received.frombytes(content[:len(content) - len(content) % received.itemsize])
                        fds.extend(received)
                buffer += data
                while len(buffer) >= 8:
                    obj, word = struct.unpack_from('=II', buffer)
                    size, opcode = word >> 16, word & 0xffff
                    if len(buffer) < size:
                        break
                    body, buffer = buffer[8:size], buffer[size:]
                    self.requests.append((obj, opcode, body))
                    if obj == 1 and opcode == 1:
                        registry, = struct.unpack('=I', body)
                        globals_ = [(10, 'wl_seat'), (11, 'zwlr_virtual_pointer_manager_v1')]
                        if self.keyboard:
                            globals_.append((12, 'zwp_virtual_keyboard_manager_v1'))
                        for name, interface in globals_:
                            self.server.sendall(message(registry, 0, struct.pack('=I', name) +
                                                        string(interface) + struct.pack('=I', 1)))
                    elif obj == 1 and opcode == 0:
                        callback, = struct.unpack('=I', body)
                        self.server.sendall(message(callback, 0, struct.pack('=I', 1)))
                    elif obj == registry and opcode == 0:
                        length, = struct.unpack_from('=I', body, 4)
                        interface = body[8:8 + length - 1].decode()
                        if interface == 'zwp_virtual_keyboard_manager_v1':
                            self.keyboard_manager, = struct.unpack_from('=I', body, len(body) - 4)
                    elif obj == self.keyboard_manager and opcode == 0:
                        keyboard, = struct.unpack_from('=I', body, 4)
                        self.keyboards.add(keyboard)
                    elif obj in self.keyboards and opcode == 0 and fds:
                        fmt, length = struct.unpack('=II', body)
                        fd = fds.pop(0)
                        try:
                            self.keymaps.append((fmt, os.read(fd, length)))
                        finally:
                            os.close(fd)
        except (OSError, ValueError) as exc:
            self.error = exc
        finally:
            for fd in fds:
                os.close(fd)

    def close(self):
        self.client.close()
        self.thread.join(waiting.HANG_SECONDS)
        self.server.close()


@unittest.skipUnless(hasattr(socket.socket, 'recvmsg') and hasattr(socket, 'SCM_RIGHTS'),
                     'Wayland descriptor passing requires Unix sockets')
class WaylandVirtualTests(unittest.TestCase):
    def setUp(self):
        self.server = Compositor()
        self.client = wayland_virtual.Connection(self.server.client)

    def tearDown(self):
        self.client.close()
        self.server.close()

    def test_registry_binds_only_required_interfaces_at_supported_version(self):
        self.client.roundtrip()
        bindings = [body for obj, opcode, body in self.server.requests
                    if obj == self.client.registry and opcode == 0]
        self.assertEqual(len(bindings), 3)
        for body in bindings:
            self.assertEqual(struct.unpack_from('=I', body, len(body) - 8)[0], 1)

    def test_keymap_reaches_compositor_as_an_fd_with_nul_termination(self):
        keyboard = self.client.keyboard('xkb_keymap { };')
        self.client.key(keyboard, 30, True)
        self.client.key(keyboard, 30, False)
        self.client.destroy_keyboard(keyboard)
        self.client.roundtrip()
        self.assertEqual(self.server.keymaps[-1], (1, b'xkb_keymap { };\0'))
        keys = [struct.unpack('=III', body)[1:] for obj, opcode, body in self.server.requests
                if obj == keyboard and opcode == 1]
        self.assertEqual(keys, [(30, 1), (30, 0)])

    def test_absolute_position_preserves_negative_desktop_origin(self):
        self.client.absolute(-100, 150, (-200, -50, 800, 600))
        self.client.roundtrip()
        motions = [struct.unpack('=IIIII', body)[1:] for obj, opcode, body in self.server.requests
                   if obj == self.client.pointer and opcode == 1]
        self.assertEqual(motions[-1], (100, 200, 800, 600))

    def test_fractional_wheel_and_pixel_scroll_keep_axes_and_frames(self):
        self.client.scroll(0.5, -0.25, 'line')
        self.client.scroll(0.5, -0.75, 'line')
        self.client.scroll(3.25, -2.5, 'pixel')
        self.client.roundtrip()
        events = [(opcode, body) for obj, opcode, body in self.server.requests
                  if obj == self.client.pointer]
        discrete = [struct.unpack('=IIii', body)[1:] for opcode, body in events if opcode == 7]
        self.assertEqual(discrete, [(0, -40 * 256, -1), (1, 40 * 256, 1)])
        axes = [struct.unpack('=IIi', body)[1:] for opcode, body in events if opcode == 3]
        self.assertEqual(axes[-2:], [(0, -832), (1, 640)])
        self.assertEqual(sum(opcode == 4 for opcode, body in events), 3)

    def test_missing_virtual_keyboard_refuses_before_creating_input_devices(self):
        other = Compositor(keyboard=False)
        try:
            with self.assertRaisesRegex(RuntimeError, 'virtual keyboard'):
                wayland_virtual.Connection(other.client)
            self.assertFalse(any(len(body) == 8 and opcode == 0
                                 for obj, opcode, body in other.requests if obj not in (1, 2)))
        finally:
            other.close()

    def test_invalid_numeric_input_is_rejected_before_the_wire(self):
        for value in (float('nan'), float('inf'), 1e20):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.client.motion(value, 1)

    def test_zero_delta_phase_end_stops_both_axes(self):
        self.client.scroll(0, 0, 'pixel', phase=4)
        self.client.roundtrip()
        stops = [struct.unpack('=II', body)[1] for obj, opcode, body in self.server.requests
                 if obj == self.client.pointer and opcode == 6]
        self.assertEqual(stops, [0, 1])


if __name__ == '__main__':
    unittest.main()
