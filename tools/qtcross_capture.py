"""Capture the open Crossing decks using synthetic settings and offscreen Qt."""

import argparse
import json
import os
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT / "win_app/tests"), str(ROOT)]

import app_config
import test_winzone
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QStyle, QStyleOptionButton
import theme


def capture_deck(window, fixture, path):
    scroll = window.crossing_deck_scroll
    viewport = scroll.viewport()
    bar = scroll.verticalScrollBar()
    height = bar.maximum() + viewport.height()
    ratio = window.devicePixelRatioF()
    canvas = QImage(round(viewport.width() * ratio), round(height * ratio), QImage.Format.Format_ARGB32)
    canvas.setDevicePixelRatio(ratio)
    canvas.fill(QColor(theme.colour("ground")))
    painter = QPainter(canvas)
    try:
        for position in range(0, height, viewport.height()):
            bar.setValue(position)
            fixture.settle()
            point = viewport.mapTo(window, QPoint())
            rect = QRect(round(point.x() * ratio), round(point.y() * ratio),
                         round(viewport.width() * ratio), round(viewport.height() * ratio))
            painter.drawPixmap(0, bar.value(), window.grab().copy(rect))
    finally:
        painter.end()
        bar.setValue(0)
        fixture.settle()
    if not canvas.save(str(path)):
        raise RuntimeError("Scrolled deck capture failed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("palette", choices=("light", "dark"))
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen" or "qtcross" not in os.environ.get("HOME", ""):
        raise RuntimeError("An offscreen Qt synthetic QTCROSS profile is required")
    args.destination.mkdir(parents=True, exist_ok=True)
    original = test_winzone.write_synthetic_settings

    def settings(folder):
        path = original(folder)
        document = app_config.load_settings(path)
        document["peers"] = document["peers"][:1]
        document.pop("crossing_desk", None)
        document["peers"][0]["name"] = "MacBook Pro"
        document["peers"][0]["label"] = "MacBook Pro"
        app_config.write_settings(path, document)
        return path

    fixture = test_winzone.WinzoneTests()
    fixture.setUpClass()
    records = []
    try:
        with mock.patch.object(test_winzone, "write_synthetic_settings", settings):
            fixture.setUp()
        window = fixture.window
        window._apply_appearance(args.palette)
        page = window.crossing_page
        for width, height in ((900, 640), (640, 600)):
            window.resize(width, height)
            fixture.settle()
            for extras, name in ((False, "controls"), (True, "additional")):
                page.show_extras(extras)
                window.crossing_deck_scroll.verticalScrollBar().setValue(0)
                fixture.settle()
                if not extras:
                    for control in (window.profile_ledger_module, window.crossing_zone_module,
                                    window.resistance_module, window.way_home_module, window.shortcut_module):
                        preferred = max(control.heightForWidth(control.width()), control.sizeHint().height())
                        if control.height() > preferred * 1.25 + 32:
                            raise AssertionError("The open controls retained another deck's height")
                stem = f"{sys.platform}-{args.palette}-{width}x{height}-{name}"
                if not window.grab().save(str(args.destination / f"{stem}.png")):
                    raise RuntimeError("Window capture failed")
                capture_deck(window, fixture, args.destination / f"{stem}-deck.png")
                tools = []
                for tool, button in window.crossing_tool_buttons.items():
                    option = QStyleOptionButton()
                    button.initStyleOption(option)
                    room = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
                    if button.fontMetrics().horizontalAdvance(button.text()) > room.width():
                        raise AssertionError(f"Clipped {tool} tool at {width}")
                    tools.append({"tool": tool, "width": button.width(), "text_room": room.width()})
                scroll = window.crossing_deck_scroll
                if scroll.viewport().height() < 100 or scroll.horizontalScrollBar().maximum():
                    raise AssertionError("The deck needs usable height without horizontal scrolling")
                records.append({"size": [window.width(), window.height()], "deck": name,
                                "document_height": scroll.widget().height(),
                                "controls": {key: {"width": control.width(), "height": control.height(),
                                                   "natural_height": control.heightForWidth(control.width())
                                                   if control.hasHeightForWidth() else control.sizeHint().height()}
                                             for key in ("profile_ledger_module", "crossing_zone_module",
                                                         "resistance_module", "way_home_module", "shortcut_module")
                                             for control in (getattr(window, key),)},
                                "map_height": window.atlas_canvas.height(),
                                "stage_y": window.crossing_stage.mapTo(window, QPoint()).y(),
                                "deck_height": scroll.viewport().height(), "tools": tools})
        (args.destination / f"{sys.platform}-{args.palette}-geometry.json").write_text(
            json.dumps(records, indent=2), encoding="utf-8")
        print(f"{sys.platform} {args.palette}: four windows and four full decks captured; geometry passed")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
