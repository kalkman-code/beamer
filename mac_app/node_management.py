"""Attach management to the same locked store and authenticated links as Full Beamer."""

import ApplicationServices
import Quartz

import desktop_mac
import macos_compat
from core import node_runtime


def permissions():
    return ('input', 'clipboard') if (macos_compat.post_event_access(Quartz, ApplicationServices)
                                      and macos_compat.input_monitoring(Quartz)) else ('clipboard',)


def attach(controller, store):
    def changed():
        if (node_runtime.node_mode.runtime_role(store.current()) != 'full'
                and not getattr(controller, '_node_mode_stopped', False)):
            controller._node_mode_stopped = True
            controller.book.node_local_start_required = True
            controller.stop()

    def peers():
        return [dict(id=peer, displays=list(getattr(link, 'displays', {}) or {}))
                for peer, link in list(controller._peers_up.items())]

    session = node_runtime.NodeSession(store.path, platform='mac',
        supported=(node_runtime.CAPABILITY,), permissions=permissions,
        displays=lambda: tuple(desktop_mac.display_map()), read=store.current,
        change=store.node_transaction, lock=store.lock, peers=peers,
        release=controller._return_local, changed=changed)
    controller.node_session = session
    controller.book.node_session = session
    original = controller._identity_fn

    def identity():
        value = dict(original())
        value['caps'] = list(value['caps']) + [node_runtime.CAPABILITY]
        return value

    controller._identity_fn = identity
    return session
