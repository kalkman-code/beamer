"""Atomic group writes retain the previous journal through Windows replacement denials."""
import errno
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from core import group_store


def denied(code):
    error = PermissionError(errno.EACCES, 'synthetic Windows replacement denial')
    error.winerror = code
    return error


class GroupStoreReplaceTests(unittest.TestCase):
    def test_temporary_windows_denial_recovers_without_exposing_partial_journal(self):
        for code in (5, 32):
            with self.subTest(winerror=code), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'group-permissions.json'
                store = group_store.GroupStore(path)
                store.save({'previous': True})
                previous = path.read_bytes()
                replace = group_store.os.replace
                attempts = []

                def temporarily_denied(source, target):
                    attempts.append(source)
                    self.assertEqual(path.read_bytes(), previous)
                    if len(attempts) < 3:
                        raise denied(code)
                    return replace(source, target)

                with patch.object(group_store.os, 'replace', side_effect=temporarily_denied), \
                        patch.object(time, 'sleep') as sleep:
                    store.save({'committed': True})
                self.assertEqual(json.loads(path.read_text()), {'committed': True})
                self.assertEqual(len(attempts), 3)
                self.assertEqual(sleep.call_count, 2)
                self.assertEqual(list(Path(folder).glob('.group-state-*')), [])

    def test_permanent_windows_denial_is_bounded_and_keeps_previous_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'group-permissions.json'
            store = group_store.GroupStore(path)
            store.save({'previous': True})
            previous = path.read_bytes()
            error = denied(5)
            with patch.object(group_store.os, 'replace', side_effect=error) as replace, \
                    patch.object(time, 'sleep') as sleep:
                with self.assertRaises(PermissionError) as raised:
                    store.save({'uncommitted': True})
            self.assertIs(raised.exception, error)
            self.assertEqual(replace.call_count, 5)
            self.assertEqual(sleep.call_count, 4)
            self.assertEqual(path.read_bytes(), previous)
            self.assertEqual(list(Path(folder).glob('.group-state-*')), [])

    def test_other_io_error_is_not_retried_and_keeps_previous_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'group-permissions.json'
            store = group_store.GroupStore(path)
            store.save({'previous': True})
            previous = path.read_bytes()
            error = OSError(errno.ENOSPC, 'synthetic full disk')
            with patch.object(group_store.os, 'replace', side_effect=error) as replace, \
                    patch.object(time, 'sleep') as sleep:
                with self.assertRaises(OSError) as raised:
                    store.save({'uncommitted': True})
            self.assertIs(raised.exception, error)
            replace.assert_called_once()
            sleep.assert_not_called()
            self.assertEqual(path.read_bytes(), previous)
            self.assertEqual(list(Path(folder).glob('.group-state-*')), [])
