
import importlib.util
from pathlib import Path
import sys

_NAME = "beamer_keychain_guard"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        _NAME, Path(__file__).resolve().parents[2] / "core" / "tests" / "keychain_guard.py")
    sys.modules[_NAME] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules[_NAME])
sys.modules[_NAME].chain_sitecustomize(__file__)
