"""Render the real scope header without showing or activating a window."""

import argparse
import json
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def peers(count):
    from core import protocol
    return [{"id": protocol.id_text(bytes([40 + index]) * 16),
             "name": f"Synthetic computer {index + 1}", "host": "192.0.2.20", "port": 24820,
             "token": f"synthetic-render-only-{index}", "side": "right",
             "ways": {"edge": True, "notch": True, "thirds": [], "corners": [], "corner": False}}
            for index in range(count)]


def mac(destination, resources):
    sys.path.insert(0, str(ROOT / "mac_app"))
    import AppKit
    import Quartz
    import theme
    from mac_app.tests.test_window_geometry import offscreen_control_window
    from mac_app.tests.design_offscreen import settle, rect_list

    AppKit.NSApplication.sharedApplication()
    theme.init_fonts()
    control = offscreen_control_window()
    resources.callback(control.window.close)
    control._select_page("design")
    records = []
    for count in (0, 1, 3):
        control.settings_store._cache["peers"] = peers(count)
        control._refresh_design_targets()
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for width in (640, 1100):
                control.window.setFrame_display_(((100000, 100000), (width, 1000)), False)
                for _ in range(4):
                    settle(control.window)
                choice = control.design_target_select
                view = control.design_browse
                w, h = view.bounds().size
                context = Quartz.CGBitmapContextCreate(
                    None, round(w * 2), round(h * 2), 8, 0,
                    Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
                    Quartz.kCGImageAlphaPremultipliedLast)
                Quartz.CGContextScaleCTM(context, 2, 2)
                Quartz.CGContextSetRGBFillColor(context, *theme.rgb(theme.T["panel"]), 1)
                Quartz.CGContextFillRect(context, ((0, 0), (w, h)))
                view.layer().renderInContext_(context)
                rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(context))
                name = f"mac-{count}-{width}-{appearance}.png"
                (destination / name).write_bytes(bytes(rep.representationUsingType_properties_(
                    AppKit.NSBitmapImageFileTypePNG, {})))
                frames = [rect_list(cell.frame()) for _, cell, _ in choice.cells]
                record = dict(file=name, computers=count, appearance=appearance, width=width,
                              scope_width=choice.view.bounds().size.width,
                              titles=[title for _, title in choice.choices], frames=frames,
                              selected=[key for key, cell, _ in choice.cells if cell.accessibilityValue() == 1],
                              window_visible=control.window.isVisible())
                assert len(frames) == 1 + count + bool(count), record
                assert len(record["selected"]) == 1, record
                assert not record["window_visible"], record
                for x, y, cw, ch in frames:
                    assert x >= 0 and x + cw <= record["scope_width"] + .5 and ch >= 30, record
                records.append(record)
    return records


def qt(destination, resources):
    sys.path.insert(0, str(ROOT / "win_app"))
    sys.path.insert(0, str(ROOT / "win_app/tests"))
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    import theme
    from test_settings_layout_acceptance import SyntheticWindow, responder_harness, write_synthetic_settings

    app = QApplication.instance() or QApplication([])
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE["body"]))
    records = []
    with ExitStack() as local:
        folder = local.enter_context(tempfile.TemporaryDirectory())
        with mock.patch.object(responder_harness, "free_port", return_value=24820):
            window = SyntheticWindow(write_synthetic_settings(Path(folder)))
        local.callback(window.close)
        local.callback(window.server.stop)
        local.callback(window.tile_hover.stop)
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window._select_page("design")
        window.show()
        for count in (0, 1, 3):
            machines = peers(count)
            settings = {**window._crossing_settings(), "peers": machines, "zones": []}
            with mock.patch.object(window, "_crossing_settings", return_value=settings), mock.patch.object(
                    window, "_crossing_machines", return_value=[(p["id"], p["name"]) for p in machines]):
                window._refresh_design_targets()
            for appearance in ("light", "dark"):
                window._apply_appearance(appearance)
                for width in (640, 1100):
                    window.resize(width, 1000)
                    for _ in range(8):
                        app.processEvents()
                    choice = window.design_target_choice
                    name = f"{sys.platform}-{count}-{width}-{appearance}.png"
                    window.design_preview_stage.grab().save(str(destination / name))
                    titles = [choice.itemText(i) for i in range(choice.count())]
                    record = dict(file=name, computers=count, appearance=appearance, width=width,
                                  titles=titles, selected=choice.currentIndex(),
                                  offscreen=window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
                    assert titles.count("For all crossings") == 1 and len(titles) == 1 + count + bool(count), record
                    assert record["offscreen"], record
                    records.append(record)
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=("mac", "qt"))
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=True)
    with ExitStack() as resources:
        records = (mac if args.platform == "mac" else qt)(args.destination, resources)
    (args.destination / f"{args.platform}-{sys.platform}.json").write_text(json.dumps(records, indent=2) + "\n")
    print(f"{len(records)} real offscreen renders: {args.destination}")
