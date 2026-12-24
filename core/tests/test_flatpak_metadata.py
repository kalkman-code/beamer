import unittest
import json
from pathlib import Path
import tempfile
from unittest import mock
import xml.etree.ElementTree as ET
from tools.flatpak_metadata import main, render
from flatpak.check_qt import check_versions


class MetadataTests(unittest.TestCase):
    def test_manifest_keeps_target_inventory_after_base_cleanup(self):
        manifest = json.loads((Path(__file__).resolve().parents[2] / "uk.co.kalkman.beamer.json").read_text())
        modules = {module["name"]: module for module in manifest["modules"]}
        commands = modules["beamer"]["build-commands"]
        inventory = next(command for command in commands if "dependency_licences.py --platform" in command)
        self.assertGreater(commands.index(inventory), commands.index("/app/cleanup-BaseApp.sh"))
        packaging = next(command for command in commands if "pip3 install" in command and "packaging-25.0" in command)
        self.assertGreater(commands.index(packaging), commands.index("/app/cleanup-BaseApp.sh"))
        self.assertLess(commands.index(packaging), commands.index(inventory))
        self.assertIn("--requirements flatpak/requirements.txt", inventory)
        self.assertNotIn("python3-jsonschema", modules)

    def test_the_sandbox_may_talk_to_nothing_but_the_tray_the_keyring_and_the_login_service(self):
        manifest = json.loads((Path(__file__).resolve().parents[2] / "uk.co.kalkman.beamer.json").read_text())
        self.assertEqual([arg for arg in manifest["finish-args"] if arg.startswith(("--talk-", "--system-", "--own-", "--socket=s"))],
                         ["--talk-name=org.kde.StatusNotifierWatcher", "--talk-name=org.freedesktop.secrets",
                          "--system-talk-name=org.freedesktop.login1"])

    def test_flatpak_roots_match_baseapp_without_weakening_distro_requirements(self):
        root = Path(__file__).resolve().parents[2]
        manifest = json.loads((root / "uk.co.kalkman.beamer.json").read_text())
        self.assertEqual(manifest["runtime"], "org.kde.Platform")
        self.assertEqual(manifest["base"], "io.qt.PySide.BaseApp")
        self.assertEqual(manifest["runtime-version"], "6.10")
        self.assertEqual(manifest["base-version"], manifest["runtime-version"])
        self.assertIn("PySide6-Essentials==6.10.3", (root / "flatpak/requirements.txt").read_text())
        self.assertIn("PySide6-Essentials>=6.11.1", (root / "win_app/requirements-linux.txt").read_text())

    def test_qt_and_pyside_must_both_match_the_flatpak_patch_pin(self):
        check_versions("6.10.3", "6.10.3")
        for qt, pyside in (("6.11.3", "6.11.2"), ("6.10.4", "6.10.3"),
                           ("6.10.3", "6.10.2"), ("6.11.3", "6.11.3")):
            with self.subTest(qt=qt, pyside=pyside), self.assertRaises(RuntimeError):
                check_versions(qt, pyside)

    def test_qt_probe_runs_after_cleanup_and_in_the_runtime_before_bundling(self):
        root = Path(__file__).resolve().parents[2]
        manifest = json.loads((root / "uk.co.kalkman.beamer.json").read_text())
        commands = next(m["build-commands"] for m in manifest["modules"] if m["name"] == "beamer")
        probe = "/app/share/beamer/flatpak/check_qt.py"
        self.assertIn(f"install -Dm644 flatpak/check_qt.py {probe}", commands)
        self.assertGreater(commands.index(f"LD_BIND_NOW=1 python3 {probe}"),
                           commands.index("/app/cleanup-BaseApp.sh"))
        script = (root / "tools/build_flatpak.sh").read_text()
        before = script[:script.index("flatpak build-bundle")]
        self.assertIn("flatpak build --runtime", before[:before.index(probe)])

    def test_current_prerelease_precedes_history_and_is_reproducible(self):
        template = '<component><releases><release version="1.6.0~beta.7"/></releases></component>'
        result = render(template, "1.6.0-beta.12", "2026-11-01")
        self.assertEqual(result, render(template, "1.6.0-beta.12", "2026-11-01"))
        releases = ET.fromstring(result).findall("releases/release")
        self.assertEqual(releases[0].attrib, {"version": "1.6.0~beta.12", "date": "2026-11-01", "type": "development"})
        self.assertEqual(releases[1].get("version"), "1.6.0~beta.7")

    def test_stable_and_existing_release_do_not_duplicate(self):
        result = render('<component><releases><release version="1.6.0"/></releases></component>',
                        "1.6.0", "2026-11-01")
        releases = ET.fromstring(result).findall("releases/release")
        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0].get("type"), "stable")

    def test_current_template_leaves_no_unexpanded_release_placeholders(self):
        template = (Path(__file__).resolve().parents[2] / 'flatpak/uk.co.kalkman.beamer.metainfo.xml').read_text()
        result = render(template, '1.6.0-beta.13', '2026-11-01')
        self.assertFalse('@VERSION@' in result, 'Unexpanded version placeholder')
        self.assertFalse('@TIMESTAMP@' in result, 'Unexpanded timestamp placeholder')
        self.assertFalse('@DATE@' in result, 'Unexpanded date placeholder')
        source = ET.fromstring(template).find("releases/release/description")
        actual = ET.fromstring(result).find("releases/release/description")
        self.assertEqual(ET.tostring(actual), ET.tostring(source))

    def test_authored_prose_markup_translations_and_history_survive(self):
        template = '''<component><releases>
          <release version="@VERSION@" timestamp="@TIMESTAMP@" type="stable">
            <description><p>Send <em>files</em> safely.</p><ul><li>Keep pairings.</li></ul></description>
            <description xml:lang="de"><p>Dateien senden.</p></description>
            <url>https://example.org/updates</url>
          </release>
          <release version="1.5.19" date="2026-11-03"><description><p>Old prose.</p></description></release>
        </releases></component>'''
        result = render(template, "1.6.0-rc.6", "2026-11-13")
        releases = ET.fromstring(result).findall("releases/release")
        self.assertEqual(releases[0].attrib, {"version": "1.6.0~rc.6", "date": "2026-11-13", "type": "development"})
        self.assertEqual(releases[0].findtext("description/p/em"), "files")
        self.assertEqual(releases[0].findtext("description/ul/li"), "Keep pairings.")
        self.assertEqual(releases[0].findall("description")[1].findtext("p"), "Dateien senden.")
        self.assertEqual(releases[0].findtext("url"), "https://example.org/updates")
        self.assertEqual(releases[1].findtext("description/p"), "Old prose.")
        self.assertEqual(render(result, "1.6.0-rc.6", "2026-11-13"), result)

    def test_existing_release_keeps_its_description_and_duplicate_is_removed(self):
        template = '''<component><releases><release version="1.6.0" timestamp="123">
          <description><p>Authored stable release.</p></description></release>
          <release version="1.6.0"/><release version="1.5.19"/></releases></component>'''
        result = render(template, "1.6.0", "2026-11-13")
        releases = ET.fromstring(result).findall("releases/release")
        self.assertEqual([r.get("version") for r in releases], ["1.6.0", "1.5.19"])
        self.assertEqual(releases[0].findtext("description/p"), "Authored stable release.")
        self.assertEqual(releases[0].attrib, {"version": "1.6.0", "date": "2026-11-13", "type": "stable"})

    def test_invalid_identity_and_date_fail(self):
        for version, stamp in (("../bad", "2026-11-01"), ("1.0.0", "today")):
            with self.assertRaises(ValueError):
                render('<component><releases/></component>', version, stamp)

    def test_installed_version_mismatch_fails_without_rendering(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            version, output = root / "VERSION", root / "installed.xml"
            version.write_text("1.6.0-beta.12")
            original = '<component><releases><release version="1.6.0~beta.7"/></releases></component>'
            output.write_text(original)
            with mock.patch("sys.argv", ["metadata", "unused", str(version), str(output), "--check"]):
                with self.assertRaises(SystemExit):
                    main()
            self.assertEqual(output.read_text(), original)
