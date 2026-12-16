"""Native first-run card checks in a separate process."""
import base64
import copy
import unittest
from unittest import mock

from mac_app.tests.test_machines_panel import Base, entry
from mac_app.tests.design_offscreen import settle
from mac_app.tests.test_window_geometry import kvm_bridge_app


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


class FlatPagesNativeTests(Base):
    def computers(self, count):
        for peer in list(self.store.current()["peers"]):
            self.store.remove_peer(peer["token"])
        for number in range(count):
            ident = base64.urlsafe_b64encode(bytes([number + 10]) * 16).decode().rstrip("=")
            token = base64.urlsafe_b64encode(bytes([number + 100]) * 32).decode().rstrip("=")
            self.store.add_peer(entry(ident, token, f"Synthetic computer {number + 1}", host_pinned=False))
        self.window.peers_changed()
        self.window._select_page("computers")
        self.panel.refresh()

    def click(self, button):
        view = button.view
        self.assertTrue(kvm_bridge_app.AppKit.NSApp.sendAction_to_from_(view.action(), view.target(), view))
        settle(self.window.window)

    def test_all_four_computer_states_can_open_controls_at_640_and_wide(self):
        for count, pairing in ((0, False), (1, False), (5, False), (1, True), (5, True)):
            self.computers(count)
            if self.panel.open:
                self.click(self.panel.pair_button)
            if pairing:
                self.click(self.panel.pair_button)
            for width in (640, 1728):
                self.window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                self.window.windowDidResize_(None)
                settle(self.window.window)
                self.assertEqual(len(self.rows()), count)
                self.assertEqual(self.panel.sheet.view.isHidden(), not pairing)
                for more in self.panel.computer_more.values():
                    more.set_open(True)
                settle(self.window.window)
                for row in self.rows():
                    controls = {(getattr(view, "focus_id", None) or (None, None))[1]: view for view in walk(row)}
                    for key in ("in_use", "send_input", "host_pinned", "directions", "left_out", "remove"):
                        self.assertIn(key, controls)
                        self.assertFalse(controls[key].isHiddenOrHasHiddenAncestor())
                        frame = controls[key].convertRect_toView_(controls[key].bounds(), row)
                        self.assertGreater(frame.size.width, 0)
                        self.assertGreaterEqual(frame.origin.x, -1)
                        self.assertLessEqual(frame.origin.x + frame.size.width, row.bounds().size.width + 1)
                    self.assertNotIn("drives", controls)
                    self.assertNotIn("driven", controls)
                    directions = controls["directions"]
                    self.assertEqual(directions.numberOfItems(), 4)
                    self.assertEqual([directions.itemTitleAtIndex_(index) for index in range(4)],
                                     ["Both directions", "This Mac drives it", "It drives this Mac", "Neither direction"])
                    self.assertEqual(directions.indexOfSelectedItem(), 0)
            self.assertFalse(self.window.window.isVisible())

    def test_each_direction_choice_survives_page_return_refresh_and_saved_reload(self):
        self.computers(1)
        token = self.store.current()["peers"][0]["token"]
        self.window.direction_handler = lambda token, **change: self.store.set_peer(token, **change)
        for index, (send, allow_drive) in enumerate(((True, True), (True, False), (False, True), (False, False))):
            with self.subTest(index=index):
                directions = self.panel._computer_direction_controls[token][0]
                directions.selectItemAtIndex_(index)
                self.assertTrue(kvm_bridge_app.AppKit.NSApp.sendAction_to_from_(
                    directions.action(), directions.target(), directions))
                self.assertEqual((self.store.current()["peers"][0]["send"],
                                  self.store.current()["peers"][0]["allow_drive"]), (send, allow_drive))
                self.window._select_page("readiness")
                self.window._select_page("computers")
                self.store.load()
                self.panel.invalidate()
                self.panel.refresh()
                self.assertEqual(self.panel._computer_direction_controls[token][0].indexOfSelectedItem(), index)

    def test_pin_edit_survives_page_change_refresh_and_saved_reload(self):
        self.computers(1)
        token = self.store.current()["peers"][0]["token"]
        self.window.direction_handler = lambda token, **change: self.store.set_peer(token, **change)
        pin = next(view for view in walk(self.rows()[0]) if getattr(view, "focus_id", None) == (token, "host_pinned"))
        pin.press()
        self.assertTrue(self.store.current()["peers"][0]["host_pinned"])
        self.window._select_page("readiness")
        self.window._select_page("computers")
        with mock.patch.object(kvm_bridge_app, "accessibility_granted", return_value=True), mock.patch.object(
                kvm_bridge_app, "input_monitoring_granted", return_value=True):
            self.window.refresh()
        self.store.load()
        self.panel.invalidate()
        self.panel.refresh()
        pin = next(view for view in walk(self.rows()[0]) if getattr(view, "focus_id", None) == (token, "host_pinned"))
        self.assertEqual(pin.accessibilityValue(), 1)

    def test_readiness_areas_stay_open_after_refresh_without_writing(self):
        self.window._select_page("readiness")
        before = copy.deepcopy(self.store.current())
        for section in self.window.page_sections["readiness"]:
            self.assertTrue(section.is_open)
        self.assertNotIn("readiness", self.window.capability_ledgers)
        self.assertEqual(tuple(self.window.readiness_modules), ("access", "link"))
        for view in self.window.readiness_modules.values():
            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        with mock.patch.object(kvm_bridge_app, "accessibility_granted", return_value=False), mock.patch.object(
                kvm_bridge_app, "input_monitoring_granted", return_value=False):
            self.window.refresh()
        for view in self.window.readiness_modules.values():
            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(self.store.current(), before)
        self.assertFalse(hasattr(self.window, "setup_pair"))


if __name__ == "__main__":
    unittest.main()
