"""Explicit Background consent request for a worker thread, never a startup status probe.

The Background portal has no autostart getter. Qt must retain the confirmed response and
present unknown state after restarting, rather than request consent while rendering settings.
https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Background.html
"""

from portal import JeepneyBus, Portal, PortalError, Refused

BACKGROUND = "org.freedesktop.portal.Background"
COMMAND = ["beamer", "--hidden"]


def request_enabled(enabled: bool, *, parent_window: str = "", connect=JeepneyBus) -> bool:
    """Request consent after an explicit click; call from a worker, not Qt's event thread.

    Return only confirmed autostart state. Cancellation, refusal and transport failure raise
    OSError so the caller can restore its switch without claiming the change succeeded.
    """
    bus = None
    try:
        bus = connect()
        desktop = Portal(bus)
        result = desktop.request(BACKGROUND, "RequestBackground", "sa{sv}", lambda token: (
            parent_window, {"handle_token": ("s", token), "autostart": ("b", enabled),
                            "commandline": ("as", list(COMMAND)),
                            "dbus-activatable": ("b", False)}))
        confirmed = result.get("autostart")
        if type(confirmed) is not bool or confirmed != enabled:
            raise OSError("The desktop did not confirm the requested autostart state")
        return confirmed
    except (PortalError, Refused) as error:
        raise OSError(str(error)) from error
    finally:
        if bus is not None:
            bus.close()
