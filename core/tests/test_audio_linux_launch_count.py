import os
import re
import subprocess
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import audio_linux, audio_product
from core.audio_programmes import ProgrammeCapture
from core.audio_service import AudioService
from core.tests.audio_page_fixture import PEER
from core.tests.test_audio_linux import node


class WindowLaunchCountTests(unittest.TestCase):
    def setUp(self):
        self.launches = []
        self.windows = {f'0x{number:x}': (str(9000 + number), f'app{number}') for number in range(1, 21)}
        self.binaries = {pid: name for pid, name in self.windows.values()}
        self.clock = [1000.0]
        document = [node(1, 'music', 11, 'Stream/Output/Audio')]
        document[0]['info']['props']['application.id'] = 'org.example.Music'
        for active in (
                patch.dict(os.environ, {'DISPLAY': ':99'}),
                patch.object(audio_linux.shutil, 'which', return_value='/usr/bin/xprop'),
                patch.object(audio_linux.subprocess, 'run', side_effect=self._xprop),
                patch.object(audio_linux, '_process_binary', side_effect=self._binary),
                patch.object(audio_linux, '_desktop_apps', return_value={}),
                patch.object(audio_linux.time, 'monotonic', side_effect=lambda: self.clock[0])):
            active.start()
            self.addCleanup(active.stop)
        self.adapter = audio_linux.PipeWireAdapter(defer_setup=True)
        self.adapter._document = lambda: document

    def _binary(self, pid):
        if pid not in self.binaries:
            raise FileNotFoundError(pid)
        return self.binaries[pid]

    def _xprop(self, command, **_options):
        self.launches.append(list(command))
        if command[1] == '-root':
            text = '_NET_CLIENT_LIST(WINDOW): window id # ' + ', '.join(self.windows)
        else:
            if command[2] not in self.windows:
                raise subprocess.CalledProcessError(1, command)
            pid, name = self.windows[command[2]]
            text = (f'_NET_WM_PID(CARDINAL) = {pid}\n' if pid else '') + f'WM_CLASS(STRING) = "{name}", "{name}"\n'
        return subprocess.CompletedProcess(command, 0, text, '')

    def names(self):
        return {row['name'] for row in self.adapter.enumerate_sources() if row.get('window')}

    def test_a_minute_of_mixing_starts_no_window_lookups(self):
        mix = ProgrammeCapture(self.adapter, 'linux', PEER, audio_product.set_local_mix(dict(local_route=PEER)))
        self.addCleanup(mix.close)
        with patch.object(self.adapter, 'capture_program', side_effect=OSError) as opened:
            for _ in range(120):
                self.clock[0] += .5
                mix.refresh()
        opened.assert_called_with(('pipewire:11:music',), mute_local=False)
        self.assertEqual(self.launches, [])

    def test_a_minute_of_page_polls_asks_about_each_window_once(self):
        service = SimpleNamespace(adapter=self.adapter, lock=threading.RLock(), stop=threading.Event(),
                                  _sources=[], _sources_at=0.0, _sources_thread=object())
        for _ in range(60):
            self.clock[0] += 1
            AudioService._refresh_sources(service)
            self.assertEqual(len(service._sources), 21)
        listings = [command for command in self.launches if command[1] == '-root']
        self.assertLessEqual(len(listings), 13)
        self.assertEqual(len(self.launches) - len(listings), 20)

    def test_a_window_that_names_no_process_is_not_asked_on_every_poll(self):
        self.windows = {'0x1': ('', 'nameless')}
        for _ in range(60):
            self.clock[0] += 1
            self.assertEqual(self.names(), set())
        self.assertLessEqual(sum(command[1] == '-id' for command in self.launches), 3)

    def test_an_unreachable_display_is_not_asked_on_every_poll(self):
        with patch.object(audio_linux.subprocess, 'run',
                          side_effect=subprocess.TimeoutExpired('xprop', .5)) as run:
            for _ in range(60):
                self.clock[0] += 1
                self.assertEqual(self.names(), set())
        self.assertLessEqual(run.call_count, 13)

    def test_a_reused_window_id_names_its_new_app(self):
        self.windows = {'0x1': ('9001', 'app1')}
        self.assertEqual(self.names(), {'app1'})
        self.windows = {'0x1': ('9100', 'other')}
        self.binaries = {'9100': 'other'}
        self.assertEqual(self.names(), {'other'})

    def test_an_app_opened_as_another_closes_is_listed_within_five_seconds(self):
        for polled_while_closed, lingering in ((True, {}), (True, {'0x1': ('9001', 'app1')}), (False, {})):
            with self.subTest(polled_while_closed=polled_while_closed, lingering=bool(lingering)):
                self.setUp()
                self.windows, self.binaries = {'0x1': ('9001', 'app1')}, {'9001': 'app1'}
                self.assertEqual(self.names(), {'app1'})
                self.windows, self.binaries = lingering, {}
                self.clock[0] += 1
                if polled_while_closed:
                    self.assertEqual(self.names(), set())
                self.windows, self.binaries = {'0x1': ('9100', 'other')}, {'9100': 'other'}
                self.clock[0] += 4
                self.assertEqual(self.names(), {'other'})

    def test_a_window_that_closes_before_it_is_read_does_not_hide_the_next_one(self):
        self.windows, self.binaries = {'0x1': ('9001', 'app1')}, {'9001': 'app1'}
        listing = self.adapter._window_apps.query
        with patch.object(self.adapter._window_apps, 'query', side_effect=lambda *args: (
                listing(*args) if args[0] == '-root' else self._closed(args))):
            self.assertEqual(self.names(), set())
        self.windows, self.binaries = {'0x1': ('9100', 'other')}, {'9100': 'other'}
        self.clock[0] += 5
        self.assertEqual(self.names(), {'other'})

    @staticmethod
    def _closed(args):
        raise subprocess.CalledProcessError(1, ['xprop', *args])

    def test_one_unreadable_window_does_not_hide_the_rest(self):
        self.windows = {'0x1': ('9500', 'protected'), '0x2': ('9002', 'app2')}
        self.assertEqual(self.names(), {'app2'})


if __name__ == '__main__':
    unittest.main()
