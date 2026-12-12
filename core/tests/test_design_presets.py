import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import design_presets as presets


def example():
    return {"format": "beamer-design", "version": 1, "name": "Sea glass",
            "design": {"style": "glow", "colours": {"stops": ["#Ab12Ef"], "angle": 30},
                       "pace": 1, "size_fraction": .045, "arrival": "match"}}


class FormatTests(unittest.TestCase):
    def test_round_trip_canonical_mapping(self):
        value = presets.loads(json.dumps(example()).encode())
        self.assertEqual(value["design"]["colours"], {"stops": ["#ab12ef"], "angle": 0})
        settings = presets.settings_values(value)
        self.assertEqual(settings["glow_colour"], "custom:0:#ab12ef")
        self.assertEqual(settings["effect_length"], "normal")
        self.assertEqual(presets.from_settings(settings, "Sea glass"), value)
        self.assertEqual(presets.loads(presets.dumps(value, licence="CC0-1.0"))["licence"], "CC0-1.0")

    def test_all_offered_styles_and_arrivals(self):
        for style in presets.STYLES:
            data = example()
            data["design"].update(style=style, arrival=style if style in presets.ARRIVALS else "match")
            self.assertEqual(presets.normalise(data)["design"]["style"], style)

    def test_rejects_structural_and_numeric_attacks(self):
        cases = [b'{} {}', b'{"name":"a","name":"b"}', b'\xff', b'[' * 10000,
                 b' ' * (presets.MAX_BYTES + 1), b'{"x":NaN}', b'{"x":Infinity}',
                 b'{"x": [[[[[]]]]]}']
        for raw in cases:
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                presets.loads(raw)
        for path, value in [("version", True), ("name", "bad\u202ename"), ("name", "a\x00b"),
                            ("name", "x" * 65), ("licence", "public-domain"), ("extra", "x")]:
            data = example()
            data[path] = value
            with self.subTest(path=path, value=value), self.assertRaises(ValueError):
                presets.normalise(data)
        for field, value in [("style", "hyperdrive"), ("style", []), ("pace", True),
                             ("pace", float("inf")), ("pace", 10 ** 1000),
                             ("pace", .24), ("size_fraction", .081),
                             ("arrival", "off"), ("frame_rate", "display")]:
            data = example()
            data["design"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                presets.normalise(data)
        for colours in ({"stops": ["abcdef"], "angle": 0}, {"stops": [], "angle": 0},
                        {"stops": ["#abcdef"] * 9, "angle": 0},
                        {"stops": ["#abcdef"], "angle": True},
                        {"stops": ["#abcdef"], "angle": 0, "url": "x"}):
            data = example()
            data["design"]["colours"] = colours
            with self.subTest(colours=colours), self.assertRaises(ValueError):
                presets.normalise(data)

    def test_explicit_export_licence_preserves_existing_terms(self):
        with self.assertRaises(ValueError):
            presets.dumps(example())
        data = dict(example(), licence="CC-BY-4.0")
        with self.assertRaises(ValueError):
            presets.dumps(data, licence="CC0-1.0")
        self.assertEqual(presets.loads(presets.dumps(data, licence="CC-BY-4.0")), presets.normalise(data))

    def test_apply_undo_preserves_policy_and_unrelated_changes(self):
        original = {"glow_style": "beam", "glow_colour": "ocean", "frame_rate": "quarter",
                    "shortcut_arrival": False, "reduced_motion": True, "peer": "private"}
        before = copy.deepcopy(original)
        applied, snapshot = presets.apply(example(), original)
        self.assertEqual(original, before)
        self.assertEqual(applied["glow_style"], "glow")
        self.assertEqual(applied["frame_rate"], "quarter")
        self.assertFalse(applied["shortcut_arrival"])
        applied["peer"] = "changed"
        restored = presets.undo(applied, snapshot)
        self.assertEqual(restored, dict(original, peer="changed"))

    def test_fixed_design_stops_shuffle_and_undo_restores_its_intent(self):
        from core import surprise

        original = dict(glow_style="beam", surprise_style=True, surprise_colour=True,
                        surprise_size=True, surprise_length=True,
                        surprise_style_pool="selected", surprise_styles=["beam", "glow"])
        applied, snapshot = presets.apply(example(), original)
        self.assertFalse(applied["surprise_style"])
        for key in ("surprise_colour", "surprise_size", "surprise_length"):
            self.assertFalse(applied[key], key)
        for _ in range(5):
            self.assertEqual(surprise.roll(applied, ("#123456",)), {})
        self.assertEqual(presets.undo(applied, snapshot), original)

    def test_export_cannot_carry_machine_data(self):
        settings = {"glow_colour": "custom:0:#123456", "peer": "private", "keys": "secret",
                    "frame_rate": "quarter", "shortcut_arrival": False}
        value = presets.from_settings(settings, "Mine")
        exported = presets.loads(presets.dumps(value, licence="LicenseRef-Private"))
        self.assertEqual(set(exported), {"format", "version", "name", "design", "licence"})
        self.assertEqual(set(exported["design"]), {"style", "colours", "pace", "size_fraction", "arrival"})

    def test_malformed_data_does_not_mutate_settings(self):
        settings = {"glow_style": "beam", "frame_rate": "quarter"}
        bad = example()
        bad["design"]["style"] = "python.module"
        with self.assertRaises(ValueError):
            presets.apply(bad, settings)
        self.assertEqual(settings, {"glow_style": "beam", "frame_rate": "quarter"})

    def test_capture_named_palette_and_all_core_packs(self):
        from core import effects
        for colour in effects.PACK_IDS:
            with self.subTest(colour=colour):
                self.assertTrue(presets.from_settings({"glow_colour": colour}, "Named")["design"]["colours"]["stops"])
        captured = presets.from_settings({"glow_colour": "ocean"}, "Ocean", palette=["#123456", "#abcdef"])
        self.assertEqual(captured["design"]["colours"]["stops"], ["#123456", "#abcdef"])

    def test_schema_has_exact_offered_ids_and_closed_objects(self):
        schema = presets._SCHEMA
        self.assertEqual(tuple(schema["properties"]["design"]["properties"]["style"]["enum"]), presets.STYLES)
        self.assertEqual(tuple(schema["properties"]["design"]["properties"]["arrival"]["enum"]), presets.ARRIVALS)
        for item in (schema, schema["properties"]["design"], schema["properties"]["design"]["properties"]["colours"]):
            self.assertIs(item["additionalProperties"], False)


class SchemaTests(unittest.TestCase):
    def test_published_schema_lists_every_style_and_arrival_the_app_accepts(self):
        # Randomise was an arrival in the app but missing here, so a saved design using it failed validation.
        schema = json.loads((Path(presets.__file__).with_name("design_preset.schema.json")).read_text(encoding="utf-8"))
        design = next(value for value in _walk(schema) if isinstance(value, dict) and "arrival" in value.get("properties", {}))
        self.assertEqual(set(design["properties"]["arrival"]["enum"]), set(presets.ARRIVALS))
        self.assertEqual(set(design["properties"]["style"]["enum"]), set(presets.STYLES))


def _walk(node):
    yield node
    children = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
    for child in children:
        yield from _walk(child)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "library"
        self.library = presets.Library(self.path)

    def test_save_deduplicate_rename_export_remove(self):
        first = self.library.save(example())
        self.assertEqual(self.library.save(example())["id"], first["id"])
        changed = example()
        changed["design"]["pace"] = 2
        second = self.library.save(changed)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(self.library.list()), 2)
        self.library.rename(first["id"], "Renamed")
        self.assertEqual(self.library.get(first["id"])["preset"]["name"], "Renamed")
        exported = presets.loads(self.library.export(first["id"], licence="LicenseRef-Private"))
        self.assertNotIn("id", exported)
        self.library.delete(first["id"])
        self.assertEqual(len(self.library.list()), 1)
        self.assertFalse(any(path.name.startswith(".") for path in self.path.iterdir()))

    def test_active_provenance_survives_restart_and_is_not_a_library_entry(self):
        data = dict(example(), author="Original creator", licence="CC-BY-4.0")
        self.library.set_active(data)
        restarted = presets.Library(self.path)
        self.assertEqual(restarted.active(), presets.normalise(data))
        self.assertEqual(restarted.list(), [])
        restarted.set_active(None)
        self.assertIsNone(restarted.active())

    def test_atomic_export_keeps_existing_file_on_replace_failure(self):
        path = Path(self.temp.name) / "export.beamerdesign"
        path.write_bytes(b"previous good export")
        with patch.object(os, "replace", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(OSError):
                presets.write_file(path, example(), licence="CC0-1.0")
        self.assertEqual(path.read_bytes(), b"previous good export")
        presets.write_file(path, example(), licence="CC0-1.0")
        self.assertEqual(presets.read_file(path)["licence"], "CC0-1.0")
        link = Path(self.temp.name) / "link.beamerdesign"
        link.symlink_to(path)
        with self.assertRaises(ValueError):
            presets.write_file(link, example(), licence="CC0-1.0")

    def test_malicious_library_files_and_paths_are_bounded(self):
        entry = self.library.save(example())
        outside = Path(self.temp.name) / "outside"
        outside.write_text("private")
        for bad_id in ("../outside", "not-a-uuid", entry["id"] + "/x"):
            with self.assertRaises(ValueError):
                self.library.get(bad_id)
        (self.path / (entry["id"] + ".beamerdesign")).unlink()
        (self.path / (entry["id"] + ".beamerdesign")).symlink_to(outside)
        self.assertEqual(self.library.list(), [])
        with self.assertRaises(ValueError):
            self.library.get(entry["id"])
        with self.assertRaises(ValueError):
            presets.read_file(self.path / (entry["id"] + ".beamerdesign"))
        self.assertEqual(outside.read_text(), "private")

    def test_import_rejects_windows_reparse_file_before_opening(self):
        import stat
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_size=10, st_file_attributes=0x400)
        with patch.object(os, "stat", return_value=info), patch.object(os, "open") as opened:
            with self.assertRaises(ValueError):
                presets.read_file("synthetic-reparse.beamerdesign")
        opened.assert_not_called()

    def test_rejects_symlink_root(self):
        target = Path(self.temp.name) / "target"
        target.mkdir()
        self.path.symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.library.save(example())

    def test_failed_atomic_replace_keeps_previous_entry_and_removes_temporary(self):
        entry = self.library.save(example())
        with patch.object(os, "replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.library.rename(entry["id"], "Renamed")
        self.assertEqual(self.library.get(entry["id"])["preset"]["name"], "Sea glass")
        self.assertEqual(len(list(self.path.iterdir())), 1)

    def test_library_scan_and_entry_limits(self):
        self.library.save(example())
        changed = example()
        changed["name"] = "Another"
        with patch.object(presets, "MAX_ENTRIES", 1):
            with self.assertRaises(ValueError):
                self.library.save(changed)
        (self.path / "ignored").touch()
        with patch.object(presets, "MAX_DIRECTORY_ENTRIES", 1):
            with self.assertRaises(ValueError):
                self.library.list()

    def test_oversized_or_invalid_saved_file_is_ignored(self):
        entry = self.library.save(example())
        path = self.path / (entry["id"] + ".beamerdesign")
        path.write_bytes(b" " * (presets.MAX_BYTES + 1))
        self.assertEqual(self.library.list(), [])
        with self.assertRaises(ValueError):
            self.library.get(entry["id"])
        path.write_bytes(b'{"format":"future"}')
        self.assertEqual(self.library.list(), [])

    @unittest.skipUnless(os.open in os.supports_dir_fd, "Requires directory descriptors")
    def test_root_swap_cannot_redirect_library_write(self):
        self.library.save(example())
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        moved = Path(self.temp.name) / "moved"
        real_open = os.open
        swapped = False

        def swapping_open(path, flags, *args, **kwargs):
            nonlocal swapped
            if flags & os.O_CREAT and not swapped:
                swapped = True
                self.path.rename(moved)
                self.path.symlink_to(outside, target_is_directory=True)
            return real_open(path, flags, *args, **kwargs)

        changed = example()
        changed["name"] = "Second"
        with patch.object(os, "open", side_effect=swapping_open):
            try:
                self.library.save(changed)
            except ValueError:
                pass
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
