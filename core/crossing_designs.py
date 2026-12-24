"""Per-crossing design overrides over the one default design.

The default design is the top-level design keys every existing settings file already holds, so a
file from before per-crossing designs keeps its look with no conversion. `crossing_designs` adds
sparse overrides on top, keyed `<peer_id>:<way>` for a crossing leaving this machine.

Overrides share across a group as directed seams, `<from_id>-><to_id>:<way>`, so the machine on
the other side plays the matching arrival. A machine's own departures are never replaced by what a
peer sends; only the directed entries for other machines' seams are taken from the wire.
"""

import json
import logging

from . import custom_colours, effects
from .i18n import N_

LOGGER = logging.getLogger(__name__)

# Every key a crossing may override; the rest of the design (frame rate, shortcut arrival,
# Surprise me) is the same for all crossings.
OVERRIDE_KEYS = ("glow_style", "glow_colour", "effect_pace", "effect_size_fraction", "effect_length", "effect_size")
# Legacy snapshots keep their historical cap. Versioned maps reject an oversized message whole,
# retaining held values and tombstones; their byte budget fits twice in the 16 MiB settings frame.
MAX_OVERRIDES = 1024
MAX_SYNC_OVERRIDES = 32768
MAX_SYNC_BYTES = 4 * 1024 * 1024
MAX_REVISION = (1 << 53) - 1
MAX_VERSION = MAX_REVISION
MAX_KEY = 160
DIRECTED = "->"
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
PARTS = ("start", "middle", "end")
CORNER_END_TOLERANCE = 0.05


def way_key(peer_id, way):
    return f"{peer_id}:{way}"


def directed_key(from_id, to_id, way):
    return f"{from_id}{DIRECTED}{to_id}:{way}"


def arrival_ways(edge, offset=None, *, notch=False):
    """The sender's possible departure ways for a crossing that landed on `edge` at `offset`
    (0..1 along that edge), most specific first: notch, corner, third of the edge, whole edge."""
    ways = []
    if notch:
        ways.append("notch")
    opposite = OPPOSITE.get(edge)
    if not opposite:
        return tuple(ways)
    if isinstance(offset, (int, float)) and not isinstance(offset, bool):
        clamped = max(0.0, min(1.0, float(offset)))
        if clamped <= CORNER_END_TOLERANCE or clamped >= 1.0 - CORNER_END_TOLERANCE:
            end = 0 if clamped <= CORNER_END_TOLERANCE else 1
            if opposite in ("left", "right"):
                corner = f"{'top' if end == 0 else 'bottom'}_{opposite}"
            else:
                corner = f"{opposite}_{'left' if end == 0 else 'right'}"
            ways.append(f"corner:{corner}")
        part = PARTS[min(2, max(0, int(clamped * 3)))]
        ways.append(f"part:{opposite}:{part}")
    ways.append(f"edge:{opposite}")
    return tuple(ways)


def arrival_way(designs, from_id, to_id, edge, offset=None, *, notch=False):
    """The sender's departure way for an arrival on `edge` at `offset`: the most specific candidate
    with a directed override in `designs`, or the primary way (`notch` or `edge:<opposite>`)."""
    candidates = arrival_ways(edge, offset, notch=notch)
    if not candidates:
        return None
    if from_id and isinstance(designs, dict):
        for candidate in candidates:
            if to_id:
                entry = designs.get(directed_key(from_id, to_id, candidate))
                if _values(entry):
                    return candidate
            elif any(_values(entry) and (parts := split_key(key)) is not None
                     and parts[0] == from_id and parts[2] == candidate
                     for key, entry in clean(designs).items()):
                return candidate
    return "notch" if notch else f"edge:{OPPOSITE[edge]}" if edge in OPPOSITE else candidates[0]


def split_key(key):
    """(from_id, to_id, way) for a directed key, (None, peer_id, way) for a local one, else None."""
    if not isinstance(key, str) or not 3 <= len(key) <= MAX_KEY:
        return None
    if DIRECTED in key:
        sender, rest = key.split(DIRECTED, 1)
        peer, colon, way = rest.partition(":")
        if not sender or not peer or not colon or not way or DIRECTED in way:
            return None
        return sender, peer, way
    peer, colon, way = key.partition(":")
    return (None, peer, way) if peer and colon and way else None


def valid_override(key, value):
    # Imported late: settings_sync imports this module for its own validation.
    if key == "glow_style":
        return value in ("glow", "beam") + effects.EFFECT_IDS
    if key == "glow_colour":
        return value in ("signal", "colourful", "ocean", "sunset", "mono", "aurora") + effects.PACK_IDS or custom_colours.valid(value)
    if key == "effect_length":
        return value in tuple(name for name, _label in effects.LENGTHS)
    if key == "effect_size":
        return value in tuple(name for name, _label in effects.SIZES)
    if key == "effect_pace":
        return effects.valid_effect_pace(value)
    if key == "effect_size_fraction":
        return effects.valid_effect_size_fraction(value)
    return False


def clean(designs):
    """The valid part of a stored or received overrides dict: known keys, valid values."""
    if not isinstance(designs, dict):
        return {}
    result = {}
    for key, entry in designs.items():
        if split_key(key) is None or not isinstance(entry, dict):
            continue
        # Earlier aggregate snapshots used _version for the same ordering metadata.
        revision = entry.get("_revision", entry.get("_version"))
        if "_version" in entry and (type(entry["_version"]) is not int
                                    or not 1 <= entry["_version"] <= MAX_REVISION):
            continue
        if "_revision" in entry and (type(revision) is not int or not 0 <= revision <= MAX_REVISION):
            continue
        if entry.get("_deleted") is True:
            if revision is not None and revision > 0:
                result[key] = {"_revision": revision, "_deleted": True}
            continue
        kept = {name: entry[name] for name in OVERRIDE_KEYS if name in entry and valid_override(name, entry[name])}
        if kept:
            if revision is not None:
                kept["_revision"] = revision
            result[key] = kept
    return result


def _values(entry):
    if not isinstance(entry, dict) or entry.get("_deleted") is True:
        return {}
    return {key: value for key, value in entry.items()
            if key in OVERRIDE_KEYS and valid_override(key, value)}


def resolve(default, designs, peer_id=None, way=None):
    """`default` (the top-level design values) with the crossing's overrides laid over it."""
    values = dict(default)
    if peer_id is not None and way is not None:
        table = designs or {}
        override = table.get(way_key(peer_id, way))
        if not _values(override) and isinstance(way, str) and way.startswith("part:"):
            parts = way.split(":")
            if len(parts) == 3:
                override = table.get(way_key(peer_id, f"edge:{parts[1]}"))
        values.update(_values(override))
    return values


def resolve_arrival(default, designs, from_id, to_id, way):
    """The design a seam plays on arrival: the sender's directed override for it, else the default."""
    values = dict(default)
    if not from_id or not way or not isinstance(designs, dict):
        return values
    candidates = (way,) if isinstance(way, str) else tuple(w for w in way if isinstance(w, str))
    for candidate in candidates:
        if to_id:
            override = designs.get(directed_key(from_id, to_id, candidate))
            if _values(override):
                values.update(_values(override))
                break
        else:
            matched = next(
                (entry for key, entry in designs.items()
                 if _values(entry) and (parts := split_key(key)) is not None
                 and parts[0] == from_id and parts[2] == candidate),
                None,
            )
            if matched is not None:
                values.update(_values(matched))
                break
    return values


def overridden(designs, peer_id, way):
    return bool(_values((designs or {}).get(way_key(peer_id, way))))


def with_override(designs, peer_id, way, values):
    """`designs` with this crossing's overrides set to `values`' override keys; a crossing left with
    none is no longer custom."""
    result = clean(designs)
    entry = _values(values)
    key = way_key(peer_id, way)
    if entry:
        previous = result.get(key, {})
        if {name: value for name, value in previous.items() if name in OVERRIDE_KEYS} == entry:
            return result
        revision = previous.get("_revision", 0)
        if revision >= MAX_REVISION:
            raise ValueError(N_("This crossing design has reached its revision limit"))
        entry["_revision"] = revision + 1
        result[key] = entry
    else:
        return without_override(result, peer_id, way)
    return clean(result)


def without_override(designs, peer_id, way):
    result = clean(designs)
    key = way_key(peer_id, way)
    previous = result.get(key)
    if previous is not None and not previous.get("_deleted"):
        revision = previous.get("_revision", 0)
        if revision >= MAX_REVISION:
            raise ValueError(N_("This crossing design has reached its revision limit"))
        result[key] = {"_revision": revision + 1, "_deleted": True}
    return result


def prune_peer(designs, peer_id):
    result = clean(designs)
    for key in tuple(result):
        author, target, way = split_key(key)
        if author is None and target == peer_id:
            result = without_override(result, target, way)
        elif author is not None and peer_id in (author, target):
            result.pop(key)
    return result


def migrated(raw):
    """A stored `crossing_designs`, tolerating its absence in a file from before this existed."""
    from core.colour_catalogue import migrate
    return {key: {name: migrate(value) if name == "glow_colour" else value
                  for name, value in entry.items()} for key, entry in clean(raw).items()}


def export(designs, own_id):
    """What this machine sends: its own departures as directed seams, plus the directed seams it
    holds for other machines, so a relay in the middle of a group does not drop them."""
    sent = {}
    for key, entry in clean(designs).items():
        sender, peer, way = split_key(key)
        sent[key if sender is not None else directed_key(own_id, peer, way)] = dict(
            entry, _revision=entry.get("_revision", 0))
    return sent


def merge_incoming(held, incoming, own_id):
    """Merge versioned seams without making an omitted key a deletion. Local departures stay
    authoritative. Legacy unversioned messages retain their historical author-snapshot meaning,
    but cannot replace a versioned edit or deletion. Relays retain the existing settings trust;
    revisions are conflict ordering, not cryptographic evidence of an author's identity."""
    existing = clean(held)
    sent = {key: entry for key, entry in clean(incoming).items()
            if split_key(key)[0] is not None and split_key(key)[0] != own_id}
    versioned = any("_revision" in entry for entry in sent.values())
    if versioned:
        if not sync_fits(sent):
            LOGGER.warning("A versioned design sync exceeded its bounded message budget; nothing was taken")
            return existing
        result = dict(existing)
        for key, entry in sent.items():
            previous = result.get(key)
            if previous is None or _record_order(entry) > _record_order(previous):
                result[key] = entry
        return result
    truncated = len(sent) > MAX_OVERRIDES
    if truncated:
        LOGGER.warning("A design sync carried %d seams; only the first %d were taken", len(sent), MAX_OVERRIDES)
        # By key, so every machine keeps the same seams whatever order the sender listed them in.
        sent = {key: sent[key] for key in sorted(sent)[:MAX_OVERRIDES]}
    authors = set() if truncated else {split_key(key)[0] for key in sent}
    result = {key: entry for key, entry in existing.items()
              if split_key(key)[0] is None or "_revision" in entry
              or (split_key(key)[0] != own_id and split_key(key)[0] not in authors)}
    result.update({key: entry for key, entry in sent.items()
                   if result.get(key, {}).get("_revision", 0) == 0})
    return clean(result)


def _record_order(entry):
    return (entry.get("_revision", 0), entry.get("_deleted") is True,
            json.dumps(entry, sort_keys=True, separators=(",", ":")))


def needs_answer(held, incoming, own_id):
    sent = clean(incoming)
    return any(key not in sent or _record_order(entry) > _record_order(sent[key])
               for key, entry in export(held, own_id).items())


def sync_fits(designs):
    return (len(designs) <= MAX_SYNC_OVERRIDES
            and len(json.dumps(designs, ensure_ascii=True, separators=(",", ":")).encode("utf-8")) <= MAX_SYNC_BYTES)
