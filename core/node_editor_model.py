"""Shared draft editing for the local Node settings surfaces."""

import copy

from . import effects, media_key_policy, node_mode, settings_sync
from .i18n import N_, tr, trc


LABELS = {
    'resistance_px': N_('Resistance'),
    'block_while_dragging': N_('Hold while dragging'),
    'cursor_centering': N_('Centre pointer on arrival'),
    'shortcut': N_('Switch with a shortcut'),
    'trigger_key': N_('Shortcut key'),
    'shortcut_goes_to': N_('Shortcut destination'),
    'trigger_style': N_('Shortcut action'),
    'double_tap_ms': N_('Double-tap interval (ms)'),
    'media_policy': N_('Media keys'),
    'home_chord': N_('Return-home shortcut'),
    'pause_chord': N_('Pause shortcut'),
    'crossing_designs': N_('Crossing designs'),
    'glow_style': N_('Crossing effect'),
    'glow_colour': N_('Crossing colour'),
    'shortcut_colour': N_('Shortcut colour'),
    'effect_length': N_('Effect length'),
    'effect_size': N_('Effect size'),
    'effect_pace': N_('Effect pace'),
    'effect_size_fraction': N_('Effect size fraction'),
    'frame_rate': N_('Frame rate'),
    'shortcut_arrival': N_('Animate shortcut arrival'),
    'shortcut_arrival_style': N_('Shortcut arrival effect'),
    'surprise_style': N_('Shuffle effect'),
    'surprise_style_pool': N_('Shuffle effect pool'),
    'surprise_styles': N_('Selected shuffle effects'),
    'surprise_colour': N_('Shuffle colour'),
    'surprise_size': N_('Shuffle size'),
    'surprise_length': N_('Shuffle length'),
    'style_favourites': N_('Favourite effects'),
}
CHOICES = {
    'trigger_key': tuple(sorted(node_mode.DEFAULT_TRIGGER_KEYS)),
    'cursor_centering': settings_sync.CURSOR_CENTERING_MODES,
    'shortcut_goes_to': ('last', 'next', 'ticked'), 'trigger_style': settings_sync.TRIGGER_STYLES,
    'media_policy': media_key_policy.POLICIES, 'glow_style': settings_sync.GLOW_STYLES,
    'glow_colour': settings_sync.GLOW_COLOURS, 'effect_length': settings_sync.LENGTHS,
    'effect_size': tuple(value for value, _ in effects.SIZES),
    'frame_rate': tuple(value for value, _, _ in effects.FRAME_RATES),
    'shortcut_arrival_style': effects.SWITCH_STYLES, 'surprise_style_pool': ('all', 'selected'),
}


NAMES = {
    'input': N_('Input'), 'screen_capture': N_('Screen capture'), 'part': N_('Part'),
    'pending': N_('Pending'), 'active': N_('Active'),
    'always': N_('Always'), 'half': N_('Half'), 'quarter': N_('Quarter'), 'follow': N_('Follow'),
    'match': N_('Match'), 'locator': N_('Locator'), 'random': N_('Random'),
    'last': N_('Last'), 'ticked': N_('Ticked'), 'double_tap': N_('Double tap'),
}


def words(value):
    return NAMES.get(value) or str(value).replace('_', ' ').replace('-', ' ').capitalize()


def display_choices(values):
    result = []
    for display in values or ():
        if isinstance(display, dict):
            identity = display.get('id') or display.get('display_id')
            name = display.get('name') or display.get('label') or identity
        else:
            identity, name = display, display
        if isinstance(identity, str) and identity and identity not in [key for key, _ in result]:
            result.append((identity, str(name)))
    return result


class EditorDraft:
    def __init__(self, session):
        self.session = session
        self.peer_id = None
        self.policy = None
        self.view = {}
        self.refresh()

    def refresh(self):
        self.view = self.session.editor_view()
        return self.view

    def select(self, peer_id):
        self.refresh()
        self.peer_id = peer_id
        child = self.child()
        offer = self.offer()
        self.policy = copy.deepcopy((child or offer or {}).get('policy') or self.view.get('local_policy'))
        if self.policy is None:
            raise node_mode.PolicyRejected(N_('The complete settings are not available yet. Reconnect this computer.'))
        self.policy = node_mode.normalise_policy(self.policy)
        if child is None and offer is None:
            self.policy['permissions'] = []
            self.policy['displays'] = []
        return self.policy

    def peer(self):
        return next((peer for peer in self.view.get('peers', ()) if peer.get('id') == self.peer_id), {})

    def child(self):
        return next((child for child in self.view.get('children', ()) if child.get('id') == self.peer_id), None)

    def offer(self):
        return next((offer for offer in self.view.get('offers', ()) if offer.get('peer_id') == self.peer_id), None)

    def selection_identity(self):
        entry = self.offer() or self.child() or {}
        digest = node_mode.policy_digest(entry['policy']) if entry.get('policy') else entry.get('digest')
        return self.peer_id, entry.get('generation'), entry.get('revision'), digest

    def status(self):
        child, offer = self.child(), self.offer()
        if child:
            return tr('Acknowledged revision {revision} · desired revision {desired} · {state}').format(
                revision=child.get('revision', 0), desired=child.get('desired_revision', child.get('revision', 0)),
                state=tr(words(child.get('status', 'pending'))))
        if offer:
            if self.policy and node_mode.policy_digest(self.policy) != node_mode.policy_digest(offer['policy']):
                return N_('The offer changed. Choose this computer again to review its complete settings.')
            return N_('This computer has offered to manage this Beamer. Review every setting before accepting.')
        return N_('Choose a paired computer. Management starts only after that computer accepts locally.')

    def displays(self):
        values = self.view.get('displays', ()) if self.offer() else self.peer().get('displays', ())
        return display_choices(values)

    def required_displays(self):
        choices = self.displays()
        present = {identity for identity, _ in choices}
        return choices + [(identity, tr('Unavailable display')) for identity in self.policy['displays'] if identity not in present]

    def peer_choices(self):
        return [(peer['id'], peer.get('name') or tr('Paired computer'))
                for peer in self.view.get('peers', ())]

    def target_peers(self):
        result = [(identity, name) for identity, name in self.peer_choices() if identity != self.peer_id]
        own = self.view.get('machine_id')
        if own and own != self.peer_id and own not in [identity for identity, _ in result]:
            result.insert(0, (own, self.view.get('name') or tr('This computer')))
        return result

    def route_choices(self):
        peers = dict(self.peer_choices())
        return [(index, tr('{display} · {side} → {peer} · {methods}').format(
            display=target['display'], side=tr(words(target['side'])),
            peer=peers.get(target['peer'], tr('Unavailable computer')),
            methods=trc('list', ', ').join(tr(words(name)) for name in target['methods'])))
            for index, target in enumerate(self.policy['targets'])]

    def set_value(self, key, value):
        if key not in self.policy['values']:
            raise node_mode.PolicyRejected(N_('This setting is not managed by Node mode'))
        if not settings_sync._valid(key, value, node_mode.DEFAULT_TRIGGER_KEYS):
            raise node_mode.PolicyRejected(tr('Choose a valid value for {setting}').format(setting=tr(LABELS.get(key, words(key)))))
        self.policy['values'][key] = copy.deepcopy(value)

    def add_target(self, peer, display, side, methods, parts=(), corner='top_left'):
        target = dict(peer=peer, display=display, side=side, methods=list(methods), parts=list(parts), corner=corner)
        proposed = copy.deepcopy(self.policy)
        proposed['targets'].append(target)
        self.policy = node_mode.normalise_policy(proposed)

    def perform(self, action, *, consent, identity):
        self.refresh()
        if consent is not True or identity != self.selection_identity():
            raise node_mode.PolicyRejected(N_('The selection changed. Review it and give consent again.'))
        if not self.peer_id:
            raise node_mode.PolicyRejected(N_('Choose a paired computer first'))
        policy = node_mode.normalise_policy(self.policy)
        if action == 'manage':
            self.session.request_parent(self.peer_id, policy, local_consent=True)
        elif action == 'accept':
            if self.offer() is None or node_mode.policy_digest(policy) != node_mode.policy_digest(self.offer()['policy']):
                raise node_mode.PolicyRejected(N_('The offer changed. Choose this computer again to review its complete settings.'))
            offer = self.offer()
            expected = dict(generation=offer.get('generation'), revision=offer.get('revision'),
                            digest=node_mode.policy_digest(offer['policy']))
            self.session.accept_offer(self.peer_id, local_consent=True, expected=expected)
        elif action == 'apply':
            self.session.propose(self.peer_id, policy, local_consent=True)
        elif action == 'release':
            self.session.release_child(self.peer_id)
        else:
            raise node_mode.PolicyRejected(N_('This local action is unavailable'))
        self.refresh()
