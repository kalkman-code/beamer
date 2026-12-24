"""Exercise complete Qt appearance changes without desktop services or visible windows."""

import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

import app_config
import kvm_bridge_win as kvm
import theme
from core.tests import waiting
from tools.page_switch_benchmark import instructions
from win_app.tests.test_settings_layout_acceptance import SyntheticWindow

CHANGE_WORK = {None: 640, "app": 1290, "design": 1640, "crossing": 1140, "features": 980}
ALLOWANCE = 1.25


def _no_service_but_group_keyring(thread):
    # Linux opens the group keyring off the GUI thread (core/group_runtime.py). Groups are not
    # under test here, so that setup is left pending; any other service is still a failure.
    if thread.name != "Beamer-groups":
        raise AssertionError("service started")


class AppearanceWindow(SyntheticWindow):
    def _make_pairing(self):
        return None


class StyleEvents(QObject):
    def __init__(self):
        super().__init__()
        self.count = 0

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.StyleChange:
            self.count += 1
        return False


class AppearanceLatencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "settings.json"
        settings = app_config.load_settings(path)
        settings.update(appearance="dark", check_updates=False)
        app_config.write_settings(path, settings)
        self.enterContext(mock.patch.object(kvm, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(mock.patch.object(threading.Thread, "start", _no_service_but_group_keyring))
        self.enterContext(mock.patch("core.disk_usage.local_usage", return_value=None))
        self.enterContext(mock.patch("core.audio_service.AudioService", autospec=True, return_value=None))
        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.window = AppearanceWindow(path, input_controller_available=False)
        self.addCleanup(self.dispose)
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.show()
        self.settle()

    def dispose(self):
        self.window._closing = True
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def settle(self):
        deadline = time.perf_counter() + waiting.HANG_SECONDS
        while True:
            for _ in range(3):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()
            pending = any(timer.isSingleShot() and timer.isActive()
                          for timer in self.window.findChildren(QTimer))
            if getattr(self.window._body, "_motion_ghost", None) is None and not pending:
                break
            self.assertLess(time.perf_counter(), deadline, "appearance and queued layout did not finish")
            QTest.qWait(5)

    @staticmethod
    def hidden_window(window_type, *args, **kwargs):
        window = window_type(*args, **kwargs)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        return window

    def test_screen_view_window_inherits_live_appearance(self):
        from core import picture_in_picture as pip
        import screen_view_feature

        feature = self.window.screen_view_feature
        self.addCleanup(feature.close)
        peer = "a" * 32
        feature.service.attach(object(), peer, "Synthetic computer", {pip.CAPABILITY}, lambda _: True)
        viewer_type = screen_view_feature.ScreenViewWindow
        def create_viewer(*args, **kwargs):
            return self.hidden_window(viewer_type, *args, **kwargs)
        with mock.patch.object(screen_view_feature, "ScreenViewWindow", new=create_viewer):
            feature.toggle(peer)
        viewer = feature.windows[peer][1]
        self.assertIs(viewer.parentWidget(), self.window)
        self.assertTrue(viewer.isWindow())
        for choice in ("light", "dark"):
            self.window._apply_appearance(choice)
            viewer.ensurePolished()
            self.assertEqual(viewer.palette().color(QPalette.ColorRole.Window), QColor(theme.colour("ground")))

    def test_screen_capture_consent_windows_inherit_live_appearance(self):
        from PySide6.QtWidgets import QDialog
        import screen_view_capture

        capture = self.window.screen_view_feature.service.capture
        dialogs = []
        def create_dialog(*args, **kwargs):
            dialog = self.hidden_window(QDialog, *args, **kwargs)
            def decline():
                dialogs.append(dialog)
                return QDialog.DialogCode.Rejected
            dialog.test_decline = decline
            return dialog
        create_dialog.DialogCode = QDialog.DialogCode
        screen = mock.Mock()
        screen.name.return_value = "Synthetic screen"
        for choice in ("light", "dark"):
            dialogs = []
            self.window._apply_appearance(choice)
            with mock.patch.object(screen_view_capture, "QDialog", new=create_dialog), \
                    mock.patch.object(screen_view_capture, "wait_for_decision",
                                      side_effect=lambda dialog: dialog.test_decline()), \
                    mock.patch.object(screen_view_capture, "QGuiApplication", new=SimpleNamespace(screens=lambda: [screen])), \
                    mock.patch.object(capture, "_identity", return_value="synthetic"):
                self.assertIsNone(capture._choose_display("Synthetic computer"))
                self.assertFalse(capture._approve_wayland("Synthetic computer"))
                capture._show_indicator("Synthetic computer")
            dialogs.append(capture._indicator)
            for dialog in dialogs:
                self.assertIs(dialog.parentWidget(), self.window)
                dialog.ensurePolished()
                self.assertEqual(dialog.palette().color(QPalette.ColorRole.Window), QColor(theme.colour("ground")))
            capture.stop()
            self.app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertFalse(self.window.findChildren(QDialog), "consent windows must be released after use")

    def test_parentless_top_level_window_inherits_each_theme(self):
        from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

        dialog = self.hidden_window(QDialog)
        dialog.setObjectName("synthetic_prompt")
        dialog.setProperty("beamer_theme_window", True)
        local_sheet = "#synthetic_prompt QPushButton { background: #112233; }"
        dialog.setStyleSheet(local_sheet)
        self.addCleanup(dialog.deleteLater)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('Synthetic consent text', dialog))
        layout.addWidget(QPushButton('Synthetic action', dialog))
        event_filter = theme._appearance_event_filter
        self.assertIsNotNone(event_filter)

        for choice in ('light', 'dark'):
            self.window._apply_appearance(choice)
            dialog.show()
            self.settle()
            expected = QColor(theme.colour('ground'))
            self.assertEqual(dialog.palette().color(QPalette.ColorRole.Window), expected)
            self.assertEqual(dialog.property('beamer_appearance'), choice)
            self.assertIn(f'color: {theme.colour("ink")}', dialog.styleSheet())
            self.assertIn(f'QWidget[beamer_appearance="{choice}"]#synthetic_prompt QPushButton', dialog.styleSheet())
            self.assertIn('background: #112233;', dialog.styleSheet())
            dialog.setStyleSheet(local_sheet)
            self.app.processEvents()
            self.assertIn(f'QWidget[beamer_appearance="{choice}"]#synthetic_prompt QPushButton', dialog.styleSheet())
            self.assertIs(theme._appearance_event_filter, event_filter)
            dialog.hide()

    def test_screen_share_consent_dialog_inherits_each_theme(self):
        from screen_view_source_ui import _ConsentDialog, _Prompt

        prompt = _Prompt(1, "Synthetic viewer", "default", None, None, mock.Mock())
        dialog = _ConsentDialog(mock.Mock(), prompt)
        dialog._binding_started = True
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.hide)

        dialog.show()
        for choice in ("light", "dark"):
            self.window._apply_appearance(choice)
            self.settle()
            self.assertTrue(dialog.property("beamer_theme_window"))
            self.assertEqual(dialog.property("beamer_appearance"), choice)
            self.assertEqual(dialog.palette().color(QPalette.ColorRole.Window), QColor(theme.colour("ground")))
            self.assertIn(f'color: {theme.colour("ink")}', dialog.styleSheet())

    def test_home_pill_refreshes_its_local_style_with_the_theme(self):
        from PySide6.QtCore import Qt

        pill = self.window.home_pill
        pill._active = True
        pill.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(pill.hide)
        pill.show()
        self.window._apply_appearance("light")
        self.window._apply_appearance("dark")
        self.assertIn(f'background: {theme.colour("panel")}', pill.styleSheet())
        self.assertIn(f'color: {theme.colour("ink")}', pill.styleSheet())

    def test_tray_menu_inherits_each_window_palette(self):
        with mock.patch.object(kvm, "QSystemTrayIcon"):
            kvm.WindowsApplication._build_tray(self.window)
        menu = self.window.tray_menu
        self.assertIs(menu.parentWidget(), self.window)
        for choice in ("light", "dark"):
            self.window._apply_appearance(choice)
            menu.ensurePolished()
            self.assertEqual(menu.palette().color(QPalette.ColorRole.WindowText), QColor(theme.colour("ink")))

    def test_beam_node_phone_and_drawing_windows_inherit_the_main_root(self):
        import beam_consent_ui
        import draw_overlay
        import phone_zone_qt

        prompt = beam_consent_ui.Prompt(self.window, SimpleNamespace(WAYLAND=True))
        prompt.runtime = SimpleNamespace(physical_serial=lambda: 7, local_approval=lambda _: False)
        record = {"source_id": "synthetic", "action": {"version": 1, "name": "Synthetic action",
            "steps": [{"kind": "beamer", "action": "show_action_list"}]},
            "bindings": {}, "content_hash": "a" * 64, "revision": 1}
        dialog_type = beam_consent_ui.QDialog
        def create_permission(*args, **kwargs):
            return self.hidden_window(dialog_type, *args, **kwargs)
        with mock.patch.object(beam_consent_ui, "QDialog", new=create_permission):
            prompt._present(record, lambda _: None)
        prompt.previous = None
        self.addCleanup(prompt._dismiss, lambda: None)
        self.assertIs(prompt.dialog.parentWidget(), self.window)
        management = self.open_node_management()
        self.addCleanup(management.close)
        self.assertIs(management.parentWidget(), self.window)
        self.assertTrue(management.isWindow())
        adapter = phone_zone_qt.PhoneZoneQt(self.window)
        self.addCleanup(adapter.deleteLater)
        self.addCleanup(adapter.close)
        chooser_type = phone_zone_qt.RecipientChooser
        def create_chooser(*args, **kwargs):
            return self.hidden_window(chooser_type, *args, **kwargs)
        with mock.patch.object(phone_zone_qt, "RecipientChooser", new=create_chooser):
            adapter.handle({"state": "choose", "peers": []})
        chooser = adapter.chooser
        self.assertIs(chooser.parentWidget(), self.window)
        self.assertEqual(chooser.windowType(), Qt.WindowType.Popup)
        self.assertIs(adapter.target.parentWidget(), self.window)
        self.assertEqual(adapter.target.windowType(), Qt.WindowType.Tool)
        drawing = draw_overlay.DrawCrossing({}, "Synthetic computer", lambda _: None,
                                           screens=[self.app.primaryScreen()], parent=self.window)
        self.addCleanup(drawing.finish, None)
        self.assertEqual(len(drawing.windows), 1)
        draw_window = drawing.windows[0]
        self.assertIs(draw_window.parentWidget(), self.window)
        self.assertEqual(draw_window.windowType(), Qt.WindowType.Tool)
        for choice in ("light", "dark"):
            self.window._apply_appearance(choice)
            for root in (prompt.dialog, management, chooser, adapter.target, draw_window):
                root.ensurePolished()
                self.assertEqual(root.palette().color(QPalette.ColorRole.WindowText), QColor(theme.colour("ink")))

    def open_node_management(self):
        from core import protocol
        import node_shell_qt

        window_type = node_shell_qt.ManagementWindow
        def create(*args, **kwargs):
            return self.hidden_window(window_type, *args, **kwargs)
        # Qt 6.10 crashes registering slots if its subclass's show descriptor is mocked.
        with mock.patch.object(node_shell_qt, "ManagementWindow", new=create):
            self.window._node_management(protocol.id_text(b"a" * 16))
        return self.window._node_management_window

    def test_closing_node_management_releases_the_window(self):
        from shiboken6 import isValid

        for _ in range(3):
            management = self.open_node_management()
            self.assertEqual([], management.findChildren(QTimer))
            replacement = self.open_node_management()
            self.assertIsNot(replacement, management)
            self.assertEqual([], replacement.findChildren(QTimer))
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertFalse(isValid(management))
            self.assertIs(self.window._node_management_window, replacement)
            management = replacement
            management.close()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertFalse(isValid(management))
            self.assertIsNone(self.window._node_management_window)

    def test_complete_window_changes_settle_without_repolishing_identical_choices(self):
        observer = StyleEvents()
        self.app.installEventFilter(observer)
        self.addCleanup(self.app.removeEventFilter, observer)
        count = len(self.window.findChildren(QWidget))
        control = self.window.appearance_choice
        sheet = self.window.styleSheet()
        samples, works = [], []
        style_events = []
        for choice in ("light", "dark", "light", "dark"):
            started, before = time.perf_counter(), instructions()
            self.window._apply_appearance(choice)
            self.settle()
            work = instructions() - before if before is not None else 0
            works.append(round(work / 1e6))
            elapsed = (time.perf_counter() - started) * 1000
            samples.append(round(elapsed, 2))
            self.assertEqual(theme.is_dark(), choice == "dark")
            style_events.append(observer.count)
            self.assertLess(observer.count, count * 3,
                            "each widget must be restyled a bounded number of times")
            self.assertEqual(self.window.palette().color(QPalette.ColorRole.Window), QColor(theme.colour("ground")))
            observer.count = 0
            self.window._apply_appearance(choice)
            self.assertEqual(observer.count, 0, "an identical choice must not restyle the window")
            self.assertIs(self.window.appearance_choice, control)
            self.assertEqual(self.window.styleSheet(), sheet, "palette changes must retain the compiled stylesheet")
        print(f"Qt appearance: widgets={count}, change-and-settle-ms={samples}, "
              f"million-instructions={works}, style-events={style_events}", flush=True)
        self.assertLessEqual(max(works), CHANGE_WORK[None] * ALLOWANCE)

    def test_hidden_controls_refresh_before_first_paint_and_changes_stay_fast_on_each_page(self):
        from PySide6.QtWidgets import QLabel, QLineEdit

        observer = StyleEvents()
        self.app.installEventFilter(observer)
        self.addCleanup(self.app.removeEventFilter, observer)
        count = len(self.window.findChildren(QWidget))
        samples = {}
        for page in ("app", "design", "crossing", "features"):
            self.window._select_page(page)
            self.settle()
            samples[page] = []
            observer.count = 0
            for choice in ("light", "dark"):
                started, before = time.perf_counter(), instructions()
                self.window._appearance_chosen(choice)
                self.settle()
                work = (instructions() - before) / 1e6 if before is not None else 0
                samples[page].append((round((time.perf_counter() - started) * 1000, 2), round(work)))
                current = self.window.stack.currentWidget()
                for widget in current.findChildren(QWidget):
                    if not widget.isVisibleTo(current) or widget.styleSheet():
                        continue
                    role = widget.property("vernier")
                    if isinstance(widget, QLabel) and role in ("heading", "note", "note-quiet"):
                        colour = {"heading": "ink", "note": "ink_2", "note-quiet": "ink_3"}[role]
                        self.assertEqual(widget.palette().color(QPalette.ColorRole.WindowText),
                                         QColor(theme.colour(colour)))
                    elif isinstance(widget, QLineEdit) and role != "pair-code":
                        self.assertEqual(widget.palette().color(QPalette.ColorRole.Text),
                                         QColor(theme.colour("ink")))
                self.assertLess(observer.count, count * 3, f"{page}/{choice}")
                observer.count = 0
                self.assertLessEqual(work, CHANGE_WORK[page] * ALLOWANCE, f"{page}/{choice}")
        print(f"Qt appearance callback by page, ms and million instructions: {samples}", flush=True)

    def test_unchanged_settings_notifications_do_not_refresh_peer_pages(self):
        self.window.settings_watcher.blockSignals(True)
        self.window._refresh_settings_from_disk()
        with mock.patch.object(self.window, "_refresh_peers", wraps=self.window._refresh_peers) as peers:
            for _ in range(13):
                self.window._refresh_settings_from_disk()
            peers.assert_not_called()
            with mock.patch.object(app_config, "load_settings", wraps=app_config.load_settings) as reads:
                for _ in range(13):
                    self.window._refresh_settings_from_disk(str(self.window.config_path))
                reads.assert_not_called()
            saved = app_config.load_settings(self.window.config_path)
            saved["name"] = "Changed by synthetic external writer"
            app_config.write_settings(self.window.config_path, saved)
            self.window._refresh_settings_from_disk(str(self.window.config_path))
            peers.assert_called_once()
            self.assertEqual(self.window._window_settings()["name"], saved["name"])
        with mock.patch.object(app_config, "load_settings", side_effect=OSError("temporary read failure")):
            self.window._window_settings(force=True)
        self.assertTrue(self.window._window_settings_stale)
        with mock.patch.object(app_config, "load_settings", wraps=app_config.load_settings) as reads:
            self.window._refresh_settings_from_disk(str(self.window.config_path))
            self.assertGreater(reads.call_count, 0, "a stale snapshot must retry even with unchanged metadata")
        self.assertFalse(self.window._window_settings_stale)

    def test_colour_choice_preserves_design_register_geometry_without_refitting(self):
        self.window._select_page("design")
        self.settle()
        ledger = self.window._page_ledgers["design"]
        geometry = [(widget, widget.geometry()) for widget in ledger.findChildren(QWidget)
                    if widget.isVisibleTo(ledger)]
        # Grouped Design (3d35429a6) has no register; its refit replaces the register fit.
        with mock.patch.object(ledger, "refit", wraps=ledger.refit) as fits:
            for choice in ("light", "dark"):
                self.window._appearance_chosen(choice)
                self.settle()
            self.assertEqual(fits.call_count, 0, "a colour choice must not refit unchanged Design geometry")
        self.assertEqual([(widget, widget.geometry()) for widget, _rect in geometry], geometry)

    def test_hidden_layout_changes_are_fitted_when_revealed(self):
        from PySide6.QtWidgets import QLabel

        self.window._select_page("design")
        self.settle()
        ledger = self.window._page_ledgers["design"]
        hidden = next(capability.controls for _item, capability in ledger._records
                      if capability.key == "appearance")
        hidden.hide()
        layout = hidden.layout()
        text = QLabel("Short text")
        text.setWordWrap(True)
        layout.addWidget(text)
        hidden.setFixedWidth(180)
        text.setText("A longer description that must wrap correctly when this retained control is revealed. " * 4)
        # Grouped Design (3d35429a6) panels use native layouts instead of the register's
        # scheduled adaptation, so the revealed geometry itself is the check.
        QCoreApplication.sendEvent(hidden, QEvent(QEvent.Type.LayoutRequest))
        hidden.show()
        self.settle()
        layout.activate()
        self.assertTrue(text.isVisibleTo(ledger))
        self.assertGreater(text.height(), text.fontMetrics().height())
        self.assertGreaterEqual(hidden.height(), text.height())

    def test_inline_copied_notes_refit_when_their_text_or_visibility_changes(self):
        self.window._select_page("app")
        self.settle()
        ledger = self.window._page_ledgers["app"]
        from PySide6.QtWidgets import QLabel
        from grouped_settings import OptionRow

        note = next(label for label in ledger.findChildren(QLabel)
                    if label.isVisibleTo(ledger) and label.text().startswith("System follows"))
        row = next(row for row in ledger.findChildren(OptionRow) if row.isAncestorOf(note))
        previous = row.height()
        note.setText("A changed inline description that must wrap across several lines. " * 10)
        self.window._appearance_chosen("light")
        self.settle()
        self.assertGreater(row.height(), previous)
        self.assertGreaterEqual(note.height(), note.heightForWidth(note.width()))
        grown = row.height()
        note.hide()
        self.window._appearance_chosen("dark")
        self.settle()
        self.assertTrue(note.isHidden())
        # The row shrinks back to its content or to the shared settings-row floor, whichever is taller.
        self.assertLess(row.height(), grown)
        self.assertEqual(row.height(), max(row.minimumHeight(), row.sizeHint().height()))


if __name__ == "__main__":
    unittest.main()
