"""Portal geometry diagnostics are numeric, opt-in and independent of root debug logging."""
import io
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.portal_peek import Frame


class PortalDebugTests(unittest.TestCase):
    def diagnostic(self):
        from core import portal_debug
        return portal_debug

    def operation(self):
        frame = Frame(b'PRIVATE-SYNTHETIC-PIXELS', 160, 96, 'jpeg')
        return ('image', [], frame, 1., 'source-over', (30., 38., 70., 38., 30., 62.))

    def test_default_and_nonexact_opt_in_do_not_log_or_open_files(self):
        debug = self.diagnostic()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/'not-created'/'portal.log'
            for value in ('', '0', 'true', 'yes'):
                with self.subTest(value=value), patch.dict(os.environ, BEAMER_PORTAL_IMAGE_DEBUG=value):
                    self.assertFalse(debug.enabled())
                    with self.assertNoLogs(debug.LOGGER, logging.DEBUG):
                        debug.record('qt', self.operation(), ((60,76), (140,76), (60,124)), (60,80,80,40))
                        debug.file_sink(target)
                    self.assertFalse(target.exists())

    def test_opt_in_records_only_numeric_geometry_without_enabling_root_debug(self):
        debug = self.diagnostic()
        root = logging.getLogger()
        root_level, old_level = root.level, debug.LOGGER.level
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        debug.LOGGER.addHandler(handler)
        self.addCleanup(debug.LOGGER.removeHandler, handler)
        self.addCleanup(debug.LOGGER.setLevel, old_level)
        self.addCleanup(root.setLevel, root_level)
        root.setLevel(logging.INFO)
        debug.LOGGER.setLevel(logging.INFO)
        with patch.dict(os.environ, BEAMER_PORTAL_IMAGE_DEBUG='1'):
            debug.record('qt', self.operation(), ((60,76), (140,76), (60,124)), (60,80,80,40))
        self.assertEqual(root.level, logging.INFO)
        text = stream.getvalue().strip()
        self.assertNotIn('PRIVATE', text)
        data = json.loads(text.removeprefix('portal_image '))
        self.assertEqual(data, dict(renderer='qt', screen_units='logical-points',
            screen_origin=[30.,38.], screen_right=[70.,38.], screen_bottom=[30.,62.],
            device_origin_px=[60.,76.], device_right_px=[140.,76.], device_bottom_px=[60.,124.],
            frame_px=[160,96], oval_bounds_px=[60.,80.,80.,40.], oval_px=[80.,40.]))

    def test_helper_file_is_bounded_and_contains_the_opt_in_record(self):
        debug = self.diagnostic()
        old_level, old_propagate = debug.LOGGER.level, debug.LOGGER.propagate
        old_handlers = set(debug.LOGGER.handlers)
        def restore():
            for handler in tuple(debug.LOGGER.handlers):
                if handler not in old_handlers:
                    debug.LOGGER.removeHandler(handler)
                    handler.close()
            debug.LOGGER.setLevel(old_level)
            debug.LOGGER.propagate = old_propagate
        self.addCleanup(restore)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/'logs'/'portal.log'
            with patch.dict(os.environ, BEAMER_PORTAL_IMAGE_DEBUG='1'):
                debug.file_sink(target)
                debug.file_sink(target)
                debug.record('qt-x11', self.operation(), ((60,76),(140,76),(60,124)), (60,80,80,40))
            text = target.read_text()
            self.assertEqual(text.count('portal_image '), 1)
            self.assertNotIn('PRIVATE', text)
            new_handlers = set(debug.LOGGER.handlers)-old_handlers
            self.assertEqual(len(new_handlers), 1)
            handler = new_handlers.pop()
            self.assertEqual(handler.maxBytes, 1024*1024)
            self.assertEqual(handler.backupCount, 3)
            restore()


if __name__ == '__main__':
    unittest.main()
