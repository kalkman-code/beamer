import json
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from core import audio_linux, audio_windows
from core.audio_mutes import MAX_SAVED, SpeakerMutes, speaker_mute_store
from core.portable_store import PortableStoreError


class Speakers:

    def __init__(self, *names):
        self.present = list(names)
        self.default = names[0]
        self.levels = dict.fromkeys(names, .42)
        self.muted = set()
        self.writes = []

    def set(self, name, muted):
        self.writes.append((name, muted))
        (self.muted.add if muted else self.muted.discard)(name)

    def undo(self, name, level):
        if name not in self.present:
            return False
        if name in self.muted and abs(self.levels[name] - level) < .005:
            self.set(name, False)
        return True


class FakeHold:
    def __init__(self, speakers, mark=None):
        self.mark = mark
        self.speakers, self.device = speakers, speakers.default
        self.lines, self.ready = [], threading.Condition()
        self.stdin = SimpleNamespace(close=self.finish)
        self.stdout = SimpleNamespace(readline=self.readline, close=lambda: None)
        self.finished = False
        if self.device in speakers.muted:
            self.say(muted=False)
            self.finished = True
        else:
            speakers.set(self.device, True)
            self.say(muted=True, id=self.device, level=speakers.levels[self.device])

    def say(self, **value):
        with self.ready:
            self.lines.append(json.dumps(value).encode() + b'\n')
            self.ready.notify_all()

    def readline(self, _limit):
        with self.ready:
            self.ready.wait_for(lambda: self.lines or self.finished, 5)
            return self.lines.pop(0) if self.lines else b''

    def person_takes_over(self):
        self.finished = True
        self.say(undone=True)

    def finish(self):
        if not self.finished:
            self.finished = True
            undone = self.speakers.undo(self.device, self.speakers.levels[self.device])
            if undone and self.mark:
                Path(self.mark).unlink()
            self.say(undone=undone)

    def wait(self, timeout=None):
        return 0


class Store(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Path(folder.name) / 'settings.beamer'

    def store(self):
        return speaker_mute_store(self.settings)

    def saved(self):
        return self.store().load().get('devices', {})


class SpeakerMuteRecordTests(Store):
    def test_unreadable_record_is_ignored(self):
        path = self.store().path
        path.write_text('not json', encoding='utf-8')
        with self.assertLogs('core.audio_mutes', 'WARNING'):
            mutes = SpeakerMutes(self.store())
        undo = mock.Mock()
        self.assertIsNone(mutes.devices_changed({'usb'}, undo))
        undo.assert_not_called()

    def test_invalid_entries_are_dropped(self):
        self.store().save({'devices': {'usb': .5, 'bad': 'loud', 'line\nbreak': .5, 'nan': float('nan')}})
        undo = mock.Mock(return_value=True)
        SpeakerMutes(self.store()).undo(undo)
        undo.assert_called_once_with('usb', .5)

    def test_failed_undo_backs_off_until_the_device_returns(self):
        now = [0.]
        self.store().save({'devices': {'usb': .5}})
        mutes = SpeakerMutes(self.store(), clock=lambda: now[0])
        undo = mock.Mock(return_value=False)
        mutes.devices_changed({'usb'}, undo).join()
        self.assertIsNone(mutes.devices_changed({'usb'}, undo))
        now[0] = 5.
        mutes.devices_changed({'usb'}, undo).join()
        now[0] = 10.
        self.assertIsNone(mutes.devices_changed({'usb'}, undo))
        mutes.devices_changed(set(), undo)
        mutes.devices_changed({'usb'}, undo).join()
        self.assertEqual(undo.call_count, 3)
        self.assertEqual(self.saved(), {'usb': .5})

    def test_held_mute_is_never_undone_by_a_device_change(self):
        mutes = SpeakerMutes(self.store())
        mutes.hold('usb', .5)
        undo = mock.Mock()
        self.assertIsNone(mutes.devices_changed({'usb'}, undo))
        mutes.undo(undo, now=True)
        undo.assert_not_called()

    def test_oldest_record_makes_room(self):
        mutes = SpeakerMutes(self.store())
        for number in range(MAX_SAVED + 1):
            mutes.hold(f'device {number}', .5)
            mutes.release(f'device {number}', False)
        self.assertEqual(len(self.saved()), MAX_SAVED)
        self.assertNotIn('device 0', self.saved())

    def test_a_locked_vault_does_not_stop_the_mute_or_its_undo(self):
        vault = mock.Mock()
        vault.read_group_state.side_effect = vault.write_group_state.side_effect = PortableStoreError('locked')
        with self.assertLogs('core.audio_mutes', 'WARNING'):
            mutes = SpeakerMutes(speaker_mute_store(self.settings, vault))
            mutes.hold('usb', .5)
            mutes.release('usb', True)

    def test_portable_record_stays_in_the_vault(self):
        vault = mock.Mock()
        vault.read_group_state.return_value = {}
        store = speaker_mute_store(self.settings, vault)
        SpeakerMutes(store).hold('usb', .5)
        vault.write_group_state.assert_called_with('speaker-mutes', {'devices': {'usb': .5}})
        self.assertFalse(store.path.exists())


class GuardCases:
    def test_mutes_and_undoes_one_output(self):
        guard = self.guard()
        self.assertTrue(guard.acquire())
        self.assertTrue(guard.acquire())
        self.assertEqual(self.saved(), {'usb': .42})
        self.assertTrue(guard.restore())
        self.assertFalse(guard.restore())
        self.assertEqual(self.speakers.writes, [('usb', True), ('usb', False)])
        self.assertEqual(self.saved(), {})

    def test_output_the_person_muted_is_left_alone(self):
        self.speakers.muted.add('usb')
        guard = self.guard()
        self.assertFalse(guard.acquire())
        self.assertFalse(guard.restore())
        self.assertEqual(self.speakers.writes, [])
        self.assertEqual(self.saved(), {})

    def test_lost_output_is_undone_at_the_next_start_and_no_other_is_touched(self):
        self.assertTrue(self.lose_while_muted())
        self.speakers.muted.add('speakers')
        self.speakers.present.append('usb')
        mutes = SpeakerMutes(self.store())
        self.changed(mutes)
        self.assertEqual(self.speakers.muted, {'speakers'})
        self.assertEqual(self.speakers.writes, [('usb', True), ('usb', False)])
        self.assertEqual(self.saved(), {})

    def test_lost_output_is_undone_when_it_returns(self):
        self.lose_while_muted()
        self.changed(self.mutes)
        self.assertEqual(self.speakers.muted, {'usb'})
        self.speakers.present.append('usb')
        self.changed(self.mutes)
        self.assertEqual(self.speakers.muted, set())

    def test_lost_output_the_person_has_changed_since_is_left_alone(self):
        self.lose_while_muted()
        self.speakers.present.append('usb')
        self.speakers.levels['usb'] = .6
        self.changed(self.mutes)
        self.assertEqual(self.speakers.muted, {'usb'})
        self.assertEqual(self.saved(), {})

    def test_returned_output_can_be_muted_again(self):
        self.lose_while_muted()
        self.speakers.present.append('usb')
        self.speakers.default = 'usb'
        guard = self.guard()
        self.assertTrue(guard.acquire())
        self.assertTrue(guard.restore())
        self.assertEqual(self.speakers.muted, set())

    def lose_while_muted(self):
        guard = self.guard()
        self.assertTrue(guard.acquire())
        self.speakers.present.remove('usb')
        self.speakers.default = 'speakers'
        self.assertFalse(guard.restore())
        self.assertEqual(self.saved(), {'usb': .42})
        return self.speakers.muted == {'usb'}

    def changed(self, mutes):
        thread = mutes.devices_changed(self.speakers.present, self.guard(mutes).undo)
        if thread is not None:
            thread.join()


class WindowsSpeakerMuteTests(GuardCases, Store):
    def setUp(self):
        super().setUp()
        self.speakers = Speakers('usb', 'speakers')
        self.mutes = SpeakerMutes(self.store())
        self.holds = []

    def guard(self, mutes=None):
        def popen(command, **options):
            self.assertEqual(command, ['helper.exe', 'mute-hold'])
            self.holds.append(FakeHold(self.speakers, options['env'].get('BEAMER_MUTE_MARK')))
            return self.holds[-1]

        def runner(command, **_options):
            self.assertEqual(command[:2], ['helper.exe', 'mute-undo'])
            undone = self.speakers.undo(command[2], float(command[3]))
            return SimpleNamespace(returncode=0, stdout=json.dumps({'undone': undone}))

        return audio_windows._WindowsLocalSpeakerMute('helper.exe', mutes=mutes or self.mutes,
                                                      popen=popen, runner=runner)

    def crash(self):
        self.assertTrue(self.guard().acquire())
        self.assertEqual(len(self.marks()), 1)
        with mock.patch.object(self.mutes, 'release'):
            self.holds[-1].finish()

    def marks(self):
        return list(self.settings.parent.glob('*.mark'))

    def test_a_mute_the_person_makes_after_the_helper_undid_ours_is_left_alone(self):
        self.crash()
        self.assertEqual(self.speakers.muted, set())
        self.assertEqual(self.saved(), {'usb': .42})
        self.speakers.muted.add('usb')
        self.changed(SpeakerMutes(self.store()))
        self.assertEqual(self.speakers.muted, {'usb'})
        self.assertEqual(self.saved(), {})

    def test_a_mute_the_helper_could_not_undo_is_undone_at_the_next_start(self):
        self.lose_while_muted()
        self.assertEqual(len(self.marks()), 1)
        self.speakers.present.append('usb')
        self.changed(SpeakerMutes(self.store()))
        self.assertEqual(self.speakers.muted, set())
        self.assertEqual(self.marks(), [])

    def test_marks_never_pile_up(self):
        guard = self.guard()
        guard.acquire()
        guard.restore()
        self.assertEqual(self.marks(), [])
        self.speakers.muted.add('usb')
        self.assertFalse(self.guard().acquire())
        self.assertEqual(self.marks(), [])
        stray = self.settings.with_name(self.store().path.name + '.' + 'a' * 32 + '.mark')
        stray.touch()
        SpeakerMutes(self.store())
        self.assertEqual(self.marks(), [])

    def test_a_folder_that_cannot_hold_a_mark_still_mutes_and_undoes(self):
        with mock.patch.object(Path, 'touch', side_effect=PermissionError):
            guard = self.guard()
            self.assertTrue(guard.acquire())
            self.assertTrue(guard.restore())
        self.assertEqual(self.speakers.muted, set())

    def test_record_is_dropped_as_soon_as_the_person_takes_over(self):
        guard = self.guard()
        self.assertTrue(guard.acquire())
        self.holds[0].person_takes_over()
        self.assertTrue(guard._hold.ended.wait(5))
        self.assertEqual(self.saved(), {})
        guard.restore()
        self.assertEqual(self.speakers.writes, [('usb', True)])

    def test_silent_helper_is_let_go_and_does_not_block(self):
        class Silent(FakeHold):
            def say(self, **value):
                pass

            def finish(self):
                with self.ready:
                    self.finished = True
                    self.ready.notify_all()

        hold = Silent(self.speakers)
        guard = audio_windows._WindowsLocalSpeakerMute('helper.exe', popen=lambda *_args, **_options: hold)
        with mock.patch.object(audio_windows, 'MUTE_SECONDS', .05):
            self.assertFalse(guard.acquire())
        self.assertTrue(hold.finished)
        self.assertFalse(guard.restore())

    def test_missing_or_failing_helper_mutes_nothing(self):
        guard = audio_windows._WindowsLocalSpeakerMute('helper.exe', popen=mock.Mock(side_effect=OSError))
        self.assertFalse(guard.acquire())
        self.assertFalse(guard.restore())
        for result in (OSError(), subprocess.TimeoutExpired('helper.exe', 1), SimpleNamespace(returncode=2, stdout=''),
                       SimpleNamespace(returncode=0, stdout='[]')):
            guard = audio_windows._WindowsLocalSpeakerMute('helper.exe', runner=mock.Mock(side_effect=[result]))
            self.assertFalse(guard.undo('usb', .5))

    def test_adapter_undoes_a_saved_mute_when_its_output_is_listed(self):
        self.mutes.hold('usb', .42)
        self.mutes.release('usb', False)
        adapter = audio_windows.WindowsAudioAdapter(helper='helper.exe', mutes=self.mutes)
        adapter._available = lambda: True
        adapter._output_monitor = mock.Mock(failed=False)
        adapter._output_monitor.snapshot.return_value = [dict(id='usb', name='Headphones', available=True)]
        called = threading.Event()
        with mock.patch.object(audio_windows._WindowsLocalSpeakerMute, 'undo',
                               side_effect=lambda device, level: called.set() or True) as undo:
            adapter.enumerate_outputs()
            self.assertTrue(called.wait(5))
            self.mutes.undo(undo)
        undo.assert_called_once_with('usb', .42)


class LinuxSpeakerMuteTests(GuardCases, Store):
    tool = 'wpctl'

    def setUp(self):
        super().setUp()
        self.speakers = Speakers('usb', 'speakers')
        self.mutes = SpeakerMutes(self.store())
        self.serials = {}
        self.issued = 40

    def document(self):
        rows = [dict(id=9, type='PipeWire:Interface:Metadata', props={'metadata.name': 'default'},
                     metadata=[dict(subject=0, key='default.audio.sink', value={'name': self.speakers.default})])]
        for name in list(self.serials):
            if name not in self.speakers.present:
                del self.serials[name]
        for name in self.speakers.present:
            if name not in self.serials:
                self.issued += 1
                self.serials[name] = self.issued
            rows.append(dict(id=self.serials[name], type='PipeWire:Interface:Node', info=dict(props={
                'media.class': 'Audio/Sink', 'node.name': name, 'object.serial': self.serials[name]})))
        return rows

    def runner(self, command, **_options):
        target = command[2]
        name = (next((name for name, serial in self.serials.items() if str(serial) == target), None)
                if self.tool == 'wpctl' else target)
        if name not in self.speakers.present:
            return SimpleNamespace(returncode=1, stdout='')
        muted, level = name in self.speakers.muted, self.speakers.levels[name]
        if command[1] == 'get-volume':
            return SimpleNamespace(returncode=0, stdout=f'Volume: {level:.2f}' + (' [MUTED]' if muted else ''))
        if command[1] == 'get-sink-mute':
            return SimpleNamespace(returncode=0, stdout='Mute: ' + ('yes' if muted else 'no'))
        if command[1] == 'get-sink-volume':
            return SimpleNamespace(returncode=0, stdout=f'Volume: front-left: 27525 / {level:.0%} / -22 dB')
        self.assertIn(command[1], ('set-mute', 'set-sink-mute'))
        self.speakers.set(name, command[3] == '1')
        return SimpleNamespace(returncode=0, stdout='')

    def guard(self, mutes=None):
        return audio_linux._LinuxLocalSpeakerMute(self.document, mutes=mutes or self.mutes, runner=self.runner,
                                                  which=lambda name: name == self.tool)

    def test_volume_changed_during_the_mute_does_not_keep_it_muted(self):
        guard = self.guard()
        guard.acquire()
        self.speakers.levels['usb'] = .6
        self.assertTrue(guard.restore())
        self.assertEqual(self.speakers.muted, set())

    def test_output_that_left_and_returned_during_the_mute_is_undone(self):
        guard = self.guard()
        guard.acquire()
        self.speakers.present.remove('usb')
        self.document()
        self.speakers.present.append('usb')
        self.assertTrue(guard.restore())
        self.assertEqual(self.speakers.muted, set())

    def test_lost_graph_mutes_nothing_and_keeps_the_record(self):
        guard = self.guard()
        guard.acquire()
        with mock.patch.object(guard, '_document', side_effect=OSError):
            self.assertFalse(guard.restore())
            self.assertFalse(guard.acquire())
        self.assertEqual(self.saved(), {'usb': .42})

    def test_adapter_undoes_a_saved_mute_when_its_output_is_listed(self):
        self.mutes.hold('usb', .42)
        self.mutes.release('usb', False)
        adapter = audio_linux.PipeWireAdapter(graph_provider=self.document, mutes=self.mutes)
        called = threading.Event()
        with mock.patch.object(audio_linux, 'flatpak_pipewire_available', return_value=True), \
                mock.patch.object(audio_linux._LinuxLocalSpeakerMute, 'undo',
                                  side_effect=lambda device, level: called.set() or True) as undo:
            adapter.snapshot()
            self.assertTrue(called.wait(5))
            self.mutes.undo(undo)
        undo.assert_called_once_with('usb', .42)


class LinuxPulseSpeakerMuteTests(LinuxSpeakerMuteTests):
    tool = 'pactl'


if __name__ == '__main__':
    unittest.main()
