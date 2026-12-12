"""The privilege boundary accepts bounded local paths and current generations only."""
import unittest

from core.drop_helper_protocol import decode, encode, paths_message, state_message


class ProtocolTests(unittest.TestCase):
    def test_paths_preserve_unicode_and_shell_metacharacters_as_data(self):
        paths = [r'C:\Users\Example\notes & $(no).txt', 'C:\\資料\\a.txt']
        self.assertEqual(paths, paths_message(decode(encode(
            dict(kind='paths', generation=7, paths=paths))), 7))

    def test_stale_or_unbounded_or_nonlocal_paths_fail_closed(self):
        for paths in [[r'\\server\share\a'], [r'\\?\C:\a'], ['relative.txt'],
                      [r'C:\a:stream'], ['C:\\a\x00b'], [r'C:\a\..\b'],
                      ['C:\\' + 'x' * 33000], [r'C:\a'] * 4097]:
            with self.subTest(paths=str(paths)[:80]), self.assertRaises(ValueError):
                paths_message(dict(kind='paths', generation=1, paths=paths), 1)
        self.assertEqual([], paths_message(dict(kind='paths', generation=1, paths=[r'C:\a']), 2))

    def test_invalid_frames_and_commands_are_refused(self):
        for raw in [b'{}', b'[]', b'NaN', b'{"kind":"exec","command":"x"}', b'x' * 65537]:
            with self.subTest(raw=raw[:40]), self.assertRaises(ValueError):
                state_message(decode(raw))
        with self.assertRaises(ValueError):
            state_message(dict(kind='state', generation=0, rects=[[0, 0, -1, 8]], probe=None))

    def test_geometry_is_bounded_and_state_round_trips(self):
        state = dict(kind='state', generation=3, rects=[[0, 0, 2, 1080]], probe=[400, 400, 16, 16])
        self.assertEqual(state, state_message(decode(encode(state))))
        for generation in [True, -1, 2**63]:
            with self.assertRaises(ValueError):
                state_message(dict(state, generation=generation))
