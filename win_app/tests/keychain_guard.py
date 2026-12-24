
import importlib.util
from pathlib import Path
import sys

_NAME = "beamer_keychain_guard"


def _load():
    loaded = sys.modules.get(_NAME)
    if loaded is not None:
        return loaded
    root = next(parent for parent in Path(__file__).resolve().parents
                if (parent / "core" / "tests" / "keychain_guard.py").is_file())
    spec = importlib.util.spec_from_file_location(_NAME, root / "core" / "tests" / "keychain_guard.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_NAME] = module
    spec.loader.exec_module(module)
    return module


guard = _load()
