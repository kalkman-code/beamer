"""Exercise the full desktop QMenu with synthetic peers, links and audio devices."""

import json
import os
from pathlib import Path
import subprocess
import sys
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QStyleOptionMenuItem, QSystemTrayIcon

import app_config
import kvm_bridge_win as kvm
from core import audio_product, crossing_state, i18n, profiles, protocol, return_edge
from core.audio_approval import ApprovalState
from core.audio_page_model import PENDING_AUDIO_CAPTION
from core.tests.phone_features import phone_features
from core.tests import responder_harness as harness
from core.tests import waiting
from win_app.tests import test_tray_icon as fixture


SCENES = (
    "01-unpaired", "02-routing-enabled", "03-sending-muted", "04-both-directions-muted",
    "05-connected-destination-picker", "06-sending", "07-disconnected-destination",
    "08-paused-with-resume", "09-missing-output", "10-five-desktops",
    "11-incoming-with-saved-destination", "12-peer-refused", "13-refusal-with-audio-settings",
    "14-crossing-profiles", "15-german-long-desktop", "16-german-long-destination",
    "17-negotiated-refusal",
)


class TrayMenuQtTests(unittest.TestCase):
    scenes = {}
    viewport_clipped = {}

    @classmethod
    def tearDownClass(cls):
        folder = os.environ.get("BEAMER_TRAY_EVIDENCE_DIR")
        if not folder:
            return
        sha = os.environ.get("BEAMER_TRAY_SOURCE_SHA")
        if not sha:
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        geometry = {
            "version": 1,
            "source": {"sha": sha, "platform": f"{sys.platform}-Qt-{QApplication.platformName()}", "units": "px"},
            "expectedScenes": list(SCENES),
            "scenes": [cls.scenes[key] for key in SCENES if key in cls.scenes],
        }
        path = Path(folder)
        (path / "geometry.json").write_text(json.dumps(geometry, indent=2) + "\n", encoding="utf-8")
        (path / "viewport.json").write_text(json.dumps(cls.viewport_clipped, indent=2) + "\n", encoding="utf-8")

    def setUp(self):
        self.enterContext(phone_features())
        callback_errors = []
        self.enterContext(patch.object(sys, "excepthook", side_effect=lambda *error: callback_errors.append(
            "".join(traceback.format_exception(*error)))))
        self.addCleanup(self.assertEqual, callback_errors, [])
        self.addCleanup(i18n.install, i18n.language())
        i18n.install("de" if self._testMethodName == "test_translated_menu_fits_a_long_desktop_name" else "en")
        self.online = set()
        self.outbound = set()
        self.accepts = {}
        self.audio = dict(available=True, destinations=set(), outputs=[
            dict(id="headset", name="USB headset", available=True),
            dict(id="speakers", name="Desk speakers", available=True),
        ])
        from core.tests.audio_page_fixture import AudioFixture
        self.audio_service = AudioFixture()
        self.audio_service.configure = Mock()
        self.audio_service.close = Mock()
        self.audio_service.attach = Mock(return_value=None)
        self.audio_service.detach = Mock()
        with patch.object(QSystemTrayIcon, "setVisible"), patch("core.audio_service.AudioService", return_value=self.audio_service):
            fixture.TrayWindowTest.setUp(self)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.menu = self.window.tray_menu
        for menu in [self.menu, *self.menu.findChildren(QMenu)]:
            menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.enterContext(patch.object(self.window.sender, "peers_up", side_effect=lambda: list(self.outbound)))
        self.enterContext(patch.object(self.window.sender.links, "up", side_effect=lambda peer: peer in self.outbound))
        self.enterContext(patch.object(self.window.sender, "_accepts", self.accepts))
        self.enterContext(patch.object(self.window.server, "links", side_effect=lambda: set(self.online)))
        self.enterContext(patch.object(kvm.platform_parts, "WAYLAND", False))
        self.window._tray_refresh_timer.setInterval(30)

    def tearDown(self):
        self.menu.close()
        fixture.TrayWindowTest.tearDown(self)

    def saved(self):
        return app_config.load_settings(self.config)

    def save(self, *, peers=None, audio=None):
        settings = self.saved()
        if peers is not None:
            settings["peers"] = peers
        if audio is not None:
            settings["audio_follow"] = dict(audio_product.normalise(settings.get("audio_follow")), **audio)
        app_config.write_settings(self.config, settings)
        self.window._window_settings(force=True)

    def open_menu(self):
        self.assertFalse(self.menu.isVisible())
        # pop-up is the same menu entry point used by QSystemTrayIcon.
        self.menu.popup(QPoint(32, 32))
        self.app.processEvents()
        self.assertTrue(self.menu.isVisible())
        return self.menu

    def action(self, menu, caption):
        return next(action for action in menu.actions() if action.isVisible() and
                    (action.text() == caption or action.toolTip() == caption.replace("&&", "&")))

    def click(self, menu, caption):
        action = self.action(menu, caption)
        self.assertTrue(action.isEnabled(), caption)
        if not menu.rect().contains(menu.actionGeometry(action)):
            self.focus_action(menu, action)
        place = menu.actionGeometry(action)
        self.assertTrue(menu.rect().contains(place))
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, place.center())
        self.app.processEvents()
        return action

    def focus_action(self, menu, action):
        for _ in range(len(menu.actions()) + 1):
            if menu.activeAction() is action:
                break
            QTest.keyClick(menu, Qt.Key.Key_Down)
        self.assertIs(menu.activeAction(), action)
        self.assertTrue(menu.rect().contains(menu.actionGeometry(action)), action.text())

    def submenu(self, menu, caption):
        action = self.action(menu, caption)
        self.assertTrue(action.isEnabled(), caption)
        self.focus_action(menu, action)
        QTest.keyClick(menu, Qt.Key.Key_Right)
        self.app.processEvents()
        submenu = action.menu()
        self.assertTrue(submenu.isVisible(), caption)
        return submenu

    def capture(self, menu, label):
        style = menu.style()
        panel = style.pixelMetric(QStyle.PixelMetric.PM_MenuPanelWidth, None, menu)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_MenuHMargin, None, menu)
        rectangles = []
        below_viewport = []
        for index, action in enumerate(menu.actions()):
            if not action.isVisible() or action.isSeparator():
                continue
            allocation = menu.actionGeometry(action)
            self.assertGreaterEqual(allocation.left(), menu.rect().left(), action.text())
            self.assertLessEqual(allocation.right(), menu.rect().right(), action.text())
            option = QStyleOptionMenuItem()
            menu.initStyleOption(option, action)
            content = QSize(option.fontMetrics.horizontalAdvance(action.text().replace("&&", "&")),
                            option.fontMetrics.height())
            ideal = style.sizeFromContents(QStyle.ContentsType.CT_MenuItem, option, content, menu)
            self.assertGreaterEqual(allocation.width() + 1, ideal.width(), action.text())
            # QMenu has a native vertical scroller when the available display is short.
            if not menu.rect().contains(allocation):
                below_viewport.append(index)
                continue
            # QMenu paints its own labels. Capture their actual row allocation; style hints
            # separately check that it can hold the text and indicator. Separators have no label.
            rectangles.append({"id": f"row-{index}", "rect": [allocation.x(), allocation.y(),
                                                               allocation.width(), allocation.height()]})
        folder = os.environ.get("BEAMER_TRAY_EVIDENCE_DIR")
        if folder:
            path = Path(folder)
            path.mkdir(parents=True, exist_ok=True)
            self.assertTrue(menu.grab().save(str(path / f"{label}.png")))
            self.viewport_clipped[label] = below_viewport
            self.scenes[label] = {"id": label, "containers": [{"id": "menu", "minInset": panel + margin,
                "rect": [0, 0, menu.width(), menu.height()], "texts": rectangles}]}

    def test_pending_tray_callbacks_do_not_use_widgets_after_shutdown_begins(self):
        with patch.object(self.window, "_closing", True), \
                patch.object(self.window, "_window_settings") as read, \
                patch.object(self.window, "_drive_status") as status:
            self.window._open_tray_menu()
            self.window._refresh_tray_menu()
            self.window._refresh_tray_state()
        read.assert_not_called()
        status.assert_not_called()
        self.assertFalse(self.window._tray_refresh_timer.isActive())

    def test_audio_tray_has_one_switch_and_current_status(self):
        self.save(peers=[], audio=dict(hear_controlled=False))
        menu = self.open_menu()
        self.assertEqual(self.window.audio_status_action.text(), 'Sound from other computers is off')
        self.assertFalse(self.action(menu, 'Hear the computer you control').isChecked())
        self.click(menu, 'Hear the computer you control')
        self.assertTrue(self.saved()['audio_follow']['hear_controlled'])
        menu = self.open_menu()
        self.assertEqual(self.window.audio_status_action.text(), 'Pair a computer to hear its sound')
        self.assertTrue(self.action(menu, 'Hear the computer you control').isChecked())
        self.capture(menu, 'audio-simplified')

    def test_refused_save_restores_the_native_hearing_switch(self):
        self.save(peers=[], audio=dict(hear_controlled=True))
        with patch.object(self.window, '_save_audio_follow', return_value=False):
            self.click(self.open_menu(), 'Hear the computer you control')
        self.menu.close()
        self.assertTrue(self.action(self.open_menu(), 'Hear the computer you control').isChecked())

    def test_five_desktops_deduplicate_links_and_keep_return_on_wayland(self):
        peers = [bytes([index + 13]) * 16 for index in range(5)]
        entries = [harness.entry(peer, f"Computer {index}", token=harness.token(index + 10))
                   for index, peer in enumerate(peers)]
        self.save(peers=entries)
        keys = [entry["id"] for entry in entries]
        self.outbound.update(peers[:2])
        self.online.update(peers[1:3])
        self.accepts.update(dict.fromkeys(peers[:2], True))
        with patch.object(kvm.platform_parts, "WAYLAND", True), \
                patch.object(type(self.window.sender), "redirecting", new_callable=PropertyMock, return_value=True), \
                patch.object(type(self.window.sender), "owner", new_callable=PropertyMock, return_value=peers[0]), \
                patch.object(self.window.sender, "set_redirecting") as return_home, \
                patch.object(self.window.sender, "go") as send:
            menu = self.open_menu()
            self.assertEqual(self.window.connection_action.text(), "3 of 5 computers connected")
            actions = menu.actions()
            self.assertLess(actions.index(self.window.bring_back_action), actions.index(self.window.send_input_menu.menuAction()))
            self.assertTrue(self.window.send_input_menu.menuAction().isVisible())
            self.assertFalse(self.window.send_input_menu.menuAction().isEnabled())
            self.assertNotIn(keys[0], self.window.machine_actions)
            computers = self.submenu(menu, "Computers")
            self.assertTrue(self.action(computers, "Computer 4 · Offline").isEnabled())
            computers.close()
            self.click(menu, "Bring input back")
            return_home.assert_called_once_with(False)
            send.assert_not_called()
        self.capture(self.open_menu(), "10-five-desktops")

    def test_tray_status_tracks_live_sound_and_the_first_crossing(self):
        key = protocol.id_text(harness.B)
        self.save(peers=[harness.entry(harness.B, 'Studio PC')])
        self.audio_service.offer = (key, object())
        self.assertIsNotNone(self.open_menu())
        self.assertEqual(self.window.audio_status_action.text(), 'Hear Studio PC here?')
        self.audio_service.offer = None
        self.menu.close()
        self.audio_service.active()
        self.audio_service.fixture_model['peer'] = key
        self.assertIsNotNone(self.open_menu())
        self.assertEqual(self.window.audio_status_action.text(), 'Studio PC’s sound plays here')

    def test_tray_offers_and_dispatches_resume_for_paused_per_computer_route(self):
        key = protocol.id_text(harness.B)
        self.save(peers=[harness.entry(harness.B, 'Studio PC')],
                  audio=audio_product.set_local_route(dict(hear_controlled=False), key))
        self.audio_service.switch_model['paused'] = True

        def do_resume():
            self.audio_service.calls.append(('resume',))
            self.audio_service.switch_model['paused'] = False

        self.audio_service.resume = do_resume
        menu = self.open_menu()
        self.assertEqual(self.window.audio_status_action.text(), 'Audio is paused')
        resume_action = self.action(menu, 'Resume audio')
        self.assertTrue(resume_action.isEnabled())
        self.assertFalse(resume_action.isCheckable())
        self.click(menu, 'Resume audio')
        self.assertEqual(self.audio_service.calls, [('resume',)])
        self.menu.close()
        menu = self.open_menu()
        self.assertFalse(any(a.isVisible() and a.text() == 'Resume audio' for a in menu.actions()))

    def test_connected_peer_requires_remote_input_permission(self):
        entries = [harness.entry(harness.B, "Studio PC"), harness.entry(harness.C, "Laptop")]
        self.save(peers=entries)
        self.outbound.update((harness.B, harness.C))
        self.accepts.update({harness.B: True, harness.C: False})
        with patch.object(self.window.sender, "go") as send:
            choices = self.submenu(self.open_menu(), "Send input")
            declined = self.action(choices, "Laptop is unavailable")
            self.assertFalse(declined.isEnabled())
            self.window._send_tray_input(entries[1]["id"])
            send.assert_not_called()
            self.accepts[harness.C] = True
            self.assertTrue(QSignalSpy(self.window._tray_refresh_timer.timeout).wait(waiting.HANG_SECONDS * 1000))
            self.app.processEvents()
            self.assertIs(self.action(choices, "Send input to Laptop"), declined)
            self.click(choices, "Send input to Laptop")
            send.assert_called_once_with(harness.C)

    def test_translated_menu_fits_a_long_desktop_name(self):
        key = protocol.id_text(harness.B)
        name = "Édition & Höhenwerkstatt, Schnittplatz am oberen Ende der Halle"
        self.save(peers=[harness.entry(harness.B, name)], audio=dict(enabled=True, destination=key))
        self.online.add(harness.B)
        self.outbound.add(harness.B)
        self.accepts[harness.B] = True
        self.audio_service.active()
        self.audio_service.fixture_model['peer'] = key
        menu = self.open_menu()
        self.capture(menu, "15-german-long-desktop")
        last_action = menu.actions()[-1]
        if not menu.rect().contains(menu.actionGeometry(last_action)):
            self.focus_action(menu, last_action)
        self.assertIn(name.split('&')[0].strip(), self.window.audio_status_action.text())

    def test_profile_selection_and_page_shortcuts_keep_stable_destinations(self):
        settings = self.saved()
        settings = crossing_state.set_same_ways(settings, True, platform="pc", now=100)["settings"]
        settings = crossing_state.new_profile(settings, "Sofa", platform="pc", now=101)["settings"]
        app_config.write_settings(self.config, settings)
        menu = self.open_menu()
        choices = self.submenu(menu, self.window.profile_menu.title())
        self.capture(choices, "14-crossing-profiles")
        to_desk = settings["crossing_desk"]["active"]["value"] != profiles.DESK_ID
        self.click(choices, "Desk" if to_desk else "Sofa")
        active = self.saved()["crossing_desk"]["active"]["value"]
        self.assertNotEqual(active, settings["crossing_desk"]["active"]["value"])

        peer = protocol.id_text(harness.B)
        self.save(peers=[harness.entry(harness.B, "Desk PC")])
        self.audio_service.states[peer] = ApprovalState('incoming', request='pending')
        request = self.click(self.open_menu(), i18n.tr(PENDING_AUDIO_CAPTION))
        self.assertFalse(request.icon().isNull())
        self.assertEqual(self.window._page, "audio")
        self.assertEqual(self.window.audio_page.automatic.approval_title.text(), 'Waiting for your answer')
        self.assertIs(self.window.input_menu.parentWidget(), self.menu)
        self.assertIs(self.window.profile_menu.parentWidget(), self.menu)
        # A top-level audio action must still be reachable through the same Qt object.
        for key, action, _, _ in self.window._tray_audio_actions.entries:
            with self.subTest(audio_action=key):
                self.assertIn(action, self.menu.actions())
                self.assertIs(action.parent(), self.menu)
        self.click(self.open_menu(), "Open Mobile")
        self.assertEqual(self.window._page, "mobile")

    def test_open_crossing_map_exposes_the_existing_per_screen_lock(self):
        own = self.saved()["machine_id"]
        with patch.object(self.window, "_own_displays", return_value={"0": return_edge.Rect(0, 0, 1920, 1080)}):
            self.click(self.open_menu(), "Open Crossing Map")
            self.assertEqual(self.window._page, "crossing")
            advanced = self.window.crossing_page.advanced_edges_switch
            self.assertTrue(advanced.isVisible())
            if not advanced.isChecked():
                QTest.mouseClick(advanced, Qt.MouseButton.LeftButton)
                self.app.processEvents()
            self.assertTrue(advanced.isChecked())
            edit = self.window.crossing_page.segment_bar.edit_button
            self.window.crossing_page.scroll.ensureWidgetVisible(edit)
            self.app.processEvents()
            self.assertTrue(edit.isVisible())
            self.assertTrue(edit.isEnabled())
            QTest.mouseClick(edit, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            padlock = self.window._easy_edge_popover.item_buttons["lock"]
            self.assertTrue(padlock.isVisible())
            self.assertTrue(padlock.isEnabled())
            self.assertFalse(profiles.screen_locked(self.saved(), own, "0"))
            QTest.mouseClick(padlock, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertTrue(profiles.screen_locked(self.saved(), own, "0"))


if __name__ == "__main__":
    unittest.main()
