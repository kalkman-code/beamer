"""Offscreen panel captures from synthetic settings without ordering a window."""

import copy
import json
import sys
from pathlib import Path
from unittest import mock

from core import feature_flags
from mac_app.tests.design_offscreen import AppKit, capture, offscreen_control_window, rect_list, settle
import theme


def render(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with mock.patch.object(feature_flags, "BEAM_ENABLED", True), \
            mock.patch.object(feature_flags, "HEADLESS_ENABLED", True):
        control = offscreen_control_window()
    try:
        before = copy.deepcopy(control.settings_store.current())
        control.window.setFrame_display_(((100000, 100000), (900, 640)), False)
        control._select_page("features")
        ledger = control.feature_ledger
        measurements = []
        for key, title, *_ in ledger.capabilities:
            ledger.select(key)
            settle(control.window)
            well = ledger.detail_well
            well.setWantsLayer_(True)
            layer = well.layer()
            width, colour = layer.borderWidth(), layer.borderColor()
            try:
                layer.setBorderWidth_(1)
                layer.setBorderColor_(theme.colour("signal").CGColor())
                (destination / (key + ".png")).write_bytes(capture(well))
            finally:
                layer.setBorderWidth_(width)
                layer.setBorderColor_(colour)
            measurements.append({"key": key, "title": title,
                                 "panel": rect_list(well.bounds()),
                                 "viewport": rect_list(control.pages["features"].contentView().bounds()),
                                 "window_visible": bool(control.window.isVisible())})
            if control.window.isVisible():
                raise AssertionError("The capture window must stay offscreen")
        if control.settings_store.current() != before:
            raise AssertionError("Inspecting Features changed saved settings")
        (destination / "measurements.json").write_text(json.dumps(measurements, indent=2) + "\n")
        print(f"Captured {len(measurements)} outlined Features panels from synthetic settings")
    finally:
        control.window.close()


if __name__ == "__main__":
    render(sys.argv[1])
