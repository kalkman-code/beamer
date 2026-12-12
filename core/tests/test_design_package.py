"""Exercise the frozen-app schema lookup without loading native frameworks."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile


class DesignPackageTests(unittest.TestCase):
    def test_schema_loads_when_core_is_zipped_and_data_is_in_resources(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            folder = Path(directory)
            archive = folder / "app.zip"
            with zipfile.ZipFile(archive, "w") as bundled:
                for path in (root / "core").glob("*.py"):
                    bundled.write(path, "core/" + path.name)
            resources = folder / "resources"
            (resources / "core").mkdir(parents=True)
            (resources / "core" / "design_preset.schema.json").write_bytes(
                (root / "core" / "design_preset.schema.json").read_bytes())
            for flavour in ("py2app", "pyinstaller"):
                with self.subTest(flavour=flavour):
                    environment = {key: value for key, value in os.environ.items()
                                   if key not in ("PYTHONPATH", "RESOURCEPATH")}
                    setup = ""
                    if flavour == "py2app":
                        environment["RESOURCEPATH"] = str(resources)
                    else:
                        setup = "sys._MEIPASS = sys.argv[2]; "
                    script = ("import sys; sys.path.insert(0, sys.argv[1]); " + setup
                              + "from core import design_presets as p; "
                              + "assert p._SCHEMA['properties']['version']['enum'] == [1, 2]; "
                              + "assert p.ARRIVALS == p.effects.SWITCH_STYLES; "
                              + "print('bundled schema loaded')")
                    result = subprocess.run([sys.executable, "-B", "-c", script, str(archive), str(resources)],
                                            cwd=folder, env=environment, capture_output=True, text=True,
                                            timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "bundled schema loaded")


if __name__ == "__main__":
    unittest.main()
