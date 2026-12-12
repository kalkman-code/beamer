"""Current phone trust controls desktop mobile features."""

from core import feature_flags, protocol


DOWNLOAD_URL = "https://beamerapp.co.uk/pocket"


def paired(settings):
    if not feature_flags.PHONE_FEATURES or not isinstance(settings, dict):
        return False
    peers = settings.get("peers")
    if not isinstance(peers, (list, tuple)):
        return False
    return any(
        isinstance(peer, dict)
        and type(peer.get("port")) is int and peer["port"] == 0
        and peer.get("platform") in ("ios", "android")
        and protocol.read_id(peer.get("id")) is not None
        and peer.get("id") != settings.get("machine_id")
        and protocol.linkable(peer)
        for peer in peers
    )
