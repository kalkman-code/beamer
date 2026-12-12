"""Shared source choices for the native settings and live ownership labels."""

from core import peerlist, protocol
from core.i18n import tr


def choices(peers, selected, local_label=None, *, hide=False):
    result = [("", tr("Automatic")), ("local", local_label or tr("This computer"))]
    for peer in peerlist.desktops(peers):
        ident = peer.get("id")
        if protocol.read_id(ident) is None:
            continue
        title = peerlist.label_for(peers, peer_id=ident, hide=hide) or tr("Unnamed computer")
        if peer.get("in_use", True) is False or peer.get("allow_drive", True) is False or peer.get("dormant"):
            title = tr("{name} — unavailable").format(name=title)
        result.append((ident, title))
    known = {ident for ident, _ in result}
    for ident in selected:
        if ident and ident not in known:
            result.append((ident, tr("Unavailable source")))
            known.add(ident)
    return result


def summary(keyboard, pointer, label):
    keyboard_text = tr("Keyboard from {name}").format(name=label(keyboard)) if keyboard else tr("Keyboard here")
    pointer_text = tr("mouse from {name}").format(name=label(pointer)) if pointer else tr("mouse here")
    return tr("{keyboard}; {mouse}").format(keyboard=keyboard_text, mouse=pointer_text)
