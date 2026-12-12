"""Admission controls for a Pocket request to view a desktop screen."""

import re

CAPABILITY = "screen-view-v1"
REQUEST = "screen_view_request"
CANCEL = "screen_view_cancel"
RESULT = "screen_view_result"
PROFILES = frozenset(("small", "expanded", "maximised", "low"))
_REQUEST_ID = re.compile(r"[0-9a-f]{32}\Z")


def read(message):
    if not isinstance(message, dict):
        return None
    kind = message.get("type")
    if kind == REQUEST:
        if (set(message) != {"type", "version", "request", "profile"}
                or type(message["version"]) is not int or message["version"] != 1
                or not isinstance(message["request"], str)
                or _REQUEST_ID.fullmatch(message["request"]) is None
                or not isinstance(message["profile"], str) or message["profile"] not in PROFILES):
            return None
    elif kind == CANCEL:
        if (set(message) != {"type", "version", "request"}
                or type(message["version"]) is not int or message["version"] != 1
                or not isinstance(message["request"], str)
                or _REQUEST_ID.fullmatch(message["request"]) is None):
            return None
    else:
        return None
    return message.copy()


def result(request, status):
    if (not isinstance(request, str) or _REQUEST_ID.fullmatch(request) is None
            or status not in {"pending", "declined", "unavailable", "busy", "stopped"}):
        raise ValueError("invalid Pocket screen-view result")
    return {"type": RESULT, "version": 1, "request": request, "status": status}


def valid_result(message):
    if (not isinstance(message, dict)
            or set(message) != {"type", "version", "request", "status"}
            or message.get("type") != RESULT or type(message.get("version")) is not int
            or message.get("version") != 1):
        return False
    try:
        result(message["request"], message["status"])
    except (KeyError, TypeError, ValueError):
        return False
    return True
