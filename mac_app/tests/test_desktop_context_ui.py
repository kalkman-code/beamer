"""Local privacy grants and the Mac's per-phone sharing controls."""

import copy
import json
import unittest
from unittest import mock

if not __package__:
    import automation_guard  # noqa: F401

from test_machines_panel import Base, FIRST, SECOND, SECOND_TOKEN, THIRD, THIRD_TOKEN, entry
from settings_store import SettingsError, SettingsStore
from core.tests.phone_features import phone_features


OFF = dict.fromkeys(("enabled", "window_titles", "media", "presentation", "notes"), False)


class DesktopContextActionTests(unittest.TestCase):
    def test_explicit_action_only_requests_the_enabled_category_once(self):
        import kvm_bridge_app as app

        grant = {**OFF, "media": True}
        tray = mock.Mock(_context_access_pending=False)
        tray.controller.book.peers.return_value = [{"token": SECOND_TOKEN, "desktop_context": grant}]
        native = mock.Mock()
        native.request_access.return_value = "granted"
        tray.desktop_context.adapter = app.DesktopContextAdapter(native=native)
        with mock.patch.object(app, "threading") as threads, mock.patch.object(app, "AppHelper") as callbacks:
            self.assertFalse(app.TrayApp._allow_context_apps(tray, SECOND_TOKEN))
            threads.Thread.assert_not_called()
            grant["enabled"] = True
            self.assertTrue(app.TrayApp._allow_context_apps(tray, SECOND_TOKEN))
            self.assertFalse(app.TrayApp._allow_context_apps(tray, SECOND_TOKEN))
            threads.Thread.return_value.start.assert_called_once_with()
            native.request_access.assert_not_called()
            threads.Thread.call_args.kwargs["target"]()
            self.assertEqual(native.request_access.call_args_list,
                             [mock.call("com.apple.Music"), mock.call("com.spotify.client")])
            native.frontmost.assert_not_called()
            callbacks.callAfter.assert_called_once()
            finish, result = callbacks.callAfter.call_args.args
            finish(result)
        self.assertFalse(tray._context_access_pending)
        tray.control_window.panel.context_access_result.assert_called_once_with(
            SECOND_TOKEN, {"com.apple.Music": "granted", "com.spotify.client": "granted"})


class DesktopContextSettingsTests(Base):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())

    def test_missing_and_corrupt_grants_fail_closed(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", port=0)
        settings = copy.deepcopy(self.store.current())
        self.assertEqual(settings["peers"][1]["desktop_context"], OFF)
        settings["peers"][1]["desktop_context"] = {
            "enabled": 1, "window_titles": "yes", "media": True,
            "presentation": False, "notes": True, "unknown": True,
        }
        self.store.save_settings(settings)
        expected = {**OFF, "media": True}
        self.assertEqual(SettingsStore(self.store.path).current()["peers"][1]["desktop_context"], expected)

    def test_hand_edited_grants_normalise_without_truthy_values(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", port=0)
        for corrupt in (None, [], "enabled", {"enabled": 0, "notes": True, "private": True}):
            settings = copy.deepcopy(self.store.current())
            settings["peers"][1]["desktop_context"] = corrupt
            self.store.path.write_text(json.dumps(settings), encoding="utf-8")
            grant = SettingsStore(self.store.path).current()["peers"][1]["desktop_context"]
            self.assertEqual(grant, OFF)
            self.assertTrue(all(type(value) is bool for value in grant.values()))

    def test_grants_are_local_to_one_peer_and_removed_with_pairing(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", port=0)
        grant = self.store.set_peer_desktop_context(FIRST, enabled=True, presentation=True, notes=True)
        self.assertTrue(grant["notes"])
        self.assertEqual(self.store.current()["peers"][0]["desktop_context"], OFF)
        self.store.set_peer_desktop_context(FIRST, presentation=False)
        self.assertFalse(self.store.current()["peers"][1]["desktop_context"]["notes"])
        self.store.remove_peer(SECOND_TOKEN)
        self.store.add_peer(entry(SECOND, SECOND_TOKEN, "Pocket", platform="ios", port=0))
        self.assertEqual(self.store.current()["peers"][1]["desktop_context"], OFF)

    def test_setter_rejects_unknown_fields_non_booleans_and_removed_peers(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="android", port=0)
        before = self.store.path.read_bytes()
        for choices in ({"enabled": 1}, {"notes": "true"}, {"all": True}, {}):
            with self.assertRaises(SettingsError):
                self.store.set_peer_desktop_context(FIRST, **choices)
        with self.assertRaises(SettingsError):
            self.store.set_peer_desktop_context(SECOND, enabled=True)
        self.assertEqual(self.store.path.read_bytes(), before)


class DesktopContextPanelTests(Base):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())

    def controls(self, token):
        phone = self.panel._context_peer(token) is not None
        page = "mobile" if phone else "computers"
        self.window._select_page(page)
        root = self.panel.phone_list if phone else self.panel.list
        self.window.window.contentView().layoutSubtreeIfNeeded()
        self.assertIs(root.window(), self.window.window)
        self.assertFalse(root.isHiddenOrHasHiddenAncestor())
        result = {}
        pending = [root]
        while pending:
            view = pending.pop()
            ident = getattr(view, "focus_id", None)
            if ident and ident[0] == token:
                result[ident[1]] = view
            pending.extend(view.subviews())
        return result

    def test_phone_controls_default_off_and_notes_require_presentation(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", port=0)
        self.panel._toggle_directions(SECOND_TOKEN)
        controls = self.controls(SECOND_TOKEN)
        self.assertFalse(controls["context_notes"].enabled)
        self.assertFalse(controls["context_media"].enabled)
        for field in OFF:
            self.assertEqual(controls["context_" + field].accessibilityValue(), 0)
            self.assertIn("Pocket", controls["context_" + field].accessibilityLabel())
        self.assertNotIn("context_enabled", self.controls(self.store.current()["peers"][0]["token"]))

    def test_switch_calls_only_the_local_privacy_handler(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="android", port=0)
        self.panel._toggle_directions(SECOND_TOKEN)
        self.window.desktop_context_handler = mock.Mock()
        self.panel._desktop_context(SECOND_TOKEN, enabled=True)
        self.window.desktop_context_handler.assert_called_once_with(SECOND_TOKEN, enabled=True)
        self.assertEqual(self.directions, [])

    def test_app_access_requires_separate_explicit_action(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", port=0)
        self.panel._toggle_directions(SECOND_TOKEN)
        self.window.desktop_context_access_handler = mock.Mock()
        self.panel.refresh()
        self.window.desktop_context_access_handler.assert_not_called()
        self.panel._context_access(SECOND_TOKEN)
        self.window.desktop_context_access_handler.assert_called_once_with(SECOND_TOKEN)

    def test_saved_grants_invalidate_the_row_without_showing_titles_or_notes(self):
        self.pair(FIRST, SECOND_TOKEN, "Pocket", platform="ios", port=0)
        self.panel._toggle_directions(SECOND_TOKEN)
        self.store.set_peer_desktop_context(FIRST, enabled=True, presentation=True, notes=True)
        self.panel.refresh()
        controls = self.controls(SECOND_TOKEN)
        self.assertEqual(controls["context_enabled"].accessibilityValue(), 1)
        self.assertTrue(controls["context_notes"].enabled)

    def test_phone_cards_fill_panel_width_with_all_switches_on_and_explain_waiting_and_screen_view(self):
        self.pair(FIRST, SECOND_TOKEN, "iPhone", platform="ios", port=0)
        self.pair(SECOND, THIRD_TOKEN, "Pixel 10a", platform="android", port=0)
        self.store.set_peer_desktop_context(
            FIRST, enabled=True, window_titles=True, media=True, presentation=True, notes=True,
        )
        self.panel.context_access_result(SECOND_TOKEN, {})
        self.window._select_page("mobile")
        for width in (640, 1024):
            self.window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            self.window.windowDidResize_(None)
            self.panel.refresh()
            self.window.window.contentView().layoutSubtreeIfNeeded()
            cards = list(self.panel.phone_list.arrangedSubviews())
            self.assertEqual(len(cards), 2)
            panel_width = self.panel.phone_list.bounds().size.width
            from grouped_settings import G
            section = self.window.mobile_workbench._grouped_panels[0]
            available_width = section.panel.bounds().size.width - 2 * G["option_inset"]
            self.assertGreater(available_width, 0)
            self.assertAlmostEqual(panel_width, available_width, delta=1)
            frame = self.panel.phone_list.convertRect_toView_(self.panel.phone_list.bounds(), section.panel)
            self.assertAlmostEqual(frame.origin.x, G["option_inset"], delta=1)
            self.assertAlmostEqual(section.panel.bounds().size.width - frame.origin.x - frame.size.width,
                                   G["option_inset"], delta=1)
            for card in cards:
                self.assertAlmostEqual(card.bounds().size.width, panel_width, delta=1)
            controls = self.controls(SECOND_TOKEN)
            self.assertLess(controls["context_access"].bounds().size.width, panel_width - 100)
            for control in controls.values():
                self.assertFalse(control.isHiddenOrHasHiddenAncestor())
                rect = control.convertRect_toView_(control.bounds(), cards[0])
                self.assertGreater(rect.size.width, 0)
                self.assertGreater(rect.size.height, 0)
                self.assertGreaterEqual(rect.origin.x, -1)
                self.assertGreaterEqual(rect.origin.y, -1)
                self.assertLessEqual(rect.origin.x + rect.size.width, panel_width + 1)
                self.assertLessEqual(rect.origin.y + rect.size.height, cards[0].bounds().size.height + 1)
        texts = self.texts(cards[0])
        self.assertIn("Waiting for iPhone to connect. Open Beamer Pocket on the phone to connect.", texts)
        self.assertNotIn("Shares Beamer Pocket only, after approval on your iPhone.", texts)
        with mock.patch.object(self.window, "inbound_ids", return_value={FIRST}):
            self.panel.refresh()
            self.window.window.contentView().layoutSubtreeIfNeeded()
            connected_texts = self.texts(list(self.panel.phone_list.arrangedSubviews())[0])
        self.assertNotIn("Waiting for iPhone to connect. Open Beamer Pocket on the phone to connect.", connected_texts)
        self.assertNotIn("Shares Beamer Pocket only, after approval on your iPhone.", connected_texts)
