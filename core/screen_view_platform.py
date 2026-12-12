"""Load only platform screen-view adapters that explicitly pass their native gates."""

import importlib
import inspect


def qualified_source(source):
    available = getattr(source, "available", None)
    required = ("request_approval", "start", "stop", "request_keyframe", "observe_safety")
    try:
        if not callable(available) or available() is not True:
            return None
    except Exception:
        return None
    return source if all(callable(getattr(source, name, None)) for name in required) else None


def qualified_decoder(module):
    available = getattr(module, "available", None)
    factory = getattr(module, "create_decoder", None)
    try:
        if not callable(available) or available() is not True or not callable(factory):
            return None
        parameters = tuple(inspect.signature(factory).parameters.values())
        if (not parameters or parameters[0].name != "profile"
                or parameters[0].kind not in (inspect.Parameter.POSITIONAL_ONLY,
                                              inspect.Parameter.POSITIONAL_OR_KEYWORD)):
            return None
        return factory
    except Exception:
        return None


def _module(name):
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def compose_for(platform):
    if platform == "macos":
        source_module = _module("screen_view_source")
        decoder_module = _module("screen_view_decoder")
    elif platform == "windows":
        source_module = _module("screen_view_source")
        module_available = getattr(source_module, "available", None)
        factory = getattr(source_module, "create_screen_view_source", None)
        try:
            source_module = (factory() if callable(factory) and callable(module_available)
                             and module_available() is True else None)
        except Exception:
            source_module = None
        decoder_module = _module("screen_view_decoder")
    elif platform == "linux":
        source_module = _module("screen_view_source_linux")
        decoder_module = _module("screen_view_decoder")
    else:
        return None, None
    return qualified_source(source_module), qualified_decoder(decoder_module)
