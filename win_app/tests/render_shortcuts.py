"""Capture synthetic shortcut settings through Qt's offscreen platform."""

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QWidget

import theme
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


def settle(app):
    for _ in range(8):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        app.processEvents()


def render(destination, phase):
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        raise RuntimeError("Shortcut captures require QT_QPA_PLATFORM=offscreen")
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE["body"]))
    records = []
    with tempfile.TemporaryDirectory(prefix="shortcut-render-") as temporary:
        path = write_synthetic_settings(Path(temporary))
        window = SyntheticWindow(path)
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        try:
            window.show()
            settle(app)
            original = path.read_bytes()
            for appearance in ("light", "dark"):
                window._apply_appearance(appearance)
                for width in (1300, 640):
                    window.resize(width, 900)
                    keys = ("desktop-shortcuts",) if phase == "after" else ("desktop-shortcuts", "keyboard-shortcut")
                    for key in keys:
                        window._select_feature_capability(key)
                        settle(app)
                        if phase == "after" and window.features_page._narrow:
                            window.features_page._scroll_page_to_detail()
                            settle(app)
                        stem = f"{phase}-win-{appearance}-{width}"
                        if key == "keyboard-shortcut":
                            stem += "-switch"
                        output = destination / (stem + ".png")
                        panel = window.shortcut_customiser if phase == "after" else window.features_page.detail
                        raster = panel.grab()
                        if raster.isNull() or not raster.save(str(output)):
                            raise RuntimeError(f"Could not save {output}")
                        window.grab().save(str(destination / (stem + "-viewport.png")))
                        children = []
                        for child in panel.findChildren(QWidget):
                            if child.isHidden():
                                continue
                            point = child.mapTo(panel, QPoint())
                            children.append(dict(kind=type(child).__name__,
                                                 rect=[point.x(), point.y(), child.width(), child.height()]))
                        records.append(dict(file=output.name, appearance=appearance, requested_width=width,
                                            window=[window.width(), window.height()],
                                            offscreen=window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen),
                                            platform=app.platformName(), panel=[panel.width(), panel.height()],
                                            dpr=window.devicePixelRatioF(), children=children))
            assert path.read_bytes() == original, "Captures changed synthetic settings"
            (destination / f"{phase}-win-geometry.json").write_text(json.dumps(records, indent=2) + "\n")
            print(f"Saved {len(records)} {phase} Qt shortcut captures; platform={app.platformName()}")
        finally:
            window.design_picker.hide()
            window.server.stop()
            window.close()
            window.deleteLater()
            settle(app)


if __name__ == "__main__":
    render(sys.argv[1], sys.argv[2])
