"""Real V5 AppKit renders and geometry; synthetic settings, no visible or activated window."""

import json
import sys
import time
from pathlib import Path

from mac_app.tests.design_offscreen import offscreen_control_window, settle, rect_list
from mac_app.tests.render_gate5 import opaque_capture
from mac_app.tests import test_row_interaction as interactions


def render(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    control = offscreen_control_window(paired=True)
    window = control.window
    clicker = interactions.RowInteractionTests()
    clicker.window = window
    records = []
    control._select_page("design")
    section = next(section for section in control.design_sections if section.key == "styles")
    clicker.click(section.row.view)
    library = control.glow_style_select

    def shot(name, view, **extra):
        assert not window.isVisible()
        (destination / (name + ".png")).write_bytes(opaque_capture(view))
        records.append(dict(file=name + ".png", bounds=rect_list(view.bounds()),
                            window=rect_list(window.frame()), visible=False, **extra))

    try:
        for appearance in ("dark", "light"):
            control._apply_appearance(appearance)
            for size, width, height in (("normal", 1100, 900), ("minimum", 640, 540)):
                window.setFrame_display_(((100000, 100000), (width, height)), False)
                window.contentView().layoutSubtreeIfNeeded()
                settle(window)
                clicker.click(library.cells["skin"][0])
                settle(window)
                shot(f"{appearance}-{size}-gallery", library.view,
                     tiles=len(library.cells), columns=library.columns,
                     selected=library.value, adjustment=rect_list(library.adjust_view.frame()))
                clip = control.pages["design"].contentView()
                document = control.pages["design"].documentView()
                point = library.view.convertPoint_toView_((0, library.view.bounds().size.height), document)
                clip.scrollToPoint_((0, max(0, point.y - 12)))
                control.pages["design"].reflectScrolledClipView_(clip)
                settle(window)
                shot(f"{appearance}-{size}-page", window.contentView())
            clicker.click(library.cells["rule"][0])
            settle(window)
            shot(f"{appearance}-minimum-variant-picker", library.view)
            clicker.click(library.favourite_cells["rule"])
            clicker.click(library.filter.cells[1][1])
            settle(window)
            shot(f"{appearance}-minimum-favourites", library.view)
            clicker.click(library.filter.cells[0][1])
            clicker.click(library.favourite_cells["rule"])
        started = time.perf_counter()
        for index in range(61):
            window.setFrame_display_(((100000, 100000), (640 + index * 8, 700)), False)
            window.contentView().layoutSubtreeIfNeeded()
        records.append(dict(resizes=61, seconds=time.perf_counter() - started,
                            crossing_tiles=len(library.cells), shortcut_tiles=len(control.switch_style_select.cells),
                            preview_count=len(control.effect_stills)))
        (destination / "measurements.json").write_text(json.dumps(records, indent=2) + "\n")
        print(f"Rendered {len(records) - 1} real AppKit images; 61 resizes in {records[-1]['seconds']:.3f}s")
    finally:
        control.tile_hover.stop()
        control.previews.stop()
        control.appearance_watch.stop()
        window.close()
        window.setContentView_(None)


if __name__ == "__main__":
    render(sys.argv[1])
