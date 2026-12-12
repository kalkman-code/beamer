"""Safe, one-line attribution at the desktop settings commit boundaries."""

from contextlib import contextmanager
from contextvars import ContextVar
import sys


_WRITER = ContextVar("input_mode_writer", default=None)
_CALLERS = frozenset(("defaults", "migration", "ui", "settings_sync_from_peer", "profile_switch", "settings"))
_SYNC = frozenset(("apply_same", "_on_settings", "_apply_followed_design", "_receive_desk", "_receive_layout"))
_PROFILES = frozenset(("_profile_event", "_switch_tray_profile"))
_APPS = frozenset(("kvm_bridge_app.py", "kvm_bridge_win.py"))


@contextmanager
def writer(caller):
    token = _WRITER.set(caller if caller in _CALLERS else "settings")
    try:
        yield
    finally:
        _WRITER.reset(token)


def _caller():
    explicit = _WRITER.get()
    if explicit is not None:
        return explicit
    frame = sys._getframe(1)
    ui = False
    try:
        while frame is not None:
            name = frame.f_code.co_name
            filename = frame.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
            if filename in _APPS:
                if name in _SYNC:
                    return "settings_sync_from_peer"
                if name in _PROFILES:
                    return "profile_switch"
                ui = True
            elif filename in ("settings_store.py", "app_config.py") and name in ("_reimport", "load_settings"):
                return "migration"
            frame = frame.f_back
    finally:
        del frame
    return "ui" if ui else "settings"


def _values(settings):
    if not isinstance(settings, dict):
        return "uninitialised", "uninitialised"
    mode = "absent"
    if "input_mode" in settings:
        value = settings["input_mode"]
        mode = value if type(value) is str and value in ("both", "keyboard", "mouse") else "invalid"
    legacy = "absent"
    if "mouse_only" in settings:
        value = settings["mouse_only"]
        legacy = value if type(value) is bool else "invalid"
    return mode, legacy


def record(logger, before, after):
    old, new = _values(before), _values(after)
    if old != new:
        # Inspect code names only after a change. Never inspect frame locals or format raw settings.
        logger.info("input-mode changed caller=%s input_mode=%s->%s mouse_only=%s->%s",
                    _caller(), old[0], new[0], old[1], new[1])
