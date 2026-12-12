"""Synthetic sources and transport faults around the production phone offer route."""

import base64
import hashlib
from pathlib import Path
import threading
import time
import uuid

from core.file_transfer import FileTransfers
from core.phone_zone import Controller


class FileHarness:
    def __init__(self, root, send, peers, read_id):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._send = send
        self._peers = peers
        self._read_id = read_id
        self._lock = threading.RLock()
        self._records = {}
        self.transfers = FileTransfers(self.send, lambda: {'files_max_mib': 1024})

    def link(self, peer, caps):
        if caps is None:
            self.transfers.peer_down(peer)
        else:
            self.transfers.peer_up(peer, caps)

    def send(self, peer, message):
        data = message['data']
        with self._lock:
            record = self._records.get(data['id'])
            if record and data['kind'] == 'chunk':
                if record['pause_at'] is not None and data['offset'] >= record['pause_at']:
                    return False
            sent = self._send(peer, message)
            if sent and record and data['kind'] == 'chunk':
                record['sent_end'] = max(record['sent_end'], data['offset'] + len(base64.b64decode(data['bytes'])))
            return sent

    def receive(self, peer, message):
        data = message['data']
        with self._lock:
            record = self._records.get(data['id'])
            if record:
                if data['kind'] == 'ready':
                    record['ready_offsets'].append(data['offset'])
                if data['kind'] == 'complete' and record['drop_complete'] and not record['dropped_complete']:
                    record['dropped_complete'] += 1
                    return
        self.transfers.receive(peer, message)

    def offer(self, body):
        case = body['case']
        if case not in {'small', 'large', 'batch', 'disabled', 'decline', 'cancel', 'resume', 'lost_complete'}:
            raise ValueError('Unknown file case')
        sizes = [1073741824] if case == 'large' else ([0, 3, 1048613] if case == 'batch' else [1048613])
        prefix = 'e2e2-' + uuid.uuid4().hex[:12]
        files = []
        paths = []
        block = bytes(range(256)) * 4096
        for index, size in enumerate(sizes):
            name = f'{prefix}-{index}.bin'
            path = self.root / name
            digest = hashlib.sha256()
            with path.open('xb') as stream:
                remaining = size
                while remaining:
                    chunk = block[:min(len(block), remaining)]
                    stream.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            paths.append(str(path))
            files.append(dict(name=name, size=size, sha256=digest.hexdigest()))
        pause_at = body.get('pause_at', 262144 if case in {'cancel', 'resume'} else None)
        if pause_at is not None and (type(pause_at) is not int or pause_at <= 0):
            raise ValueError('Invalid pause offset')
        def offer(peer, selected):
            with self._lock:
                ident = self.transfers.offer(self._read_id(peer), selected, regular_files_only=True)
                self._records[ident] = dict(case=case, files=files, pause_at=pause_at,
                                           drop_complete=body.get('drop_complete', case == 'lost_complete') is True,
                                           dropped_complete=0, sent_end=0, ready_offsets=[], started=time.monotonic())
                return ident
        zone = Controller(offer, self._peers)
        entered = zone.enter(paths)
        if entered['state'] != 'candidate':
            raise ValueError(entered['text'])
        result = zone.drop(paths)
        if result['state'] == 'choose' and body.get('phone_id'):
            result = zone.choose(body['phone_id'])
        if result['state'] != 'sent':
            raise ValueError(result['text'])
        return dict(id=result['transfer_id'], files=files, total=sum(sizes))

    def release(self, ident):
        with self._lock:
            self._records[ident]['pause_at'] = None
        self.transfers.resume(ident)

    def snapshot(self):
        rows = self.transfers.snapshot()
        with self._lock:
            for row in rows:
                record = self._records.get(row['id'])
                if record:
                    row.update({key: record[key] for key in ('case', 'files', 'sent_end', 'ready_offsets', 'dropped_complete')})
                    row['elapsed_seconds'] = time.monotonic() - record['started']
        return rows

    def close(self):
        self.transfers.close()
