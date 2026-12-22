import unittest
from unittest import mock

try:
    import theme
    import tokens
except ImportError:  # PySide6 is only in the Windows build venv
    theme = None


@unittest.skipIf(theme is None, "PySide6 is not installed")
class SetDarkTests(unittest.TestCase):
    def tearDown(self):
        theme.set_dark(True)

    def test_swaps_the_palette_and_back(self):
        theme.set_dark(True)
        self.assertEqual(theme.P, tokens.PALETTE)
        self.assertTrue(theme.is_dark())
        theme.set_dark(False)
        self.assertEqual(theme.P, tokens.PALETTE_LIGHT)
        self.assertFalse(theme.is_dark())
        theme.set_dark(True)
        self.assertEqual(theme.P, tokens.PALETTE)
        self.assertTrue(theme.is_dark())

    def test_stylesheet_carries_the_light_palette_when_light(self):
        theme.set_dark(False)
        self.assertIn(tokens.PALETTE_LIGHT["ground"], theme.stylesheet())
        theme.set_dark(True)
        self.assertIn(tokens.PALETTE["ground"], theme.stylesheet())

    def test_action_styles_keep_their_content_rect_in_each_state(self):
        from types import SimpleNamespace

        from PySide6.QtGui import QColor, QImage, QPainter
        from PySide6.QtWidgets import QApplication, QPushButton, QStyle, QStyleOptionButton
        import page_homes
        from widgets import ActionButton

        app = QApplication.instance() or QApplication([])
        flags = QStyle.StateFlag
        for dark in (False, True):
            theme.set_dark(dark)
            theme.apply_stylesheet(app)
            controls = []
            for kind in (QPushButton, ActionButton):
                for role, segments in (("choice", (None, "first", "middle", "last")),
                                       ("map_action", (None,))):
                    for segment in segments:
                        control = kind("Control")
                        control.setProperty("vernier", role)
                        control.setProperty("segment", segment)
                        control.setCheckable(True)
                        controls.append((control, (role, segment)))
            for elide in (False, True):
                link = page_homes.link(SimpleNamespace(), "Control", "app", "startup", elide=elide)
                link.setProperty("link_tone", "signal")
                controls.append((link, ("settings_link", elide)))

            for control, variant in controls:
                horizontal, vertical = tokens.LINK_PADDING if variant[0] == 'settings_link' else tokens.STATE_PADDING
                control.setProperty("keyboard_ring", True)
                control.resize(120, 34)
                control.ensurePolished()
                style = control.style()

                def paint(state):
                    option = QStyleOptionButton()
                    control.initStyleOption(option)
                    option.text = ""
                    option.state = flags.State_Enabled | state
                    if control.isChecked():
                        option.state |= flags.State_On
                    image = QImage(control.size(), QImage.Format.Format_ARGB32)
                    image.fill(QColor(theme.colour("panel")))
                    painter = QPainter(image)
                    try:
                        style.drawControl(QStyle.ControlElement.CE_PushButton, option, painter, control)
                    finally:
                        painter.end()
                    content = style.subElementRect(QStyle.SubElement.SE_PushButtonContents, option, control)
                    self.assertGreaterEqual(content.left(), horizontal)
                    self.assertGreaterEqual(content.top(), vertical)
                    self.assertGreaterEqual(control.rect().right() - content.right(), horizontal)
                    self.assertGreaterEqual(control.rect().bottom() - content.bottom(), vertical)
                    x = control.width() // 2
                    return content, image.pixelColor(x, 3).name(), image.pixelColor(x, 0).name()

                base_fill = None
                for checked in ((False, True) if control.isCheckable() else (False,)):
                    with self.subTest(dark=dark, kind=type(control).__name__, variant=variant, checked=checked):
                        control.setChecked(checked)
                        rest = paint(flags.State_Raised)
                        hover = paint(flags.State_Raised | flags.State_MouseOver)
                        pressed = paint(flags.State_Sunken | flags.State_MouseOver)
                        focus = paint(flags.State_Raised | flags.State_HasFocus)
                        self.assertEqual(len({rest[1], hover[1], pressed[1]}), 3)
                        self.assertEqual(focus[2], theme.colour("signal"))
                        for state in (hover, pressed, focus):
                            self.assertEqual(state[0], rest[0])
                        if checked:
                            self.assertNotEqual(rest[1], base_fill)
                        base_fill = rest[1]


@unittest.skipIf(theme is None, "PySide6 is not installed")
class HighContrastTests(unittest.TestCase):
    COLOURS = {
        "window": "#202020", "text": "#ffffff", "highlight": "#ffff00",
        "highlight_text": "#000000", "disabled": "#aaaaaa",
    }

    def tearDown(self):
        theme.set_dark(True)

    def test_high_contrast_overrides_explicit_light_and_refreshes_in_place(self):
        palette = theme.P
        with mock.patch.object(theme, "system_high_contrast", return_value=self.COLOURS):
            self.assertTrue(theme.set_dark(False))
            self.assertIs(theme.P, palette)
            self.assertTrue(theme.is_dark())
            for key in ("ground", "panel", "well"):
                self.assertEqual(theme.colour(key), self.COLOURS["window"])
            for key in ("ink", "ink_2", "ink_3", "signal", "edge"):
                self.assertEqual(theme.colour(key), self.COLOURS["text"])
            self.assertFalse(theme.set_dark(False))
            with mock.patch.object(theme, "system_high_contrast", return_value={**self.COLOURS, "highlight": "#00ffff"}):
                self.assertTrue(theme.set_dark(False))
        self.assertTrue(theme.set_dark(False))
        self.assertEqual(theme.P, tokens.PALETTE_LIGHT)

    def test_high_contrast_keeps_native_glyphs_and_paired_selection_colours(self):
        with mock.patch.object(theme, "system_high_contrast", return_value=self.COLOURS):
            theme.set_dark(False)
        sheet = theme.stylesheet()
        self.assertNotIn("checkbox-check-", sheet)
        self.assertNotIn("choice-arrow-", sheet)
        self.assertIn("selection-background-color: #ffff00", sheet)
        self.assertIn("selection-color: #000000", sheet)
        self.assertIn("QMenu::item:selected { background: #ffff00; color: #000000; }", sheet)
        self.assertIn('QWidget[vernier="rack"] { background: #202020; }', sheet)

    def test_native_probe_reads_only_and_converts_colourref_byte_order(self):
        import ctypes

        user32 = mock.Mock()
        def parameters(action, size, pointer, flags):
            self.assertEqual(action, 0x0042)
            self.assertEqual(flags, 0)
            self.assertEqual(size, pointer._obj.cbSize)
            pointer._obj.dwFlags = 1
            return 1
        user32.SystemParametersInfoW.side_effect = parameters
        user32.GetSysColor.return_value = 0x00563412
        with mock.patch.object(theme.sys, "platform", "win32"), mock.patch.object(ctypes, "windll", mock.Mock(user32=user32), create=True):
            colours = theme.system_high_contrast()
        self.assertTrue(colours)
        self.assertEqual(set(colours.values()), {"#123456"})
        self.assertEqual(user32.GetSysColor.call_count, 5)

    def test_native_probe_rejects_disabled_or_failed_query_without_reading_colours(self):
        import ctypes

        for result, flags in ((0, 1), (1, 0)):
            with self.subTest(result=result, flags=flags):
                user32 = mock.Mock()
                def parameters(action, size, pointer, update):
                    pointer._obj.dwFlags = flags
                    return result
                user32.SystemParametersInfoW.side_effect = parameters
                with mock.patch.object(theme.sys, "platform", "win32"), mock.patch.object(ctypes, "windll", mock.Mock(user32=user32), create=True):
                    self.assertIsNone(theme.system_high_contrast())
                user32.GetSysColor.assert_not_called()

    def test_native_colour_notifications_queue_refresh_without_consuming_messages(self):
        import ctypes
        from ctypes import wintypes

        app = mock.Mock()
        app._beamer_theme_watchers = []
        callback = mock.Mock()
        with mock.patch("PySide6.QtGui.QGuiApplication.instance", return_value=app), mock.patch.object(theme.sys, "platform", "win32"):
            theme.watch_system(callback)
        watcher = app.installNativeEventFilter.call_args.args[0]
        self.assertIn(watcher, app._beamer_theme_watchers)
        message = wintypes.MSG()
        with mock.patch("PySide6.QtCore.QTimer.singleShot") as timer:
            for event in (0x0015, 0x001A, 0x031A):
                message.message = event
                self.assertEqual(watcher.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)), (False, 0))
            message.message = 0x0100
            watcher.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message))
        self.assertEqual(timer.call_args_list, [mock.call(0, callback)] * 3)
        callback.assert_not_called()

    def test_window_contrast_palette_transitions_restore_retained_native_controls(self):
        import os
        from PySide6.QtCore import QCoreApplication, QEvent, Qt
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton, QVBoxLayout, QWidget

        self.enterContext(mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}))
        app = QApplication.instance() or QApplication([])
        previous_dark, previous_contrast = theme.is_dark(), theme._high_contrast
        previous_filter = theme._appearance_event_filter
        previous_main = theme._appearance_main_window
        window = QWidget()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        layout = QVBoxLayout(window)
        choice = QComboBox()
        choice.addItems(["First", "Second"])
        editor = QLineEdit("Retained native text")
        disabled = QPushButton("Disabled native action")
        disabled.setEnabled(False)
        for widget in (choice, editor, disabled):
            layout.addWidget(widget)

        def cleanup():
            current_filter = theme._appearance_event_filter
            if current_filter is not previous_filter and current_filter is not None:
                app.removeEventFilter(current_filter)
                current_filter.deleteLater()
            theme._appearance_event_filter = previous_filter
            theme._appearance_main_window = previous_main
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            with mock.patch.object(theme, "system_high_contrast", return_value=previous_contrast):
                theme.set_dark(previous_dark)

        self.addCleanup(cleanup)
        theme.watch_parentless_windows(window)
        window.show()
        app.processEvents()

        def assert_native_palette(highlight, selected_text, disabled_text, ground):
            for widget in (window, choice, editor, disabled):
                with self.subTest(owner=widget.metaObject().className(), highlight=highlight):
                    palette = widget.palette()
                    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive,
                                  QPalette.ColorGroup.Disabled):
                        self.assertEqual(palette.color(group, QPalette.ColorRole.Highlight), QColor(highlight))
                        self.assertEqual(palette.color(group, QPalette.ColorRole.HighlightedText), QColor(selected_text))
                    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText,
                                 QPalette.ColorRole.ButtonText):
                        self.assertEqual(palette.color(QPalette.ColorGroup.Disabled, role), QColor(disabled_text))
            self.assertEqual(window.palette().color(QPalette.ColorRole.Window), QColor(ground))

        for colours in (self.COLOURS, {**self.COLOURS, "highlight": "#00ffff"}):
            with self.subTest(contrast_highlight=colours["highlight"]):
                with mock.patch.object(theme, "system_high_contrast", return_value=colours):
                    theme.set_dark(True)
                    theme.apply_window_appearance(window)
                    app.processEvents()
                assert_native_palette(colours["highlight"], colours["highlight_text"],
                                      colours["disabled"], colours["window"])

        choice.hide()
        with mock.patch.object(theme, "system_high_contrast", return_value=None):
            theme.set_dark(True)
            theme.apply_window_appearance(window)
            app.processEvents()
            assert_native_palette(tokens.PALETTE["signal_dim"], tokens.PALETTE["ink"],
                                  tokens.PALETTE["ink_3"], tokens.PALETTE["ground"])
            choice.show()
            app.processEvents()
            assert_native_palette(tokens.PALETTE["signal_dim"], tokens.PALETTE["ink"],
                                  tokens.PALETTE["ink_3"], tokens.PALETTE["ground"])
            for dark, palette in ((False, tokens.PALETTE_LIGHT), (True, tokens.PALETTE)):
                theme.set_dark(dark)
                theme.apply_window_appearance(window)
                app.processEvents()
                assert_native_palette(palette["signal_dim"], palette["ink"],
                                      palette["ink_3"], palette["ground"])

    def _contrast_host(self):
        import os
        from PySide6.QtCore import QCoreApplication, QEvent, Qt
        from PySide6.QtWidgets import QApplication, QWidget

        self.enterContext(mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}))
        app = QApplication.instance() or QApplication([])
        previous_dark, previous_contrast = theme.is_dark(), theme._high_contrast
        previous_filter = theme._appearance_event_filter
        previous_main = theme._appearance_main_window
        window = QWidget()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        def cleanup():
            current_filter = theme._appearance_event_filter
            if current_filter is not previous_filter and current_filter is not None:
                app.removeEventFilter(current_filter)
                current_filter.deleteLater()
            theme._appearance_event_filter = previous_filter
            theme._appearance_main_window = previous_main
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            with mock.patch.object(theme, "system_high_contrast", return_value=previous_contrast):
                theme.set_dark(previous_dark)

        self.addCleanup(cleanup)
        theme.watch_parentless_windows(window)
        window.show()
        app.processEvents()
        return app, window

    def test_late_parented_step_dialog_preserves_native_contrast_selection(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPalette
        from beam_page import _StepDialog

        app, window = self._contrast_host()
        with mock.patch.object(theme, "system_high_contrast", return_value=self.COLOURS):
            theme.set_dark(True)
            theme.apply_window_appearance(window)
            app.processEvents()
            dialog = _StepDialog({"kind": "click", "display": "screen", "app": "editor",
                                  "x": 10, "y": 20, "button": "left"}, window)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.assertIs(dialog.parentWidget(), window)
            dialog.show()
            app.processEvents()
            for widget in (dialog.controls["button"], dialog.controls["display"]):
                with self.subTest(owner=widget.metaObject().className()):
                    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive,
                                  QPalette.ColorGroup.Disabled):
                        palette = widget.palette()
                        self.assertEqual(palette.color(group, QPalette.ColorRole.Highlight),
                                         QColor(self.COLOURS["highlight"]))
                        self.assertEqual(palette.color(group, QPalette.ColorRole.HighlightedText),
                                         QColor(self.COLOURS["highlight_text"]))
            dialog.close()

    def test_parentless_home_control_rebuild_preserves_same_contrast_palette(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPalette
        import home_pill

        app, window = self._contrast_host()
        pill = home_pill.HomePill(lambda: None)
        pill.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        pill.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.addCleanup(pill.deleteLater)
        self.addCleanup(pill.shutdown)
        with mock.patch.object(theme, "system_high_contrast", return_value=self.COLOURS), \
                mock.patch.object(home_pill, "support_reason", return_value=""):
            theme.set_dark(True)
            theme.apply_window_appearance(window)
            for showing in ("first", "same-theme re-show"):
                try:
                    with self.subTest(showing=showing):
                        pill.sync(True, "Synthetic driver")
                        app.processEvents()
                        self.assertTrue(pill.isVisible())
                        palette = pill.palette()
                        self.assertEqual(palette.color(QPalette.ColorRole.Window), QColor(self.COLOURS["window"]))
                        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive,
                                      QPalette.ColorGroup.Disabled):
                            self.assertEqual(palette.color(group, QPalette.ColorRole.Highlight),
                                             QColor(self.COLOURS["highlight"]))
                            self.assertEqual(palette.color(group, QPalette.ColorRole.HighlightedText),
                                             QColor(self.COLOURS["highlight_text"]))
                finally:
                    pill.hide()
                    app.processEvents()

    def test_contrast_controls_render_offscreen_with_native_glyphs_and_selection(self):
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLabel, QPushButton, QVBoxLayout, QWidget
        from contrast_fixture import grayscale_text
        from widgets import ActionButton

        app = QApplication.instance() or QApplication([])
        self.enterContext(grayscale_text(app))
        for background, foreground in (("#202020", "#ffffff"), ("#ffffff", "#000000")):
            with self.subTest(background=background):
                colours = {**self.COLOURS, "window": background, "text": foreground,
                           "highlight": "#008080", "highlight_text": "#ffffff"}
                with mock.patch.object(theme, "system_high_contrast", return_value=colours):
                    theme.set_dark(True)
                theme.apply_stylesheet(app)
                host = QWidget()
                self.addCleanup(host.deleteLater)
                layout = QVBoxLayout(host)
                title = QLabel("High contrast controls")
                title.setProperty("vernier", "eyebrow")
                layout.addWidget(title)
                checkbox = QCheckBox("Enabled")
                layout.addWidget(checkbox)
                choice = QComboBox()
                choice.addItems(["First", "Second"])
                layout.addWidget(choice)
                buttons = []
                for kind in (QPushButton, ActionButton):
                    button = kind("Selected")
                    button.setProperty("vernier", "choice")
                    button.setCheckable(True)
                    button.setChecked(True)
                    layout.addWidget(button)
                    buttons.append(button)
                host.resize(320, 200)
                host.ensurePolished()
                layout.activate()
                before = checkbox.grab().toImage()
                checkbox.setChecked(True)
                after = checkbox.grab().toImage()
                self.assertNotEqual(before, after, "Native check mark must remain visible")
                self.assertEqual(title.palette().color(QPalette.ColorRole.WindowText), QColor(foreground))
                self.assertEqual(choice.palette().color(QPalette.ColorRole.Highlight), QColor(colours["highlight"]))
                self.assertEqual(choice.palette().color(QPalette.ColorRole.HighlightedText), QColor(colours["highlight_text"]))
                for button in buttons:
                    selected = button.grab().toImage()
                    self.assertEqual(selected.pixelColor(selected.width() // 2, 3), QColor(colours["highlight"]))
                    self.assertTrue(any(selected.pixelColor(x, y) == QColor(colours["highlight_text"])
                        for x in range(8, selected.width() - 8) for y in range(6, selected.height() - 6)),
                        f"{type(button).__name__} must use the selected foreground")
                host.close()


@unittest.skipIf(theme is None, "PySide6 is not installed")
class DeferredAppearanceLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_native_editor_refresh_ignores_deleted_cpp_widget_with_live_python_reference(self):
        import weakref
        import shiboken6
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QLineEdit, QWidget

        window = QWidget()
        self.addCleanup(shiboken6.delete, window)
        theme.apply_window_appearance(window)
        appearance = window._beamer_appearance
        editor = QLineEdit(window)
        reference = weakref.ref(editor)
        with mock.patch.object(QTimer, "singleShot") as timer:
            appearance.defer_refresh(editor)
        self.assertIs(timer.call_args.args[1], editor)
        refresh = timer.call_args.args[2]
        shiboken6.delete(editor)
        self.assertIs(reference(), editor)
        self.assertFalse(shiboken6.isValid(editor))
        refresh()

        retained = QLineEdit(window)
        with mock.patch.object(QTimer, "singleShot") as timer:
            appearance.defer_refresh(retained)
        timer.call_args.args[2]()
        self.assertFalse(retained._beamer_appearance_pending)
        self.assertEqual(retained._beamer_colour_generation, (appearance.token, appearance.generation))

    def test_parentless_window_refresh_ignores_deleted_cpp_widget_with_live_python_reference(self):
        import weakref
        import shiboken6
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QWidget

        previous_filter = theme._appearance_event_filter
        previous_main = theme._appearance_main_window
        main = QWidget()
        window = QWidget()
        reference = weakref.ref(window)

        def cleanup():
            current_filter = theme._appearance_event_filter
            if current_filter is not previous_filter and current_filter is not None:
                self.app.removeEventFilter(current_filter)
                shiboken6.delete(current_filter)
            theme._appearance_event_filter = previous_filter
            theme._appearance_main_window = previous_main
            if shiboken6.isValid(window):
                shiboken6.delete(window)
            shiboken6.delete(main)

        self.addCleanup(cleanup)
        theme.watch_parentless_windows(main)
        with mock.patch.object(QTimer, "singleShot") as timer:
            theme._appearance_event_filter.defer_window(window)
        self.assertIs(timer.call_args.args[1], window)
        refresh = timer.call_args.args[2]
        shiboken6.delete(window)
        self.assertIs(reference(), window)
        self.assertFalse(shiboken6.isValid(window))
        refresh()


@unittest.skipIf(theme is None, "PySide6 is not installed")
class WantsDarkTests(unittest.TestCase):
    def test_dark_and_light_are_absolute(self):
        self.assertTrue(theme.wants_dark("dark", False))
        self.assertFalse(theme.wants_dark("light", True))

    def test_system_and_anything_unrecognised_follow_the_system(self):
        self.assertTrue(theme.wants_dark("system", True))
        self.assertFalse(theme.wants_dark("system", False))
        self.assertTrue(theme.wants_dark("sepia", True))
        self.assertFalse(theme.wants_dark("sepia", False))


@unittest.skipIf(theme is None, "PySide6 is not installed")
class StylesheetApplicationTests(unittest.TestCase):
    def test_identical_application_stylesheet_is_not_repolished(self):
        class Application:
            def __init__(self):
                from PySide6.QtGui import QPalette

                self.value = ""
                self.applied = []
                self.colours = QPalette()

            def palette(self):
                return self.colours

            def setPalette(self, value):
                self.colours = value

            def styleSheet(self):
                return self.value

            def setStyleSheet(self, value):
                self.value = value
                self.applied.append(value)

        app = Application()
        self.assertTrue(theme.apply_stylesheet(app))
        self.assertFalse(theme.apply_stylesheet(app))
        self.assertEqual(app.applied, [theme.stylesheet()])


if __name__ == "__main__":
    unittest.main()
