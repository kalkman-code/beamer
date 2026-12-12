"""Privacy policy for machine identities at the desktop presentation boundary."""

import re
from functools import lru_cache
from ipaddress import IPv6Address


HIDDEN = "•••"
_IPV4_OR_MAC = re.compile(
    r"\b(?:\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?|[0-9a-f]{1,2}(?:[:-][0-9a-f]{1,2}){5})\b",
    re.IGNORECASE,
)
_IPV6_CANDIDATE = r"(?:[0-9a-f]{0,4}:){2,8}[0-9a-f:.]*(?:%[\w.-]+)?"
_IPV6 = re.compile(r"\[(" + _IPV6_CANDIDATE + r")\](?::\d+)?|(?<!\w)("
                   + _IPV6_CANDIDATE + r")(?![\w:])", re.IGNORECASE)
_DNS_LABEL = re.compile(r"[a-z\d_-]+(?:\.[a-z\d_-]+)*", re.IGNORECASE)
_HOSTNAME = re.compile(r"(?<![\w-])(?:[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?\.)+[a-z]{2,63}(?![\w-])", re.IGNORECASE)


def present(name, address, *, hide, neutral):
    """Return the name and address that may be shown for this computer."""
    return (neutral, "") if hide else (name, address)


def _replace_ipv6(match):
    bracketed, bare = match.groups()
    value = bracketed or bare
    address = value.rstrip(".")
    try:
        IPv6Address(address)
    except ValueError:
        return match[0]
    return HIDDEN + value[len(address):]


@lru_cache(maxsize=32)
def _name_pattern(names):
    parts = []
    for name in sorted(names, key=lambda name: (-len(name), name)):
        part = re.escape(name)
        # The same hostname may appear as a fully qualified name in a connection message.
        if "." not in name and _DNS_LABEL.fullmatch(name):
            part += r"(?:\.[a-z\d_-]+)*"
        parts.append(part)
    return re.compile(r"(?<![\w-])(?:" + "|".join(parts) + r")(?::\d+)?(?![\w-])", re.IGNORECASE)


def redact(text, hide, names=()):
    """Mask addresses and known computer names inside status and diagnostic text."""
    if not hide or not text:
        return text
    text = _IPV4_OR_MAC.sub(HIDDEN, _IPV6.sub(_replace_ipv6, text))
    text = _HOSTNAME.sub(HIDDEN, text)
    known = frozenset(name.strip() for name in names if isinstance(name, str) and name.strip())
    if known:
        text = _name_pattern(known).sub(HIDDEN, text)
    return text
