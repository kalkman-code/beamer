"""The Mac's notices go through UNUserNotificationCenter (beta.4 on three machines: a refused crossing
raised one through rumps' NSUserNotificationCenter, deprecated since macOS 11, and nothing showed;
Beamer was never in Notifications settings). Driven against a stand-in framework, so no test asks
this Mac for anything or puts a notification on screen."""

import logging
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import rumps

import notices
from kvm_bridge_app import TrayApp
from core import i18n, locale
from core import peerlist


class FakeContent:
    def __init__(self):
        self.title = self.body = None
        self.sound = None

    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def setTitle_(self, text):
        self.title = text

    def setBody_(self, text):
        self.body = text

    def setCategoryIdentifier_(self, category):
        self.category = category

    def setSound_(self, sound):
        self.sound = sound


class FakeRequest:
    @classmethod
    def requestWithIdentifier_content_trigger_(cls, ident, content, trigger):
        request = cls()
        request.ident, request.content, request.trigger = ident, content, trigger
        return request


class FakeCenter:
    def __init__(self):
        self.asked = []
        self.added = []
        self.delegate = None

    def setNotificationCategories_(self, categories):
        self.categories = categories

    def setDelegate_(self, delegate):
        self.delegate = delegate

    def requestAuthorizationWithOptions_completionHandler_(self, options, handler):
        self.asked.append(options)
        handler(True, None)

    def addNotificationRequest_withCompletionHandler_(self, request, handler):
        self.added.append(request)
        if handler is not None:
            handler(None)


class FakeFramework:
    UNAuthorizationOptionAlert = 1 << 2
    UNAuthorizationOptionSound = 1 << 1
    UNNotificationPresentationOptionBanner = 16
    UNNotificationPresentationOptionList = 8
    UNNotificationPresentationOptionSound = 2
    UNNotificationActionOptionForeground = 4
    UNNotificationAction = SimpleNamespace(actionWithIdentifier_title_options_=lambda *args: args)
    UNNotificationCategory = SimpleNamespace(
        categoryWithIdentifier_actions_intentIdentifiers_options_=lambda name, *_args: name)
    UNMutableNotificationContent = FakeContent
    UNNotificationRequest = FakeRequest

    def __init__(self, center=None, fails=False):
        self.center = center or FakeCenter()
        self.fails = fails

        class Sound:
            @staticmethod
            def defaultSound():
                return "default"

        self.UNNotificationSound = Sound
        framework = self

        class Center:
            @staticmethod
            def currentNotificationCenter():
                if framework.fails:
                    # What the real call raises in a process that is not an app bundle (run from source).
                    raise RuntimeError("bundleProxyForCurrentProcess is nil")
                return framework.center

        self.UNUserNotificationCenter = Center


class NoticesTest(unittest.TestCase):
    def setUp(self):
        self.framework = FakeFramework()
        self.notices = notices.Notices(logging.getLogger("test-notices"), framework=lambda: self.framework)

    def test_settings_click_is_bound_to_the_matching_notice_and_runs_once(self):
        opened = mock.Mock()
        self.assertTrue(self.notices.post("Beamer", "Open settings", open_settings=opened))
        identifier = next(iter(self.notices._settings_actions))
        self.notices._activate("other", "com.apple.UNNotificationDefaultActionIdentifier")
        self.notices._activate(identifier, "beamer-audio-allow")
        opened.assert_not_called()
        for _ in range(2):
            self.notices._activate(identifier, "com.apple.UNNotificationDefaultActionIdentifier")
        opened.assert_called_once_with()

    def test_audio_notification_routes_only_the_matching_action_once(self):
        actions = []
        self.assertTrue(self.notices.post('Audio', 'Open Audio to answer.', audio_action=actions.append))
        note = self.framework.center.added[-1]
        self.assertEqual(note.content.category, 'beamer-audio-approval')
        activate = self.framework.center.delegate.activate
        activate('old-notification', 'beamer-audio-allow')
        activate(note.ident, 'beamer-audio-allow')
        activate(note.ident, 'beamer-audio-decline')
        self.assertEqual(actions, [True])

    def test_audio_notification_body_and_decline_dispatch_distinct_actions(self):
        actions = []
        for choice in ('com.apple.UNNotificationDefaultActionIdentifier', 'beamer-audio-decline'):
            self.assertTrue(self.notices.post('Audio', 'Answer in Beamer.', audio_action=actions.append))
            note = self.framework.center.added[-1]
            self.framework.center.delegate.activate(note.ident, choice)
        self.assertEqual(actions, [None, False])

    def test_asking_requests_alerts_and_sound_once(self):
        self.notices.ask()
        self.notices.ask()
        self.assertEqual(self.framework.center.asked,
                         [FakeFramework.UNAuthorizationOptionAlert | FakeFramework.UNAuthorizationOptionSound])

    def test_a_notice_shows_while_beamer_is_in_front_too(self):
        # macOS keeps a notice from the app in front out of sight unless its delegate asks to show it,
        # and Beamer's window is usually in front when a crossing is refused from its own page.
        self.notices.ask()
        shown = []
        self.framework.center.delegate.userNotificationCenter_willPresentNotification_withCompletionHandler_(
            self.framework.center, None, shown.append)
        self.assertEqual(shown, [FakeFramework.UNNotificationPresentationOptionBanner
                                 | FakeFramework.UNNotificationPresentationOptionList
                                 | FakeFramework.UNNotificationPresentationOptionSound])

    def test_a_notice_is_one_request_with_its_title_body_and_the_default_sound_and_no_trigger(self):
        self.assertTrue(self.notices.post("Can't cross to Laptop-PC", "It is being driven from Desk-PC."))
        self.assertTrue(self.notices.post("Second", "Another."))
        first, second = self.framework.center.added
        self.assertEqual((first.content.title, first.content.body, first.content.sound, first.trigger),
                         ("Can't cross to Laptop-PC", "It is being driven from Desk-PC.", "default", None))
        self.assertNotEqual(first.ident, second.ident)

    def test_us_notice_text_uses_american_spelling(self):
        with mock.patch.object(locale, "is_us_region", return_value=True):
            self.assertTrue(self.notices.post(i18n.tr("Cancelled"), i18n.tr("Colourful behaviour is a favourite.")))
        notice = self.framework.center.added[0].content
        self.assertEqual((notice.title, notice.body),
                         ("Canceled", "Colorful behavior is a favorite."))

    def test_posting_asks_first_when_nothing_has_asked_yet(self):
        self.notices.post("Title", "Body")
        self.assertEqual(len(self.framework.center.asked), 1)

    def test_run_from_source_with_no_bundle_a_notice_is_logged_and_never_raises(self):
        framework = FakeFramework(fails=True)
        quiet = notices.Notices(logging.getLogger("test-notices"), framework=lambda: framework)
        with self.assertLogs("test-notices", level="INFO") as said:
            self.assertFalse(quiet.post("Title", "Body"))
            quiet.ask()
        self.assertTrue(any("Title" in line for line in said.output))

    def test_the_real_framework_is_the_default_and_names_what_the_notices_use(self):
        framework = notices.user_notifications()
        for name in ("UNUserNotificationCenter", "UNMutableNotificationContent", "UNNotificationRequest",
                     "UNNotificationSound", "UNAuthorizationOptionAlert", "UNAuthorizationOptionSound"):
            self.assertTrue(hasattr(framework, name), name)


class _FakeTrayApp:
    _notify_user_main = TrayApp._notify_user_main
    _drive_status = TrayApp._drive_status

    def __init__(self):
        self.logger = logging.getLogger("test-notices-tray")
        self.controller = mock.Mock()
        self.controller.cfg.hide_addresses = True
        self.controller.cfg.input_mode = "both"
        self.controller.cfg.independent_sources = False
        self.notices = mock.Mock()
        self._refusal_notices = peerlist.RefusalThrottle()
        self._refresh_tray_state = mock.Mock()


class TrayNoticeTest(unittest.TestCase):
    def test_the_tray_app_posts_through_the_notices_not_rumps_with_addresses_hidden_as_set(self):
        fake = _FakeTrayApp()
        with mock.patch.object(rumps, "notification") as old, mock.patch("AppKit.NSBeep"):
            fake._notify_user_main("Can't cross to Bee", "Bee at 192.0.2.30 refused.")
        old.assert_not_called()
        title, body = fake.notices.post.call_args.args
        self.assertEqual(title, "Can't cross to Bee")
        self.assertNotIn("192.0.2.30", body)

    def test_repeated_refusals_update_the_tray_but_post_one_notice(self):
        for message in ("Can't cross to Bee: it is driving Sea.",
                        "Can't cross to Bee: another computer is driving it.",
                        "Can't cross to Bee: it is driving another computer."):
            with self.subTest(message=message):
                fake = _FakeTrayApp()
                with mock.patch.object(rumps, "notification") as old, mock.patch("AppKit.NSBeep"):
                    fake._notify_user_main("Beamer", message)
                    fake._notify_user_main("Beamer", message)
                old.assert_not_called()
                self.assertEqual(fake.notices.post.call_count, 1)
                self.assertEqual(fake._refresh_tray_state.call_count, 2)

    def test_tray_state_names_the_current_input_owner(self):
        fake = _FakeTrayApp()
        fake.controller.redirecting = True
        fake.controller.on_label = "Sea"
        fake.controller.driver = None
        self.assertEqual(fake._drive_status(), "Driving Sea")
        fake.controller.redirecting = False
        fake.controller.driver = object()
        fake.controller.driver_label = "Bee"
        self.assertEqual(fake._drive_status(), "Driven by Bee")
        fake.controller.driver = None
        self.assertEqual(fake._drive_status(), "Input on this Mac")

    def test_tray_state_names_the_selected_device(self):
        fake = _FakeTrayApp()
        fake.controller.redirecting = True
        fake.controller.on_label = "Sea"
        for mode, expected in (("keyboard", "Keyboard on Sea"), ("mouse", "Mouse on Sea")):
            fake.controller.cfg.input_mode = mode
            self.assertEqual(fake._drive_status(), expected)


if __name__ == "__main__":
    unittest.main()
