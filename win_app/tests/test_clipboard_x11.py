import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

try:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication
except ImportError:  # PySide6 is only in the Windows venv
    QApplication = None

WIN_APP = Path(__file__).resolve().parent.parent
if str(WIN_APP.parent) not in sys.path:
    sys.path.append(str(WIN_APP.parent))
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def make_png(colour="red", size=2) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(QColor(colour))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    return bytes(buffer.data())


@unittest.skipIf(QApplication is None, "needs PySide6")
class ClipboardX11Test(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        if self.app.platformName() == "wayland":
            # A Wayland session uses clipboard_portal, never this module, and Qt's Wayland clipboard is
            # the compositor's, shared and answered later: run this module offscreen or on X11.
            self.skipTest("clipboard_x11 is the X11 clipboard; run it offscreen or on X11")
        import clipboard_x11

        self.cb = clipboard_x11
        self.clipboard = self.app.clipboard()
        self.real_timeout = clipboard_x11.TIMEOUT_SECONDS
        self.real_owns = clipboard_x11._owns
        self.clipboard.clear()
        clipboard_x11.forget_sync()

    def tearDown(self):
        self.cb.TIMEOUT_SECONDS = self.real_timeout
        self.cb._owns = self.real_owns
        self.app.processEvents()

    def outside_text(self, text):
        self.clipboard.setText(text)

    def spin_until(self, done, limit=3.0):
        end = time.monotonic() + limit
        while not done() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.001)

    def on_worker(self, fn):
        """Run fn on a plain thread while this (the GUI) thread spins the event loop."""
        box = {}

        def run():
            box["value"] = fn()

        thread = threading.Thread(target=run)
        thread.start()
        self.spin_until(lambda: not thread.is_alive())
        thread.join(1)
        self.assertFalse(thread.is_alive(), "worker call never returned")
        return box["value"]

    def test_text_round_trip(self):
        self.assertTrue(self.cb.set_contents("héllo\nworld", None))
        self.assertEqual(self.cb.get_contents(), ("héllo\nworld", None))

    def test_crlf_text_is_written_as_lf(self):
        self.assertTrue(self.cb.set_contents("one\r\ntwo", None))
        self.assertEqual(self.cb.get_contents(), ("one\ntwo", None))

    def test_png_round_trip_is_the_same_bytes(self):
        png = make_png()
        self.assertTrue(self.cb.set_contents(None, png))
        self.assertEqual(self.cb.get_contents(), (None, png))

    def test_image_only_clipboard_is_encoded_as_png(self):
        image = QImage(3, 2, QImage.Format.Format_ARGB32)
        image.fill(QColor("blue"))
        self.clipboard.setImage(image)
        text, png = self.cb.get_contents()
        self.assertIsNone(text)
        self.assertTrue(png.startswith(PNG_SIGNATURE))
        decoded = QImage.fromData(png, "PNG")
        self.assertEqual((decoded.width(), decoded.height()), (3, 2))

    def test_text_and_png_together(self):
        png = make_png("green")
        self.assertTrue(self.cb.set_contents("caption", png))
        self.assertEqual(self.cb.get_contents(), ("caption", png))

    def test_nothing_to_set_is_false(self):
        self.assertFalse(self.cb.set_contents(None, None))

    def test_undecodable_png_leaves_the_text_only(self):
        self.assertTrue(self.cb.set_contents("kept", b"not a png"))
        self.assertEqual(self.cb.get_contents(), ("kept", None))
        self.assertFalse(self.cb.set_contents(None, b"not a png"))

    def test_empty_clipboard_reads_as_nothing(self):
        self.assertEqual(self.cb.get_contents(), (None, None))

    def test_strict_read_distinguishes_gui_failure_from_empty(self):
        self.assertEqual(self.cb.read_contents(), (None, None))
        failure = OSError("selection busy")
        with mock.patch.object(self.cb, "_read", side_effect=failure):
            with self.assertLogs(self.cb.LOGGER, level="ERROR") as logged:
                with self.assertRaises(OSError):
                    self.cb.read_contents()
                self.assertEqual(self.cb.get_contents(), (None, None))
            self.assertEqual(len(logged.records), 2)
            self.assertEqual([record.getMessage() for record in logged.records],
                             ["clipboard call failed", "clipboard call failed"])
            self.assertTrue(all(record.exc_info[1] is failure for record in logged.records))

    def test_strict_read_reports_a_worker_timeout(self):
        self.cb.TIMEOUT_SECONDS = 0.01
        outcome = []
        def read():
            try:
                self.cb.read_contents()
            except OSError:
                outcome.append("failed")
        thread = threading.Thread(target=read)
        thread.start()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome, ["failed"])

    def test_changed_contents_after_an_outside_change(self):
        self.outside_text("from another app")
        self.assertEqual(self.cb.changed_contents(), ("from another app", None))
        self.assertEqual(self.cb.changed_contents(), (None, None))
        self.outside_text("again")
        self.assertEqual(self.cb.changed_contents(), ("again", None))

    def test_first_call_sends_what_is_there(self):
        self.outside_text("already copied")
        self.cb.forget_sync()
        self.assertEqual(self.cb.changed_contents(), ("already copied", None))

    def test_a_failed_read_does_not_count_as_sent(self):
        self.assertEqual(self.cb.changed_contents(), (None, None))
        self.assertIsNone(self.cb._synced_counter)
        self.outside_text("now there")
        self.assertEqual(self.cb.changed_contents(), ("now there", None))

    def test_own_write_is_not_a_change(self):
        self.outside_text("old")
        self.cb.changed_contents()
        self.assertTrue(self.cb.set_contents("from the other machine", None))
        self.assertEqual(self.cb.changed_contents(), (None, None))
        self.outside_text("copied here afterwards")
        self.assertEqual(self.cb.changed_contents(), ("copied here afterwards", None))

    def test_own_write_announced_late_is_not_a_change(self):
        # dataChanged may arrive from the event loop after setMimeData has returned. The offscreen
        # platform never reports ownership, which X11 does for data this process set.
        self.cb._owns = lambda clipboard: True
        self.assertTrue(self.cb.set_contents("late", None))
        self.cb._on_data_changed()
        self.assertEqual(self.cb.changed_contents(), (None, None))

    def test_outside_change_after_a_late_own_announcement_still_counts(self):
        self.cb._owns = lambda clipboard: True
        self.assertTrue(self.cb.set_contents("mine", None))
        self.outside_text("theirs")
        self.cb._on_data_changed()
        self.assertEqual(self.cb.changed_contents(), ("theirs", None))

    def test_forget_sync_sends_again(self):
        self.outside_text("once")
        self.assertEqual(self.cb.changed_contents(), ("once", None))
        self.assertEqual(self.cb.changed_contents(), (None, None))
        self.cb.forget_sync()
        self.assertEqual(self.cb.changed_contents(), ("once", None))

    def test_worker_thread_calls_are_marshalled_to_the_gui_thread(self):
        seen = []
        real = self.cb._read

        def spy():
            seen.append(threading.current_thread() is threading.main_thread())
            return real()

        self.cb._read = spy
        try:
            self.assertTrue(self.on_worker(lambda: self.cb.set_contents("via worker", None)))
            self.assertEqual(self.on_worker(self.cb.get_contents), ("via worker", None))
            self.assertEqual(self.on_worker(self.cb.changed_contents), (None, None))
            self.outside_text("outside")
            self.assertEqual(self.on_worker(self.cb.changed_contents), ("outside", None))
        finally:
            self.cb._read = real
        self.assertEqual(seen, [True, True])

    def test_a_wedged_gui_thread_times_out_instead_of_wedging_the_caller(self):
        self.cb.TIMEOUT_SECONDS = 0.05
        box = {}

        def run():
            box["get"] = self.cb.get_contents()
            box["changed"] = self.cb.changed_contents()
            box["set"] = self.cb.set_contents("never written", None)

        thread = threading.Thread(target=run)
        started = time.monotonic()
        thread.start()
        thread.join(3)  # this thread does not process events, as a wedged GUI thread would not
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(box, {"get": (None, None), "changed": (None, None), "set": False})
        self.app.processEvents()
        self.assertEqual(self.cb.get_contents(), (None, None), "a cancelled write must not land late")

    def test_no_application_reads_and_writes_nothing(self):
        code = (
            "import clipboard_x11 as c; "
            "print(c.get_contents(), c.changed_contents(), c.set_contents('a', None)); "
            "c.forget_sync()"
        )
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=os.pathsep.join([str(WIN_APP.parent), str(WIN_APP)]))
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=WIN_APP, env=env, capture_output=True, text=True, timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "(None, None) (None, None) False")

    def test_bundle_formats_round_trip_without_transcoding(self):
        payloads = {mime: ('data for ' + mime).encode() for mime in self.cb.SUPPORTED_REPRESENTATIONS}
        self.assertTrue(self.cb.set_bundle({'representations': payloads}))
        self.assertEqual(self.cb.get_bundle()['representations'], payloads)
        self.assertEqual(self.cb.changed_contents(), (None, None))

    def test_bundle_has_one_clipboard_change_for_all_representations(self):
        self.cb.get_bundle()
        before = self.cb.change_stamp()
        self.assertTrue(self.cb.set_bundle({'representations': {'text/plain': b'text', 'text/html': b'<b>text</b>'}}))
        self.assertEqual(self.cb.change_stamp(), before + 1)

    def test_write_stamp_stays_at_beamers_write_after_a_local_copy(self):
        self.assertTrue(self.cb.set_bundle({'representations': {'text/plain': b'remote'}}))
        self.app.processEvents()
        self.assertTrue(callable(getattr(self.cb, 'write_stamp', None)))
        written = self.cb.write_stamp()
        self.outside_text('local immediately after write')
        self.app.processEvents()
        self.assertEqual(self.cb.change_stamp(), written + 1)
        self.assertEqual(self.cb.write_stamp(), written)

    def test_queued_bundle_does_not_overwrite_a_new_local_copy(self):
        self.cb.get_bundle()
        self.outside_text('original')
        expected = self.cb.change_stamp()
        queued, result = [], {}
        seen = threading.Event()
        runner = mock.Mock()
        def enqueue(job):
            queued.append(job)
            seen.set()
        runner.run.emit.side_effect = enqueue
        def write():
            result['written'] = self.cb.set_bundle_if_unchanged({'representations': {'text/plain': b'remote'}}, expected)
        with mock.patch.object(self.cb, '_runner_for', return_value=runner):
            worker = threading.Thread(target=write)
            worker.start()
            try:
                self.assertTrue(seen.wait(1), 'worker did not queue its GUI write')
                self.outside_text('new local copy')
                self.cb._Runner._execute(None, queued[0])
            finally:
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(result['written'])
        self.assertEqual(self.cb.get_contents(), ('new local copy', None))

    def test_guarded_bundle_rechecks_policy_on_the_gui_thread(self):
        self.cb.get_bundle()
        self.outside_text('local')
        self.assertFalse(self.cb.set_bundle_if_unchanged({'representations': {'text/plain': b'remote'}},
                                                       self.cb.change_stamp(), allowed=lambda: False))
        self.assertEqual(self.cb.get_contents(), ('local', None))

    def test_password_marker_blocks_legacy_and_bundle_reads(self):
        from PySide6.QtCore import QMimeData
        for marker in self.cb.PRIVACY_FORMATS:
            mime = QMimeData()
            mime.setText('private')
            mime.setData(marker, b'secret')
            self.clipboard.setMimeData(mime)
            self.assertTrue(self.cb.get_bundle()['blocked'])
            self.assertEqual(self.cb.get_contents(), (None, None))

    def test_selection_owner_exclusions_and_default_password_managers(self):
        self.outside_text('private')
        for identifier, exclusions in [('org.keepassxc.KeePassXC', ()), ('local-editor', ('local-editor',))]:
            with mock.patch.object(self.cb, '_selection_owner', return_value=(12, identifier)):
                self.assertTrue(self.cb.get_bundle(exclusions)['blocked'])

    def test_every_private_marker_blocks_before_reading_representations(self):
        from PySide6.QtCore import QMimeData

        class TrackingMimeData(QMimeData):
            def data(self, name):
                reads.append(name)
                return super().data(name)

        for marker in ('org.nspasteboard.AutoGeneratedType', 'com.agilebits.onepassword',
                       'de.petermaurer.TransientPasteboardType', 'com.typeit4me.clipping',
                       'Pasteboard generator type', 'ExcludeClipboardContentFromMonitorProcessing',
                       'ORG.NSPASTEBOARD.CONCEALEDTYPE'):
            with self.subTest(marker=marker):
                reads = []
                mime = TrackingMimeData()
                mime.setData(marker, b'')
                mime.setData('text/plain', b'private')
                mime.setData('text/html', b'<b>private</b>')
                self.clipboard.setMimeData(mime)
                self.assertTrue(self.cb.get_bundle()['blocked'])
                self.assertNotIn('text/plain', reads)
                self.assertNotIn('text/html', reads)

    def test_file_references_never_fall_back_to_rich_or_legacy_text(self):
        from PySide6.QtCore import QMimeData
        from core import clipboard

        for uris, paths in ((b'file:///home/user/report.txt', ['/home/user/report.txt']),
                            (b'file://remote/share/private.pdf', []),
                            (b'file:///home/user/report.txt\nfile://remote/share/private.pdf', []),
                            (b'file:///home/user/bad%00name', []), (b'', [])):
            with self.subTest(uris=uris):
                mime = QMimeData()
                mime.setData('text/uri-list', uris)
                mime.setData('text/plain', b'file://remote/share/private.pdf')
                mime.setData('text/html', b'<a href="file://remote/share/private.pdf">file</a>')
                self.clipboard.setMimeData(mime)
                bundle = self.cb.get_bundle()
                self.assertEqual(bundle['files'], paths)
                self.assertEqual(bundle['representations'], {})
                self.assertIsNone(clipboard.legacy_message(bundle, ('clipboard', 'clipboard_image')))
                self.assertEqual(self.cb.get_contents(), (None, None))

    def test_value_dependent_privacy_markers_keep_explicit_public_content(self):
        from PySide6.QtCore import QMimeData
        for marker, value in (('x-kde-passwordManagerHint', b'public'),
                              ('canincludeinclipboardhistory', b'\x01\x00\x00\x00'),
                              ('CanUploadToCloudClipboard', b'1')):
            with self.subTest(marker=marker):
                mime = QMimeData()
                mime.setData(marker, value)
                mime.setData('text/plain', b'public text')
                self.clipboard.setMimeData(mime)
                self.assertEqual(self.cb.get_contents(), ('public text', None))

    def test_local_uris_are_not_representations(self):
        from PySide6.QtCore import QMimeData
        mime = QMimeData()
        mime.setData('text/uri-list', b'file:///home/user/report.txt\r\n')
        self.clipboard.setMimeData(mime)
        bundle = self.cb.get_bundle()
        self.assertEqual(bundle['files'], ['/home/user/report.txt'])
        self.assertEqual(bundle['representations'], {})

    def test_owner_changes_discard_collected_formats(self):
        self.outside_text('first')
        with mock.patch.object(self.cb, '_selection_owner', side_effect=[(1, 'editor'), (2, 'editor')]):
            bundle = self.cb.get_bundle()
        self.assertTrue(bundle['blocked'])
        self.assertEqual(bundle['representations'], {})

    def test_jpeg_and_other_native_images_get_a_png_fallback_for_old_peers(self):
        from core import protocol
        image = QImage(3, 2, QImage.Format.Format_ARGB32)
        image.fill(QColor('green'))
        converted = []
        for mime, fmt in [('image/jpeg', 'JPEG'), ('image/tiff', 'TIFF'), ('image/bmp', 'BMP'), ('image/webp', 'WEBP')]:
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if not image.save(buffer, fmt):
                continue
            payload = bytes(buffer.data())
            bundle = self.cb.legacy_bundle({'representations': {mime: payload}})
            self.assertTrue(protocol.png_fits(bundle['representations'].get('image/png')), mime)
            self.assertEqual(bundle['representations'][mime], payload)
            converted.append(mime)
        self.assertIn('image/jpeg', converted)
        self.assertIn('image/bmp', converted)

    def test_legacy_conversion_rejects_oversized_header_before_decoding(self):
        reader = mock.Mock()
        reader.size.return_value.isValid.return_value = True
        reader.size.return_value.width.return_value = 100000
        reader.size.return_value.height.return_value = 100000
        with mock.patch.object(self.cb, 'QImageReader', return_value=reader):
            bundle = self.cb.legacy_bundle({'representations': {'image/jpeg': b'compressed'}})
        self.assertNotIn('image/png', bundle['representations'])
        reader.read.assert_not_called()
        reader.setDevice.assert_called_once_with(None)


if __name__ == "__main__":
    unittest.main()
