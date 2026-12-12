"""Synthetic selected-window adapter checks; these tests never invoke native capture."""

import base64
import ctypes
import io
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QImage
from app_beam_capture import AppWindowCapture, MAX_BYTES, _encode, _same_window, decode_image


def jpeg(width=960, height=600):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(0xff2d748a)
    return _encode(image, 'balanced')


class AppBeamCaptureTests(unittest.TestCase):
    def test_disabled_worker_never_reads_pipes_or_calls_native_capture(self):
        from app_beam_capture import dispatch_native_worker, WORKER_ARGUMENT
        with patch('app_beam_capture.feature_flags.APP_BEAM_ENABLED', False), \
                patch('app_beam_capture._pipe_stream') as pipes, \
                patch('app_beam_capture._native') as native:
            self.assertTrue(dispatch_native_worker(['Beamer', WORKER_ARGUMENT]))
            pipes.assert_not_called()
            native.assert_not_called()

    def test_selected_identity_and_quality_bounds(self):
        row = dict(window=23, pid=44, started='567', title='Synthetic editor')
        requests = []
        def native(request):
            requests.append(request)
            return [row] if request['operation'] == 'windows' else base64.b64encode(jpeg()).decode('ascii')
        capture = AppWindowCapture(run=native, platform='win32', wayland=False)
        key, title = capture.windows()[0]
        self.assertEqual(title, row['title'])
        self.assertIsNone(capture.capture('unselected', 'balanced'))
        self.assertEqual(len(requests), 1)
        self.assertIsNotNone(capture.capture(key, 'balanced'))
        self.assertEqual(requests[-1]['window'], row)
        self.assertIsNone(capture.capture(key, 'low'))
        self.assertTrue(_same_window(row, dict(row)))
        self.assertFalse(_same_window(row, dict(row, started='568')))
        self.assertFalse(_same_window(row, dict(row, pid=45)))
        self.assertFalse(_same_window(row, None))

    def test_close_during_native_capture_fences_late_pixels(self):
        row = dict(window=23, pid=44, started='567', title='Synthetic editor')
        def native(request):
            if request['operation'] == 'windows':
                return [row]
            capture.close()
            return base64.b64encode(jpeg()).decode('ascii')
        capture = AppWindowCapture(run=native, platform='win32', wayland=False)
        key = capture.windows()[0][0]
        self.assertIsNone(capture.capture(key, 'balanced'))
        self.assertEqual(capture.windows(), [])

    def test_invalid_window_records_and_wayland_never_falls_back_to_x11(self):
        row = dict(window=23, pid=44, started='567', title='Synthetic editor')
        capture = AppWindowCapture(run=lambda _: [dict(row, window=0), dict(row, title='bad\nlabel'), row],
                                   platform='linux', wayland=False)
        self.assertEqual(len(capture.windows()), 1)
        portal = Mock(reason='Choose an app window in the desktop sharing chooser.')
        portal.windows.return_value = [('selected', 'Selected app window')]
        portal.capture.return_value = jpeg()
        capture = AppWindowCapture(run=lambda _: self.fail('Wayland must never fall back to X11'),
                                   platform='linux', wayland=True, portal_capture=portal)
        self.assertTrue(capture.available())
        self.assertTrue(capture.requires_consent)
        self.assertEqual(capture.windows(), [('selected', 'Selected app window')])
        self.assertIsNotNone(capture.capture('selected', 'balanced'))
        portal.capture.return_value = b'not-jpeg'
        self.assertIsNone(capture.capture('selected', 'balanced'))
        capture.stop()
        portal.stop.assert_called_once_with()
        capture.close()
        portal.close.assert_called_once_with()
        self.assertFalse(capture.available())

    def test_decoder_rejects_unbounded_and_non_jpeg_data(self):
        raw = jpeg()
        image = decode_image(raw)
        self.assertEqual((image.width(), image.height()), (960, 600))
        self.assertLessEqual(len(raw), MAX_BYTES)
        for invalid in (b'', b'bad image', b'x' * (MAX_BYTES+1), None):
            self.assertIsNone(decode_image(invalid))
        oversized = QImage(4097, 1, QImage.Format.Format_RGB32)
        self.assertIsNone(_encode(oversized, 'low'))

    def test_killable_worker_has_timeout_and_hides_its_console(self):
        capture = AppWindowCapture(platform='win32', wayland=False)
        with patch('app_beam_capture.subprocess.run', side_effect=subprocess.TimeoutExpired('native', 1.5)) as run:
            self.assertIsNone(capture._worker({'operation': 'windows'}))
        self.assertEqual(run.call_args.kwargs['timeout'], 1.5)
        self.assertIn('creationflags', run.call_args.kwargs)

    def test_windowed_worker_uses_parent_pipes_without_a_console(self):
        from app_beam_capture import WORKER_ARGUMENT, dispatch_native_worker
        incoming = io.BytesIO(b'{"operation":"windows"}')
        outgoing = io.BytesIO()
        with patch('app_beam_capture.sys.stdin', None), patch('app_beam_capture.sys.stdout', None), \
                patch('app_beam_capture.feature_flags.APP_BEAM_ENABLED', True), \
                patch('app_beam_capture._pipe_stream', side_effect=[incoming, outgoing]) as pipes, \
                patch('app_beam_capture._native', return_value=[]) as native:
            self.assertTrue(dispatch_native_worker(['beamer', WORKER_ARGUMENT]))
        self.assertEqual(outgoing.getvalue(), b'[]')
        native.assert_called_once_with({'operation': 'windows'})
        self.assertEqual(pipes.call_count, 2)
        self.assertFalse(dispatch_native_worker(['beamer']))

    def test_source_worker_bootstraps_package_without_capture(self):
        import app_beam_capture
        environment = dict(os.environ, PYTHONPATH='')
        process = subprocess.run([sys.executable, app_beam_capture.__file__, app_beam_capture.WORKER_ARGUMENT],
            input=b'[]', capture_output=True, timeout=3, env=environment,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(process.returncode, 0, process.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(process.stdout, b'')

    def test_native_session_denial_happens_before_enumeration(self):
        from app_beam_capture import _native
        with patch('portal_capture_qt.desktop_safe', return_value=False), patch('app_beam_capture._windows_api') as native:
            self.assertIsNone(_native({'operation': 'windows'}))
            native.assert_not_called()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows ctypes seam')
    def test_windows_prints_only_selected_window_and_rechecks_identity(self):
        from app_beam_capture import _windows_capture
        selected = dict(window=23, pid=44, started='567', title='Synthetic editor')
        user, kernel, gdi = Mock(), Mock(), Mock()
        pixels = ctypes.create_string_buffer(b'\x88\x66\x44\xff' * 6)
        def rectangle(hwnd, rect):
            rect._obj.left = rect._obj.top = 0
            rect._obj.right, rect._obj.bottom = 3, 2
            return True
        def dib(dc, info, mode, address, section, offset):
            address._obj.value = ctypes.addressof(pixels)
            return 8
        user.GetWindowRect.side_effect = rectangle
        user.GetDC.return_value = 4
        user.PrintWindow.return_value = True
        gdi.CreateCompatibleDC.return_value = 5
        gdi.CreateDIBSection.side_effect = dib
        gdi.SelectObject.return_value = 7
        with patch('app_beam_capture.ctypes.WinDLL', return_value=gdi), \
                patch('app_beam_capture._windows_record', side_effect=[selected, selected]):
            image = _windows_capture(selected, user, kernel)
        self.assertEqual((image.width(), image.height()), (3, 2))
        user.PrintWindow.assert_called_once_with(23, 5, 2)
        gdi.DeleteObject.assert_called_once_with(8)
        user.ReleaseDC.assert_called_once_with(23, 4)
        with patch('app_beam_capture.ctypes.WinDLL', return_value=gdi), \
                patch('app_beam_capture._windows_record', side_effect=[selected, dict(selected, pid=45)]):
            self.assertIsNone(_windows_capture(selected, user, kernel))

    def test_x11_uses_selected_composite_pixmap_and_balances_ownership(self):
        from app_beam_capture import _x11_capture
        selected = dict(window=23, pid=44, started='567', title='Synthetic editor')
        window, pixmap = Mock(), Mock()
        window.composite_name_window_pixmap.return_value = pixmap
        window.get_attributes.return_value = SimpleNamespace(visual=9)
        pixmap.get_geometry.return_value = SimpleNamespace(depth=32, width=3, height=2)
        pixmap.get_image.return_value = SimpleNamespace(data=b'\x88\x66\x44\xff'*6)
        visual = SimpleNamespace(visual_id=9, red_mask=0xff0000, green_mask=0xff00, blue_mask=0xff)
        info = SimpleNamespace(pixmap_formats=[SimpleNamespace(depth=32, bits_per_pixel=32)],
            roots=[SimpleNamespace(allowed_depths=[SimpleNamespace(visuals=[visual])])], image_byte_order=0)
        display = Mock()
        display.display.info = info
        display.create_resource_object.return_value = window
        conn = SimpleNamespace(display=display, root=Mock())
        x = SimpleNamespace(ZPixmap=2, LSBFirst=0)
        composite = SimpleNamespace(RedirectAutomatic=0)
        modules = {'Xlib': SimpleNamespace(X=x), 'Xlib.ext': SimpleNamespace(composite=composite)}
        with patch.dict(sys.modules, modules), patch('app_beam_capture._x11_record', side_effect=[selected, selected]):
            image = _x11_capture(conn, selected)
        self.assertEqual((image.width(), image.height()), (3, 2))
        display.create_resource_object.assert_called_once_with('window', 23)
        pixmap.free.assert_called_once()
        window.composite_unredirect_window.assert_called_once_with(0)
        conn.root.get_image.assert_not_called()
        with patch.dict(sys.modules, modules), \
                patch('app_beam_capture._x11_record', side_effect=[selected, dict(selected, started='568')]):
            self.assertIsNone(_x11_capture(conn, selected))


if __name__ == '__main__':
    unittest.main()
