"""The firewall row offers only actions it can take. Run offscreen."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[2]))

from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

import firewall_win
import kvm_bridge_win
import linux_stand_ins


class FirewallAdviceButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def owner(self):
        return SimpleNamespace(_closing=False, _firewall_busy=True, _firewall_again=False, _refresh_setup_card=lambda: None,
                               _request_window_refresh=mock.Mock(),
                               firewall_note=QLabel(), firewall_button=QPushButton("Checking…"))

    def test_linux_advice_without_an_action_shows_no_check_again(self):
        owner = self.owner()
        status = linux_stand_ins.firewall.status("", 24800)
        with mock.patch.object(kvm_bridge_win, "firewall_win", linux_stand_ins.firewall), \
                mock.patch.object(kvm_bridge_win.portable_runtime, "enabled", return_value=False):
            kvm_bridge_win.WindowsApplication._on_firewall(owner, status)
        self.assertIn("cannot check the firewall", owner.firewall_note.text())
        self.assertTrue(owner.firewall_button.isHidden())

    def test_advice_with_an_action_keeps_its_button(self):
        owner = self.owner()
        advice = linux_stand_ins.Advice("Checked.", "Check again", "check")
        status = SimpleNamespace(error=None, blocked=False, allowed=True, covered=True, pairing_allowed=True,
                                 pairing_covered=True, pairing_tcp_allowed=True, pairing_tcp_covered=True)
        stand_in = SimpleNamespace(advise=lambda _status: advice)
        with mock.patch.object(kvm_bridge_win, "firewall_win", stand_in), \
                mock.patch.object(kvm_bridge_win.portable_runtime, "enabled", return_value=False), \
                mock.patch.object(kvm_bridge_win.widgets, "set_role"):
            kvm_bridge_win.WindowsApplication._on_firewall(owner, status)
        self.assertFalse(owner.firewall_button.isHidden())
        self.assertTrue(owner.firewall_button.isEnabled())
        self.assertEqual(owner.firewall_button.text(), "Check again")

    def test_initial_windows_firewall_check_has_one_status(self):
        parent = QWidget()
        owner = self.owner()
        owner._firewall_action = mock.Mock()
        with mock.patch.object(kvm_bridge_win.sys, "platform", "win32"):
            kvm_bridge_win.WindowsApplication._firewall_module(owner, QVBoxLayout(parent))
        self.assertEqual(owner.firewall_note.text(), "Reading Windows Firewall rules for Beamer…")
        self.assertEqual(owner.firewall_note.property("vernier"), "note")
        self.assertTrue(owner.firewall_button.isHidden())

    def test_windows_firewall_recheck_replaces_fault_then_shows_current_result(self):
        owner = self.owner()
        owner._firewall_target = lambda: ("Beamer.exe", 24820)
        owner._refresh_tray_state = mock.Mock()
        owner._run_firewall = lambda job: kvm_bridge_win.WindowsApplication._run_firewall(owner, job)
        failed = firewall_win.FirewallStatus(24820, False, False, (), (), False, (), False, error="check failed")
        ready = firewall_win.FirewallStatus(24820, True, False, (), (), True, (), False)
        missing = firewall_win.FirewallStatus(24820, False, False, (), (), False, (), False)
        label = kvm_bridge_win.WindowsApplication._firewall_readiness_label
        with mock.patch.object(kvm_bridge_win, "firewall_win", firewall_win), \
                mock.patch.object(kvm_bridge_win.sys, "platform", "win32"), \
                mock.patch.object(kvm_bridge_win.portable_runtime, "enabled", return_value=False), \
                mock.patch.object(kvm_bridge_win.threading, "Thread"):
            kvm_bridge_win.WindowsApplication._on_firewall(owner, failed)
            self.assertEqual(owner.firewall_note.property("vernier"), "note-fault")
            self.assertEqual(label(owner), "Review")
            owner._request_window_refresh.reset_mock()

            kvm_bridge_win.WindowsApplication._check_firewall(owner)
            self.assertEqual(owner.firewall_note.text(), "Reading Windows Firewall rules for Beamer…")
            self.assertNotIn("Checking", owner.firewall_note.text())
            self.assertEqual(owner.firewall_note.property("vernier"), "note")
            self.assertEqual(label(owner), "Checking")
            self.assertTrue(owner.firewall_button.isHidden())
            owner._request_window_refresh.assert_called_once_with()

            kvm_bridge_win.WindowsApplication._on_firewall(owner, ready)
            self.assertIn("lets your other computers reach Beamer", owner.firewall_note.text())
            self.assertEqual(owner.firewall_note.property("vernier"), "note")
            self.assertEqual(label(owner), "Ready")
            self.assertFalse(owner.firewall_button.isHidden())

            kvm_bridge_win.WindowsApplication._on_firewall(owner, missing)
            self.assertEqual(owner.firewall_note.property("vernier"), "note-amber")
            self.assertEqual(label(owner), "Review")
            self.assertNotIn("Checking", owner.firewall_note.text())
            self.assertEqual(owner._refresh_tray_state.call_count, 3)


if __name__ == "__main__":
    unittest.main()
