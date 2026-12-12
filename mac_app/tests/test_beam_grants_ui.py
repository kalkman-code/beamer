"""Grant controls with fake native views and no windows or input."""

from contextlib import nullcontext
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
import uuid

import beam_ui as native
from core.beam_store import BeamStore


class MacGrantTests(unittest.TestCase):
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
                view = SimpleNamespace(store=store, set_picker=SimpleNamespace(value=set_id),
                    runtime=runtime, _choose_binding_value=lambda *_: peer, refresh_library=Mock())
                controls = [MagicMock() for _ in range(4)]
                for control in controls:
                    control.state.return_value = native.AppKit.NSControlStateValueOff
                def choose():
                    controls[0].state.return_value = native.AppKit.NSControlStateValueOn
                    controls[3].state.return_value = native.AppKit.NSControlStateValueOn
                    return native.AppKit.NSAlertSecondButtonReturn
                alert = MagicMock()
                alert.runModal.side_effect = choose
                with patch.object(native.AppKit, 'NSView'), patch.object(native.AppKit, 'NSScrollView'), \
                     patch.object(native.AppKit, 'NSButton') as buttons, \
                     patch.object(native.AppKit, 'NSAlert') as alerts:
                    buttons.checkboxWithTitle_target_action_.side_effect = controls
                    alerts.alloc.return_value.init.return_value = alert
                    native.Editor.manage_peer_grants(view)
                self.assertEqual(set_id if physical else None, store.peer_default(peer))
                self.assertEqual(physical, bool(store.menu_snapshot(peer)))
                runtime.local_approval.assert_called_once_with(7)
