
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import node_receiver_runtime, node_runtime, node_storage


DAMAGE = {
    "cut short": lambda text: text[:len(text) // 2],
    "empty": lambda text: "",
    "zeroed": lambda text: "\0" * len(text),
    "saved with a byte order mark": lambda text: "\ufeff" + text,
    "not an object": lambda text: "[]",
}
UNREADABLE = "Your settings could not be read. Beamer kept a copy. Start again, then pair your computers again."
WHOLE = json.dumps({"schema": 6, "machine_id": "AQEBAQEBAQEBAQEBAQEBAQ", "peers": [], "zones": []})


class DamagedSettingsStart(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-damaged-"))
        self.path = Path(folder) / "settings.json"

    def copies(self):
        return list(self.path.parent.glob("settings.node-recovery-*.json"))

    def test_opening_the_window_twice_keeps_one_copy(self):
        self.path.write_text("{", encoding="utf-8")
        for _ in range(2):
            node_runtime.dispatch(self.path, platform="pc", run=lambda session, hidden: None)
        self.assertEqual([copy.read_text() for copy in self.copies()], ["{"])

    def test_the_words_about_a_copy_show_only_with_one(self):
        said = []
        run = lambda session, hidden: said.append(session.view()["status"])
        self.path.write_text(json.dumps({"node_mode": {"schema": 1, "role": "recovery", "reason": "x"}}), encoding="utf-8")
        node_runtime.dispatch(self.path, platform="pc", run=run)
        self.path.write_text("{", encoding="utf-8")
        with patch.object(node_storage, "keep_copy", side_effect=OSError("full")):
            node_runtime.dispatch(self.path, platform="pc", run=run)
        self.path.with_name("node-recovery-pending.json").write_text("{}", encoding="utf-8")
        node_runtime.dispatch(self.path, platform="pc", run=run)
        self.assertEqual(said, ["Node settings need local recovery. Remote control is stopped."] * 3)
        self.assertEqual(self.copies(), [])

    def test_the_first_role_check_leaves_damage_to_recovery(self):
        for name, damage in DAMAGE.items():
            with self.subTest(name):
                self.path.write_text(damage(WHOLE), encoding="utf-8")
                self.assertEqual(node_receiver_runtime.startup_role(self.path), node_receiver_runtime.FULL_RECORD)
                self.assertEqual(node_storage.startup_role(self.path), "recovery")

    def test_the_recovery_choice_keeps_the_damaged_file_and_starts_again(self):
        damaged = DAMAGE["cut short"](WHOLE).encode("utf-8")
        self.path.write_bytes(damaged)
        seen = []

        def window(session, hidden=False):
            seen.append(session.view()["role"])
            self.assertEqual(session.view()["status"], UNREADABLE)
            self.assertEqual([copy.read_bytes() for copy in self.copies()], [damaged])
            session.leave(choice="defaults")
            seen.append(session.view()["role"])

        self.assertTrue(node_runtime.dispatch(self.path, platform="pc", run=window))
        self.assertEqual(seen, ["recovery", "full"])
        self.assertEqual([copy.read_bytes() for copy in self.copies()], [damaged])
        self.assertEqual(node_storage.startup_role(self.path), "full")

    def test_a_file_locked_for_a_moment_is_read_when_it_is_free(self):
        self.path.write_text(WHOLE, encoding="utf-8")
        original, refused = Path.open, []

        def busy(path, *args, **kwargs):
            if path == self.path and len(refused) < 3:
                refused.append(path)
                raise PermissionError(13, "in use")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", busy), patch.object(node_receiver_runtime.time, "sleep"):
            self.assertEqual(node_receiver_runtime.startup_role(self.path), node_receiver_runtime.FULL_RECORD)
        self.assertEqual(len(refused), 3)
        self.assertEqual(node_storage.startup_role(self.path), "full")


if __name__ == "__main__":
    unittest.main()
