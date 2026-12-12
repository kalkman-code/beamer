import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("render_style_previews", Path(__file__).with_name("render_style_previews.py"))
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)


class PreviewToolingTests(unittest.TestCase):
    def test_catalogues_include_styles_without_their_own_colour_pack(self):
        from core.tests import render_effect_sets
        offered = {style for style, _pack, _palette in renderer.catalogue()}
        self.assertIn("dissolve", offered)
        self.assertIn("shadow_handoff", offered)
        groups = {name: (ids, pack) for name, ids, pack in render_effect_sets.catalogue()}
        self.assertEqual(groups["dissolve"][0], ("dissolve",))
        self.assertEqual(groups["dissolve"][1][0], "signal")

    def test_qt_bootstrap_ignores_cwd_and_trims_platform(self):
        with patch.object(sys, "path", ["", str(renderer.ROOT), *sys.path]), patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen "}):
            renderer.configure_backend("qt")
            self.assertEqual(sys.path[0], str(renderer.ROOT / "win_app"))
            self.assertEqual(os.environ["QT_QPA_PLATFORM"], "offscreen")

    def test_failed_render_keeps_previous_complete_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "clip.mp4"
            target.write_bytes(b"complete old clip")
            with self.assertRaises(RuntimeError):
                with renderer.atomic_output(target) as pending:
                    pending.write_bytes(b"partial new clip")
                    self.assertEqual(target.read_bytes(), b"complete old clip")
                    raise RuntimeError("encoder failed")
            self.assertEqual(target.read_bytes(), b"complete old clip")
            self.assertEqual(list(Path(folder).iterdir()), [target])
            with renderer.atomic_output(target) as pending:
                pending.write_bytes(b"complete new clip")
            self.assertEqual(target.read_bytes(), b"complete new clip")


if __name__ == "__main__":
    unittest.main()
