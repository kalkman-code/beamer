from email.message import Message
from types import SimpleNamespace
import unittest
from pathlib import Path
import tempfile
from unittest import mock
from tools import dependency_licences
from tools.dependency_licences import dependency_closure, inventory, root_names


def dist(name, dependencies=(), licence="MIT", version="1.0"):
    meta = Message()
    meta["Name"] = name
    if licence:
        meta["License-Expression"] = licence
    for dependency in dependencies:
        meta["Requires-Dist"] = dependency
    return SimpleNamespace(metadata=meta, version=version)


class DependencyTests(unittest.TestCase):
    def test_active_environment_metadata_wins_over_duplicate_system_distribution(self):
        active = dist("Shiboken6", version="6.12.0")
        system = dist("shiboken6", version="6.11.2")
        with mock.patch.object(dependency_licences.metadata, "distributions", return_value=[active, system]):
            found = dependency_licences.installed_distributions()
        self.assertIs(found["shiboken6"], active)
        self.assertEqual(dependency_closure(["shiboken6==6.12.0"], found), [active])

    def test_markers_extras_and_later_extra_visit(self):
        installed = {"a": dist("a", ['b[feature]', 'c; sys_platform == "never"']),
                     "b": dist("b", ['d; extra == "feature"']), "d": dist("d")}
        closure = dependency_closure(["a", "b"], installed)
        self.assertEqual([d.metadata["Name"] for d in closure], ["a", "b", "d"])
        self.assertEqual(dependency_closure(['missing; sys_platform == "never"'], {}), [])

    def test_missing_version_and_direct_url_fail(self):
        for roots, installed in ((["missing"], {}), (["a>=2"], {"a": dist("a")}),
                                 (["a @ https://example.com/a.whl"], {"a": dist("a")})):
            with self.assertRaises(RuntimeError):
                dependency_closure(roots, installed)

    def test_unavailable_licence_is_failure_not_invented_notice(self):
        with self.assertRaisesRegex(RuntimeError, "No licence metadata"):
            inventory([dist("a", licence=None)])
        self.assertEqual(inventory([dist("a")]), ["a\t1.0\tMIT"])

    def test_root_requirements_retain_markers_extras_and_versions(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "requirements.txt"
            path.write_text('a[feature]>=1; python_version >= "3" # retained requirement\n')
            roots = root_names(path)
            self.assertEqual(roots, ['a[feature]>=1; python_version >= "3"'])
            path.write_text('-r other.txt\n')
            with self.assertRaises(ValueError):
                root_names(path)
