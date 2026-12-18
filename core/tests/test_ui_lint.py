"""Exercise copy checks without importing either desktop toolkit."""

import unittest

from tools import ui_lint


class UiLintTests(unittest.TestCase):
    def test_desktop_and_core_copy(self):
        issues = list(ui_lint.lint())
        self.assertFalse(issues, "\n".join(issues))

    def test_translation_arguments_and_literals(self):
        for source, rule in (
            ('units = ("B", "KiB", "MB")', "binary unit"),
            ('tr("2 MiB")', "binary unit"),
            ('trn("byte", "{count} KiB", n)', "binary unit"),
            ('view.setText(f"{total:.1f} GiB")', "binary unit"),
            ('N_("Too  many")', "double space"),
            ('QLabel("Ready  now")', "double space"),
            ('trc("hint", "Ready" if ok else "Waiting ·")', "trailing separator"),
            ('label = tr("{name} | ").format(name=name)', "trailing separator"),
            ('button.set_title(tr("Select All"))', "title-case button"),
            ('label, action = tr("Open Settings"), "open"', "title-case button"),
            ('QPushButton(tr("Save As…"))', "title-case button"),
            ('widgets.action_button(N_("Check for Updates"), callback)', "title-case button"),
            ('alert.addButtonWithTitle_("Start Again")', "title-case button"),
            ('self.retry_button.setText(tr("Try Again"))', "title-case button"),
        ):
            with self.subTest(source=source):
                issues = ui_lint.lint_source(source, "sample.py")
                self.assertEqual(len(issues), 1)
                self.assertTrue(issues[0].startswith("sample.py:1: " + rule), issues)

    def test_british_spelling(self):
        for word in ("Color", "behavior", "Center", "canceled"):
            with self.subTest(word=word):
                self.assertEqual(list(ui_lint.problems(word)), ["US spelling"])

    def test_code_and_named_destinations_are_not_copy_errors(self):
        source = """
# 16 MiB internal buffer
config = {"color": "center", "behavior": "canceled"}
log.warning("Failed  again")
trc("color", "Colour")
tr('<span style="color: red">{color} cancelled</span>')
tr(" · ").join(parts)
tr("Response: —")
choices.append(f"{name} · " + status)
QLabel(tr("System Settings"))
QPushButton(tr("Open Computers"))
widgets.action_button(tr("Start App Beam"), callback)
widgets.action_button(tr("Already on in System Settings"), callback)
QPushButton(tr("Choose a USB device"))
"""
        self.assertEqual(ui_lint.lint_source(source), [])
