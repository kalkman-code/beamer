"""Native clipboard bundle orchestration checks."""

import struct
import unittest
from unittest import mock

import clipboard_win as windows
import clipboard_portal as wayland
from core.clipboard import legacy_message
from test_clipboard_win import FakeMem32, FakeWin32


class RegisteredWin32(FakeWin32):
    def RegisterClipboardFormatW(self, name):
        return 0xC000 + list(windows.REGISTERED_FORMATS).index(name)

    def IsClipboardFormatAvailable(self, fmt):
        return fmt in self.formats

    def GetClipboardSequenceNumber(self):
        return 10


class WindowsBundles(unittest.TestCase):
    def setUp(self):
        self.mem = FakeMem32()
        self.win = RegisteredWin32(self.mem)

    def encoded_image(self, fmt):
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QColor, QImage

        image = QImage(3, 2, QImage.Format.Format_ARGB32)
        image.fill(QColor(20, 70, 120))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(image.save(buffer, fmt), f"The shipped Qt codecs must support {fmt}")
        return bytes(buffer.data())

    def test_html_header_offsets_use_utf8_bytes_and_extract_fragment(self):
        fragment = '<p>café £</p>'.encode()
        encoded = windows.html_to_native(fragment)
        self.assertEqual(windows.html_from_native(encoded), fragment)
        for field in (b'StartHTML', b'EndHTML', b'StartFragment', b'EndFragment'):
            self.assertIn(field + b':', encoded)
        self.assertIsNone(windows.html_from_native(b'StartFragment:999\r\nEndFragment:1000\r\nshort'))

    def test_all_registered_formats_publish_together_and_round_trip(self):
        representations = {mime: b'{\\rtf1 test}' if mime == 'text/rtf' else b'sample'
                           for mime in windows.MIME_FORMATS}
        representations['text/html'] = b'<b>rich</b>'
        with mock.patch.object(windows, '_owner_identifier', return_value='editor.exe'):
            self.assertTrue(windows._set_bundle(self.win, self.mem, {'representations': representations}))
            bundle = windows._get_bundle(self.win, self.mem)
        self.assertEqual(bundle['representations'], representations)
        self.assertEqual(self.win.emptied, 1)

    def test_jpeg_and_tiff_publish_native_bitmaps_and_keep_original_formats(self):
        for mime, fmt in (('image/jpeg', 'JPEG'), ('image/tiff', 'TIFF')):
            with self.subTest(mime=mime):
                payload = self.encoded_image(fmt)
                representations = {mime: payload}
                self.assertTrue(windows._set_bundle(self.win, self.mem, {'representations': representations}))
                self.assertIn(windows.CF_DIB, self.win.formats)
                dib = self.mem.contents(self.win.formats[windows.CF_DIB])
                width, height, pixels = windows.dib_to_bgra(dib)
                self.assertEqual((width, height), (3, 2))
                for offset in range(0, len(pixels), 4):
                    for actual, expected in zip(pixels[offset:offset + 4], (120, 70, 20, 255)):
                        self.assertAlmostEqual(actual, expected, delta=4 if fmt == 'JPEG' else 0)
                for name in windows.MIME_FORMATS[mime]:
                    native = self.win.formats[self.win.RegisterClipboardFormatW(name)]
                    self.assertEqual(self.mem.contents(native), payload)
                self.assertEqual(representations, {mime: payload})

    def test_invalid_image_keeps_its_original_format_without_a_bitmap(self):
        payload = b'not a JPEG'
        self.assertTrue(windows._set_bundle(self.win, self.mem,
                                           {'representations': {'image/jpeg': payload}}))
        self.assertNotIn(windows.CF_DIB, self.win.formats)
        native = self.win.formats[self.win.RegisterClipboardFormatW('JFIF')]
        self.assertEqual(self.mem.contents(native), payload)

    def test_native_bitmap_fallback_rejects_large_headers_before_decoding(self):
        for width, height in ((100000, 1), (4096, 4096)):
            with self.subTest(size=(width, height)):
                reader = mock.Mock()
                reader.size.return_value.isValid.return_value = True
                reader.size.return_value.width.return_value = width
                reader.size.return_value.height.return_value = height
                with mock.patch('clipboard_x11.QImageReader', return_value=reader):
                    self.assertTrue(windows._set_bundle(self.win, self.mem,
                                                       {'representations': {'image/tiff': b'compressed'}}))
                self.assertNotIn(windows.CF_DIB, self.win.formats)
                reader.read.assert_not_called()
                reader.setDevice.assert_called_once_with(None)

    def test_image_conversion_cannot_bypass_native_sequence_or_policy_guards(self):
        bundle = {'representations': {'image/jpeg': self.encoded_image('JPEG')}}
        convert = windows.legacy_bundle
        for guard in ('sequence', 'policy'):
            with self.subTest(guard=guard):
                permitted = [True]
                self.win.GetClipboardSequenceNumber = lambda: 10
                before = self.win.emptied

                def changed_while_converting(value):
                    result = convert(value)
                    if guard == 'sequence':
                        self.win.GetClipboardSequenceNumber = lambda: 11
                    else:
                        permitted[0] = False
                    return result

                with mock.patch.object(windows, 'legacy_bundle', side_effect=changed_while_converting):
                    self.assertFalse(windows._set_bundle(self.win, self.mem, bundle,
                                                        expected_stamp=10, allowed=lambda: permitted[0]))
                self.assertEqual(self.win.emptied, before)

    def test_snip_with_temporarily_unreadable_sharing_flag_can_be_retried(self):
        png = self.encoded_image('PNG')
        cloud_flag = self.win.RegisterClipboardFormatW('CanUploadToCloudClipboard')
        history_flag = self.win.RegisterClipboardFormatW('CanIncludeInClipboardHistory')
        png_format = self.win.RegisterClipboardFormatW('PNG')
        self.win.formats = {
            png_format: self.mem.handle_for(png),
            windows.CF_DIB: self.mem.handle_for(windows.png_to_dib(png)),
            cloud_flag: 0,
            history_flag: self.mem.handle_for(struct.pack('<I', 1)),
        }
        with mock.patch.object(windows, '_IS_WINDOWS', True), \
                mock.patch.object(windows, 'user32', self.win), \
                mock.patch.object(windows, 'kernel32', self.mem), \
                mock.patch.object(windows, '_owner_identifier', return_value='SnippingTool.exe'), \
                mock.patch.object(self.win, 'GetClipboardData', wraps=self.win.GetClipboardData) as read:
            with self.assertRaises(OSError):
                windows.read_bundle()
            self.assertNotIn(mock.call(png_format), read.call_args_list)
            self.win.formats[cloud_flag] = self.mem.handle_for(struct.pack('<I', 1))
            bundle = windows.read_bundle()
        self.assertFalse(bundle['blocked'])
        self.assertEqual(bundle['representations'], {'image/png': png})

    def test_private_formats_stop_before_reading_content(self):
        for name, payload in [('ExcludeClipboardContentFromMonitorProcessing', b'x'),
                              ('CanIncludeInClipboardHistory', struct.pack('<I', 0)),
                              ('CanUploadToCloudClipboard', struct.pack('<I', 0))]:
            with self.subTest(name=name):
                self.win.formats = {self.win.RegisterClipboardFormatW(name): self.mem.handle_for(payload)}
                with mock.patch.object(windows, '_owner_identifier', return_value='editor.exe'):
                    bundle = windows._get_bundle(self.win, self.mem)
                self.assertTrue(bundle['blocked'])
                self.assertEqual(bundle['representations'], {})

    def test_clipboard_owner_exclusions_are_case_insensitive(self):
        for owner, exclusions in [('C:\\Apps\\KeePassXC.exe', ()), ('C:\\Apps\\Editor.exe', ('editor.exe',))]:
            with mock.patch.object(windows, '_owner_identifier', return_value=owner):
                self.assertTrue(windows._get_bundle(self.win, self.mem, exclusions)['blocked'])

    def test_windows_explicit_sharing_opt_in_is_allowed(self):
        self.win.formats = {self.win.RegisterClipboardFormatW(name): self.mem.handle_for(struct.pack('<I', 1))
                            for name in ('CanIncludeInClipboardHistory', 'CanUploadToCloudClipboard')}
        with mock.patch.object(windows, '_owner_identifier', return_value='editor.exe'):
            self.assertFalse(windows._get_bundle(self.win, self.mem)['blocked'])

    def test_public_writer_uses_a_message_window_without_absorbing_a_later_copy(self):
        self.win.CreateWindowExW = mock.Mock(return_value=123)
        self.win.DestroyWindow = mock.Mock()
        self.win.OpenClipboard = mock.Mock(return_value=1)
        self.win.GetClipboardSequenceNumber = lambda: 11 if self.win.DestroyWindow.called else 10
        with mock.patch.object(windows, '_IS_WINDOWS', True), \
                mock.patch.object(windows, 'user32', self.win), \
                mock.patch.object(windows, 'kernel32', self.mem):
            self.assertTrue(windows.set_bundle({'representations': {'text/plain': b'text'}}))
            self.assertEqual(windows.change_stamp(), 11)
        self.win.OpenClipboard.assert_called_once_with(123)
        self.win.DestroyWindow.assert_called_once_with(123)
        self.assertEqual(windows._synced_sequence, 10)
        self.assertEqual(windows.write_stamp(), 10)

    def test_native_sequence_is_checked_after_open_before_empty(self):
        self.win.OpenClipboard = lambda owner: setattr(self.win, 'GetClipboardSequenceNumber', lambda: 11) or 1
        bundle = {'representations': {'text/plain': b'remote'}}
        self.assertFalse(windows._set_bundle(self.win, self.mem, bundle, expected_stamp=10))
        self.assertEqual(self.win.emptied, 0)

    def test_native_policy_is_checked_before_empty(self):
        bundle = {'representations': {'text/plain': b'remote'}}
        self.assertFalse(windows._set_bundle(self.win, self.mem, bundle, expected_stamp=10, allowed=lambda: False))
        self.assertEqual(self.win.emptied, 0)

    def test_hdrop_is_local_only_and_never_a_representation(self):
        paths = 'C:\\docs\\one.txt\x00C:\\docs\\two.txt\x00\x00'.encode('utf-16-le')
        self.win.formats[windows.CF_HDROP] = self.mem.handle_for(struct.pack('<IiiII', 20, 0, 0, 0, 1) + paths)
        with mock.patch.object(windows, '_owner_identifier', return_value='explorer.exe'):
            bundle = windows._get_bundle(self.win, self.mem)
        self.assertEqual(bundle['files'], ['C:\\docs\\one.txt', 'C:\\docs\\two.txt'])
        self.assertEqual(bundle['representations'], {})

    def test_file_selection_blocks_parallel_text_and_html_before_reading_them(self):
        header = struct.pack('<IiiII', 20, 0, 0, 0, 1)
        cases = (
            ('local', header + 'C:\\docs\\one.txt\x00\x00'.encode('utf-16-le'), ['C:\\docs\\one.txt']),
            ('remote', header + '\\\\server\\share\\one.txt\x00\x00'.encode('utf-16-le'), []),
            ('malformed', b'not a DROPFILES structure', []),
            ('empty', b'', []),
        )
        html_format = self.win.RegisterClipboardFormatW('HTML Format')
        for name, payload, expected_files in cases:
            with self.subTest(selection=name):
                self.win.formats = {
                    windows.CF_HDROP: self.mem.handle_for(payload),
                    windows.CF_UNICODETEXT: self.mem.handle_for('parallel file path\0'.encode('utf-16-le')),
                    html_format: self.mem.handle_for(windows.html_to_native(b'<p>parallel file path</p>')),
                }
                with mock.patch.object(windows, '_owner_identifier', return_value='explorer.exe'), \
                        mock.patch.object(self.win, 'GetClipboardData', wraps=self.win.GetClipboardData) as read:
                    bundle = windows._get_bundle(self.win, self.mem)
                self.assertEqual(bundle['files'], expected_files)
                self.assertEqual(bundle['representations'], {})
                self.assertIsNone(legacy_message(bundle, ('clipboard', 'clipboard_image')))
                formats_read = [call.args[0] for call in read.call_args_list]
                self.assertNotIn(windows.CF_UNICODETEXT, formats_read)
                self.assertNotIn(html_format, formats_read)

    def test_file_selection_sequence_race_is_checked_before_returning_paths(self):
        payload = struct.pack('<IiiII', 20, 0, 0, 0, 1) + 'C:\\docs\\one.txt\x00\x00'.encode('utf-16-le')
        self.win.formats[windows.CF_HDROP] = self.mem.handle_for(payload)
        self.win.GetClipboardSequenceNumber = mock.Mock(side_effect=[10, 11])
        with mock.patch.object(windows, '_owner_identifier', return_value='explorer.exe'), \
                mock.patch.object(self.win, 'CloseClipboard', wraps=self.win.CloseClipboard) as close:
            bundle = windows._get_bundle(self.win, self.mem)
        self.assertTrue(bundle['blocked'])
        self.assertEqual(bundle['files'], [])
        self.assertEqual(bundle['representations'], {})
        close.assert_called_once_with()

    def test_failed_native_publish_clears_partial_clipboard(self):
        real = self.win.SetClipboardData
        def fail_second(fmt, handle):
            return 0 if len(self.win.formats) else real(fmt, handle)
        self.win.SetClipboardData = fail_second
        self.assertFalse(windows._set_bundle(self.win, self.mem, {'representations': {'text/html': b'<b>x</b>', 'text/rtf': b'{\\rtf1 x}'}}))
        self.assertEqual(self.win.formats, {})

    def test_racing_owner_discards_every_format(self):
        self.win.GetClipboardSequenceNumber = mock.Mock(side_effect=[10, 11])
        with mock.patch.object(windows, '_owner_identifier', return_value='editor.exe'):
            bundle = windows._get_bundle(self.win, self.mem)
        self.assertTrue(bundle['blocked'])
        self.assertEqual(bundle['representations'], {})

    def test_oversized_native_allocation_is_never_copied(self):
        self.win.formats[windows.CF_UNICODETEXT] = self.mem.handle_for(b'xx')
        with mock.patch.object(windows, '_owner_identifier', return_value='editor.exe'), \
                mock.patch.object(self.mem, 'GlobalSize', return_value=windows.MAX_REPRESENTATION_BYTES + 1), \
                mock.patch.object(self.mem, 'GlobalLock') as lock:
            bundle = windows._get_bundle(self.win, self.mem)
        self.assertTrue(bundle['blocked'])
        lock.assert_not_called()

    def test_png_dib_conversion_checks_dimensions_before_loading_the_codec(self):
        payload = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + struct.pack('>II', 100000, 100000) + b'\x00' * 9
        qt = mock.Mock()
        with mock.patch.dict('sys.modules', {'PySide6.QtGui': qt}):
            self.assertIsNone(windows._png_to_bgra(payload))
        qt.QImage.fromData.assert_not_called()


class WaylandBundles(unittest.TestCase):
    def test_queued_portal_write_cannot_overwrite_a_new_copy(self):
        session = mock.Mock()
        session.stamp, session.changes = 10, 4
        remote = mock.Mock()
        def ask(call, **kwargs):
            session.stamp += 1
            return call(session)
        remote.ask.side_effect = ask
        with mock.patch.object(wayland.inject_portal, 'remote', return_value=remote):
            self.assertFalse(wayland.set_bundle_if_unchanged({'representations': {'text/plain': b'remote'}}, 10))
        session.set_selection.assert_not_called()

    def test_portal_policy_is_checked_inside_the_session_callback(self):
        session = mock.Mock()
        session.stamp, session.changes = 10, 4
        remote = mock.Mock()
        remote.ask.side_effect = lambda call, **kwargs: call(session)
        with mock.patch.object(wayland.inject_portal, 'remote', return_value=remote):
            self.assertFalse(wayland.set_bundle_if_unchanged({'representations': {'text/plain': b'remote'}},
                                                          10, allowed=lambda: False))
        session.set_selection.assert_not_called()

    def test_every_representation_is_collected_from_one_snapshot(self):
        payloads = {mime: ('data for ' + mime).encode() for mime in windows.MIME_FORMATS}
        with mock.patch.object(wayland, '_offered', return_value=(list(payloads), False, 4)), \
                mock.patch.object(wayland, '_read', side_effect=lambda mime, *args: payloads[mime]):
            bundle = wayland.get_bundle()
        self.assertEqual(bundle['representations'], payloads)

    def test_sensitive_types_block_without_requesting_secret_bytes(self):
        for marker in wayland.PRIVACY_FORMATS:
            with self.subTest(marker=marker), \
                    mock.patch.object(wayland, '_offered', return_value=([marker, 'text/plain'], False, 4)), \
                    mock.patch.object(wayland, '_read') as read:
                self.assertTrue(wayland.get_bundle()['blocked'])
                read.assert_not_called()

    def test_a_changed_snapshot_is_not_combined_with_the_next_copy(self):
        with mock.patch.object(wayland, '_offered', side_effect=[(['text/plain'], False, 4), (['text/plain'], False, 5)]), \
                mock.patch.object(wayland, '_read', return_value=b'first'):
            bundle = wayland.get_bundle()
        self.assertTrue(bundle['blocked'])
        self.assertEqual(bundle['representations'], {})

    def test_local_files_go_to_the_transfer_flow_only(self):
        with mock.patch.object(wayland, '_offered', return_value=(['text/uri-list'], False, 4)), \
                mock.patch.object(wayland, '_read', return_value=b'file:///home/user/report.txt\r\n'):
            bundle = wayland.get_bundle()
        self.assertEqual(bundle['files'], ['/home/user/report.txt'])
        self.assertEqual(bundle['representations'], {})

    def test_a_remote_uri_is_never_transferred(self):
        with mock.patch.object(wayland, '_offered', return_value=(['text/uri-list'], False, 4)), \
                mock.patch.object(wayland, '_read', return_value=b'file://remote/share/file'):
            self.assertEqual(wayland.get_bundle()['files'], [])

    def test_own_selection_is_never_echoed(self):
        with mock.patch.object(wayland, '_offered', return_value=(['text/plain'], True, 4)), \
                mock.patch.object(wayland, '_read') as read:
            self.assertEqual(wayland.get_bundle()['representations'], {})
            read.assert_not_called()

    def test_all_formats_are_published_in_a_single_selection(self):
        session = mock.Mock()
        session.changes = 7
        session.set_selection.return_value = True
        remote = mock.Mock()
        remote.ask.side_effect = lambda call, **kwargs: call(session)
        payloads = {mime: ('data for ' + mime).encode() for mime in windows.MIME_FORMATS}
        with mock.patch.object(wayland.inject_portal, 'remote', return_value=remote):
            self.assertTrue(wayland.set_bundle({'representations': payloads}))
        offered = session.set_selection.call_args.args[0]
        self.assertTrue(all(offered[mime] == data for mime, data in payloads.items()))
        session.set_selection.assert_called_once()
        self.assertEqual(wayland._synced, 7)
