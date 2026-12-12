"""Read every settings page under Windows contrast colours without changing the desktop."""

from unittest import TestCase, mock

from tests import test_appearance_contrast as appearance

from PySide6.QtGui import QColor, QPalette

import theme


class HighContrastPages(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = appearance.AppearanceContrast()
        cls.addClassCleanup(appearance.AppearanceContrast.doClassCleanups)
        cls.probe.setUpClass()
        cls.addClassCleanup(cls.probe.tearDownClass)

    def test_every_page_reads_in_dark_and_light_contrast_themes(self):
        probe = self.probe
        for background, foreground in (("#202020", "#ffffff"), ("#ffffff", "#000000")):
            with self.subTest(background=background):
                colours = {
                    "window": background, "text": foreground, "highlight": "#008080",
                    "highlight_text": "#ffffff", "disabled": "#808080",
                }
                with mock.patch.object(theme, "system_high_contrast", return_value=colours):
                    probe.window._apply_appearance("dark")
                probe.settle()
                self.assertEqual(theme.colour("ground"), background)
                probe.expected_card_palette = {"panel": background, "rule": background}
                checked, cards, failures = probe.sweep(f"contrast-{background}")
                self.assertGreater(checked, 100)
                self.assertGreaterEqual(cards, 10)
                self.assertEqual(failures, [])

                probe.show_page("parity")
                page = probe.window.stack.currentWidget()
                bar = page.scroll.verticalScrollBar()
                maximum = bar.maximum()
                step = max(1, page.scroll.viewport().height() - 40)
                seen, support_checked, failures = set(), 0, []
                probe.clipped_texts = set()
                for position in dict.fromkeys((*range(0, maximum + 1, step), maximum)):
                    bar.setValue(position)
                    probe.settle()
                    image = probe.window.grab().toImage()
                    count, text_failures = probe.check_text(image, f"contrast-{background}/parity/{position}", seen)
                    support_checked += count
                    failures += text_failures
                count, text_failures = probe.revisit_clipped(page.scroll, f"contrast-{background}/parity", seen)
                support_checked += count
                failures += text_failures
                failures += [f"parity: {text[:40]!r} never fully in view"
                             for _widget, text in probe.clipped_texts - seen]
                self.assertGreater(support_checked, 100)
                self.assertEqual(failures, [])

                with mock.patch.object(theme, "system_high_contrast", return_value={**colours, "highlight": "#ffff00", "highlight_text": "#000000"}):
                    probe.window._apply_appearance("dark")
                probe.settle()
                for widget in (probe.window, probe.window.language_choice):
                    with self.subTest(palette_owner=widget.metaObject().className()):
                        self.assertEqual(widget.palette().color(QPalette.ColorRole.Highlight), QColor("#ffff00"))
                        self.assertEqual(widget.palette().color(QPalette.ColorRole.HighlightedText), QColor("#000000"))
