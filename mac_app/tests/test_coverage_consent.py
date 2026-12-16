"""Receiver-local approval presentation with a synthetic native UI boundary."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock, patch

import beam_consent_ui as consent


class ConsentPresentationTests(unittest.TestCase):
    def test_complete_action_is_presented_and_only_cancel_gets_a_keyboard_default(self):
        prompt = consent.Prompt()
        prompt.runtime = NS(physical_serial=Mock(return_value=17))
        panel, text, scroll = MagicMock(), MagicMock(), MagicMock()
        heading, detail_label, timer_label = MagicMock(), MagicMock(), MagicMock()
        buttons = [MagicMock(), MagicMock()]
        panel_class, text_class, scroll_class, button_class = (MagicMock() for _ in range(4))
        field_class = MagicMock()
        field_class.wrappingLabelWithString_.return_value = heading
        field_class.labelWithString_.side_effect = [detail_label, timer_label]
        panel_class.alloc().initWithContentRect_styleMask_backing_defer_.return_value = panel
        text_class.alloc().initWithFrame_.return_value = text
        scroll_class.alloc().initWithFrame_.return_value = scroll
        button_class.alloc().initWithFrame_.side_effect = buttons
        previous = object()
        workspace = NS(frontmostApplication=lambda: previous)
        app = MagicMock()
        appkit = NS(NSWorkspace=NS(sharedWorkspace=lambda: workspace),
            NSPanel=panel_class, NSTextField=field_class, NSTextView=text_class,
            NSScrollView=scroll_class, NSButton=button_class,
            NSApplication=NS(sharedApplication=lambda: app),
            NSWindowStyleMaskTitled=1, NSWindowStyleMaskClosable=2, NSBackingStoreBuffered=2,
            NSFloatingWindowLevel=3, NSBezelStyleRounded=1)
        record = dict(source_id='source-computer', action={'name': 'Open notes', 'steps': []}, bindings={},
                      content_hash='content-hash', revision=4)
        choose = Mock()
        with patch.object(consent, 'AppKit', appkit), \
             patch.object(consent, 'countdown', return_value=MagicMock()) as timer, \
             patch.object(consent, 'review_report', return_value='Complete action review') as review:
            prompt._present(record, choose)
        self.assertEqual(prompt.serial, 17)
        self.assertIs(prompt.panel, panel)
        self.assertIs(prompt.choose, choose)
        review.assert_called_once_with(record['action'], record['bindings'],
                                       content_hash='content-hash', revision=4)
        field_class.wrappingLabelWithString_.assert_called_once_with(
            'Request from source-computer\nRun “Open notes” on this computer once? Review the exact steps and values below.')
        text.setString_.assert_called_once_with('Complete action review')
        timer.assert_called_once()
        buttons[0].setKeyEquivalent_.assert_called_once_with('\x1b')
        buttons[1].setKeyEquivalent_.assert_called_once_with('')
        panel.setInitialFirstResponder_.assert_called_once_with(buttons[0])
        choose.assert_not_called()

    def test_cancel_button_and_window_close_both_deny_the_pending_action(self):
        buttons = consent._Buttons.alloc().init()
        choose = Mock()
        buttons.prompt = NS(choose=choose)
        buttons.cancel_(None)
        buttons.windowWillClose_(None)
        self.assertEqual([call.args for call in choose.call_args_list], [(False,), (False,)])
