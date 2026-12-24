"""Synthetic consent controls; one offscreen module, with no build or install."""

import copy
import unittest

import AppKit

from group_controls import GroupControls


class Runtime:
    def __init__(self):
        self.calls = []
        self.data = {"enabled": True, "groups": [{"id": "group", "name": "Synthetic group", "members": [
            {"id": "member", "name": "Synthetic member", "platform": "macos"},
            {"id": "target", "name": "Synthetic target", "platform": "windows"}], "pending_removals": 1}],
            "peers": [{"id": "member", "name": "Synthetic member", "available": True}],
            "pending": [{"id": "request-one", "group": "Synthetic group", "kind": "intro", "name": "Synthetic member",
                "detail": "Synthetic member may drive Synthetic target; reverse input is off."}]}

    def view(self):
        return copy.deepcopy(self.data)

    def unreconciled(self, entry):
        return False

    def call(self, method, *args, **kwargs):
        self.calls.append((method, args, kwargs))


class GroupControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.runtime = Runtime()
        self.control = GroupControls(self.runtime)
        self.control.group.value = "group"
        self.control.refresh(force=True)
        self.control.member.value = "member"
        self.control.target.value = "target"

    def test_removal_confirmation_remains_bound_to_named_member(self):
        self.control._remove()
        self.assertEqual([], self.runtime.calls)
        self.control.member.value = "target"
        self.control._confirm_remove()
        self.assertEqual(("remove", ("group", "member"), {}), self.runtime.calls[-1])

    def test_privacy_refreshes_a_pending_confirmation_without_changing_its_target(self):
        self.runtime.data["peers"][0]["name"] = "fixture-group-member.example"
        self.runtime.data["pending"][0]["detail"] = "fixture-group-member.example can control fixture-local.example."
        self.control.own_name = lambda: "fixture-local.example"
        self.control.refresh()
        self.control._remove()
        self.assertIn("fixture-group-member.example", self.control.confirm.view.title())

        self.control.hide_addresses = lambda: True
        self.control.refresh()
        self.assertIn("Computer 1", self.control.confirm.view.title())
        self.assertNotIn("fixture-group-member.example", self.control.confirm.view.title())
        detail = self.control.pending.arrangedSubviews()[0].stringValue()
        self.assertNotIn("fixture-group-member.example", detail)
        self.assertNotIn("fixture-local.example", detail)
        self.control.member.value = "target"
        self.control._confirm_remove()
        self.assertEqual(("remove", ("group", "member"), {}), self.runtime.calls[-1])

    def test_restore_button_sends_one_bound_restore_approval(self):
        self.control.restore.view.performClick_(None)
        self.assertEqual([("restore_member", ("group", "member"), {})], self.runtime.calls)
        self.assertIn("Missing permission records stay off", self.control.restore_note.text)

    def test_join_uses_all_group_desktops_and_the_visible_directions(self):
        self.control.forward.value = True
        self.control.reverse.value = False
        self.control._offer()
        self.assertEqual([('join_group', ('group', 'member'), {'forward': True, 'reverse': False})],
                         self.runtime.calls)

    def test_local_desktop_is_not_a_member_or_target_choice(self):
        self.runtime.data['self_id'] = 'target'
        self.control.refresh(force=True)
        self.assertNotIn('target', [ident for ident, _ in self.control.target.choices])

    def test_same_named_devices_keep_distinct_native_menu_entries(self):
        for item in self.runtime.data['groups'][0]['members'] + self.runtime.data['peers']:
            item['name'] = 'Synthetic desktop'
        self.control.refresh(force=True)
        self.assertEqual(len(self.control.member.choices), self.control.member.popup.numberOfItems())
        for ident in ('member', 'target'):
            self.control.member.value = ident
            self.assertEqual(ident, self.control.member.value)

    def test_join_reads_and_renders_offscreen_at_narrow_and_wide_widths(self):
        import os
        from pathlib import Path
        from mac_app.tests.test_window_geometry import offscreen_control_window
        from mac_app.tests.design_offscreen import capture, settle
        control = offscreen_control_window(computers=5, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        import theme
        control.window.setAppearance_(theme.appearance_named(True))
        group = control.panel.groups
        control.controller.book.group_runtime = self.runtime
        group.runtime = self.runtime
        group.refresh(force=True)
        group.group.value = 'group'
        group.refresh(force=True)
        group.member.value = 'member'
        self.assertTrue(control.sidebar.rows['computers'][1].accessibilityPerformPress())
        self.assertFalse(control.groups_more.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.groups_more.is_open)
        control.groups_more.set_open(True)
        section = control.computer_settings_panels['groups']
        self.assertFalse(section.view.isHiddenOrHasHiddenAncestor())
        for width in (640, 960):
            with self.subTest(width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                for label in (group.note, group.join_note, group.restore_note):
                    rect = label.view.convertRect_toView_(label.view.bounds(), section.body)
                    self.assertGreater(rect.size.width, 0)
                    self.assertGreaterEqual(rect.origin.x, -0.5)
                    self.assertLessEqual(rect.origin.x + rect.size.width, section.body.bounds().size.width + 0.5)
                    needed = label.view.attributedStringValue().boundingRectWithSize_options_(
                        (label.view.bounds().size.width, 10000),
                        AppKit.NSStringDrawingUsesLineFragmentOrigin).size.height
                    self.assertGreaterEqual(label.view.bounds().size.height, needed - 0.5)
                for button in group.actions:
                    self.assertGreaterEqual(button.view.bounds().size.width,
                                            button.view.attributedTitle().size().width + 16)
                self.assertFalse(control.window.isVisible())
                destination = os.environ.get('GROUPPAIR_RENDER_DIR')
                if destination:
                    directory = Path(destination)
                    directory.mkdir(parents=True, exist_ok=True)
                    (directory / f'group-{width}.png').write_bytes(capture(group.view))
                    group.note.view.scrollRectToVisible_(group.note.view.bounds())
                    settle(control.window)
                    (directory / f'page-{width}.png').write_bytes(capture(control.window.contentView()))

    def test_restore_reads_and_fits_the_real_readiness_section_at_640_points(self):
        from mac_app.tests.test_window_geometry import offscreen_control_window
        from mac_app.tests.design_offscreen import settle
        control = offscreen_control_window(computers=5, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        group = control.panel.groups
        control.controller.book.group_runtime = self.runtime
        group.runtime = self.runtime
        group.refresh(force=True)
        control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        self.assertTrue(control.sidebar.rows['computers'][1].accessibilityPerformPress())
        self.assertFalse(control.groups_more.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.groups_more.is_open)
        control.groups_more.set_open(True)
        settle(control.window)
        section = control.computer_settings_panels['groups']
        self.assertFalse(section.view.isHiddenOrHasHiddenAncestor())
        for view in (group.restore.view, group.restore_note.view):
            view.scrollRectToVisible_(view.bounds())
            settle(control.window)
            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
            rect = view.convertRect_toView_(view.bounds(), section.body)
            self.assertGreater(rect.size.width, 0)
            self.assertGreaterEqual(rect.origin.x, -0.5)
            self.assertLessEqual(rect.origin.x + rect.size.width, section.body.bounds().size.width + 0.5)
        words = group.restore_note.view.attributedStringValue()
        needed = words.boundingRectWithSize_options_((group.restore_note.view.bounds().size.width, 10000),
            AppKit.NSStringDrawingUsesLineFragmentOrigin).size.height
        self.assertGreaterEqual(group.restore_note.view.bounds().size.height, needed - 0.5)
        self.assertTrue(group.restore_note.text.startswith('Pair again with one trusted computer.'))

    def test_pending_approval_binds_exact_request_and_directions_are_explicit(self):
        self.assertIn("reverse input is off", self.runtime.view()["pending"][0]["detail"])
        self.control._pending_buttons[0].target.fire_(None)
        self.assertEqual(("approve", ("request-one",), {}), self.runtime.calls[-1])
        self.control.forward.value = False
        self.control.reverse.value = True
        self.control._introduce()
        self.assertEqual(("introduce", ("group", "member", "target"), {"forward": False, "reverse": True}),
                         self.runtime.calls[-1])

    def test_unavailable_peer_cannot_start_group_setup(self):
        self.runtime.data["peers"][0]["available"] = False
        self.control._offer()
        self.assertEqual([], self.runtime.calls)
        self.assertIn("unavailable", self.control.feedback.text)

    def test_unavailable_key_store_hides_all_grant_controls(self):
        self.runtime.data = {"enabled": False, "reason": "Synthetic protected storage unavailable"}
        self.control.refresh()
        self.assertTrue(self.control.form.isHidden())

    def test_summary_pluralises_members_and_pending_removals_independently(self):
        for members in (0, 1, 2):
            for pending in (0, 1, 2):
                with self.subTest(members=members, pending=pending):
                    self.runtime.data["groups"][0].update(
                        members=[{"id": str(i), "name": str(i)} for i in range(members)],
                        pending_removals=pending)
                    self.control.refresh(force=True)
                    self.assertEqual(self.control.summary.text,
                                     f"Synthetic group: {members} member" + ("" if members == 1 else "s") +
                                     f"; {pending} removal" + ("" if pending == 1 else "s") + " pending")
        self.assertEqual(self.runtime.calls, [])


if __name__ == "__main__":
    unittest.main()
