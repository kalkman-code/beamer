"""Bounded, full-replacement desktop context; never a remote-control channel."""

import json
import math

CAPABILITY = "desktop_context_v1"
MESSAGE = "desktop_context"
PERMISSION_KEYS = ("enabled", "window_titles", "media", "presentation", "notes")
SECTIONS = ("app", "audio", "media", "presentation")
MAX_BYTES = 32768
EXPIRES_IN_MS = 15000


def permissions(value):
    value = value if isinstance(value, dict) else {}
    result = {key: value.get(key) is True for key in PERMISSION_KEYS}
    result["notes"] = result["notes"] and result["presentation"]
    return result


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    value = "".join(char for char in value if char in "\n\t" or ord(char) >= 32)
    return value.encode("utf-8", "replace")[:limit].decode("utf-8", "ignore")


def _app(value, titles):
    if not isinstance(value, dict):
        return None
    ident = _text(value.get("id"), 256)
    name = _text(value.get("name"), 256)
    if not ident or not name:
        return None
    result = dict(id=ident, name=name)
    if titles and isinstance(value.get("window_title"), str):
        result["window_title"] = _text(value["window_title"], 1024)
    return result


def _audio(value):
    if not isinstance(value, dict):
        return None
    volume, muted = value.get("volume"), value.get("muted")
    if type(volume) not in (int, float) or not 0 <= volume <= 1 or not math.isfinite(volume) or type(muted) is not bool:
        return None
    return dict(volume=volume, muted=muted)


def _media(value):
    if not isinstance(value, dict) or not isinstance(value.get("state"), str) or value["state"] not in {"playing", "paused", "stopped"}:
        return None
    ident = _text(value.get("app_id"), 256)
    if not ident:
        return None
    return dict(app_id=ident, title=_text(value.get("title"), 1024),
                artist=_text(value.get("artist"), 1024), state=value["state"])


def _presentation(value, notes):
    if not isinstance(value, dict):
        return None
    slide, total = value.get("slide"), value.get("total")
    ident = _text(value.get("app_id"), 256)
    if not ident or type(slide) is not int or type(total) is not int or not 1 <= slide <= total <= 100000:
        return None
    result = dict(app_id=ident, slide=slide, total=total)
    if notes and isinstance(value.get("notes"), str):
        result["notes"] = _text(value["notes"], 8192)
    return result


def message(snapshot, policy, seq):
    if type(seq) is not int or not 1 <= seq <= 9007199254740991:
        raise ValueError("Invalid context sequence")
    policy = permissions(policy)
    if not policy["enabled"]:
        policy = permissions(None)
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    data = dict(version=1, seq=seq, expires_in_ms=EXPIRES_IN_MS,
                enabled=policy["enabled"], permissions=policy, **dict.fromkeys(SECTIONS))
    if policy["enabled"]:
        data.update(app=_app(snapshot.get("app"), policy["window_titles"]),
                    audio=_audio(snapshot.get("audio")),
                    media=_media(snapshot.get("media")) if policy["media"] else None,
                    presentation=_presentation(snapshot.get("presentation"), policy["notes"]) if policy["presentation"] else None)
    return dict(type=MESSAGE, data=data)


def read(value):
    if not isinstance(value, dict) or set(value) != {"type", "data"} or value.get("type") != MESSAGE:
        return None
    data = value.get("data")
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        return None
    if type(data.get("enabled")) is not bool or type(data.get("expires_in_ms")) is not int:
        return None
    policy = data.get("permissions")
    if not isinstance(policy, dict) or set(policy) != set(PERMISSION_KEYS) or any(type(v) is not bool for v in policy.values()):
        return None
    try:
        canonical = message(data, policy, data.get("seq"))
        if canonical != value or len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_BYTES:
            return None
    except (ValueError, TypeError, UnicodeError, OverflowError):
        return None
    return canonical


def redact(value, policy):
    old = read(value)
    if old is None:
        return None
    current = permissions(policy)
    # A queued sample cannot gain consent granted after it was collected.
    effective = {key: current[key] and old["data"]["permissions"][key] for key in PERMISSION_KEYS}
    return message(old["data"], effective, old["data"]["seq"])
