"""Capture synthetic shortcut settings without ordering a native window."""

import copy
import json
import sys
from pathlib import Path

from mac_app.tests.design_offscreen import AppKit, capture, offscreen_control_window, rect_list, settle


def render(destination, phase):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    control = offscreen_control_window()
    records = []
    before = copy.deepcopy(control.settings_store.current())
    try:
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for width in (1300, 900):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                control.windowDidResize_(None)
                control._select_page("features")
                keys = ("desktop-shortcuts",) if phase == "after" else ("desktop-shortcuts", "shortcut")
                for key in keys:
                    if phase == "after":
                        ledger = control.feature_ledger
                        ledger.select("desktop-shortcuts")
                    else:
                        control.feature_ledger.select(key)
                    settle(control.window)
                    page = control.pages["features"]
                    origin = 0
                    if phase == "after" and not control.feature_ledger.layout._beside:
                        origin = control.feature_ledger.detail_well.convertRect_toView_(
                            control.feature_ledger.detail_well.bounds(), page.documentView()).origin.y
                    page.contentView().scrollToPoint_((0, origin))
                    page.reflectScrolledClipView_(page.contentView())
                    settle(control.window)
                    stem = f"{phase}-mac-{appearance}-{width}"
                    if key == "shortcut":
                        stem += "-switch"
                    path = destination / (stem + ".png")
                    panel = (control.shortcut_customiser.module.view if phase == "after"
                             else control.feature_ledger.detail_well)
                    path.write_bytes(capture(panel))
                    (destination / (stem + "-viewport.png")).write_bytes(capture(control.window.contentView()))
                    records.append(dict(file=path.name, appearance=appearance, requested_width=width,
                                        window=rect_list(control.window.frame()),
                                        window_visible=bool(control.window.isVisible()),
                                        panel=rect_list(panel.bounds()),
                                        document=rect_list(page.documentView().bounds()),
                                        viewport=rect_list(page.contentView().bounds()),
                                        rows=([dict(key=key,
                                            frame=rect_list(row["view"].convertRect_toView_(row["view"].bounds(), panel)),
                                            recorder=rect_list(row["recorder"].view.convertRect_toView_(
                                                row["recorder"].view.bounds(), panel)),
                                            caps=[rect_list(cap.convertRect_toView_(cap.bounds(), panel))
                                                  for cap in row["recorder"].caps.arrangedSubviews()])
                                            for key, row in control.shortcut_customiser.rows.items()]
                                            if phase == "after" else [])))
                    assert not control.window.isVisible()
        assert control.settings_store.current() == before, "Captures changed synthetic settings"
        (destination / f"{phase}-mac-geometry.json").write_text(json.dumps(records, indent=2) + "\n")
        print(f"Saved {len(records)} {phase} Mac shortcut captures; windows never ordered")
    finally:
        control.window.close()


if __name__ == "__main__":
    render(sys.argv[1], sys.argv[2])
