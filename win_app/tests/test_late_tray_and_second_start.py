import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_save_failure_shown as fixture
import kvm_bridge_win as kvm


class LateTray(fixture.SaveFailureShown):
    def setUp(self):
        self.available = False
        self.asked = []
        self.enterContext(patch.object(kvm.QSystemTrayIcon, "isSystemTrayAvailable",
                                       side_effect=lambda: self.asked.append(1) or self.available))
        super().setUp()
        self.enterContext(patch.object(kvm.sys, "platform", "linux"))

    def look(self):
        self.window._tray_check_at = float("-inf")
        self.window._find_late_tray()

    def test_a_tray_that_appears_later_gets_the_icon_menu_and_switches(self):
        window = self.window
        self.assertFalse(window.tray_shown())
        self.look()
        first = window.tray
        self.assertFalse(window.tray_switch.isEnabled())
        self.available = True
        self.look()
        self.assertIsNot(window.tray, first)
        self.assertTrue(window.tray_shown())
        self.assertTrue(window.tray.isVisible())
        self.assertFalse(window.tray.icon().isNull())
        self.assertIs(window.tray.contextMenu(), window.tray_menu)
        self.assertTrue(window.tray_switch.isEnabled())
        self.assertTrue(window.tray_response_switch.isEnabled())
        self.assertEqual(window.app_setting_rows["Show in tray"].help.text(),
                         "With the tray hidden, closing Settings quits Beamer.")
        self.assertTrue(kvm._keeps_running_on_close(window.tray))
        with patch.object(window, "show_window") as shown:
            window.tray.activated.emit(kvm.QSystemTrayIcon.ActivationReason.Trigger)
        shown.assert_called_once_with()
        found = window.tray
        self.look()
        self.assertIs(window.tray, found)

    def test_it_looks_only_every_few_seconds_and_stops_once_found(self):
        self.look()
        count = len(self.asked)
        for _ in range(20):
            self.window._find_late_tray()
        self.assertEqual(len(self.asked), count)
        self.available = True
        self.look()
        count = len(self.asked)
        self.look()
        self.assertEqual(len(self.asked), count)


for name in [name for name in dir(fixture.SaveFailureShown) if name.startswith("test_")]:
    setattr(LateTray, name, None)


class SecondStart(unittest.TestCase):
    def start(self, *, hidden=False, shown=False, freed=False):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-second-"))
        config = Path(folder) / "settings.json"
        config.write_text("{}")
        arguments = SimpleNamespace(config=config, hidden=hidden, relaunched=False, identify_x11=None,
                                    node_qualify=None, node_relaunch=False, task_start=False)
        waited = Mock(return_value=Mock() if freed else None)
        with patch.object(kvm, "parse_args", return_value=arguments), \
                patch.object(kvm, "prepare_windows_startup"), \
                patch.object(kvm, "_claim_instance", return_value=None), \
                patch.object(kvm, "_claim_instance_waiting", waited), \
                patch.object(kvm, "activate_existing_instance", return_value=shown), \
                patch.object(kvm, "configure_logging", side_effect=RuntimeError("Beamer starts")), \
                patch.object(kvm.sys, "platform", "linux"):
            try:
                kvm.main()
            finally:
                self.waited = waited.call_count

    def test_the_first_copy_answers_and_the_second_ends(self):
        self.start(shown=True)
        self.assertEqual(self.waited, 0)

    def test_a_hidden_start_beside_a_running_copy_ends_at_once(self):
        self.start(hidden=True)
        self.assertEqual(self.waited, 0)

    def test_a_copy_that_was_closing_is_replaced(self):
        with self.assertRaisesRegex(RuntimeError, "Beamer starts"):
            self.start(freed=True)

    def test_a_copy_that_never_answers_or_closes_ends_as_a_failure(self):
        with self.assertRaises(SystemExit) as stopped:
            self.start()
        self.assertEqual(stopped.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
