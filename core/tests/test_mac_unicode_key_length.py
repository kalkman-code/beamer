"""Run the Mac key injector against a recording Quartz boundary."""

import ast
import functools
import logging
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional, Set, Tuple


ROOT = Path(__file__).resolve().parents[2]


def injector():
    path = ROOT / "mac_app/input_injector_mac.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = {"_locked", "_require", "_script", "_by_place", "plan_key_event", "inject_key",
             "text_chunks", "inject_text"}
    functions = [node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    if {function.name for function in functions} != names:
        raise AssertionError("Mac injector functions changed")
    recorded = []
    quartz = SimpleNamespace(
        CGEventCreateKeyboardEvent=lambda *_args: {},
        CGEventKeyboardSetUnicodeString=lambda _event, length, text: recorded.append((length, text)),
        CGEventSetFlags=lambda *_args: None,
        CGEventSetIntegerValueField=lambda *_args: None,
        kCGKeyboardEventAutorepeat=8)
    namespace = dict(Dict=Dict, List=List, Optional=Optional, Set=Set, Tuple=Tuple,
                     functools=functools, _state_lock=threading.RLock(), Quartz=quartz,
                     MODIFIER_FLAG_NAMES={}, KEY_NAME_TO_CODE={}, WINDOWS_ONLY_KEY_CODES={},
                     MEDIA_NX_KEYS={}, BROWSER_KEY_CHORDS={},
                     US_SHIFTED={},
                     keyboard_layout=SimpleNamespace(code_for=lambda _name: None,
                                                     char_for=lambda _code: "a"),
                     US_KEY_CODES={"a": 0}, CHORD_MODIFIERS={"cmd", "alt", "ctrl"},
                     _warned_names=set(), _mods_down=set(), _keys_down=set(), _held_codes={}, _post=lambda _event: None,
                     TEXT_CHUNK_UNITS=16, LOGGER=logging.getLogger(__name__))
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(path), "exec"), namespace)
    return namespace, recorded


class UnicodeKeyLength(unittest.TestCase):
    def test_bmp_key_uses_one_utf16_unit(self):
        module, recorded = injector()
        module["inject_key"]("é", True)
        self.assertEqual(recorded, [(1, "é")])

    def test_supplementary_key_uses_both_surrogate_units(self):
        module, recorded = injector()
        module["inject_key"]("\U0001D11E", True, us="a")
        self.assertEqual(recorded, [(2, "\U0001D11E")])

    def test_combining_text_keeps_both_code_units(self):
        module, recorded = injector()
        module["inject_text"]("e\u0301")
        self.assertEqual(recorded, [(2, "e\u0301"), (2, "e\u0301")])

    def test_supplementary_key_release_keeps_both_surrogate_units(self):
        module, recorded = injector()
        for down in (True, False):
            module["inject_key"]("\U0001D11E", down, us="a")
        self.assertEqual(recorded, [(2, "\U0001D11E"), (2, "\U0001D11E")])


if __name__ == "__main__":
    unittest.main()
