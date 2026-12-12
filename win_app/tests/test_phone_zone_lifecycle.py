"""Phone drop arming and cancellation policy with inert targets and chooser widgets."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, QPoint

import phone_zone_qt as phone


class PhoneZoneLifecycleTests(unittest.TestCase):
    def adapter(self):
        adapter = phone.PhoneZoneQt.__new__(phone.PhoneZoneQt)
        QObject.__init__(adapter)
        adapter.app = NS(phone_zone_config=Mock(return_value={"enabled": True}),
                         _mobile_unlocked=Mock(return_value=True), _phone_zone_allowed=Mock(return_value=True))
        adapter.paths, adapter.owns_drag, adapter.armed, adapter.feedback = ["synthetic"], False, False, False
        adapter.target, adapter.controller = Mock(), Mock()
        adapter.controller.tick.return_value = {"state": "ready"}
        adapter.chooser = adapter.receipt_label = None
        adapter._session_ids, adapter._session_refs = {}, {}
        return adapter

    def test_lock_or_disabled_setting_cancels_candidate_and_closes_chooser(self):
        adapter = self.adapter()
        chooser = adapter.chooser = Mock()
        adapter.app._mobile_unlocked.return_value = False
        self.assertFalse(adapter.tick(True, QPoint(100, 100)))
        self.assertFalse(adapter.armed)
        self.assertEqual(adapter.paths, [])
        self.assertIsNone(adapter.chooser)
        chooser.close.assert_called_once()
        adapter.controller.cancel_candidate.assert_called_once()
        adapter.app._phone_zone_allowed.assert_not_called()

    def test_near_pointer_arms_invisible_drop_target_and_far_pointer_does_not(self):
        adapter = self.adapter()
        with patch.object(phone, "displays", return_value=[]), \
                patch.object(phone.phone_zone, "geometry", return_value=(100, 100, 200, 80)):
            self.assertTrue(adapter.tick(True, QPoint(90, 110)))
            self.assertTrue(adapter.armed)
            adapter.target.setGeometry.assert_called_once_with(100, 100, 200, 80)
            adapter.target.setWindowOpacity.assert_called_once_with(.01)
            self.assertFalse(adapter.tick(True, QPoint(0, 0)))
        self.assertFalse(adapter.armed)
        adapter.target.hide.assert_called_once()

    def test_active_chooser_receives_peer_refresh_without_rearming_target(self):
        adapter = self.adapter()
        adapter.chooser = Mock()
        adapter.chooser.isVisible.return_value = True
        adapter.controller.tick.return_value = {"state": "choose", "peers": ["synthetic-peer"]}
        self.assertFalse(adapter.tick(True, QPoint(100, 100)))
        adapter.chooser.refresh_peers.assert_called_once_with(["synthetic-peer"])
        adapter.target.setGeometry.assert_not_called()

    def test_invalid_geometry_disarms_without_showing_a_drop_target(self):
        adapter = self.adapter()
        with patch.object(phone, "displays", return_value=[]), \
                patch.object(phone.phone_zone, "geometry", side_effect=ValueError("missing screen")):
            self.assertFalse(adapter.tick(True, QPoint(100, 100)))
        adapter.target.show.assert_not_called()
        self.assertEqual(adapter.paths, [])

    def test_close_cancels_pending_selection_and_closes_all_owned_surfaces(self):
        adapter = self.adapter()
        chooser = adapter.chooser = Mock()
        receipt = adapter.receipt_label = Mock()
        adapter.close()
        adapter.controller.cancel_candidate.assert_called_once()
        chooser.close.assert_called_once()
        receipt.close.assert_called_once()
        adapter.target.close.assert_called_once()
