"""Capture the actual Design colour control from synthetic settings, without an onscreen window."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def mac(destination):
    sys.path.insert(0, str(ROOT / "mac_app"))
    from mac_app.tests.design_offscreen import capture, offscreen_control_window, rect_list, settle
    import theme

    control = offscreen_control_window()
    records = []
    try:
        choice = control.glow_colour_select
        choice.choose("sunset")
        control.tile_hover.stop()
        for dark in (False, True):
            theme.set_dark(dark)
            theme.repaint(control.window.contentView())
            for width, size in ((1200, "default"), (640, "narrow")):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                choice.arrange(choice.view.bounds().size.width)
                scroll = control.pages["design"]
                clip, page = scroll.contentView(), scroll.documentView()
                rect = control.colour_module.convertRect_toView_(control.colour_module.bounds(), page)
                maximum = max(0, page.frame().size.height - clip.bounds().size.height)
                clip.scrollToPoint_((0, min(maximum, max(0, rect.origin.y - 12))))
                scroll.reflectScrolledClipView_(clip)
                settle(control.window)
                assert not control.window.isVisible()
                prefix = f"mac-{'dark' if dark else 'light'}-{size}"
                (destination / f"{prefix}.png").write_bytes(capture(control.window.contentView()))
                (destination / f"{prefix}-strip.png").write_bytes(capture(choice.view))
                records.append(dict(platform="mac", theme="dark" if dark else "light", size=size,
                                    strip=rect_list(choice.view.bounds()),
                                    overflow=not choice.previous.isHidden(),
                                    values=[value for value, _title in choice.choices], selected=choice.value,
                                    window_visible=bool(control.window.isVisible())))
    finally:
        control.previews.stop()
        control.window.close()
    return records


def qt(destination):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, str(ROOT / "win_app"))
    sys.path.insert(0, str(ROOT / "win_app" / "tests"))
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtWidgets import QApplication, QScrollArea
    from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
    import theme

    app = QApplication.instance() or QApplication([])
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE["body"]))
    records = []

    def settle():
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            app.processEvents()

    with tempfile.TemporaryDirectory() as directory:
        control = SyntheticWindow(write_synthetic_settings(Path(directory)))
        try:
            control.full_screen_timer.stop()
            control.refresh_timer.stop()
            control.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            control.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            control._select_page("design")
            control._page_ledgers["design"].select("colour-palette")
            control.show()
            choice = control.glow_colour_choice
            choice.choose("sunset")
            control.tile_hover.stop()
            for dark in (False, True):
                theme.set_dark(dark)
                theme.apply_stylesheet(app)
                for width, size in ((1200, "default"), (640, "narrow")):
                    control.resize(width, 900)
                    settle()
                    choice.set_value("sunset")
                    settle()
                    page_scroll = control.stack.currentWidget().findChild(QScrollArea)
                    page_scroll.ensureWidgetVisible(choice.view, 0, 16)
                    settle()
                    prefix = f"qt-{'dark' if dark else 'light'}-{size}"
                    if not control.grab().save(str(destination / f"{prefix}.png")):
                        raise RuntimeError("Could not save Qt page")
                    if not choice.view.grab().save(str(destination / f"{prefix}-strip.png")):
                        raise RuntimeError("Could not save Qt colour strip")
                    records.append(dict(platform="qt", theme="dark" if dark else "light", size=size,
                                        strip=[0, 0, choice.view.width(), choice.view.height()],
                                        overflow=not choice.previous.isHidden(), values=list(choice.values),
                                        selected=choice.value, offscreen=True))
        finally:
            control.design_picker.hide()
            control.server.stop()
            control.close()
            control.deleteLater()
            settle()
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=("mac", "qt"))
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    arguments.output.mkdir(parents=True, exist_ok=True)
    records = (mac if arguments.platform == "mac" else qt)(arguments.output)
    (arguments.output / f"{arguments.platform}-measurements.json").write_text(json.dumps(records, indent=2) + "\n")
    print(f"Captured {len(records)} {arguments.platform} theme/width cases from synthetic settings")
