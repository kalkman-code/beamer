from collections import deque
import gc
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from core import file_transfer
from core.tests import waiting
from core.file_transfer import FileTransfers

A, B = b'a' * 16, b'b' * 16
OTHER = {A: B, B: A}


class LongRunTransferTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source = self.root / 'a.txt'
        self.source.write_bytes(b'x' * 200_000)
        self.now = 1000.0
        self.wire = deque()
        self.settings = {A: {}, B: dict(files_receive=True, files_destination=str(self.root / 'in'),
                                        clipboard_file_paste=True)}
        self.ends = {}
        for own in (A, B):
            self.start(own)
        self.link_up()

    def start(self, own):
        def send(peer, message):
            self.wire.append((peer, own, message))
            return True
        end = FileTransfers(send, lambda: self.settings[own], clock=lambda: self.now,
                            clipboard_ready=lambda *_: True)
        end._start_worker = lambda: None
        self.addCleanup(end.close)
        self.ends[own] = end

    def link_up(self):
        for own, end in self.ends.items():
            end.peer_up(OTHER[own], [file_transfer.CAPABILITY, file_transfer.V2_CAPABILITY])
        self.drain()

    def step(self, end):
        if end._local:
            action, args = end._local.pop(next(iter(end._local)))
        elif not end._queue.empty():
            action, args = end._queue.get_nowait()
        else:
            return False
        action(*args)
        return True

    def drain(self):
        while True:
            busy = any([self.step(end) for end in self.ends.values()])
            if self.wire:
                target, source, message = self.wire.popleft()
                self.ends[target].receive(source, message)
                busy = True
            if not busy:
                return

    def offered(self, *, clipboard=False):
        ident = self.ends[A].offer(B, [str(self.source)], clipboard=clipboard)

        def arrived():
            self.drain()
            row = self.ends[B]._states.get(ident)
            return row and row['state'] in ('offered', 'complete')

        waiting.until(arrived, 'the offer did not arrive')
        return ident

    def begin(self):
        ident = self.offered()
        self.ends[B].accept(ident)
        self.step(self.ends[B])
        self.assertEqual(self.ends[B]._states[ident]['state'], 'transferring')
        return ident

    def restart(self, own):
        self.ends[own]._preparers.shutdown()
        self.ends[OTHER[own]].peer_down(own)
        self.drain()
        self.start(own)
        self.wire.clear()
        self.link_up()
        for _ in range(3):
            self.now += 11
            for end in self.ends.values():
                end._tick()
            self.drain()

    def test_sending_ends_when_the_receiver_restarted(self):
        for _ in range(5):
            ident = self.begin()
            self.wire.popleft()
            self.ends[A].receive(B, dict(type='file', data=dict(
                kind='ready', id=ident, manifest=self.ends[A]._states[ident]['digest'], offset=0)))
            self.step(self.ends[A])
            self.restart(B)
            self.assertEqual(self.ends[A]._states[ident]['state'], 'cancelled')

    def test_receiving_ends_when_the_sender_restarted(self):
        for _ in range(5):
            ident = self.begin()
            self.restart(A)
            row = self.ends[B]._states[ident]
            self.assertEqual((row['state'], row['stage'], row['fds']), ('cancelled', None, []))

    def test_first_paste_removes_expired_staging_left_by_an_earlier_run(self):
        stage = self.root / 'in' / file_transfer.CLIPBOARD_STAGE_DIR_NAME
        old, recent, own = (stage / name for name in ('Beamer-clip-old', 'Beamer-clip-recent', 'Holiday'))
        for path in (old, recent, own):
            (path / 'Files').mkdir(parents=True)
        stamp = time.time() - 2 * file_transfer.CLIPBOARD_STAGE_TTL_SECONDS
        for path in (old, own):
            os.utime(path, (stamp, stamp))
        ident = self.offered(clipboard=True)
        self.drain()
        self.assertEqual(self.ends[B]._states[ident]['state'], 'complete')
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(own.exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'the download mark is per platform')
    def test_marking_received_files_leaves_no_garbage(self):
        with self.source.open('r+b') as handle:
            file_transfer._mark_download(handle.fileno(), self.source)
            gc.collect()
            gc.disable()
            self.addCleanup(gc.enable)
            for _ in range(20):
                file_transfer._mark_download(handle.fileno(), self.source)
            self.assertLess(gc.collect(), 20)


if __name__ == '__main__':
    unittest.main()
