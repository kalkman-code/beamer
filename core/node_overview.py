"""Presentation of the existing local Node consent transition."""

from dataclasses import dataclass

from core import node_mode, peerlist
from core.i18n import tr


@dataclass(frozen=True)
class SwitchState:
    caption: str
    status: str = ''
    checked: bool = False
    enabled: bool = False
    offer: dict | None = None
    manage: bool = False


def snapshot(session, settings, preferred_peer=None):
    role = node_mode.runtime_role(settings)
    if session is None or role == 'recovery':
        return SwitchState(tr('Node mode'), tr('Unavailable'))
    peers = peerlist.desktops(settings.get('peers', []))
    hide = settings.get('hide_addresses', False)
    if role == 'node':
        parent = node_mode.load_record(settings)['parent_id']
        name = peerlist.label_for(peers, peer_id=parent, hide=hide) or tr('Paired computer')
        return SwitchState(tr('Node mode'), tr('Settings follow {name}.').format(name=name),
                           checked=True, enabled=True)

    paired_ids = {peer['id'] for peer in peers if peer.get('id')}
    offers = [offer for offer in session.overview_offers() if offer['peer_id'] in paired_ids]
    offer = next((offer for offer in offers if offer['peer_id'] == preferred_peer), offers[0] if offers else None)
    if offer:
        name = peerlist.label_for(peers, peer_id=offer['peer_id'], hide=hide) or tr('Paired computer')
        return SwitchState(tr('Let {name} control this computer').format(name=name),
                           tr('Accept the paired computer’s input and clipboard policy.'),
                           enabled=True, offer=offer, manage=bool(peers))
    status = tr('Waiting for an offer from a paired computer.') if peers else tr('No computer paired')
    return SwitchState(tr('Node mode'), status, manage=bool(peers))


def change(session, state, enabled):
    if not state.enabled or enabled == state.checked:
        return False
    if enabled:
        offer = state.offer
        expected = {key: offer[key] for key in ('generation', 'revision', 'digest')}
        session.accept_offer(offer['peer_id'], local_consent=True, expected=expected)
    else:
        session.leave(choice='keep')
    return True
