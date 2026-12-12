"""Shared desktop names and authenticated connection states for the full-app tray."""

from collections import Counter
import time

from core import peerlist, protocol
from core.i18n import tr
from core.link import CONNECT_SECONDS, RECONNECT_SECONDS


def desktop_labels(settings):
    names = {}
    peers = peerlist.desktops(settings.get('peers', ()))
    hide = settings.get('hide_addresses', False)
    for peer in peers:
        ident = peer.get('id')
        if (ident == settings.get('machine_id') or protocol.read_id(ident) is None
                or peer.get('platform') in ('ios', 'android') or ident in names):
            continue
        names[ident] = peerlist.label_for(peers if hide else [peer], peer_id=ident, hide=hide)

    # Two paired entries can be renamed to the same label. Keep the order and avoid exposing
    # addresses (even when the paired PC's configured address has changed).
    counts = Counter(name.casefold() for name in names.values())
    used = set(counts)
    for ident, name in names.items():
        if counts[name.casefold()] == 1:
            continue
        number = 1
        while True:
            label = tr('{name} ({number})').format(name=name, number=number)
            if label.casefold() not in used:
                break
            number += 1
        used.add(label.casefold())
        names[ident] = label
    return names


def online_ids(online):
    return {protocol.id_text(ident) if isinstance(ident, bytes) else ident for ident in online}


class DesktopPresence:
    # Allow the existing reconnect loop to make another attempt before reporting a loss.
    grace = RECONNECT_SECONDS + CONNECT_SECONDS

    def __init__(self):
        self._paired = frozenset()
        self._online = False
        self._disconnected_at = 0.0

    def refresh(self, desktops, online, *, now=None):
        paired = frozenset(desktops)
        connected = paired & online_ids(online)
        now = time.monotonic() if now is None else now
        if not connected and (self._online or paired != self._paired):
            self._disconnected_at = now
        self._online = bool(connected)
        self._paired = paired
        if not paired:
            return tr('No computers paired')
        if not connected and now - self._disconnected_at < self.grace:
            return tr('Connecting…')
        if len(paired) == 1:
            name = next(iter(desktops.values()))
            return (tr('{name} connected') if connected else tr('{name} is offline')).format(name=name)
        if not connected:
            return tr('No computers connected')
        return tr('{online} of {paired} computers connected').format(online=len(connected), paired=len(paired))
