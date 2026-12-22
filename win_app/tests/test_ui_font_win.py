"""Offscreen Qt verification for UI font choices, Windows variable-font hinting, and live switching."""

import os
import re
import sys
from pathlib import Path
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "win_app") not in sys.path:
    sys.path.insert(0, str(ROOT / "win_app"))

try:
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont, QFontInfo, QFontMetrics
    from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
    import theme
    import tokens
    import window_zoom
    from core import ui_font, ui_zoom
except ImportError:
    theme = None


@unittest.skipIf(theme is None, "PySide6 is not installed")
class UiFontWinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts("default")
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def tearDown(self):
        theme.init_fonts("default")
        self.app.setFont(theme.font(theme.TYPE["body"]))

    def test_bundled_variable_font_uses_prefer_no_hinting_and_cleartype_weights(self):
        theme.init_fonts("default")
        self.assertEqual(theme.ui_font_choice(), "default")
        self.assertEqual(theme.sans(), tokens.UI_FAMILY)
        self.assertEqual(theme.mono(), tokens.MONO_FAMILY)

        for raw_weight, expected in ((300, 400), (400, 400), (500, 500), (550, 600), (600, 600), (650, 700), (700, 700)):
            with self.subTest(weight=raw_weight):
                face = theme.font(tokens.TYPE["body"], raw_weight)
                self.assertEqual(face.family(), tokens.UI_FAMILY)
                self.assertEqual(int(face.weight()), expected)
                self.assertIn(int(face.weight()), tokens.FONT_WEIGHTS)
                self.assertEqual(face.hintingPreference(), QFont.HintingPreference.PreferNoHinting)
                self.assertEqual(face.styleStrategy(), QFont.StyleStrategy.PreferAntialias)

        mono = theme.mono_font(tokens.TYPE["field_mono"], 400)
        self.assertEqual(mono.family(), tokens.MONO_FAMILY)
        self.assertEqual(mono.hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)

    def test_platform_choices_and_hinting_for_windows_and_linux(self):
        win_available = {"Hanken Grotesk", "B612 Mono", "Segoe UI", "Consolas", "Verdana"}
        self.assertTrue(theme.set_ui_font("system", platform="win32", available=win_available))
        self.assertEqual((theme.sans(), theme.mono()), ("Segoe UI", "Consolas"))
        self.assertEqual(theme.font(tokens.TYPE["body"]).hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)
        self.assertFalse(theme.set_ui_font("system", platform="win32", available=win_available))

        self.assertTrue(theme.set_ui_font("readable", platform="win32", available=win_available))
        self.assertEqual((theme.sans(), theme.mono()), ("Verdana", "Consolas"))
        self.assertEqual(theme.font(tokens.TYPE["body"]).hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)

        self.assertTrue(theme.set_ui_font("default", platform="win32", available=win_available))
        self.assertEqual((theme.sans(), theme.mono()), ("Hanken Grotesk", "B612 Mono"))
        self.assertEqual(theme.font(tokens.TYPE["body"]).hintingPreference(), QFont.HintingPreference.PreferNoHinting)

        linux_available = {"Hanken Grotesk", "B612 Mono", "DejaVu Sans", "DejaVu Sans Mono"}
        self.assertTrue(theme.set_ui_font("readable", platform="linux", available=linux_available))
        self.assertEqual((theme.sans(), theme.mono()), ("DejaVu Sans", "DejaVu Sans Mono"))

    def test_stylesheet_uses_only_cleartype_weights_and_follows_font_switch(self):
        weights = {int(match) for match in re.findall(r"font-weight:\s*(\d+)", theme.stylesheet())}
        self.assertTrue(weights.issubset(set(tokens.FONT_WEIGHTS)), f"non-ClearType QSS weights: {weights}")

        win_available = {"Hanken Grotesk", "B612 Mono", "Segoe UI", "Consolas"}
        theme.set_ui_font("default", platform="win32", available=win_available)
        default_sheet = theme.stylesheet()
        self.assertIn('font-family: "Hanken Grotesk"', default_sheet)
        self.assertIn('font-family: "B612 Mono"', default_sheet)

        theme.set_ui_font("system", platform="win32", available=win_available)
        system_sheet = theme.stylesheet()
        self.assertIn('font-family: "Segoe UI"', system_sheet)
        self.assertIn('font-family: "Consolas"', system_sheet)

    def test_windows_registers_script_fallbacks_for_hanken_grotesk_without_changing_latin_hinting(self):
        expected_fallbacks = ("Segoe UI", "Microsoft YaHei UI", "Yu Gothic UI", "Malgun Gothic")
        expected_chain = [tokens.UI_FAMILY, *expected_fallbacks]
        expected_qss = (
            'font-family: "Hanken Grotesk", "Segoe UI", "Microsoft YaHei UI", '
            '"Yu Gothic UI", "Malgun Gothic";'
        )
        win_available = {"Hanken Grotesk", "B612 Mono", "Segoe UI", "Consolas", "Verdana"}

        # Both explicit platform="win32" and real sys.platform == "win32" register the ordered chain.
        with mock.patch.object(sys, "platform", "win32"):
            theme.init_fonts("default")
            # Repeated init_fonts must stay idempotent without duplicating substitutes.
            theme.init_fonts("default")

        substitutes = [name.casefold() for name in QFont.substitutes(tokens.UI_FAMILY)]
        self.assertEqual(substitutes[: len(expected_fallbacks)], [name.casefold() for name in expected_fallbacks])
        self.assertEqual(len(substitutes), len(set(substitutes)))

        self.assertEqual(theme.sans(), tokens.UI_FAMILY)
        self.assertEqual(theme.sans_families(), tuple(expected_chain))

        face = theme.font(tokens.TYPE["body"], 600)
        self.assertEqual(face.family(), tokens.UI_FAMILY)
        self.assertEqual(face.families(), expected_chain)
        self.assertEqual(QFontInfo(face).family(), tokens.UI_FAMILY)
        self.assertEqual(face.hintingPreference(), QFont.HintingPreference.PreferNoHinting)
        self.assertEqual(face.styleStrategy(), QFont.StyleStrategy.PreferAntialias)

        sheet = theme.stylesheet()
        self.assertGreaterEqual(sheet.count(expected_qss), 2)
        editor = QLineEdit("Привет 你好 こんにちは 안녕하세요")
        readout = QLabel("Καλώς ήρθατε")
        readout.setProperty("vernier", "readout")
        self.addCleanup(editor.deleteLater)
        self.addCleanup(readout.deleteLater)
        editor.setStyleSheet(sheet)
        readout.setStyleSheet(sheet)
        editor.ensurePolished()
        readout.ensurePolished()
        for widget in (editor, readout):
            self.assertEqual(widget.font().family(), tokens.UI_FAMILY)
            self.assertEqual(widget.font().families(), expected_chain)
            self.assertEqual(QFontInfo(widget.font()).family(), tokens.UI_FAMILY)

        # Switching away clears the Hanken Grotesk fallback chain; switching back restores it.
        theme.set_ui_font("system", platform="win32", available=win_available)
        retargeted_system = theme._retarget_qfont(face, monospace=False)
        self.assertEqual(retargeted_system.family(), "Segoe UI")
        self.assertEqual(retargeted_system.families(), ["Segoe UI"])
        self.assertEqual(retargeted_system.hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)
        self.assertNotIn("Microsoft YaHei UI", theme.stylesheet())

        theme.set_ui_font("default", platform="win32", available=win_available)
        retargeted_default = theme._retarget_qfont(retargeted_system, monospace=False)
        self.assertEqual(retargeted_default.family(), tokens.UI_FAMILY)
        self.assertEqual(retargeted_default.families(), expected_chain)
        self.assertEqual(retargeted_default.hintingPreference(), QFont.HintingPreference.PreferNoHinting)
        self.assertEqual(retargeted_default.styleStrategy(), QFont.StyleStrategy.PreferAntialias)

        retargeted_mono = theme._retarget_qfont(face, monospace=True)
        self.assertEqual(retargeted_mono.family(), tokens.MONO_FAMILY)
        self.assertEqual(retargeted_mono.families(), [tokens.MONO_FAMILY])
        self.assertEqual(retargeted_mono.hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)

        # Non-Windows platforms do not append Windows fallbacks or register Windows substitutes.
        theme.init_fonts("default", platform="linux")
        self.assertEqual(QFont.substitutes(tokens.UI_FAMILY), [])
        self.assertEqual(theme.font(tokens.TYPE["body"]).families(), [tokens.UI_FAMILY])
        self.assertNotIn("Microsoft YaHei UI", theme.stylesheet())

    def test_action_button_built_after_a_saved_choice_takes_the_active_face(self):
        # polish300 #3: main() sets the app font in the default face before the saved choice is
        # read; an ActionButton that only inherited it stayed in Hanken Grotesk on a fresh start.
        import widgets
        theme.set_ui_font("readable")
        button = widgets.ActionButton("Get update")
        self.addCleanup(button.deleteLater)
        self.assertNotEqual(self.app.font().family(), theme.sans())
        self.assertEqual(button.font().family(), theme.sans())
        theme.apply_ui_font("default", app=self.app)
        self.assertEqual(button.font().family(), tokens.UI_FAMILY)

    def test_live_font_switch_updates_window_stylesheet_and_explicit_widgets(self):
        class CustomFontWidget(QWidget):
            def __init__(self, parent=None):
                super().__init__(parent)
                self.refreshes = 0

            def refresh_fonts(self):
                self.refreshes += 1

        window = QWidget()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        layout = QVBoxLayout(window)

        option = QLabel("Display font")
        option.setFont(theme.font(tokens.TYPE["option"], 600))
        mono = QLabel("127.0.0.1:45678")
        mono.setFont(theme.mono_font(tokens.TYPE["field_mono"], 400))
        eyebrow = QLabel("APPEARANCE")
        eyebrow.setFont(theme.eyebrow_font("eyebrow"))
        editor = QLineEdit("Beamer")
        custom = CustomFontWidget()

        for widget in (option, mono, eyebrow, editor, custom):
            layout.addWidget(widget)

        def cleanup():
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()

        self.addCleanup(cleanup)
        theme.apply_window_appearance(window)
        window.show()
        self.app.processEvents()

        self.assertEqual(option.font().family(), tokens.UI_FAMILY)
        self.assertEqual(mono.font().family(), tokens.MONO_FAMILY)
        self.assertEqual(option.font().hintingPreference(), QFont.HintingPreference.PreferNoHinting)

        theme.apply_ui_font("system", app=self.app)
        self.app.processEvents()
        system_sans = theme.sans()
        system_mono = theme.mono()
        self.assertNotEqual(system_sans, tokens.UI_FAMILY)
        self.assertEqual(self.app.font().family(), system_sans)
        self.assertEqual(option.font().family(), system_sans)
        self.assertEqual(option.font().pixelSize(), round(tokens.TYPE["option"]))
        self.assertEqual(int(option.font().weight()), 600)
        self.assertEqual(option.font().hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)
        self.assertEqual(mono.font().family(), system_mono)
        self.assertEqual(mono.font().pixelSize(), round(tokens.TYPE["field_mono"]))
        self.assertEqual(eyebrow.font().family(), system_sans)
        self.assertEqual(eyebrow.font().capitalization(), QFont.Capitalization.AllUppercase)
        self.assertGreater(eyebrow.font().letterSpacing(), 0.0)
        self.assertIn(f'font-family: "{system_sans}"', window.styleSheet())
        self.assertIn(f'font-family: "{system_mono}"', window.styleSheet())
        self.assertGreaterEqual(custom.refreshes, 1)

        theme.apply_ui_font("default", app=self.app)
        self.app.processEvents()
        self.assertEqual(self.app.font().family(), tokens.UI_FAMILY)
        self.assertEqual(option.font().family(), tokens.UI_FAMILY)
        self.assertEqual(option.font().hintingPreference(), QFont.HintingPreference.PreferNoHinting)
        self.assertEqual(mono.font().family(), tokens.MONO_FAMILY)
        self.assertIn(f'font-family: "{tokens.UI_FAMILY}"', window.styleSheet())

    def test_bundled_and_system_fonts_render_without_clipping_at_100_and_150_zoom(self):
        for choice in ui_font.CHOICES:
            theme.apply_ui_font(choice, app=self.app)
            for size_key in ("small", "note", "body", "option", "section", "page_title"):
                metrics = QFontMetrics(theme.font(tokens.TYPE[size_key], 600))
                self.assertGreater(metrics.height(), 0, (choice, size_key))
                self.assertGreater(metrics.horizontalAdvance("Beamer settings 123456"), 0, (choice, size_key))
            mono_metrics = QFontMetrics(theme.mono_font(tokens.TYPE["field_mono"], 400))
            self.assertGreater(mono_metrics.height(), 0, (choice, "mono"))
            self.assertGreater(mono_metrics.horizontalAdvance("192.0.2.7:45678"), 0, (choice, "mono"))

            content = QWidget()
            layout = QVBoxLayout(content)
            layout.setContentsMargins(16, 16, 16, 16)
            layout.setSpacing(8)
            labels = []
            for text, face in (
                ("App preferences", theme.font(tokens.TYPE["page_title"], 600)),
                ("APPEARANCE", theme.eyebrow_font("eyebrow")),
                ("Interface font and readability", theme.font(tokens.TYPE["option"], 600)),
                ("Switch between Beamer's bundled font and the system font.", theme.font(tokens.TYPE["body"], 400)),
                ("192.168.1.42:45678", theme.mono_font(tokens.TYPE["field_mono"], 400)),
            ):
                label = QLabel(text)
                label.setFont(face)
                layout.addWidget(label)
                labels.append(label)
            action = QPushButton("Reset font")
            layout.addWidget(action)
            editor = QLineEdit("Beamer")
            layout.addWidget(editor)
            layout.addStretch(1)

            view = window_zoom.ZoomView(content)
            view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            theme.apply_window_appearance(view)
            view.show()
            try:
                for zoom in (1.0, 1.5):
                    with self.subTest(choice=choice, zoom=zoom):
                        width, height = ui_zoom.window_size(900, 640, zoom, (640, 540), (1920, 1080))
                        view.resize(round(width), round(height))
                        view.set_zoom(zoom)
                        for _ in range(3):
                            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                            self.app.processEvents()
                        for label in labels:
                            metrics = QFontMetrics(label.font())
                            self.assertGreaterEqual(
                                label.width(),
                                metrics.horizontalAdvance(label.text()),
                                f"horizontal clip for {choice} @ {zoom}x: {label.text()!r}",
                            )
                            self.assertGreaterEqual(
                                label.height(),
                                metrics.height(),
                                f"vertical clip for {choice} @ {zoom}x: {label.text()!r}",
                            )
                        image = view.grab().toImage()
                        self.assertFalse(image.isNull())
                        self.assertGreater(image.width(), 0)
                        self.assertGreater(image.height(), 0)
            finally:
                view.close()
                view.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

    def test_pair_code_edit_keeps_default_mono_hinting_and_retargets_on_switch(self):
        import machines_win

        theme.init_fonts("default")
        self.app.setFont(theme.font(tokens.TYPE["body"]))
        self.assertEqual(self.app.font().hintingPreference(), QFont.HintingPreference.PreferNoHinting)

        edit = machines_win.PairCodeEdit()
        self.addCleanup(edit.deleteLater)
        self.assertEqual(edit.font().family(), tokens.MONO_FAMILY)
        self.assertEqual(edit.font().hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)
        self.assertEqual(edit.font().styleStrategy(), QFont.StyleStrategy.PreferDefault)

        theme.apply_ui_font("system", app=self.app, windows=(edit,))
        self.assertEqual(edit.font().family(), theme.mono())
        self.assertEqual(edit.font().hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)

        theme.apply_ui_font("default", app=self.app, windows=(edit,))
        self.assertEqual(edit.font().family(), tokens.MONO_FAMILY)
        self.assertEqual(edit.font().hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)
        self.assertEqual(edit.font().styleStrategy(), QFont.StyleStrategy.PreferDefault)


if __name__ == "__main__":
    unittest.main()
