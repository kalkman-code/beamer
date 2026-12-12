"""Presentation migrations must never rewrite an existing animation choice."""

import unittest
from unittest import mock

from core import effects, settings_sync, design_presets, effect_gallery as gallery
from core.tests.test_settings_sync import mac_raw, pc_config, KEYS, NOW


class GalleryTests(unittest.TestCase):
    def test_balanced_rows_do_not_leave_a_single_card_on_the_last_row(self):
        self.assertEqual(gallery.balanced_rows(tuple(range(5)), 4), ((0, 1, 2), (3, 4)))
        self.assertEqual(gallery.balanced_rows(tuple(range(7)), 6), ((0, 1, 2, 3), (4, 5, 6)))

    def test_sections_cover_shipped_families_in_fixed_type_order(self):
        source = [(title, [(effect, effect, "") for effect in ids])
                  for _module, title, ids, _packs in effects.ALL_DIRECTIONS]
        source += [(title, [(effect, effect, "") for effect in ids])
                   for _module, title, ids, _packs in effects.SWITCH_DIRECTIONS]
        source.append(("Light", [(key, title, "") for key, title in (
            ("glow", "Glow"), ("beam", "Beam"), ("aperture", "Aperture"),
            ("match", "Match"), ("locator", "Locator"), ("random", "Random"))]))
        sections = gallery.sections(source)
        self.assertEqual([title for title, _families in sections], list(gallery.TYPE_TITLES))
        flattened = [family for _title, families in sections for family, _entries in families]
        self.assertEqual(len(flattened), len(set(flattened)))
        shipped_ids = {ids[0] for _module, _title, ids, _packs in
                       effects.ALL_DIRECTIONS + effects.SWITCH_DIRECTIONS}
        shipped_ids.update(gallery.INDEPENDENT)
        self.assertEqual(shipped_ids, set(gallery.FAMILY_TYPE_IDS))
        for title, families in sections:
            self.assertTrue(all(gallery.family_type(family, entries) == title for family, entries in families))
        self.assertEqual([family for family, _entries in sections[0][1]],
                         ["Instrument", "Glow", "Beam", "Aperture", "Match", "Locator"])

    def test_sections_omit_empty_types_and_keep_unknown_families_in_more(self):
        sections = gallery.sections([("Shortcut return", [("home_fold", "Home fold", "")]),
                                     ("Uncatalogued", [("future", "Future", "")])])
        self.assertEqual([title for title, _families in sections], [gallery.TYPE_TITLES[2], "More"])
        self.assertEqual(sections[0][1][0][0], "Shortcut return")
        self.assertEqual(sections[-1][1][0][0], "Uncatalogued")
        translated = gallery.sections([("Membrana", [("skin", "Membrana", "")])])
        self.assertEqual(translated[0][0], gallery.TYPE_TITLES[2])

    def test_families_collapse_but_independent_light_effects_stay_independent(self):
        groups = gallery.groups([
            ("Light", [("glow", "Glow", "Quiet"), ("beam", "Beam", "Medium"),
                       ("aperture", "Aperture", "Showpiece")]),
            ("Membrane", [("skin", "Skin", "Quiet"), ("film", "Film", "Medium"),
                          ("rupture", "Rupture", "Showpiece")])])
        self.assertEqual([name for name, _entries in groups], ["Glow", "Beam", "Aperture", "Membrane"])
        self.assertEqual(gallery.representative(groups[-1][1]), "film")
        self.assertEqual(gallery.representative(groups[-1][1], "rupture"), "rupture")
        self.assertEqual(gallery.adjustment(groups[-1][1]), "slider")
        self.assertEqual(gallery.adjustment([("rule", "Rule", "Quiet"), ("gauge", "Gauge", "Medium"),
                                              ("rangefinder", "Rangefinder", "Showpiece")]), "picker")

    def test_legacy_favourites_migrate_by_id_without_changing_styles(self):
        raw = mac_raw(glow_style="rupture", shortcut_arrival_style="rangefinder")
        raw["design_browser"] = {"crossing": {"favourites": ["rupture", "beam", "future-style"]},
                                 "switch": {"favourites": []}}
        self.assertEqual(gallery.migrated_favourites(raw),
                         {"crossing": ["skin", "beam", "future-style"], "switch": []})
        self.assertEqual(raw["crossing"]["glow_style"], "rupture")
        self.assertEqual(raw["crossing"]["shortcut_arrival_style"], "rangefinder")
        raw["crossing"]["style_favourites"] = {"crossing": [], "switch": ["gauge"]}
        self.assertEqual(gallery.migrated_favourites(raw), {"crossing": [], "switch": ["rule"]})

    def test_favourites_round_trip_through_design_sync_and_both_adapters(self):
        favourites = {"crossing": ["skin", "beam"], "switch": ["rule"]}
        values = settings_sync.mac_values(mac_raw(style_favourites=favourites, glow_style="rupture"))
        message = settings_sync.message_data(True, 20, values, groups=["design"])
        accepted = settings_sync.read(message, KEYS, now=NOW)[2]
        self.assertEqual(accepted["style_favourites"], favourites)
        pc = pc_config()
        settings_sync.apply_pc(pc, accepted)
        back = settings_sync.apply_mac(mac_raw(), settings_sync.pc_values(pc))
        self.assertEqual(back["crossing"]["style_favourites"], favourites)
        self.assertEqual(back["crossing"]["glow_style"], "rupture")
        legacy_keys = tuple(key for key in settings_sync.DESIGN_KEYS if key != "style_favourites")
        with mock.patch.object(settings_sync, "DESIGN_KEYS", legacy_keys):
            legacy = settings_sync.read(message, KEYS, now=NOW)
        self.assertEqual(legacy[2]["glow_style"], "rupture")
        self.assertNotIn("style_favourites", legacy[2])
        old_message = settings_sync.message_data(True, 21, {"glow_style": "skin"}, groups=["design"])
        old_values = settings_sync.read(old_message, KEYS, now=NOW)[2]
        self.assertEqual(settings_sync.apply_mac(back, old_values)["crossing"]["style_favourites"], favourites)

    def test_invalid_remote_favourites_cannot_replace_saved_ticks(self):
        for invalid in (None, [], {"crossing": "skin"}, {"crossing": ["skin", "skin"]},
                        {"crossing": ["x" * 100]}, {"crossing": [3]}):
            message = settings_sync.message_data(True, 20,
                        {"style_favourites": invalid, "glow_style": "film"}, groups=["design"])
            accepted = settings_sync.read(message, KEYS, now=NOW)[2]
            self.assertNotIn("style_favourites", accepted)
            self.assertEqual(accepted["glow_style"], "film")

    def test_every_legacy_variant_retains_the_exact_renderer_and_wire_id(self):
        for style in tuple(effects.CLASSIC) + effects.EFFECT_IDS:
            with self.subTest(style=style):
                renderer = effects.preview_effect(style)
                values = settings_sync.mac_values(mac_raw(glow_style=style))
                data = settings_sync.message_data(True, 20, values)
                accepted = settings_sync.read(data, KEYS, now=NOW)[2]
                self.assertEqual(accepted["glow_style"], style)
                self.assertIs(effects.preview_effect(accepted["glow_style"]), renderer)
                preset = design_presets.from_settings(values, "Legacy exact variant", palette=["#5fd4f4"])
                reloaded = design_presets.loads(design_presets.dumps(preset, licence="CC0-1.0"))
                self.assertEqual(design_presets.settings_values(reloaded)["glow_style"], style)


if __name__ == "__main__":
    unittest.main()
