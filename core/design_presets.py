"""Offline, passive design files and a bounded machine-local library.

The bundled schema is the entire supported validation vocabulary. No schema or
reference supplied by a design is ever resolved. Settings adapters return copies;
the caller persists and syncs the returned values once using its existing path.
"""

import copy
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata
import uuid

from . import custom_colours, effects, settings_sync
from .i18n import N_

MAX_BYTES = 16 * 1024
MAX_ENTRIES = 256
MAX_DIRECTORY_ENTRIES = 512
_ACTIVE_ID = "00000000-0000-0000-0000-000000000000"
STYLES = ("glow", "beam") + effects.EFFECT_IDS
ARRIVALS = effects.SWITCH_STYLES
LICENCES = ("CC0-1.0", "CC-BY-4.0", "GPL-3.0-only", "LicenseRef-Private")
SETTING_KEYS = ("glow_style", "glow_colour", "effect_length", "effect_size",
                "effect_pace", "effect_size_fraction", "shortcut_arrival_style", "shortcut_colour",
                "surprise_style", "surprise_colour", "surprise_size", "surprise_length")
_SCHEMA_ROOT = Path(os.environ.get("RESOURCEPATH") or getattr(sys, "_MEIPASS", ""))
_SCHEMA_PATH = _SCHEMA_ROOT / "core" / "design_preset.schema.json"
if not _SCHEMA_PATH.is_file():
    _SCHEMA_PATH = Path(__spec__.origin).with_name("design_preset.schema.json")
_SCHEMA = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


def _validate(value, schema):
    kind = schema["type"]
    valid = {"object": type(value) is dict, "array": type(value) is list,
             "string": type(value) is str, "integer": type(value) is int,
             "number": type(value) in (int, float)}[kind]
    if not valid:
        raise ValueError("Invalid design field type")
    if "const" in schema and value != schema["const"]:
        raise ValueError(N_("Unsupported design format or version"))
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(N_("Unsupported design choice"))
    if kind == "object":
        properties = schema["properties"]
        if set(value) - set(properties) or set(schema["required"]) - set(value):
            raise ValueError(N_("Missing or unknown design field"))
        for key, item in value.items():
            _validate(item, properties[key])
    elif kind == "array":
        if not schema["minItems"] <= len(value) <= schema["maxItems"]:
            raise ValueError("Invalid colour stop count")
        for item in value:
            _validate(item, schema["items"])
    elif kind == "string":
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", MAX_BYTES):
            raise ValueError(N_("Invalid design text length"))
        if any(unicodedata.category(char) in ("Cc", "Cf", "Cs") for char in value):
            raise ValueError(N_("Design text contains control characters"))
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise ValueError(N_("Invalid colour"))
    elif kind in ("integer", "number"):
        if not schema.get("minimum", value) <= value <= schema.get("maximum", value) or not math.isfinite(value):
            raise ValueError(N_("Design number is outside its bounds"))


def _depth_guard(text):
    depth, quoted, escaped = 0, False, False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > 4:
                raise ValueError("Design nesting is too deep")
        elif char in "]}":
            depth -= 1


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate design field")
        result[key] = value
    return result


def _constant(_value):
    raise ValueError("Non-finite design number")


def loads(raw):
    """Validate bounded UTF-8 bytes without reading any external resources."""
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise ValueError(N_("Design must be at most 16.384 KB of UTF-8 JSON"))
    try:
        text = raw.decode("utf-8", errors="strict")
        _depth_guard(text)
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
        return normalise(value)
    except (UnicodeError, RecursionError, OverflowError) as error:
        raise ValueError(N_("Invalid design JSON")) from error


def normalise(value):
    """Return an independent canonical preset, retaining optional sharing terms."""
    _validate(value, _SCHEMA)
    design = value["design"]
    has_shortcut_colour = "shortcut_colour" in design
    if has_shortcut_colour != (value["version"] == 2):
        raise ValueError("Independent Shortcut colours require design file version 2")
    if not settings_sync.valid_shortcut_colour(design.get("shortcut_colour", "match")):
        raise ValueError(N_("Shortcut colour is not offered"))
    if design["style"] not in STYLES or design["arrival"] not in ARRIVALS:
        raise ValueError(N_("Design style is not offered"))
    result = copy.deepcopy(value)
    colours = design["colours"]
    angle = colours["angle"] if len(colours["stops"]) > 1 else 0
    result["design"]["colours"] = custom_colours.parse(custom_colours.make(colours["stops"], angle))
    result["design"]["pace"] = float(design["pace"])
    result["design"]["size_fraction"] = float(design["size_fraction"])
    return result


def _encode(value):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise ValueError(N_("Design exceeds 16.384 KB"))
    return raw


def dumps(value, *, licence=None):
    """Export only after an explicit terms choice; never silently relicense."""
    result = normalise(value)
    if licence not in LICENCES:
        raise ValueError(N_("Choose a licence before exporting"))
    if "licence" in result and result["licence"] != licence:
        raise ValueError(N_("Existing sharing terms must be retained"))
    result["licence"] = licence
    return _encode(result)


def _read(path, *, dir_fd=None):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    before = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if (not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES
            or getattr(before, "st_file_attributes", 0) & 0x400):
        raise ValueError(N_("Design must be a regular file of at most 16.384 KB"))
    fd = os.open(path, flags, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError(N_("Design file changed while opening"))
        raw = stream.read(MAX_BYTES + 1)
    return loads(raw)


def read_file(path):
    try:
        return _read(path)
    except OSError as error:
        raise ValueError(N_("Cannot read design file")) from error


def _atomic_write(root, directory_fd, name, raw):
    temporary_name = "." + str(uuid.uuid4()) + ".tmp"
    temporary = temporary_name if directory_fd is not None else root / temporary_name
    target = name if directory_fd is not None else root / name
    created = False
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                     0o600, dir_fd=directory_fd)
        created = True
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    finally:
        if created:
            try:
                os.unlink(temporary, dir_fd=directory_fd)
            except FileNotFoundError:
                pass


def write_file(path, value, *, licence=None):
    """An explicit export replaces a complete file only after its bytes reach disk."""
    raw = dumps(value, licence=licence)
    path = Path(path).absolute()
    if not path.parent.is_dir():
        raise ValueError(N_("Choose an existing export folder"))
    with Library(path.parent)._directory() as (root, directory_fd):
        target = path.name if directory_fd is not None else root / path.name
        try:
            info = os.stat(target, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            info = None
        if info is not None and (not stat.S_ISREG(info.st_mode)
                                 or getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError(N_("Export must replace a regular file, not a link"))
        _atomic_write(root, directory_fd, path.name, raw)


def settings_values(value):
    design = normalise(value)["design"]
    pace, fraction, length, size = effects.design_values(design["pace"], design["size_fraction"])
    colours = design["colours"]
    return dict(glow_style=design["style"], glow_colour=custom_colours.make(colours["stops"], colours["angle"]),
                effect_pace=pace, effect_size_fraction=fraction, effect_length=length,
                effect_size=size, shortcut_arrival_style=design["arrival"],
                shortcut_colour=design.get("shortcut_colour", "match"), surprise_style=False,
                surprise_colour=False, surprise_size=False, surprise_length=False)


def from_settings(values, name, author=None, *, palette=None):
    """Capture only passive Design choices from canonical (Mac/wire) settings."""
    colour = values.get("glow_colour", "colourful")
    colours = custom_colours.parse(colour)
    if colours is None:
        pack = effects.pack(colour)
        if pack is None and palette is None:
            raise ValueError("Supply the rendered palette for a built-in colour choice")
        colours = {"stops": list(pack[1] if pack is not None else palette), "angle": 0}
    pace, fraction, _length, _size = effects.design_values(values.get("effect_pace"),
        values.get("effect_size_fraction"), values.get("effect_length"), values.get("effect_size"))
    result = dict(format="beamer-design", version=1, name=name,
                  design=dict(style=values.get("glow_style", "glow"), colours=colours,
                              pace=pace, size_fraction=fraction,
                              arrival=values.get("shortcut_arrival_style", "match")))
    shortcut = values.get("shortcut_colour", "match")
    if shortcut != "match":
        result["version"] = 2
        result["design"]["shortcut_colour"] = shortcut
    if author is not None:
        result["author"] = author
    return normalise(result)


def apply(value, values):
    """One new settings mapping plus an opaque undo token; no persistence or sync."""
    changes = settings_values(value)
    snapshot = {key: (key in values, copy.deepcopy(values.get(key))) for key in SETTING_KEYS}
    updated = dict(values)
    updated.update(changes)
    return updated, snapshot


def undo(values, snapshot):
    updated = dict(values)
    for key in SETTING_KEYS:
        present, value = snapshot[key]
        if present:
            updated[key] = copy.deepcopy(value)
        else:
            updated.pop(key, None)
    return updated


class Library:
    """UUID filenames only; corrupt entries are ignored, never trusted as paths."""

    def __init__(self, directory):
        self.directory = Path(directory).absolute()

    def _root(self):
        for path in (*reversed(self.directory.parents), self.directory):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError(N_("Design library cannot use symbolic links"))
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.directory.is_dir():
            raise ValueError("Invalid design library directory")
        return self.directory

    @contextmanager
    def _directory(self):
        root = self._root()
        if os.name == "nt":
            # Windows has no openat. Denying delete sharing pins each ancestor
            # while path-based operations run, including against junction swaps.
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create = kernel.CreateFileW
            create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
            create.restype = wintypes.HANDLE
            close = kernel.CloseHandle
            close.argtypes = (wintypes.HANDLE,)
            handles = []
            try:
                for path in (*reversed(root.parents), root):
                    handle = create(str(path), 0x80, 3, None, 3, 0x02200000, None)
                    if handle == wintypes.HANDLE(-1).value:
                        raise ValueError(N_("Cannot lock design library directory"))
                    handles.append(handle)
                    info = path.lstat()
                    if getattr(info, "st_file_attributes", 0) & 0x400:
                        raise ValueError(N_("Design library cannot use reparse points"))
                yield root, None
            finally:
                for handle in reversed(handles):
                    close(handle)
        else:
            before = root.stat()
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                opened = os.fstat(fd)
                if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                    raise ValueError(N_("Design library changed while opening"))
                yield root, fd
            finally:
                os.close(fd)

    @staticmethod
    def _filename(entry_id):
        try:
            if type(entry_id) is not str or str(uuid.UUID(entry_id)) != entry_id:
                raise ValueError("Invalid design ID")
        except (ValueError, AttributeError) as error:
            raise ValueError("Invalid design ID") from error
        return entry_id + ".beamerdesign"

    @staticmethod
    def _at(root, fd, name):
        return name if fd is not None else root / name

    def list(self):
        entries = []
        with self._directory() as (root, fd), os.scandir(fd if fd is not None else root) as paths:
            for count, path in enumerate(paths):
                if count >= MAX_DIRECTORY_ENTRIES:
                    raise ValueError(N_("Design library contains too many files"))
                if not path.name.endswith(".beamerdesign"):
                    continue
                if path.name == _ACTIVE_ID + ".beamerdesign":
                    continue
                try:
                    entry_id = path.name[:-13]
                    name = self._filename(entry_id)
                    entry = {"id": entry_id, "preset": _read(self._at(root, fd, name), dir_fd=fd)}
                except (ValueError, OSError):
                    continue
                entries.append(entry)
                if len(entries) > MAX_ENTRIES:
                    raise ValueError(N_("Design library is full"))
        return sorted(entries, key=lambda entry: (entry["preset"]["name"].casefold(), entry["id"]))

    def get(self, entry_id):
        name = self._filename(entry_id)
        try:
            with self._directory() as (root, fd):
                return {"id": entry_id, "preset": _read(self._at(root, fd, name), dir_fd=fd)}
        except OSError as error:
            raise ValueError(N_("Cannot read library design")) from error

    def _write(self, entry_id, value):
        name = self._filename(entry_id)
        raw = _encode(value)
        with self._directory() as (root, directory_fd):
            _atomic_write(root, directory_fd, name, raw)
        return {"id": entry_id, "preset": value}

    def active(self):
        name = self._filename(_ACTIVE_ID)
        with self._directory() as (root, fd):
            try:
                return _read(self._at(root, fd, name), dir_fd=fd)
            except FileNotFoundError:
                return None

    def set_active(self, value):
        if value is not None:
            self._write(_ACTIVE_ID, normalise(value))
            return
        with self._directory() as (root, fd):
            try:
                os.unlink(self._at(root, fd, self._filename(_ACTIVE_ID)), dir_fd=fd)
            except FileNotFoundError:
                pass

    def save(self, value):
        value = normalise(value)
        digest = hashlib.sha256(_encode(value)).digest()
        entries = self.list()
        for entry in entries:
            if hashlib.sha256(_encode(entry["preset"])).digest() == digest:
                return entry
        if len(entries) >= MAX_ENTRIES:
            raise ValueError(N_("Design library is full"))
        return self._write(str(uuid.uuid4()), value)

    def rename(self, entry_id, name):
        value = self.get(entry_id)["preset"]
        value["name"] = name
        return self._write(entry_id, normalise(value))

    def delete(self, entry_id):
        self.get(entry_id)
        name = self._filename(entry_id)
        with self._directory() as (root, fd):
            os.unlink(self._at(root, fd, name), dir_fd=fd)

    def export(self, entry_id, *, licence=None):
        return dumps(self.get(entry_id)["preset"], licence=licence)
