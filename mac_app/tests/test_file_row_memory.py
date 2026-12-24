"""Native transfer history churn must keep controls and observer allocations bounded."""

import gc
import os
import re
import subprocess
from types import SimpleNamespace
from unittest import mock

import objc

from mac_app.tests.test_crossing_page_machines import Page, BEE, token


class FileRowMemory(Page):
    def setUp(self):
        super().setUp()
        audio = SimpleNamespace(available=False, offered=False, configure=lambda *args: None,
                                snapshot=lambda *, discover=True: {}, close=lambda: None)
        with mock.patch('core.audio_service.AudioService', return_value=audio):
            self.build([(BEE, token(100), 'Synthetic peer')])
        self.window._select_page('transfers')
        self.controller.file_transfers.close()
        self.items = []
        self.service = SimpleNamespace(snapshot=lambda: list(self.items), accept=mock.Mock(),
                                       cancel=mock.Mock(), resume=mock.Mock(), close=mock.Mock())
        self.controller.file_transfers = self.service

    def replace(self, batch, count=8, state='complete', direction='send'):
        self.items[:] = [dict(id=f'{batch}-{index}', peer=bytes(16).hex(), direction=direction,
            state=state, name='synthetic.bin', total=4096, done=4096, speed=0, path='', error='')
            for index in range(count)]
        with objc.autorelease_pool():
            self.window._refresh_files()
            self.window.window.contentView().layoutSubtreeIfNeeded()

    @staticmethod
    def observers():
        gc.collect()
        result = subprocess.run(['/usr/bin/heap', '-s', str(os.getpid())],
                                capture_output=True, text=True, check=True)
        match = re.search(r'^\s*(\d+)\s+\d+\s+[\d.]+\s+NSKeyValueDependencyContext\s',
                          result.stdout, re.MULTILINE)
        if match is None:
            raise AssertionError('Native heap scan did not report observer contexts')
        return int(match[1])

    def test_transfer_churn_does_not_leave_native_observer_contexts(self):
        self.replace('warm')
        before = self.observers()
        for batch in range(30):
            self.replace(batch)
        growth = self.observers() - before
        self.assertLessEqual(growth, 16, f'transfer history retained {growth} native observer contexts')
        self.assertFalse(self.window.window.isVisible())

    def test_reused_controls_dispatch_only_the_current_transfer(self):
        self.replace('first', count=1, state='offered', direction='receive')
        self.replace('second', count=1, state='paused', direction='receive')
        row = self.window.files_rows.arrangedSubviews()[0]
        actions = row.arrangedSubviews()[-1]
        buttons = [view for view in actions.arrangedSubviews() if not view.isHidden()]
        self.assertEqual([str(button.identifier()) for button in buttons],
                         ['second-0:resume', 'second-0:cancel'])
        self.assertTrue(buttons[0].sendAction_to_(buttons[0].action(), buttons[0].target()))
        self.service.resume.assert_called_once_with('second-0')
        self.service.accept.assert_not_called()
        self.items.clear()
        self.window._refresh_files()
        self.assertEqual(self.window._files_row_views, {})
        self.replace('third', count=1)
        self.assertEqual(set(self.window._files_row_views), {'third-0'})
        self.assertFalse(self.window.window.isVisible())
