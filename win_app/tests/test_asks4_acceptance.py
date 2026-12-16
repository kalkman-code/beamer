"""Shared Qt paths with synthetic settings and offscreen QTest events."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from actions_on_fixture import actions_on_for
from shiboken6 import getCppPointer, isValid
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
from core import desk_zones, feature_flags, protocol, return_edge
import theme
import app_config
import test_winzone as crossing_fixture


class Asks4AcceptanceTests(unittest.TestCase):
    settle = crossing_fixture.WinzoneTests.settle

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def test_design_click_has_no_live_portals_and_rounds_pace(self):
        window = self.window
        QTest.mouseClick(window.sidebar._buttons["design"], Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(feature_flags.LIVE_PORTALS_ENABLED)
        self.assertFalse(hasattr(window, "portal_peek_settings"))
        ledger = window._page_ledgers["design"]
        self.assertNotIn("Live portals", [cap.title for _, cap in ledger._records])
        window._config.effect_pace = 1.7861673810840708
        ledger.refresh_states()
        section, capability = next(record for record in ledger._records if record[1].key == "effect-pace")
        self.assertEqual(capability.state_text(), "1.79× pace")
        # Grouped Design (3d35429a6) retired the register's pace chip; Playback shows the pace
        # through its length readout, which stays rounded.
        readout = window.length_readout
        self.assertTrue(section.isAncestorOf(readout))
        self.assertTrue(readout.isVisibleTo(ledger))
        self.assertRegex(readout.text(), r"^\d+\.\d{1,2} s$")
        self.assertIn("two_portals", window.glow_style_choice._items)
        identity = window._identity()
        offer = protocol.hello_v6(identity["id"], identity["name"], identity["platform"],
                                  identity["app"], identity["caps"], 24820)
        self.assertTrue(offer["data"]["caps_extra"])
        self.assertLessEqual(len(offer["data"]["caps"]), protocol.MAX_CAPS)
        self.assertEqual(set(protocol.read_hello(offer)["caps"]), set(identity["caps"]))

    def test_media_policy_click_persists_follow_and_survives_page_return(self):
        window = self.window
        window._select_page("features")
        window._page_ledgers["features"].select("media-keys")
        self.app.processEvents()
        menu = window.route_media_target
        self.assertTrue(menu.isVisibleTo(window))
        self.assertFalse(window.features_page.route_disclosure.is_open)
        self.assertFalse(window.route_source.isVisibleTo(window))
        for target, policy in ((window._peer_entries[0]["id"], "send"), ("local", "local"), ("follow", "send")):
            menu.setCurrentIndex(menu.findData(target))
            self.app.processEvents()
            self.assertEqual(window._config.media_policy, policy)
            self.assertEqual(app_config.load_config(window.config_path, unpaired_ok=True).media_policy, policy)
            self.assertEqual(menu.currentData(), target)
        QTest.mouseClick(window.media_receive, Qt.MouseButton.LeftButton)
        self.assertEqual(app_config.load_config(window.config_path, unpaired_ok=True).media_policy, "follow")
        window._select_page("computers")
        window._select_page("features")
        window._page_ledgers["features"].select("media-keys")
        self.app.processEvents()
        self.assertEqual(window.route_media_target.currentData(), "follow")

    def test_navigation_clicks_remain_above_footer_at_minimum_height(self):
        window = self.window
        # The version and website link now live in a shared footer container (402ffa866).
        footer_widget = window.sidebar.foot.parentWidget()
        viewport_handle = getCppPointer(window.sidebar.navigation_scroll.viewport())[0]
        minimum = window.minimumSize()
        observations = []
        for appearance in ("dark", "light"):
            window._apply_appearance(appearance)
            for width in (minimum.width(), 640, 900):
                window.resize(width, minimum.height())
                self.settle()
                viewport = window.sidebar.navigation_scroll.viewport()
                self.assertTrue(isValid(viewport))
                self.assertEqual(getCppPointer(viewport)[0], viewport_handle)
                first = next(button for button in window.sidebar._buttons.values()
                    if viewport.rect().contains(button.rect().translated(button.mapTo(viewport, QPoint()))))
                QTest.mouseClick(first, Qt.MouseButton.LeftButton)
                self.settle()
                viewport = window.sidebar.navigation_scroll.viewport()
                self.assertTrue(isValid(viewport))
                self.assertEqual(getCppPointer(viewport)[0], viewport_handle)
                for key, button in window.sidebar._buttons.items():
                    for _ in range(len(window.sidebar._buttons)):
                        if window.sidebar._selected == key:
                            break
                        current = window.sidebar._buttons[window.sidebar._selected]
                        current_rect = current.rect().translated(current.mapTo(viewport, QPoint()))
                        self.assertTrue(viewport.rect().contains(current_rect))
                        QTest.keyClick(current, Qt.Key.Key_Down)
                        self.settle()
                        viewport = window.sidebar.navigation_scroll.viewport()
                        self.assertTrue(isValid(viewport))
                        self.assertEqual(getCppPointer(viewport)[0], viewport_handle)
                    self.assertEqual(window.sidebar._selected, key)
                    visible = button.rect().translated(button.mapTo(viewport, QPoint()))
                    self.assertTrue(viewport.rect().contains(visible), (key, visible))
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    self.settle()
                    viewport = window.sidebar.navigation_scroll.viewport()
                    self.assertTrue(isValid(viewport))
                    self.assertEqual(getCppPointer(viewport)[0], viewport_handle)
                    footer = footer_widget.rect().translated(footer_widget.mapTo(window.sidebar, QPoint()))
                    rect = button.rect().translated(button.mapTo(window.sidebar, QPoint()))
                    self.assertFalse(rect.intersects(footer), (key, rect, footer))
                    visible = button.rect().translated(button.mapTo(viewport, QPoint()))
                    self.assertTrue(viewport.rect().contains(visible), (key, visible))
                self.assertTrue(window.sidebar.rect().contains(footer))
                advanced = window.sidebar._buttons["app"]
                advanced_bottom = advanced.mapTo(window.sidebar, advanced.rect().bottomLeft()).y()
                self.assertLess(advanced_bottom, footer.top())
                self.assertEqual(window.sidebar.navigation_scroll.horizontalScrollBar().maximum(), 0)
                observations.append((appearance, width, footer))
        print("ASKS4 Qt footer:", observations)


class Asks4CrossingAcceptanceTests(unittest.TestCase):
    setUpClass = classmethod(crossing_fixture.WinzoneTests.setUpClass.__func__)
    settle = crossing_fixture.WinzoneTests.settle
    close_window = crossing_fixture.WinzoneTests.close_window

    def setUp(self):
        actions_on_for(self, "test_wrap_click_saves_and_survives_refresh_then_click_disables_it")
        if self._testMethodName == "test_select_zone_and_remove_does_not_invent_an_off_notch":
            self.enterContext(mock.patch.object(feature_flags, "LEGACY_ZONE_EDITOR_ENABLED", True))
        desktop = crossing_fixture.kvm.platform_parts.desktop
        if hasattr(desktop, "local_display_map"):
            self.enterContext(mock.patch.object(desktop,
                "local_display_map", return_value={"1": return_edge.Rect(0, 0, 1920, 1080),
                                                    "2": return_edge.Rect(1920, 0, 1920, 1080)}))
        if hasattr(desktop, "local_action_state"):
            self.enterContext(mock.patch.object(desktop, "local_action_state",
                                               return_value=dict(fullscreen="windowed")))
        self.enterContext(mock.patch.object(desktop, "cursor_position", return_value=(100, 100)))
        self.enterContext(mock.patch.object(desktop, "set_cursor_position"))
        crossing_fixture.WinzoneTests.setUp(self)

    def test_wrap_click_saves_and_survives_refresh_then_click_disables_it(self):
        window = self.window
        window.crossing_page.show_advanced_edges(True)
        window._select_crossing_computer(self.own)
        self.assertTrue(window._save_zone_document(desk_zones.empty()))
        window._reflect_local_wrap(window._profile_settings(), {"one_computer": True, "shortcut_only": False})
        self.settle()
        switch = window.crossing_wrap_switch
        self.assertTrue(switch.isVisibleTo(window))
        self.assertTrue(switch.isEnabled())
        self.assertFalse(switch.isChecked())
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        self.settle()
        saved = window._wrap_document(window._profile_settings())
        self.assertTrue(any((zone.get("job") or {}).get("kind") == "wrap" for zone in saved["zones"]))
        window._reflect_local_wrap(window._profile_settings(), {"one_computer": True, "shortcut_only": False})
        self.settle()
        self.assertTrue(switch.isChecked())
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertFalse(window._wrap_document(window._profile_settings())["zones"])

    def test_select_zone_and_remove_does_not_invent_an_off_notch(self):
        window = self.window
        window.crossing_page.show_advanced_edges(True)
        window._select_crossing_computer(self.own)
        editor = window.crossing_zone_editor
        document = desk_zones.paint(desk_zones.empty(), self.own, "1",
            [{"side": "left", "span": [0.2, 0.8]}], None, zone_id="asks4-zone")
        self.assertTrue(window._save_zone_document(document))
        window.crossing_tool_buttons["select"].click()
        self.settle()
        rect = editor.canvas._screen_rect()
        point = QPoint(round(rect.left()), round(rect.center().y()))
        QTest.mouseClick(editor.canvas, Qt.MouseButton.LeftButton, pos=point)
        self.settle()
        self.assertEqual(editor.canvas.selected_zone, "asks4-zone")
        self.assertTrue(editor.remove_zone.isVisibleTo(window))
        QTest.mouseClick(editor.remove_zone, Qt.MouseButton.LeftButton)
        self.settle()
        saved = editor._document(window._profile_settings())
        self.assertEqual(saved["zones"], [])
        self.assertEqual(saved["notches"], [])
        self.assertFalse(editor.canvas.notch_on)
        self.assertTrue(editor.key.isHidden())
