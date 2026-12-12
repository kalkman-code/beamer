"""Capture the App page's keyboard shortcuts through Qt's offscreen platform.

Usage: QT_QPA_PLATFORM=offscreen python render_app_shortcuts.py <folder> <stem> [language]
One shortcut is changed and one is turned off first, so the capture shows every row state.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402

import test_settings_ledger as fixture  # noqa: E402


def render(destination, stem, language=None):
    if language:
        from core import i18n
        i18n.install(language)
        stem += "-" + language
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    fixture.SettingsLedgerJourneys.setUpClass()
    case = fixture.SettingsLedgerJourneys("test_delegate_rows_keep_focus_visible_when_selected")
    case.setUp()
    try:
        window = case.window
        editor = window.app_shortcuts
        keys = list(editor.rows)
        editor.edit(keys[0], "ctrl+alt+f10")
        editor.edit(keys[-1], "")
        for appearance, width in (("light", 1100), ("light", 640), ("dark", 1100)):
            window._apply_appearance(appearance)
            window.resize(width, 900)
            case.settle()
            window.settings_filter.navigate("app", "keyboard-shortcuts")
            for _ in range(8):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                case.app.processEvents()
            name = f"{stem}-{appearance}-{width}"
            window.grab().save(str(destination / f"{name}.png"))
            panel = editor.parentWidget()
            while panel is not None and type(panel).__name__ != "SectionPanel":
                panel = panel.parentWidget()
            (panel or editor).grab().save(str(destination / f"{name}-section.png"))
            heights = sorted({row["view"].height() for row in editor.rows.values()})
            print(name, "rows", len(editor.rows), "heights", heights, "section", (panel or editor).height())
        recorder = editor.rows[keys[1]].get("recorder")
        if recorder is not None:
            recorder.click()
            case.settle()
            window.grab().save(str(destination / f"{stem}-dark-1100-recording.png"))
            recorder.cancel()
    finally:
        case.tearDown()
        case.doCleanups()


if __name__ == "__main__":
    render(*sys.argv[1:4])
