"""The text size switch at the level of single widgets; test_live_font_switch_win walks the pages."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "win_app", ROOT / "win_app" / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

try:
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont, QFontMetrics
    from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
    import app_config
    import theme
    import tokens
    from core import feature_flags, ui_text_size
except ImportError:
    theme = None


@unittest.skipIf(theme is None, "PySide6 is not installed")
class TextSizeTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self._reset()
        self.addCleanup(self._reset)

    def _reset(self):
        theme.init_fonts("default")
        theme.apply_ui_text("default", "standard")

    def _shown(self, widget, width=300, height=200):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        widget.resize(width, height)
        widget.show()
        self.app.processEvents()

        def close():
            widget.close()
            widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(close)
        return widget

    def test_every_text_size_round_trips_without_drift(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        labels = {}
        for size in (9.5, 10.5, 11.5, 12.5, 13, 15, 24, 34):
            labels[size] = QLabel("Beamer")
            labels[size].setFont(theme.font(size, 600))
            layout.addWidget(labels[size])
        eyebrow = QLabel("APP")
        eyebrow.setFont(theme.eyebrow_font())
        spacing = eyebrow.font().letterSpacing()
        layout.addWidget(eyebrow)
        self._shown(window)
        for choice in ("larger", "large", "standard", "large", "larger", "standard"):
            theme.apply_ui_text(text_size=choice)
            for size, label in labels.items():
                with self.subTest(choice=choice, size=size):
                    self.assertEqual(label.font().pixelSize(), ui_text_size.pixels(size, choice))
                    self.assertEqual(label.font().pixelSize(), theme.font(size, 600).pixelSize())
                    self.assertEqual(int(label.font().weight()), 600)
        self.assertAlmostEqual(eyebrow.font().letterSpacing(), spacing, delta=0.1)

    def test_a_child_that_takes_its_size_from_its_parent_grows_once(self):
        parent = QWidget()
        parent.setFont(theme.font(13))
        child = QLabel("Beamer", parent)
        bold = QFont()
        bold.setBold(True)
        child.setFont(bold)
        self._shown(parent)
        self.assertEqual(child.font().pixelSize(), 13)
        theme.apply_ui_text(text_size="larger")
        self.assertEqual(parent.font().pixelSize(), 17)
        self.assertEqual(child.font().pixelSize(), 17)

    def test_a_layout_chosen_in_resize_event_runs_again_without_a_hook(self):
        # The App mixer button: placed from text widths, in resizeEvent alone.
        class Row(QWidget):
            def __init__(self):
                super().__init__()
                self.label = QLabel("App mixer", self)
                self.label.setFont(theme.font(13))
                self.stacked = None

            def resizeEvent(self, event):
                super().resizeEvent(event)
                self.stacked = self.label.sizeHint().width() > self.width()

        row = Row()
        self._shown(row, width=row.label.sizeHint().width() + 4)
        self.assertFalse(row.stacked)
        theme.apply_ui_text(text_size="larger")
        self.assertTrue(row.stacked)
        theme.apply_ui_text(text_size="standard")
        self.assertFalse(row.stacked)

    def test_a_page_never_shown_waits_for_its_own_resize(self):
        class Page(QWidget):
            widths = []

            def resizeEvent(self, event):
                self.widths.append(event.size().width())

        page = Page()
        self.addCleanup(page.deleteLater)
        theme.apply_ui_text(text_size="large")
        self.assertEqual(page.widths, [])

    def test_one_widget_that_cannot_be_measured_does_not_stop_the_rest(self):
        class Broken(QWidget):
            def refresh_fonts(self):
                raise ValueError("no such row")

        window = QWidget()
        layout = QVBoxLayout(window)
        label = QLabel("100%")
        theme.keep_width_floor(label, lambda: label.fontMetrics().horizontalAdvance("100%"))
        label.setFont(theme.font(13))
        layout.addWidget(label)
        layout.addWidget(Broken())  # Children are measured last to first, so this one comes first.
        self._shown(window)
        narrow = label.minimumWidth()
        with self.assertLogs("beamer.qt_override", "ERROR") as logged:
            theme.apply_ui_text(text_size="larger")
        self.assertIn("Broken", logged.output[0])
        self.assertGreater(label.minimumWidth(), narrow)

    def test_every_window_is_reached_without_being_named(self):
        windows = [self._shown(QLabel(name)) for name in ("settings", "popover", "panel")]
        for window in windows:
            window.setFont(theme.font(13))
        windows[2].hide()
        theme.apply_ui_text("readable", "large")
        for window in windows:
            with self.subTest(window=window.text()):
                self.assertEqual(window.font().pixelSize(), 15)
                self.assertEqual(window.font().family(), theme.sans())

    def test_a_style_sheet_that_names_a_size_is_rebuilt(self):
        label = QLabel("Profile")
        theme.keep_text_style(label, lambda: f"font-size: {theme.text_px(13)}px")
        self._shown(label)
        self.assertEqual(label.font().pixelSize(), 13)
        theme.apply_ui_text(text_size="larger")
        self.assertEqual(label.font().pixelSize(), 17)

    def test_painted_text_fits_its_box_and_never_drops_below_standard(self):
        theme.apply_ui_text(text_size="larger")
        tall = theme.fitted_font(13, 600, height=100)
        self.assertEqual(tall.pixelSize(), 17)
        tight = theme.fitted_font(13, 600, height=QFontMetrics(theme.font(15, 600, exact=True)).height())
        self.assertIn(tight.pixelSize(), (14, 15))
        self.assertEqual(theme.fitted_font(13, 600, height=1).pixelSize(), 13)
        name = "Synthetic workstation"
        room = QFontMetrics(theme.font(14, 600, exact=True)).horizontalAdvance(name)
        self.assertLess(theme.fitted_font(13, 600, height=100, width=room, text=name).pixelSize(), 17)

    def test_standard_draws_what_beamer_drew_before_the_option(self):
        for size in tokens.TYPE.values():
            self.assertEqual(theme.font(size).pixelSize(), max(1, round(size)))
            self.assertEqual(theme.widen_with_text(size), round(size))
            self.assertEqual(theme.grow_with_text(size), round(size))

    def test_the_flag_off_ignores_a_saved_size(self):
        with mock.patch.object(feature_flags, "UI_TEXT_SIZE_ENABLED", False):
            self.assertFalse(theme.apply_ui_text(text_size="larger"))
            self.assertEqual(theme.ui_text_size_choice(), "standard")
            self.assertEqual(theme.font(13).pixelSize(), 13)

    def test_the_choice_is_saved_and_a_bad_one_reads_as_standard(self):
        with tempfile.TemporaryDirectory(prefix="beamer-text-size-") as folder:
            path = Path(folder) / "settings.json"
            settings = app_config.migrate(None)
            app_config.write_settings(path, dict(settings, ui_text_size="larger"))
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).ui_text_size, "larger")
            app_config.write_settings(path, dict(settings, ui_text_size="enormous"))
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).ui_text_size, "standard")

    def test_action_button_detached_from_flow_recomputes_cached_height_for_width(self):
        from PySide6.QtWidgets import QHBoxLayout
        from crossing_ledger import _Flow
        import widgets

        source = QWidget()
        self.addCleanup(source.deleteLater)
        flow = _Flow(source)
        button = widgets.ActionButton("Fit")
        button.setProperty("vernier", "small")
        flow.addWidget(button)

        host = QWidget()
        outer = QVBoxLayout(host)
        outer.setAlignment(Qt.AlignmentFlag.AlignTop)
        heading = QHBoxLayout()
        outer.addLayout(heading)
        heading.addWidget(widgets.detach_widget(button), 0, Qt.AlignmentFlag.AlignVCenter)
        theme.keep_text_style(host, theme.stylesheet)
        self._shown(host, width=320, height=120)
        item = heading.itemAt(0)

        for choice in ("larger", "standard", "larger"):
            with self.subTest(choice=choice):
                theme.apply_ui_text(text_size=choice)
                for _ in range(4):
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    self.app.processEvents()
                width = button.width()
                expected = button.heightForWidth(width)
                self.assertEqual(item.heightForWidth(width), expected)
                self.assertEqual(button.height(), expected)


@unittest.skipIf(theme is None, "PySide6 is not installed")
class TextSizeRowTests(unittest.TestCase):
    def _walk_harness(self):
        from test_live_font_switch_win import LiveFontSwitchTests

        walk = LiveFontSwitchTests("test_appearance_choice_stays_one_row_after_a_live_switch")
        self.addCleanup(walk.doCleanups)
        walk.setUp()
        return walk

    def _choices(self):
        walk = self._walk_harness()
        window = walk._window("default")
        self.addCleanup(walk._close, window)
        return window

    @staticmethod
    def _crossing_heights(walk, window):
        from grouped_crossing_pages import GroupedCrossingPage
        from grouped_settings import SectionPanel

        walk._visit(window, "crossing")
        shown = window.stack.currentWidget()
        column = shown.findChild(QWidget, "page_column")
        page = shown.findChild(GroupedCrossingPage)
        panel = next(p for p in shown.findChildren(SectionPanel) if p.isVisibleTo(shown))
        button = window.fit_map_button
        layouts = [panel.heading]
        item = None
        while item is None:
            layout = layouts.pop(0)
            for entry in (layout.itemAt(index) for index in range(layout.count())):
                if entry.widget() is button:
                    item = entry
                elif entry.layout() is not None:
                    layouts.append(entry.layout())
        width = button.width()
        return {
            "column": column.height(),
            "page": page.height(),
            "panel": panel.height(),
            "button": button.height(),
            "item_hfw": item.heightForWidth(width),
            "button_hfw": button.heightForWidth(width),
        }

    def test_crossing_page_heights_after_live_switch_match_fresh_start(self):
        walk = self._walk_harness()
        for start, target in (
            (("default", "larger"), ("default", "standard")),
            (("default", "standard"), ("default", "larger")),
        ):
            with self.subTest(start=start, target=target):
                live = walk._window(*start)
                try:
                    walk._visit(live, "crossing")
                    walk._visit(live, "app")
                    walk._choose(live, *target)
                    live_heights = self._crossing_heights(walk, live)
                finally:
                    walk._close(live)

                fresh = walk._window(*target)
                try:
                    fresh_heights = self._crossing_heights(walk, fresh)
                finally:
                    walk._close(fresh)

                self.assertEqual(live_heights, fresh_heights)
                self.assertEqual(fresh_heights["button"], fresh_heights["button_hfw"])
                self.assertEqual(fresh_heights["item_hfw"], fresh_heights["button_hfw"])

    def test_the_row_applies_and_saves_the_choice(self):
        window = self._choices()
        control = window.ui_text_size_choice
        self.assertEqual([control.itemData(index) for index in range(control.count())], list(ui_text_size.CHOICES))
        control.setCurrentIndex(control.findData("large"))
        self.assertEqual(theme.ui_text_size_choice(), "large")
        self.assertEqual(app_config.load_config(window.config_path, unpaired_ok=True).ui_text_size, "large")

    def test_the_row_is_absent_with_the_flag_off(self):
        with mock.patch.object(feature_flags, "UI_TEXT_SIZE_ENABLED", False):
            window = self._choices()
            self.assertIsNone(window.ui_text_size_choice)
            self.assertNotIn("Text size", window.app_setting_rows)
            window._reflect_config(window._config)
        self.assertEqual(theme.ui_text_size_choice(), "standard")


if __name__ == "__main__":
    unittest.main()
