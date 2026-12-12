"""Read Mac panel decisions without importing a native UI framework."""

import ast
import sys
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest import mock

from core.feature_panels import SETTING_ROWS, available_panels
from core.tests.app_methods import load_methods
from core.tests.test_mobile_pairing_config import selected_nodes


MEDIA_POLICIES = (("local", "This computer"), ("follow", "Follow the pointer"),
                  ("send", "Send only"), ("receive", "Receive only"))


class FeaturePanelStateTests(unittest.TestCase):
    def test_disabled_features_are_hidden_and_enabled_features_remain_available(self):
        path = Path(__file__).resolve().parents[2] / "mac_app/settings_ledger.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        ledger = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "CapabilityLedger")
        init = next(node for node in ledger.body if getattr(node, "name", None) == "__init__")
        start = next(index for index, node in enumerate(init.body)
                     if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "beam_actions_available"
                             for target in node.targets))
        end = next(index for index, node in enumerate(init.body)
                   if isinstance(node, ast.Assign)
                   and any(getattr(target, "attr", None) == "capabilities" for target in node.targets))
        decisions = compile(ast.Module(body=init.body[start:end + 1], type_ignores=[]), str(path), "exec")
        keys = ("crossing", "vm-display", "beam", "beam-library", "beam-draft")
        for headless in (False, True):
            for vm in (False, True):
                for beam in (False, True):
                    for missing in (None, "beam-library", "beam-draft"):
                        with self.subTest(headless=headless, vm=vm, beam=beam, missing=missing):
                            ledger = NS()
                            module_views = {key: object() for key in keys if key != missing}
                            namespace = {
                                "self": ledger, "available_panels": available_panels,
                                "CAPABILITIES": {"features": [(key, None, None, None, None, key)
                                                             for key in keys]},
                                "module_views": module_views, "page": "features",
                                "feature_flags": NS(HEADLESS_ENABLED=headless,
                                                    VM_DISPLAY_ENABLED=vm, BEAM_ENABLED=beam),
                            }
                            exec(decisions, namespace)
                            self.assertEqual([row[0] for row in ledger.capabilities],
                                             ["crossing"] + (["vm-display"] if headless and vm else [])
                                             + (["beam"] if beam else [])
                                             + (["beam-library", "beam-draft"]
                                                if beam and missing is None else []))

    def state(self, raw, key):
        raw.setdefault("crossing_own", {"shake": True})
        ledger = load_methods("mac_app/settings_ledger.py", "CapabilityLedger", ("_state",),
                              {"tr": lambda text: text, "WAY_NAMES": {}, "SETTING_ROWS": SETTING_ROWS})()
        config = selected_nodes("mac_app/config.py", ("DEFAULT_KEY_MAP",), {})
        ledger.window = NS(settings_store=NS(current=lambda: raw),
                           controller=NS(cfg=NS(key_map=config["DEFAULT_KEY_MAP"], trigger_key="cmd_r",
                                                hide_idle_pointer=False)),
                           input_mode_select=NS(choices=(("both", "Keyboard and mouse"),)),
                           home_chord=NS(_title=lambda: "Ctrl+Alt+Shift+H"),
                           media_policy=NS(choices=MEDIA_POLICIES))
        ledger.page = "features"
        mac_source = str(Path(__file__).resolve().parents[2] / "mac_app")
        with mock.patch.object(sys, "path", [mac_source, *sys.path]):
            return ledger._state(key)

    def test_media_state_follows_the_saved_crossing_policy(self):
        raw = {"media_policy": "local", "crossing": {}}
        for policy, expected in MEDIA_POLICIES:
            raw["crossing"]["media_policy"] = policy
            with self.subTest(policy=policy):
                self.assertEqual(self.state(raw, "media-keys"), expected)

    def test_modifier_state_matches_the_editor_selection(self):
        for mapping, expected in (("semantic", "Same shortcuts"), ("positional", "Same positions"),
                                  ({"cmd": "ctrl"}, "Custom"), ({}, "Custom")):
            with self.subTest(mapping=mapping):
                self.assertEqual(self.state({"key_map": mapping}, "modifiers"), expected)
