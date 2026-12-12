import unittest
from core import phone_layout as layout


class PhoneLayoutSharedContractTest(unittest.TestCase):
    def test_drawer_icons_preserve_sixteen_canonical_symbol_ids(self):
        expected = (
            'app', 'browser', 'copy', 'paste', 'cut', 'undo', 'redo', 'keyboard',
            'text', 'folder', 'media', 'window', 'arrow', 'star', 'code', 'terminal',
        )
        self.assertEqual(layout.DRAWER_ICONS, expected)
        self.assertEqual(layout.ICONS, expected)
        self.assertEqual(len(layout.DRAWER_ICONS), 16)

    def test_validate_chord_accepts_canonical_modifiers_and_keys(self):
        self.assertEqual(
            layout.validate_chord({'modifiers': ['primary', 'shift'], 'key': 'k'}),
            {'modifiers': ['primary', 'shift'], 'key': 'k'},
        )
        self.assertEqual(
            layout._chord({'modifiers': ['cmd', 'ctrl', 'alt', 'shift'], 'key': 'f12'}, 'chord'),
            {'modifiers': ['cmd', 'ctrl', 'alt', 'shift'], 'key': 'f12'},
        )
        self.assertEqual(
            layout.validate_chord({'modifiers': [], 'key': 'escape'}),
            {'modifiers': [], 'key': 'escape'},
        )

    def test_validate_chord_rejects_invalid_modifiers_and_keys(self):
        invalid_cases = (
            {'modifiers': ['cmd', 'cmd'], 'key': 'k'},
            {'modifiers': ['meta'], 'key': 'k'},
            {'modifiers': ['cmd'], 'key': 'Key'},
            {'modifiers': ['cmd'], 'key': ' '},
            {'modifiers': ['cmd'], 'key': '\x00'},
            {'modifiers': 'cmd', 'key': 'k'},
            {'modifiers': ['cmd'], 'key': 'a' * 33},
        )
        for case in invalid_cases:
            with self.subTest(case=case):
                with self.assertRaises(layout.LayoutValidationError):
                    layout.validate_chord(case)

    def test_uuid_and_machine_id_validation(self):
        valid_uuid = '11111111-2222-4333-8444-555555555555'
        self.assertEqual(layout.validate_uuid(valid_uuid), valid_uuid)
        self.assertTrue(layout.valid_machine_id('AQEBAQEBAQEBAQEBAQEBAQ'))
        self.assertFalse(layout.valid_machine_id('AAAAAAAAAAAAAAAAAAAAAA'))
        self.assertFalse(layout.valid_machine_id('NOT-A-MACHINE-ID'))
        with self.assertRaises(layout.LayoutValidationError):
            layout.validate_uuid('NOT-A-UUID')

    def test_handle_legacy_message_never_raises_and_answers_requests_cleanly(self):
        request_id = '11111111-2222-4333-8444-555555555555'
        for kind in layout.LEGACY_REQUEST_TYPES:
            reply = layout.handle_legacy_message('peer-1', {'type': kind, 'request_id': request_id})
            self.assertEqual(
                reply,
                {
                    'type': 'phone_layout_result',
                    'request_id': request_id,
                    'status': 'unsupported',
                    'reason': 'Desktop phone layout editing is not supported.',
                },
            )
            self.assertIsNone(layout.handle_legacy_message('peer-1', {'type': kind}))
        for kind in layout.LEGACY_RESPONSE_TYPES:
            self.assertIsNone(
                layout.handle_legacy_message('peer-1', {'type': kind, 'request_id': request_id})
            )
        self.assertIsNone(layout.handle_legacy_message('peer-1', None))
        self.assertIsNone(layout.handle_legacy_message('peer-1', {'type': 'unknown'}))


if __name__ == '__main__':
    unittest.main()
