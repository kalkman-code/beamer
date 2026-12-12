"""The Full desktop editor shares the receiver's locked, durable authority store."""

import sys

import app_config
import platform_parts
from core import node_runtime


def permissions():
    if platform_parts.WAYLAND:
        return ('clipboard',)
    if sys.platform == 'win32':
        import secure_desktop_win
        return ('input', 'clipboard') if secure_desktop_win.normal_desktop_available() else ('clipboard',)
    return ('input', 'clipboard') if platform_parts.desktop.display_map() else ('clipboard',)


def attach(app):
    def changed():
        if (app_config.node_mode.runtime_role(app_config.load_settings(app.config_path)) != 'full'
                and not getattr(app, '_node_mode_stopped', False)):
            app._node_mode_stopped = True
            app.book.node_local_start_required = True
            hooks = getattr(app, 'hooks', None)
            if hooks is not None:
                hooks.stop()
            sender = getattr(app, 'sender', None)
            if sender is not None:
                sender.stop()
            server = getattr(app, 'server', None)
            if server is not None:
                server.peers_changed()

    session = node_runtime.NodeSession(app.config_path, platform='pc',
        supported=(node_runtime.CAPABILITY,), permissions=permissions,
        displays=lambda: tuple(platform_parts.desktop.display_map()),
        read=lambda: app_config.load_settings(app.config_path),
        change=lambda transform: app_config.node_transaction(app.config_path, transform),
        lock=app_config.SETTINGS_LOCK, changed=changed,
        release=lambda: getattr(app, 'sender', None) and app.sender.set_redirecting(False))
    app.node_session = session
    app.book.node_session = session
    return session
