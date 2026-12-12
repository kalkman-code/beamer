"""Offscreen evidence capture for the Mac UI; no window is ordered or activated."""

import argparse
import json
from pathlib import Path
import statistics
import time
from unittest import mock

from mac_app.tests.design_offscreen import offscreen_control_window, resize_measurements, settle
from mac_app.tests.settings_layout_offscreen import measure, render
import theme


def capture(destination):
    destination.mkdir(parents=True, exist_ok=True)
    records = []
    theme.init_fonts()
    for dark, appearance in ((True, "dark"), (False, "light")):
        started = time.perf_counter()
        with mock.patch.object(theme, "system_dark", return_value=dark):
            control = offscreen_control_window()
        construction_ms = (time.perf_counter() - started) * 1000
        try:
            folder = destination / appearance
            folder.mkdir(parents=True, exist_ok=True)
            for width, height in ((320, 300), (640, 540), (900, 640)):
                control.window.setFrame_display_(((100000, 100000), (width, height)), False)
                settle(control.window)
                for key in control.pages:
                    switches = []
                    for _ in range(3):
                        control._select_page("overview" if key != "overview" else "connection")
                        started = time.perf_counter()
                        control._select_page(key)
                        control.window.contentView().layoutSubtreeIfNeeded()
                        switches.append((time.perf_counter() - started) * 1000)
                    settle(control.window)
                    record = measure(control, key)
                    record.update(appearance=appearance, requested=[width, height],
                                  construction_ms=construction_ms, switch_layout_ms=switches)
                    refreshes = []
                    for _ in range(3):
                        started = time.perf_counter()
                        control.refresh()
                        control.window.contentView().layoutSubtreeIfNeeded()
                        refreshes.append((time.perf_counter() - started) * 1000)
                    record["refresh_layout_ms"] = refreshes
                    scroll = control.pages[key]
                    clip = scroll.contentView()
                    maximum = max(0, scroll.documentView().bounds().size.height - clip.bounds().size.height)
                    positions = (("top", 0), ("bottom", maximum)) if key == "design" else (("top", 0),)
                    paints = []
                    for name, y in positions:
                        clip.scrollToPoint_((0, y))
                        scroll.reflectScrolledClipView_(clip)
                        settle(control.window)
                        for density in (1, 2):
                            started = time.perf_counter()
                            render(control.window.contentView(), density,
                                   folder / f"{key}-{width}x{height}-{density}x-{name}.png")
                            paints.append(dict(position=name, density=density,
                                               raster_ms=(time.perf_counter() - started) * 1000))
                    record["native_rasters"] = paints
                    if key == "design":
                        for density in (1, 2):
                            render(scroll.documentView(), density,
                                   folder / f"design-{width}x{height}-{density}x-document.png")
                        times = []
                        saved = control.glow_style_select.value
                        for value, _title, _detail in control.glow_style_select.entries:
                            started = time.perf_counter()
                            control.glow_style_select.audition(value)
                            control.window.contentView().layoutSubtreeIfNeeded()
                            times.append((time.perf_counter() - started) * 1000)
                        control.glow_style_select.cancel()
                        control.glow_style_select.value = saved
                        record["design_audition_ms"] = dict(median=statistics.median(times), maximum=max(times))
                    records.append(record)
            control._select_page("design")
            records.append(dict(appearance=appearance, design_resize=resize_measurements(control)))
        finally:
            control.previews.stop()
            control.tile_hover.stop()
            control.window.close()
    report = dict(
        limits="Unordered native windows; 1x/2x bitmap density, not two physical displays. "
               "Switch/layout and raster CPU time, not compositor presentation or GPU timing. "
               "Native hover intent is excluded from direct audition timings. No real settings read.",
        records=records)
    (destination / "measurements.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    capture(parser.parse_args().destination)
