"""Building the window and changing the Crossing profile open no window but the app's own.

A child widget shown before a layout adopts it has no parent, so Qt opens it as a window of its own:
one Windows run showed 206 "Beamer" windows flashed at launch and one more on every Crossing profile change.
Run offscreen, one module per process.
"""

import traceback
import unittest

import test_crossing_page_parity as fixture
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from core import crossing_state, profiles
import app_config
import widgets


class WindowWatch(QObject):
    """Every widget that is shown as a window, with the source line that showed it."""

    def __init__(self):
        super().__init__()
        self.shown = []

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.Show and isinstance(watched, QWidget) and watched.isWindow()
                and watched.windowType() in (Qt.WindowType.Window, Qt.WindowType.Widget)):
            here = [frame for frame in traceback.extract_stack()[:-1] if "PySide6" not in frame.filename]
            self.shown.append((id(watched), type(watched).__name__,
                               " < ".join(f"{frame.name}:{frame.lineno}" for frame in here[-4:][::-1])))
        return False


class StrayWindowTests(unittest.TestCase):
    maxDiff = None  # name every stray, with the line that showed it

    def _open_window(self):
        # Own-screen resistance on builds its strip and readout shown, a path the default skips.
        settings = app_config.load_settings(self.path)
        settings["own_screens_resistance"] = True
        app_config.write_settings(self.path, settings)
        fixture.CrossingPageParityTests._open_window(self)
        self.assertTrue(self.window._config.own_screens_resistance)

    _close_window = fixture.CrossingPageParityTests._close_window
    _stop_patches = fixture.CrossingPageParityTests._stop_patches
    tearDown = fixture.CrossingPageParityTests.tearDown

    def setUp(self):
        app = QApplication.instance() or QApplication([])
        self.watch = WindowWatch()
        app.installEventFilter(self.watch)
        self.addCleanup(app.removeEventFilter, self.watch)
        fixture.CrossingPageParityTests.setUp(self)

    def strays(self):
        return [(name, where) for widget, name, where in self.watch.shown if widget != id(self.window)]

    def test_building_and_prewarming_the_window_open_no_other_window(self):
        window = self.window
        window._schedule_theme_prewarm()
        window._begin_theme_prewarm()
        while window._theme_prewarm_queue:
            window._theme_prewarm_step()
        fixture.settle(window)
        self.assertEqual(self.strays(), [])

    def test_crossing_profile_changes_open_no_window(self):
        window = self.window
        window._design_peer_caps = lambda: {entry["id"]: {"layout", "profiles"} for entry in self.peers}
        window._profile_event(crossing_state.set_same_ways, True)
        window._profile_event(crossing_state.new_profile, "Sofa")
        fixture.settle(window)
        settings = app_config.load_settings(self.path)
        ids = [item["id"] for item in profiles.profile_list(settings)]
        self.assertEqual(len(ids), 2)
        del self.watch.shown[:]
        active = settings["crossing_desk"]["active"]["value"]
        for _turn in range(5):
            active = next(pid for pid in ids if pid != active)
            self.assertTrue(window._profile_event(crossing_state.switch_profile, active))
            fixture.settle(window)
        window._switch_tray_profile(ids[0])
        fixture.settle(window)
        active = app_config.load_settings(self.path)["crossing_desk"]["active"]["value"]
        self.assertEqual(active, ids[0])
        self.assertEqual(self.strays(), [])


class ParkedWidgetTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.watch = WindowWatch()
        self.app.installEventFilter(self.watch)
        self.addCleanup(self.app.removeEventFilter, self.watch)
        self.page = QWidget()
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.layout = QVBoxLayout(self.page)
        self.page.show()
        self.addCleanup(self.page.deleteLater)
        del self.watch.shown[:]

    def adopt(self, widget):
        self.layout.addWidget(widget)
        self.app.processEvents()

    def test_shown_before_adoption_opens_no_window_and_appears_with_its_page(self):
        row = QWidget()
        widgets.set_visible(row, True)
        self.assertFalse(row.isVisible())
        self.adopt(row)
        self.assertTrue(row.isVisible())
        self.assertEqual(self.watch.shown, [])

    def test_hidden_before_adoption_stays_hidden(self):
        row = QWidget()
        widgets.set_visible(row, True)
        widgets.set_visible(row, False)
        self.adopt(row)
        self.assertFalse(row.isVisible())
        self.assertEqual(self.watch.shown, [])

    def test_a_real_window_is_not_parked(self):
        window = QWidget(None, Qt.WindowType.Tool)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(window.deleteLater)
        widgets.set_visible(window, True)
        self.assertIsNone(window.parentWidget())
        self.assertTrue(window.isVisible())

    def test_deleting_a_parked_widget_nothing_else_holds_frees_it_once(self):
        # A holder kept only by the widget's wrapper caused an access violation.
        destroyed = []

        def parked_then_dropped():
            row = QWidget()
            widgets.set_visible(row, True)
            row.destroyed.connect(lambda *_: destroyed.append(True))
            row.deleteLater()
        parked_then_dropped()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(destroyed, [True])
        first, second = widgets.park(QWidget()), widgets.park(QWidget())
        self.addCleanup(first.deleteLater)
        self.addCleanup(second.deleteLater)
        self.assertIsNotNone(first.parentWidget())
        self.assertIs(first.parentWidget(), second.parentWidget())
        self.assertFalse(first.parentWidget().isVisible())

    def test_parking_matches_qt_for_a_widget_that_was_shown_unparented(self):
        # The old path: a parentless widget shown as a window and then adopted appears with its page.
        # A parked widget must end in the same state without the window.
        parked, bare = QWidget(), QWidget()
        bare.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        widgets.set_visible(parked, True)
        bare.setVisible(True)
        self.adopt(parked)
        self.adopt(bare)
        self.assertEqual(parked.isVisible(), bare.isVisible())
        self.assertEqual(parked.isHidden(), bare.isHidden())
        self.assertEqual([name for _widget, name, _where in self.watch.shown], ["QWidget"])


if __name__ == "__main__":
    unittest.main()
