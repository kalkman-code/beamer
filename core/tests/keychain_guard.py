
from collections import Counter
import ctypes
import functools
import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import unittest

_STATE_ATTR = "_beamer_keychain_guard_state"
_SEEDS = ("_mac_seed", "_windows_seed", "_linux_seed")
_STORE_MODULES = frozenset(("core.group_store",))
_BLOCKED_IMPORTS = frozenset(("secretstorage", "Security"))
_KEYCHAIN_PREFIXES = ("SecKeychain", "SecItem", "SecAccess", "SecTrustedApplication")
_DPAPI = frozenset(("CryptProtectData", "CryptUnprotectData"))
_UI_FORBIDDEN = 0x1
_PROGRAM_EVENTS = {"subprocess.Popen": (0, 1), "os.posix_spawn": (0, 1), "os.exec": (0, 1)}
_KEYCHAIN_VERBS = frozenset(f"{action}-{kind}-password" for action in ("find", "add", "delete")
                            for kind in ("generic", "internet")) | {"dump-keychain", "export", "import"}


class KeychainBlocked(PermissionError):
    pass


class _State:
    def __init__(self):
        self.installed = False
        self.attempts = []
        self.real_cdll = ctypes.CDLL
        self.real_windll = getattr(ctypes, "windll", None)


def _state():
    state = getattr(sys, _STATE_ATTR, None)
    if state is None:
        state = _State()
        setattr(sys, _STATE_ATTR, state)
    return state


if not hasattr(_state(), "error"):
    _state().error = KeychainBlocked
KeychainBlocked = _state().error


def stand_in_seed(machine_id, *_):
    return hashlib.sha256(b"Beamer test identity v1\0" + str(machine_id).encode("utf-8")).digest()


def installed():
    return _state().installed


def attempts():
    return _state().attempts


def assert_no_requests():
    recorded = _state().attempts
    if recorded:
        sites = "\n".join(f"{count}x {entry}" for entry, count in Counter(recorded).items())
        raise AssertionError(f"Blocked {len(recorded)} real key store call(s)\n{sites}")


def _refuse(what):
    _state().attempts.append(what)
    raise _state().error(f"{what} is blocked in Beamer tests; use the stand-in identity")


def _native_faked(name):
    state = _state()
    if name == "_mac_seed":
        return ctypes.CDLL is not state.real_cdll
    if name == "_windows_seed":
        return getattr(ctypes, "windll", None) is not state.real_windll
    service = sys.modules.get("secretstorage")
    return service is not None and getattr(service, "__file__", None) is None


def _guarded_seed(name, native):
    @functools.wraps(native)
    def seed(*args, **kwargs):
        if _native_faked(name):
            return native(*args, **kwargs)
        return stand_in_seed(*args)

    seed.beamer_stand_in = True
    seed.native = native
    return seed


def patch_store(module):
    for name in _SEEDS:
        current = getattr(module, name, None)
        if current is not None and not getattr(current, "beamer_stand_in", False):
            setattr(module, name, _guarded_seed(name, current))
    return module


def stand_in_installed(module):
    return all(getattr(getattr(module, name, None), "beamer_stand_in", False) for name in _SEEDS)


class _PatchingLoader(importlib.abc.Loader):
    def __init__(self, loader):
        self._loader = loader

    def __getattr__(self, name):
        return getattr(self._loader, name)

    def create_module(self, spec):
        return self._loader.create_module(spec)

    def exec_module(self, module):
        self._loader.exec_module(module)
        patch_store(module)


class _RefusingLoader(importlib.abc.Loader):
    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        _state().attempts.append(f"import {name}")
        raise ImportError(f"import {name} is blocked in Beamer tests", name=name)


class _Finder(importlib.abc.MetaPathFinder):
    _beamer_keychain_finder = True

    def find_spec(self, fullname, path, target=None):
        if fullname in _BLOCKED_IMPORTS:
            if importlib.machinery.PathFinder.find_spec(fullname, path) is None:
                return None
            return importlib.util.spec_from_loader(fullname, _RefusingLoader())
        if fullname not in _STORE_MODULES:
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or spec.loader is None:
            return None
        spec.loader = _PatchingLoader(spec.loader)
        return spec


def _library_name(library):
    return str(library.__dict__.get("_name", ""))


def _ui_forbidden_only(native, symbol):
    def call(*args):
        flags = args[5] if len(args) > 5 else 0
        if not int(getattr(flags, "value", flags) or 0) & _UI_FORBIDDEN:
            _refuse(f"{symbol} without CRYPTPROTECT_UI_FORBIDDEN")
        native.argtypes = getattr(call, "argtypes", None)
        native.restype = getattr(call, "restype", ctypes.c_int)
        if getattr(call, "errcheck", None) is not None:
            native.errcheck = call.errcheck
        return native(*args)

    return call


def _install_native():
    lookup = ctypes.CDLL.__getitem__
    if getattr(lookup, "_beamer_keychain_guarded", False):
        return

    @functools.wraps(lookup)
    def guarded_lookup(library, name):
        symbol = name.decode("ascii", "replace") if isinstance(name, bytes) else name
        if isinstance(symbol, str):
            library_name = _library_name(library)
            if symbol.startswith(_KEYCHAIN_PREFIXES) and (
                    "Security.framework" in library_name or library_name == "None"):
                def refused(*_args, **_kwargs):
                    _refuse(symbol)
                return refused
            if symbol in _DPAPI and "crypt32" in library_name.lower():
                return _ui_forbidden_only(lookup(library, name), symbol)
        return lookup(library, name)

    guarded_lookup._beamer_keychain_guarded = True
    ctypes.CDLL.__getitem__ = guarded_lookup


def _keychain_command(program, arguments):
    if isinstance(arguments, (str, bytes)):
        words = os.fsdecode(arguments).split()
    else:
        words = [os.fsdecode(word) for word in arguments or ()]
    program = os.fsdecode(program) if program else (words[0] if words else "")
    if os.path.basename(program) != "security":
        return None
    return next((word for word in words[1:] if word in _KEYCHAIN_VERBS), None)


def _install_programs():
    def audit(event, args):
        places = _PROGRAM_EVENTS.get(event)
        if places is None:
            return
        verb = _keychain_command(args[places[0]], args[places[1]])
        if verb is not None:
            _refuse(f"security {verb}")

    sys.addaudithook(audit)


def chain_sitecustomize(caller):
    here = Path(caller).resolve().parent
    rest = [entry for entry in sys.path if Path(entry or ".").resolve() != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is not None and spec.loader is not None:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))


def _install():
    state = _state()
    if state.installed:
        return state
    _install_native()
    _install_programs()
    if not any(getattr(finder, "_beamer_keychain_finder", False) for finder in sys.meta_path):
        sys.meta_path.insert(0, _Finder())
    for name in _STORE_MODULES:
        if name in sys.modules:
            patch_store(sys.modules[name])
    unittest.addModuleCleanup(assert_no_requests)
    state.installed = True
    return state


_install()
