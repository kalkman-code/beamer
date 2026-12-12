"""Test fake Qt grant dialogs without a QApplication, native windows or input."""

from contextlib import nullcontext
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
import uuid

import beam_page as native
from core.beam_store import BeamStore


class QtGrantTests(unittest.TestCase):
    def test_default_menu_requires_local_physical_save_and_explicit_checkbox(self):
        for physical in (False, True):
            with self.subTest(physical=physical), tempfile.TemporaryDirectory() as directory:
                store = BeamStore(Path(directory) / 'beam.json', 'AQEBAQEBAQEBAQEBAQEBAQ')
                peer = 'AgICAgICAgICAgICAgICAg'
                store.reconcile_paired([peer])
                set_id = str(uuid.uuid4())
                store.create_set(set_id, 'Private', private=True)
                runtime = SimpleNamespace(authority_review=nullcontext, physical_serial=lambda: 7,
                                          local_approval=Mock(return_value=physical))
                sets = SimpleNamespace(currentData=lambda: set_id, currentText=lambda: 'Private')
                view = SimpleNamespace(store=store, sets=sets, runtime=runtime,
                                       _snapshot=store.owner_snapshot(), refresh=Mock())
                controls = [MagicMock() for _ in range(4)]
                for control in controls:
                    control.isChecked.return_value = False
                def choose():
                    controls[0].isChecked.return_value = True
                    controls[3].isChecked.return_value = True
                    return native.QDialog.DialogCode.Accepted
                dialog = MagicMock()
                dialog.exec.side_effect = choose
                with patch.object(native, 'QDialog', return_value=dialog), \
                     patch.object(native, 'QVBoxLayout'), patch.object(native, 'QComboBox') as peers, \
                     patch.object(native, 'QCheckBox', side_effect=controls), patch.object(native, 'QListWidget'), \
                     patch.object(native, 'QDialogButtonBox'), patch.object(native.widgets, 'FormRow'), \
                     patch.object(native.widgets, 'label'):
                    peers.return_value.currentData.return_value = peer
                    native.BeamSettingsPage._manage_peer_grants(view)
                self.assertEqual(set_id if physical else None, store.peer_default(peer))
                self.assertEqual(physical, bool(store.menu_snapshot(peer)))
                runtime.local_approval.assert_called_once_with(7)
