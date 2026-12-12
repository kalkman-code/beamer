"""Possession-proved owner recovery over Beamer's existing discovery socket."""

import base64
import copy
import hmac
import ipaddress
import json
import secrets

from core import group_crypto as crypto, pairing, protocol

TYPE = 'group_recover_v1'


def wire(message):
    data = json.dumps({'beamy': pairing.BEACON_VERSION, **message}, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    if len(data) > pairing.MAX_DATAGRAM_BYTES:
        raise ValueError('Recovery datagram is too large')
    return data


class OwnerRecovery:
    def __init__(self, service):
        self.service = service
        def cancel_unconfirmed(s):
            for tx in s['bootstraps'].values():
                if not tx.get('committed') and not tx.get('stored'):
                    tx['cancelled'] = True
                    tx.pop('secret', None)
        service._commit(cancel_unconfirmed)

    def _packet(self, phase, body):
        message = {'type': TYPE, 'phase': phase, 'b': body,
                   's': crypto.sign(self.service.seed, 'recover-' + phase, body)}
        wire(message)
        return message

    def _rights(self, gid, descriptor):
        held = self.service.recovery_permissions().get(descriptor['id'], {})
        if not isinstance(held, dict) or held.get('group') != gid or held.get('key') != descriptor['key']:
            return 0
        return (1 if held.get('send') is True else 0) | (2 if held.get('allow_drive') is True else 0)

    def _fresh(self, hello):
        if (type(hello.get('i')) is not int or type(hello.get('e')) is not int
                or not hello['i'] <= self.service.clock() <= hello['e']
                or hello['e'] - hello['i'] != 60):
            raise ValueError('Recovery expired')

    def _group(self, gid):
        group = self.service._group(gid)
        if self.service._denied(gid, self.service.identity['key']):
            raise ValueError('Removed identities cannot recover')
        return group

    def _check_identity(self, peer_id, key):
        service = self.service
        if peer_id == service.id:
            raise ValueError('Recovery identity conflicts with this installation')
        service._check_identity(peer_id, key)

    def approve_owner(self, gid, approval=None):
        service = self.service
        group = self._group(gid)
        if (group['owner'] != service.id
                or not service._authority(gid, service.id, service.identity['key'], 'introduce')):
            raise ValueError('Only the retained owner can recover missing owner links')
        for peer, descriptor in list(group['members'].items()):
            if (peer == service.id or service._peer(peer) is not None or peer in service.state['forgotten']
                    or service._denied(gid, descriptor['key']) or descriptor['platform'] not in ('macos', 'windows', 'linux')):
                continue
            active = [tx for tx in service.state['bootstraps'].values()
                      if tx.get('outgoing') and tx['hello']['g'] == gid and tx['previous']['key'] == descriptor['key']
                      and tx['hello']['e'] >= service.clock() and not tx.get('cancelled')]
            if active:
                continue
            self._bound()
            secret, share, nonce = crypto.new_ephemeral()
            rid = secrets.token_hex(16)
            body = {'r': rid, 'g': gid, 'o': service.id, 't': peer, 'p': service.identity['port'],
                    'q': service.identity['name'], 'x': share, 'n': nonce,
                    'i': int(service.clock()), 'e': int(service.clock()) + 60,
                    'a': self._rights(gid, descriptor), 'v': service._inventory(peer).get(gid, '')}
            packet = self._packet('hello', body)
            service._commit(lambda s: s['bootstraps'].__setitem__(rid, {'outgoing': True,
                'hello': body, 'previous': descriptor, 'secret': base64.b64encode(secret).decode('ascii'),
                'packet': packet, 'route': [], 'approval': approval}))

    def _bound(self):
        service = self.service
        expired = [rid for rid, tx in service.state['bootstraps'].items()
                   if tx['hello']['e'] < service.clock() and (not tx.get('committed') or tx.get('stored'))]
        if expired:
            service._commit(lambda s: [s['bootstraps'].pop(rid) for rid in expired])
        if len(service.state['bootstraps']) >= 64:
            raise ValueError('Too many recovery exchanges')

    def resume(self):
        for rid, tx in list(self.service.state['bootstraps'].items()):
            if tx.get('committed') and not tx.get('stored') and 'secret' in tx:
                transcript = {'hello': tx['hello'], 'answer': tx['answer']}
                share = tx['answer']['x'] if tx['outgoing'] else tx['hello']['x']
                token, _, _ = crypto.derive(base64.b64decode(tx['secret'], validate=True), share, transcript)
                self._store(rid, token)

    def messages(self):
        with self.service.lock:
            return [(copy.deepcopy(tx['packet']), tuple(tx['route']) if tx['route'] else None)
                    for tx in self.service.state['bootstraps'].values()
                    if tx['hello']['e'] >= self.service.clock() and not tx.get('cancelled')
                    and tx['previous']['id'] not in self.service.state['forgotten']
                    and not self.service._denied(tx['hello']['g'], tx['previous']['key'])
                    and not self.service._denied(tx['hello']['g'], self.service.identity['key'])
                    and not (tx.get('outgoing') and tx.get('stored'))]

    def receive(self, message, address):
        service = self.service
        with service.lock:
            try:
                packet = {key: value for key, value in message.items() if key != 'beamy'}
                if set(packet) != {'type', 'phase', 'b', 's'} or packet['type'] != TYPE:
                    return False
                wire(packet)
                source = ipaddress.ip_address(address[0])
                if source.is_multicast or source.is_unspecified or not source.is_private or not 1 <= address[1] <= 65535:
                    return False
                phase, body = packet['phase'], packet['b']
                if not isinstance(body, dict):
                    return False
                if phase == 'hello':
                    self._hello(packet, address)
                elif phase == 'challenge':
                    self._challenge(packet, address)
                elif phase == 'confirm':
                    self._confirm(packet, address)
                elif phase == 'stored':
                    self._stored(packet)
                else:
                    return False
                return True
            except (ValueError, KeyError, TypeError, OverflowError):
                return False

    def _hello(self, packet, address):
        service, b = self.service, packet['b']
        if (set(b) != {'r', 'g', 'o', 't', 'p', 'q', 'x', 'n', 'i', 'e', 'a', 'v'}
                or not self._ids(b['r'], b['g']) or protocol.read_id(b['o']) is None
                or type(b['p']) is not int or not 1 <= b['p'] <= 65535
                or type(b['a']) is not int or not 0 <= b['a'] <= 3
                or not isinstance(b['q'], str) or not 0 < len(b['q']) <= 64):
            raise ValueError('Invalid recovery hello')
        self._fresh(b)
        crypto._read_b64(b['x'], 32)
        crypto._read_b64(b['n'], 32)
        group = self._group(b['g'])
        owner = group['members'].get(group['owner'], {})
        recipient = group['members'].get(b['t'], {})
        if (recipient.get('key') != service.identity['key'] or owner.get('id') in service.state['forgotten']
                or service._denied(b['g'], owner.get('key'))
                or not service._authority(b['g'], group['owner'], owner.get('key'), 'introduce')
                or not crypto.verify(owner.get('key'), 'recover-hello', b, packet['s'])):
            raise ValueError('Recovery owner is not pinned')
        self._check_identity(b['o'], owner['key'])
        existing = service.state['bootstraps'].get(b['r'])
        if existing:
            if existing['hello'] != b or existing.get('outgoing') or existing.get('cancelled'):
                raise ValueError('Recovery changed')
            return
        self._bound()
        secret, share, nonce = crypto.new_ephemeral()
        answer = {'r': b['r'], 'o': b['o'], 't': service.id, 'p': service.identity['port'],
                  'q': service.identity['name'], 'x': share, 'n': nonce, 'h': crypto.digest(b),
                  'a': self._rights(b['g'], owner), 'v': service._inventory(group['owner']).get(b['g'], '')}
        challenge = self._packet('challenge', answer)
        previous = dict(owner)
        entry = service._peer(previous['id'])
        service._commit(lambda s: s['bootstraps'].__setitem__(b['r'], {'outgoing': False,
            'hello': b, 'answer': answer, 'previous': previous,
            'secret': base64.b64encode(secret).decode('ascii'), 'packet': challenge, 'route': list(address),
            'old_token': crypto.digest(entry['token']) if entry else ''}))

    def _challenge(self, packet, address):
        service, b = self.service, packet['b']
        if set(b) != {'r', 'o', 't', 'p', 'q', 'x', 'n', 'h', 'a', 'v'}:
            raise ValueError('Invalid recovery challenge')
        tx = service.state['bootstraps'][b['r']]
        hello, peer = tx['hello'], tx['previous']
        self._fresh(hello)
        self._group(hello['g'])
        if (not tx.get('outgoing') or tx.get('stored') or tx.get('cancelled') or b['o'] != service.id
                or b['h'] != crypto.digest(hello) or protocol.read_id(b['t']) is None
                or type(b['p']) is not int or not 1 <= b['p'] <= 65535
                or type(b['a']) is not int or not 0 <= b['a'] <= 3
                or not isinstance(b['q'], str) or not 0 < len(b['q']) <= 64
                or peer['id'] in service.state['forgotten'] or service._denied(hello['g'], peer['key'])
                or not crypto.verify(peer['key'], 'recover-challenge', b, packet['s'])):
            raise ValueError('Recovery recipient did not prove its pinned key')
        self._check_identity(b['t'], peer['key'])
        crypto._read_b64(b['n'], 32)
        if tx.get('answer') is not None and tx['answer'] != b:
            raise ValueError('Recovery recipient changed')
        transcript = {'hello': hello, 'answer': b}
        _, key, _ = crypto.derive(base64.b64decode(tx['secret'], validate=True), b['x'], transcript)
        confirmation = self._packet('confirm', {'r': b['r'], 'h': crypto.digest(transcript),
                                               'tag': crypto.confirm(key, 'recover-owner', transcript)})
        service._commit(lambda s: s['bootstraps'][b['r']].update(answer=b, packet=confirmation, route=list(address)))

    def _confirm(self, packet, address):
        service, b = self.service, packet['b']
        if set(b) != {'r', 'h', 'tag'}:
            raise ValueError('Invalid recovery confirmation')
        tx = service.state['bootstraps'][b['r']]
        hello, peer = tx['hello'], tx['previous']
        self._fresh(hello)
        self._group(hello['g'])
        transcript = {'hello': hello, 'answer': tx['answer']}
        if (tx.get('outgoing') or tx.get('cancelled') or b['h'] != crypto.digest(transcript)
                or peer['id'] in service.state['forgotten'] or service._denied(hello['g'], peer['key'])
                or not crypto.verify(peer['key'], 'recover-confirm', b, packet['s'])):
            raise ValueError('Invalid recovery owner confirmation')
        if tx.get('stored'):
            return
        token, key, reply_key = crypto.derive(base64.b64decode(tx['secret'], validate=True), hello['x'], transcript)
        if not hmac.compare_digest(b['tag'], crypto.confirm(key, 'recover-owner', transcript)):
            raise ValueError('Recovery owner did not confirm the new secret')
        receipt = self._packet('stored', {'r': b['r'], 'h': crypto.digest(transcript),
                                         'tag': crypto.confirm(reply_key, 'recover-recipient', transcript)})
        service._commit(lambda s: s['bootstraps'][b['r']].update(committed=True, packet=receipt, route=list(address)))
        self._store(b['r'], token)

    def _stored(self, packet):
        service, b = self.service, packet['b']
        if set(b) != {'r', 'h', 'tag'}:
            raise ValueError('Invalid recovery receipt')
        tx = service.state['bootstraps'][b['r']]
        if tx.get('stored'):
            if tx.get('receipt') != packet:
                raise ValueError('Changed stored recovery receipt')
            return
        hello, peer = tx['hello'], tx['previous']
        self._fresh(hello)
        self._group(hello['g'])
        transcript = {'hello': hello, 'answer': tx['answer']}
        if (not tx.get('outgoing') or tx.get('cancelled') or b['h'] != crypto.digest(transcript)
                or peer['id'] in service.state['forgotten'] or service._denied(hello['g'], peer['key'])
                or not crypto.verify(peer['key'], 'recover-stored', b, packet['s'])):
            raise ValueError('Invalid recovery recipient receipt')
        token, _, key = crypto.derive(base64.b64decode(tx['secret'], validate=True), tx['answer']['x'], transcript)
        if not hmac.compare_digest(b['tag'], crypto.confirm(key, 'recover-recipient', transcript)):
            raise ValueError('Recovery recipient did not confirm the new secret')
        service._commit(lambda s: s['bootstraps'][b['r']].update(committed=True, receipt=packet))
        self._store(b['r'], token)

    def _store(self, rid, token):
        service, tx = self.service, self.service.state['bootstraps'][rid]
        hello, answer, previous = tx['hello'], tx['answer'], tx['previous']
        group = self._group(hello['g'])
        if service._denied(hello['g'], previous['key']) or previous['id'] in service.state['forgotten']:
            raise ValueError('Recovery consent was withdrawn')
        outgoing = tx['outgoing']
        remote = answer if outgoing else hello
        peer_id = remote['t'] if outgoing else remote['o']
        if peer_id in service.state['forgotten'] or tx.get('cancelled'):
            raise ValueError('Recovery consent was withdrawn')
        self._check_identity(peer_id, previous['key'])
        descriptor = dict(previous, id=peer_id, name=remote['q'], port=remote['p'])
        existing = service._peer(peer_id)
        if existing and existing['token'] != token and existing['id'] != previous['id']:
            raise ValueError('A new pairing already exists')
        send = bool((hello['a'] & 1) and (answer['a'] & 2))
        drive = bool((hello['a'] & 2) and (answer['a'] & 1))
        def record(s):
            g = s['groups'][hello['g']]
            former = g['members'].pop(previous['id'], None)
            if former is not None and previous['id'] != peer_id:
                g.setdefault('former_members', {})[previous['id']] = former
            g['members'][peer_id] = descriptor
            g['members'].pop(hello['t'] if not outgoing else service.id, None)
            g['members'][service.id] = service.identity
            if not outgoing:
                authority = g['authorities'][g['owner']]
                g['owner'] = peer_id
                g['authorities'][peer_id] = copy.deepcopy(authority)
            s['pins'][peer_id] = descriptor
        service._commit(record)
        entry = pairing.peer_entry(protocol.read_id(peer_id), descriptor['name'], descriptor['platform'], descriptor['port'],
                                   token, tx['route'][0], int(service.clock()))
        entry.update(send=send if outgoing else drive, allow_drive=drive if outgoing else send,
                     group_id=hello['g'], group_key=descriptor['key'], group_generation=1,
                     group_sponsor=service.id if outgoing else peer_id,
                     clipboard_send=False, clipboard_receive=False, files_send=False, files_receive=False)
        entry['group_recovery_consent'] = {'previous': previous['id'], 'old_token': tx.get('old_token', '')}
        service._install(entry)
        service._ready.discard(peer_id)
        def finish(s):
            s['bootstraps'][rid]['stored'] = True
            s['bootstraps'][rid].pop('secret', None)
        service._commit(finish)

    @staticmethod
    def _ids(*values):
        return all(isinstance(value, str) and len(value) == 32
                   and all(character in '0123456789abcdef' for character in value) for value in values)
