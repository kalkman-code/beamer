"""Non-GUI checks for the Crossing > How you cross > Centre pointer when leaving row.

Verifies both the Mac (AppKit) and Windows/Linux (Qt) settings pages mount the row
immediately next to Pointer landing, wire persistence and live updates, use plain
British English strings present in every locale catalogue, and leave hidden 1.6.2
feature flags off.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from core import feature_flags, i18n, return_edge, settings_catalogue


ROOT = Path(__file__).resolve().parents[2]
LABEL = "Centre pointer when leaving"
HELP = (
    "Park this computer's pointer in the middle of the screen it left from when control moves away. "
    "Applies only to this computer."
)


class CentreOnLeaveRowTests(unittest.TestCase):
    def test_mac_grouped_crossing_mounts_row_next_to_pointer_landing(self):
        source = (ROOT / "mac_app/grouped_crossing_pages.py").read_text(encoding="utf-8")
        landing_pos = source.index("tr('Pointer landing')")
        leave_pos = source.index("crossing.centre_pointer_on_leave_row = mode.add(_switch(")
        shake_pos = source.index("shake = back.add(")
        self.assertLess(landing_pos, leave_pos)
        self.assertLess(leave_pos, shake_pos)
        self.assertIn("owner.centre_pointer_on_leave_switch", source[leave_pos:shake_pos])
        tree = ast.parse(source)
        strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        self.assertIn(HELP, strings)

    def test_mac_app_wires_switch_load_and_save(self):
        source = (ROOT / "mac_app/kvm_bridge_app.py").read_text(encoding="utf-8")
        self.assertIn('self.centre_pointer_on_leave_switch = widgets.Switch(\n            tr("Centre pointer when leaving")', source)
        self.assertIn('crossing_raw.get("centre_pointer_on_leave")', source)
        self.assertIn('"centre_pointer_on_leave": bool(self.centre_pointer_on_leave_switch.value)', source)

    def test_win_grouped_crossing_mounts_row_next_to_pointer_landing(self):
        source = (ROOT / "win_app/grouped_crossing_pages.py").read_text(encoding="utf-8")
        landing_pos = source.index("self.cursor_centering_row = cursor_centering")
        leave_pos = source.index("centre_on_leave = mode.add(_switch(w.centre_pointer_on_leave_switch))")
        extracted_pos = source.index("self.extracted_rows[w.way_home_module]")
        self.assertLess(landing_pos, leave_pos)
        self.assertLess(leave_pos, extracted_pos)
        self.assertIn("attach_note(centre_on_leave, w.centre_pointer_on_leave_note)", source[leave_pos:extracted_pos])
        self.assertIn("self.centre_pointer_on_leave_row = centre_on_leave", source[leave_pos:extracted_pos])
        self.assertIn("w.centre_pointer_on_leave_switch, w.centre_pointer_on_leave_note", source)
        self.assertIn("centre_on_leave", source[extracted_pos:extracted_pos + 180])

    def test_win_app_wires_switch_persistence_and_responder_provider(self):
        source = (ROOT / "win_app/kvm_bridge_win.py").read_text(encoding="utf-8")
        self.assertIn('self.centre_pointer_on_leave_switch = widgets.Switch(tr("Centre pointer when leaving"))', source)
        self.assertIn("def _set_centre_pointer_on_leave(self, enabled: bool) -> None:", source)
        self.assertIn("self._config.centre_pointer_on_leave = bool(enabled)", source)
        self.assertIn("centre_pointer_on_leave=lambda: bool(", source)
        self.assertIn("self.centre_pointer_on_leave_switch.setChecked(config.centre_pointer_on_leave)", source)
        tree = ast.parse(source)
        strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        self.assertIn(LABEL, strings)
        self.assertIn(HELP, strings)

    def test_defaults_and_feature_flags_stay_off(self):
        self.assertFalse(return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT)
        self.assertFalse(settings_catalogue.CONTROL_DEFAULTS["centre_pointer_on_leave"])
        self.assertFalse(feature_flags.BEAM_ENABLED)
        self.assertFalse(feature_flags.EDGE_ACTIONS_ENABLED)
        self.assertFalse(feature_flags.PHONE_FEATURES)
        self.assertFalse(feature_flags.PAIRING_QR_VISIBLE)
        self.assertFalse(feature_flags.ANDROID_REVERSE_ENABLED)

    def test_every_locale_catalogue_translates_label_and_help(self):
        template = i18n.parse_po((ROOT / "locales/beamer.pot").read_text(encoding="utf-8"))
        template_ids = {entry["msgid"] for entry in template if entry["msgid"]}
        self.assertIn(LABEL, template_ids)
        self.assertIn(HELP, template_ids)
        for code in ("de", "es", "fr", "it", "pt_BR", "ru", "tr", "zh_Hans"):
            entries = {
                entry["msgid"]: entry["msgstr"][0]
                for entry in i18n.parse_po((ROOT / "locales" / f"{code}.po").read_text(encoding="utf-8"))
                if entry["msgid"]
            }
            for text in (LABEL, HELP):
                with self.subTest(locale=code, text=text):
                    self.assertIn(text, entries)
                    self.assertTrue(entries[text].strip())
                    self.assertNotEqual(entries[text], text)


if __name__ == "__main__":
    unittest.main()
