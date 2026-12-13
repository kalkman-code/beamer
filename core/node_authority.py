"""One authority boundary for authenticated desktop traffic and Node command entry points."""

from . import node_mode, protocol


def peer_text(peer):
    return protocol.id_text(peer) if isinstance(peer, bytes) else peer


def input_allowed(settings, peer):
    role = node_mode.runtime_role(settings)
    if role == 'full':
        return True
    if role != 'node':
        return False
    record = node_mode.load_record(settings)
    if record['paused'] or record['status'] != 'active':
        return False
    return peer_text(peer) == record['parent_id'] or any(
        target['peer'] == peer_text(peer) for target in record['policy']['targets'])


def release_allowed(settings, peer, message, *, outgoing=False):
    if node_mode.runtime_role(settings) != 'node' or not isinstance(message, dict):
        return False
    record = node_mode.load_record(settings)
    peer = peer_text(peer)
    if peer != record['parent_id'] and not any(target['peer'] == peer for target in record['policy']['targets']):
        return False
    data = message.get('data')
    if not isinstance(data, dict):
        return False
    if message.get('type') == protocol.MSG_FOCUS and set(data) == {'route', 'target'}:
        return (type(data['route']) is int and 1 <= data['route'] <= protocol.MAX_SAFE_INTEGER
                and data['target'] == (settings.get('machine_id') if outgoing else peer))
    if message.get('type') == protocol.MSG_SWITCH and set(data) == {'route', 'next'}:
        return (type(data['route']) is int and 1 <= data['route'] <= protocol.MAX_SAFE_INTEGER
                and data['next'] == (peer if outgoing else settings.get('machine_id')))
    return False
def payload_allowed(settings, peer, message, *, outgoing=False):
    role = node_mode.runtime_role(settings)
    kind = message.get('type') if isinstance(message, dict) else None
    if not isinstance(kind, str):
        return False
    if role == 'recovery':
        return False
    if role == 'full':
        if settings.get('node_children'):
            return (kind not in (protocol.MSG_SETTINGS, protocol.MSG_ARRANGEMENT, 'setup_once')
                    and not kind.startswith('group_'))
        return True
    record = node_mode.load_record(settings)
    peer = peer_text(peer)
    parent = peer == record['parent_id']
    if kind in (protocol.MSG_PING, protocol.MSG_ACK, 'bye'):
        return parent
    if kind == 'node_mode':
        return parent
    if release_allowed(settings, peer, message, outgoing=outgoing):
        return True
    if not input_allowed(settings, peer):
        return False
    entry = next((item for item in settings.get('peers', []) if item.get('id') == peer), None)
    if entry is None or entry.get('in_use') is not True:
        return False
    permissions = set(record['policy']['permissions']) - set(settings.get('node_revoked_permissions', []))
    if kind in (protocol.MSG_ACCEPT, protocol.MSG_REFUSE, protocol.MSG_ACCEPTS):
        return 'input' in permissions and (parent if outgoing else any(
            target['peer'] == peer for target in record['policy']['targets']))
    if kind == protocol.MSG_SWITCH:
        return ('input' in permissions and isinstance(message.get('data'), dict)
                and message['data'].get('next') in {settings.get('machine_id')} | {
                    target['peer'] for target in record['policy']['targets']})
    if kind in protocol.INPUT_TYPES or kind == protocol.MSG_FOCUS:
        if 'input' not in permissions:
            return False
        if outgoing:
            return entry.get('send') is True and any(target['peer'] == peer for target in record['policy']['targets'])
        return parent and entry.get('allow_drive') is True
    if not parent:
        return False
    if kind in (protocol.MSG_CLIPBOARD, 'clipboard_v2'):
        return 'clipboard' in permissions
    if kind in (protocol.MSG_FILE, protocol.MSG_FILE_DRAG):
        return 'files' in permissions
    return False
