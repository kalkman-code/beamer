"""Native file references stay in the consented Files flow on Wayland."""

import unittest
from unittest import mock

import clipboard_portal
from core import clipboard


class PortalFilePrivacy(unittest.TestCase):
    def test_file_references_never_fall_back_to_rich_or_legacy_representations(self):
        for uris, paths in ((b'file:///home/user/report.txt', ['/home/user/report.txt']),
                            (b'file://remote/share/private.pdf', []),
                            (b'file:///home/user/report.txt\nfile://remote/share/private.pdf', []),
                            (b'file:///home/user/bad%00name', []), (b'', [])):
            with self.subTest(uris=uris):
                payloads = {'text/uri-list': uris, 'text/plain': b'file://remote/share/private.pdf',
                            'text/html': b'<a href="file://remote/share/private.pdf">file</a>'}
                reads = []

                def read(mime, *args):
                    reads.append(mime)
                    return payloads[mime]

                with mock.patch.object(clipboard_portal, '_offered', return_value=(list(payloads), False, 4)), \
                        mock.patch.object(clipboard_portal, '_read', side_effect=read):
                    bundle = clipboard_portal.get_bundle()
                    self.assertEqual(bundle['files'], paths)
                    self.assertEqual(bundle['representations'], {})
                    self.assertEqual(reads, ['text/uri-list'])
                    self.assertIsNone(clipboard.legacy_message(bundle, ('clipboard', 'clipboard_image')))
                    self.assertEqual(clipboard_portal.get_contents(), (None, None))
