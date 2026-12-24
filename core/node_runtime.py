"""Local Node maintenance and authenticated lifecycle dispatch, without input capture."""

import copy
from pathlib import Path
import threading
import time

from . import display_identity, node_mode, node_storage, peerlist
from .i18n import N_, tr

PERMISSION_NAMES = (N_("input"), N_("clipboard"))


CAPABILITY = node_mode.CAPABILITY
MESSAGE = 'node_mode'


class NodeSession:
    def __init__(self, path, *, platform, permissions=lambda: (), displays=lambda: (),
                 supported=(), release=lambda: None, read=None, change=None, lock=None,
                 peers=lambda: (), changed=lambda: None):
        self.path = Path(path)
        self.platform = platform
        self._permissions = permissions
        self._displays = displays
        self.supported = tuple(supported)
        self._release = release
        self.lock = lock if lock is not None else threading.RLock()
        self._reader, self._writer = read, change
        self._peers, self._changed = peers, changed
        self._routes, self._states, self._offers = {}, {}, {}
        self._connected_peers = frozenset()
        self._copy_kept = False

    def _read(self):
        return self._reader() if self._reader is not None else node_storage.read_document(self.path)

    def _change(self, transform):
        with self.lock:
            result = (self._writer(transform) if self._writer is not None
                      else node_storage.transaction(self.path, transform))
        runtime = getattr(self, 'input_runtime', None)
        if runtime is not None:
            runtime.refresh()
        self._changed()
        return result

    @staticmethod
    def _message(action, data):
        return dict(type=MESSAGE, action=action, data=copy.deepcopy(data))

    def _send(self, peer, action, data):
        with self.lock:
            routes = list(self._routes.get(peer, {}).values())
        for send in routes:
            if send(self._message(action, data)):
                return True
        return False

    def connected(self, peer, caps, send, *, route, metadata=None):
        from .node_authority import peer_text
        peer = peer_text(peer)
        if CAPABILITY not in caps or node_mode._paired(self._read(), peer) is None:
            return
        with self.lock:
            self._routes.setdefault(peer, {})[route] = send
            self._connected_peers = frozenset(self._routes)
        saved = self._read()
        record = node_mode.load_record(saved)
        self._send(peer, 'state', dict(role=record['role'], children=sorted(saved.get('node_children', {})),
                                      displays=list(self._displays())))
        self.synchronise(peer)

    def disconnected(self, peer, *, route):
        from .node_authority import peer_text
        peer = peer_text(peer)
        with self.lock:
            routes = self._routes.get(peer, {})
            routes.pop(route, None)
            if routes:
                return
            self._routes.pop(peer, None)
            self._connected_peers = frozenset(self._routes)
            self._states.pop(peer, None)
            self._offers.pop(peer, None)
        if node_mode.runtime_role(self._read()) == 'node':
            self._release()

    def link_ready(self, peer):
        return peer in self._connected_peers

    def synchronise(self, peer):
        saved = self._read()
        record = node_mode.load_record(saved)
        if record['role'] == 'node' and record['parent_id'] == peer:
            self._send(peer, 'ack', node_mode.acknowledgement(saved))
        elif peer in saved.get('node_children', {}):
            child = saved['node_children'][peer]
            self._send(peer, 'offer' if child['status'] == 'pending' else 'policy',
                       node_mode.desired_envelope(saved, peer))

    def editor_view(self):
        with self.lock:
            return self._editor_view()

    def overview_offers(self):
        with self.lock:
            return [dict(peer_id=peer, generation=offer['generation'],
                         revision=offer['revision'], digest=offer['digest'])
                    for peer, offer in self._offers.items()
                    if self._routes.get(peer) and self._states.get(peer, {}).get('role') == 'full']

    def _editor_view(self):
        saved = self._read()
        record = node_mode.load_record(saved)
        supplied = {item.get('id'): item for item in self._peers() if isinstance(item, dict)}
        entries = saved.get('peers', [])
        hide = saved.get('hide_addresses', False)
        peers = []
        for entry in entries:
            ident = entry.get('id')
            if node_mode._paired(saved, ident) is None:
                continue
            facts = supplied.get(ident, {})
            state = self._states.get(ident, {})
            name = (peerlist.label_for(entries, peer_id=ident, hide=True) or tr('Paired computer')
                    if hide else entry.get('name') or ident)
            peers.append(dict(id=ident, name=name,
                online=bool(self._routes.get(ident)), caps=[CAPABILITY] if self._routes.get(ident) else [],
                role=state.get('role', 'unknown'), children=list(state.get('children', [])),
                displays=copy.deepcopy(state.get('displays', facts.get('displays', [])))))
        names = {peer['id']: peer['name'] for peer in peers}
        def peer_name(ident):
            return names.get(ident, tr('Paired computer') if hide else ident)

        children = [dict(id=ident, name=peer_name(ident),
                         status=child['status'], revision=child['revision'], generation=child['generation'], digest=child['digest'],
                         desired_revision=saved.get('node_proposals', {}).get(ident, child)['revision'],
                         policy=copy.deepcopy(saved.get('node_proposals', {}).get(ident, child)['policy']))
                    for ident, child in saved.get('node_children', {}).items()]
        local_policy = (copy.deepcopy(record['policy']) if record['role'] == 'node' else
                        node_mode.policy_from_settings(saved, self.platform,
                            permissions=self._permissions(), displays=self._displays()))
        neutral = tr('This computer')
        name, _ = display_identity.present(saved.get('name') or neutral, '', hide=hide, neutral=neutral)
        return dict(role=record['role'], machine_id=saved.get('machine_id'), name=name,
            peers=peers, children=children,
            offers=[dict(peer_id=peer, name=peer_name(peer),
                         generation=value['generation'], revision=value['revision'], digest=value['digest'],
                         policy=copy.deepcopy(value['policy']))
                    for peer, value in self._offers.items()], local_policy=local_policy,
            permissions=list(self._permissions()), displays=list(self._displays()))

    def _online_full(self, peer):
        state = self._states.get(peer, {})
        if not self._routes.get(peer) or state.get('role') != 'full' or state.get('children'):
            raise node_mode.PolicyRejected(N_('Choose a connected Full computer without managed children'))

    def request_parent(self, peer, policy, *, local_consent):
        self._online_full(peer)
        saved = self._read()
        generation = max(saved.get('node_child_revocations', {}).get(peer, 0) + 1,
                         time.time_ns() // 1_000_000)
        self._change(lambda value: node_mode.begin_parent(value, peer, generation, policy,
                     local_consent=local_consent, supported=self.supported))
        self.synchronise(peer)

    def accept_offer(self, peer, *, local_consent, expected=None):
        if local_consent is not True:
            raise node_mode.PolicyRejected(N_('Enrolment requires explicit local consent'))
        def enrol(value):
            offer = self._offers.get(peer)
            state = self._states.get(peer, {})
            if not self._routes.get(peer) or offer is None or state.get('role') != 'full':
                raise node_mode.PolicyRejected(N_('The authenticated parent offer is no longer connected'))
            if expected is not None and expected != {key: offer[key] for key in ('generation', 'revision', 'digest')}:
                raise node_mode.PolicyRejected(N_('The parent offer changed. Review it before accepting'))
            return node_mode.begin_enrolment(value, peer, offer['generation'], offer['policy'],
                local_consent=local_consent, supported=self.supported,
                permissions=self._permissions(), displays=self._displays(),
                parent_children=[child for child in state.get('children', []) if child != value.get('machine_id')])
        self._release()
        self._change(enrol)
        with self.lock:
            self._offers.pop(peer, None)
        self.synchronise(peer)

    def propose(self, peer, policy, *, local_consent):
        saved = self._read()
        revision = node_mode.desired_envelope(saved, peer)['revision'] + 1
        self._change(lambda value: node_mode.propose_policy(value, peer, policy, revision,
                     local_consent=local_consent, supported=self.supported))
        self.synchronise(peer)

    def release_child(self, peer):
        saved = self._read()
        child = saved.get('node_children', {}).get(peer)
        self._change(lambda value: node_mode.release_child(value, peer))
        if child is not None:
            self._send(peer, 'detached', {key: child[key] for key in node_mode._ACK_FIELDS})

    def _supported_document(self, settings):
        record = node_mode.load_record(settings)
        if record['role'] != 'node':
            raise node_mode.PolicyRejected(N_('There is no Node policy to activate'))
        node_mode.normalise_policy(record['policy'], self.supported)
        return settings

    def _parent_acknowledgement(self, settings, peer, data):
        node_mode.normalise_policy(node_mode.desired_envelope(settings, peer)['policy'], self.supported)
        return node_mode.acknowledge_parent(settings, peer, data)

    def view(self):
        with self.lock:
            try:
                settings = self._read()
                record = node_mode.load_record(settings)
                role = record['role']
            except (OSError, ValueError, TypeError):
                settings, record, role = {}, {}, 'recovery'
                damaged = self._copy_kept
            else:
                damaged = False
            permissions = tuple(self._permissions())
            displays = tuple(self._displays())
            paused = record.get('paused', True)
            if role == 'recovery':
                status = (tr('Your settings could not be read. Beamer kept a copy. Start again, then pair your computers again.')
                          if damaged else tr('Node settings need local recovery. Remote control is stopped.'))
            elif role == 'full':
                status = tr('Node mode has ended. Full Beamer is available on the next local start.')
            else:
                connected = bool(self._routes.get(record.get('parent_id')))
                status = (tr('Paused locally · using revision {revision}') if paused else
                          tr('Parent connected · using revision {revision}') if connected else
                          tr('Parent offline · using revision {revision}')).format(revision=record.get('revision', 0))
                readiness = node_mode.runtime_status(settings, supported=self.supported,
                                                     permissions=permissions, displays=displays, connected=connected)
                if not paused and readiness['reason']:
                    status = tr(readiness['reason'])
            parent_id = record.get('parent_id', '')
            parent_name = peerlist.label_for(settings.get('peers', []), peer_id=parent_id,
                                             hide=settings.get('hide_addresses', False)) if parent_id else ''
            return dict(role=role, parent_id=parent_id, parent_name=parent_name,
                        generation=record.get('generation', 0), revision=record.get('revision', 0),
                        paused=paused, status=status, permissions=permissions, displays=displays,
                        restore_available=node_mode._valid_snapshot(record.get('snapshot')))

    def keep_unreadable(self):
        try:
            self._read()
        except (OSError, ValueError, TypeError):
            if node_storage.recovery_pending(self.path):
                return
            try:
                node_storage.keep_copy(self.path)
            except OSError:
                return
            self._copy_kept = True

    def pause(self):
        self._release()
        return self._change(lambda value: node_mode.set_paused(value, True))

    def resume(self):
        return self._change(lambda value: node_mode.set_paused(
            self._supported_document(value), False, permissions=self._permissions(), displays=self._displays()))

    def emergency_release(self):
        self._release()
        return self._change(node_mode.emergency_release)

    def leave(self, choice='keep'):
        self._release()
        if choice == 'defaults':
            return self._recover_defaults()
        return self._change(lambda value: node_mode.leave(value, choice=choice))

    def _recover_defaults(self):
        with self.lock:
            return node_storage.recover_document(self.path)

    def local_permissions(self):
        return tuple(self._permissions())

    def local_displays(self):
        return tuple(self._displays())

    def receive(self, authenticated_peer, message, *, own_caps, peer_caps):
        """Only call from an authenticated link; envelope identities are never credentials."""
        if CAPABILITY not in own_caps or CAPABILITY not in peer_caps:
            raise node_mode.PolicyRejected(N_('Both computers must support Node mode'))
        if (not isinstance(message, dict) or set(message) != {'type', 'action', 'data'}
                or message['type'] != MESSAGE or not isinstance(message['data'], dict)):
            raise node_mode.PolicyRejected('The Node message is incomplete')
        data = copy.deepcopy(message['data'])
        from .node_authority import peer_text
        authenticated_peer = peer_text(authenticated_peer)
        if node_mode._paired(self._read(), authenticated_peer) is None:
            raise node_mode.PolicyRejected('Node messages require an existing local pairing')
        action = message['action']
        if action == 'state':
            if (not {'role', 'children'} <= set(data) <= {'role', 'children', 'displays'} or data['role'] not in ('full', 'node', 'recovery')
                    or not isinstance(data['children'], list) or len(data['children']) > 32
                    or any(not node_mode._machine_id(child) for child in data['children'])):
                raise node_mode.PolicyRejected('The authenticated role announcement is invalid')
            node_mode._names(data.get('displays', []))
            with self.lock:
                self._states[authenticated_peer] = data
            record = node_mode.load_record(self._read())
            if (record['role'] == 'node' and record['parent_id'] == authenticated_peer
                    and record['status'] == 'active' and self._read().get('machine_id') not in data['children']):
                self.pause()
            self.synchronise(authenticated_peer)
            return None
        if action == 'offer':
            saved = self._read()
            if (node_mode.runtime_role(saved) != 'full' or set(data) != node_mode._ACK_FIELDS | {'policy'}
                    or data['parent_id'] != authenticated_peer or data['node_id'] != saved.get('machine_id')
                    or not node_mode._counter(data['generation']) or data['revision'] != 1
                    or type(data['revision']) is not int):
                raise node_mode.PolicyRejected('The parent offer does not belong to this computer')
            proposed = node_mode.normalise_policy(data['policy'], self.supported)
            if data['digest'] != node_mode.policy_digest(proposed):
                raise node_mode.PolicyRejected('The offered complete policy differs')
            with self.lock:
                self._offers[authenticated_peer] = data
            return None
        if action == 'detached':
            record = node_mode.load_record(self._read())
            if (record['role'] != 'node' or authenticated_peer != record['parent_id']
                    or set(data) != node_mode._ACK_FIELDS
                    or any(type(data[key]) is not type(record[key]) or data[key] != record[key]
                           for key in ('parent_id', 'node_id', 'generation'))):
                raise node_mode.PolicyRejected('The detached membership belongs to another generation')
            self.pause()
            return None
        if action == 'policy':
            current = node_mode.load_record(self._read())
            if current['role'] == 'node' and set(data) == node_mode._ACK_FIELDS | {'policy'}:
                duplicate = {key: data[key] for key in node_mode._ACK_FIELDS}
                if duplicate == node_mode.acknowledgement(self._read()):
                    node_mode._ack_matches(current, authenticated_peer, current['parent_id'], duplicate)
                    if node_mode.normalise_policy(data['policy'], self.supported) != current['policy']:
                        raise node_mode.PolicyRejected('The repeated revision contains another policy')
                    return self._message('ack', duplicate)
            self._release()
            changed = self._change(lambda settings: node_mode.apply_policy(
                settings, authenticated_peer, data, self.supported,
                permissions=self._permissions(), displays=self._displays(), platform=self.platform))
        elif action == 'ack':
            if node_mode.runtime_role(self._read()) == 'full':
                self._change(lambda settings: self._parent_acknowledgement(settings, authenticated_peer, data))
                return self._message('ack', data)
            record = node_mode.load_record(self._read())
            if record.get('status') == 'active':
                node_mode._ack_matches(record, authenticated_peer, record['parent_id'], data)
                return None
            changed = self._change(lambda settings: node_mode.acknowledge(
                self._supported_document(settings), authenticated_peer, data,
                permissions=self._permissions(), displays=self._displays(), platform=self.platform))
        else:
            raise node_mode.PolicyRejected('Remote commands cannot enrol, resume or leave this computer')
        return dict(type=MESSAGE, action='ack', data=node_mode.acknowledgement(changed))

    def close(self):
        self._release()
        runtime = getattr(self, 'input_runtime', None)
        if runtime is not None:
            runtime.close()


def dispatch(path, *, platform, run, hidden=False):
    """Return before Full shell/controller construction for Node and every unreadable role."""
    if node_storage.startup_role(path) == 'full':
        return False
    _open(NodeSession(path, platform=platform, supported=(CAPABILITY,)), run, hidden)
    return True


def recover(path, *, platform, run, read, hidden=False):
    _open(NodeSession(path, platform=platform, supported=(CAPABILITY,), read=read), run, hidden)


def _open(session, run, hidden):
    try:
        session.keep_unreadable()
        run(session, hidden=hidden)
    finally:
        session.close()
