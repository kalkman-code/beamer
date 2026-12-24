import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from core import node_storage


class BusyFileTests(unittest.TestCase):
    def test_a_file_that_cannot_be_read_is_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            path.write_text(json.dumps({'machine_id': 'kept', 'peers': []}), encoding='utf-8')
            before = path.read_bytes()
            with mock.patch.object(Path, 'read_bytes', side_effect=PermissionError('busy')), \
                    mock.patch.object(Path, 'read_text', side_effect=PermissionError('busy')):
                with self.assertRaises(PermissionError):
                    node_storage.recover_document(path)
            self.assertEqual(before, path.read_bytes())
            self.assertEqual(['settings.json'], [item.name for item in Path(folder).iterdir()])


if __name__ == '__main__':
    unittest.main()
