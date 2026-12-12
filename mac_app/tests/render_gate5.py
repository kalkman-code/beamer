"""Reproducible captures from synthetic settings without ordering windows."""

import copy
import json
import sys
from pathlib import Path
from unittest import mock

import Quartz
from core import alpha, feature_flags
from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, raster, rect_list, settle
import theme


SIZES = {"default": (900, 640), "narrow": (640, 540), "wide": (1300, 800)}


def opaque_capture(view):
    rep = raster(view)
    context = Quartz.CGBitmapContextCreate(None, rep.pixelsWide(), rep.pixelsHigh(), 8, 0,
        Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB), Quartz.kCGImageAlphaPremultipliedLast)
    rect = ((0, 0), (rep.pixelsWide(), rep.pixelsHigh()))
    Quartz.CGContextSetRGBFillColor(context, *theme.rgb(theme.T["ground"]), 1)
    Quartz.CGContextFillRect(context, rect)
    Quartz.CGContextDrawImage(context, rect, rep.CGImage())
    image = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(context))
    return bytes(image.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}))


def write_index(destination):
    destination = Path(destination)
    lines = ["# GATE5 MAC captures", "", "Synthetic settings; windows never ordered or activated.", "",
             "Default 900×640; narrow 640×540; wide 1300×800; Design stress frame 480×300.", "",
             "The native Mac user-resize minimum remains 640×540. The 480×300 frame is a programmatic stress check.", "",
             "Page images retain the complete scroll document. Viewport, preview-stage and outlined panel images are additional views.", "",
             "Features panels use synthetic Beam/HEADLESS enabled fixtures. Other pages use production flags.", "",
             "Phone checks use the current screen and an additional small work area. The measurements identify real secondary-screen availability. Send invokes a stub.", ""]
    lines.extend(f"- [{path.name}]({path.name})" for path in sorted(destination.glob("*.png")))
    (destination / "index.md").write_text("\n".join(lines) + "\n")


def render(destination, panels=False):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with mock.patch.object(feature_flags, "BEAM_ENABLED", panels), \
            mock.patch.object(feature_flags, "HEADLESS_ENABLED", panels):
        control = offscreen_control_window()
    records = []

    def shot(name, view, **context):
        assert not control.window.isVisible()
        assert view.bounds().size.width > 0 and view.bounds().size.height > 0, name
        data = opaque_capture(view)
        (destination / (name + ".png")).write_bytes(data)
        records.append(dict(file=name + ".png", bounds=rect_list(view.bounds()), bytes=len(data),
                            window=rect_list(control.window.frame()), window_visible=False, **context))

    try:
        before = copy.deepcopy(control.settings_store.current())
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for size, dimensions in SIZES.items():
                control.window.setFrame_display_(((100000, 100000), dimensions), False)
                control.windowDidResize_(None)
                if panels:
                    control._select_page("features")
                    ledger = control.feature_ledger
                    assert len(ledger.capabilities) == 27
                    for key, *_ in ledger.capabilities:
                        ledger.select(key)
                        settle(control.window)
                        well = ledger.detail_well
                        layer = well.layer()
                        width, colour = layer.borderWidth(), layer.borderColor()
                        layer.setBorderWidth_(1)
                        layer.setBorderColor_(theme.colour("signal").CGColor())
                        name = f"features-{key}-{appearance}-{size}"
                        shot(name, control.pages["features"].documentView(), kind="full-page", panel=key)
                        shot(name + "-panel", well, kind="outlined-panel", panel=key)
                        shot(name + "-viewport", control.window.contentView(), kind="viewport", panel=key)
                        layer.setBorderWidth_(width)
                        layer.setBorderColor_(colour)
                else:
                    for page in control.pages:
                        control._select_page(page)
                        scroll = control.pages[page]
                        scroll.contentView().scrollToPoint_((0, 0))
                        scroll.reflectScrolledClipView_(scroll.contentView())
                        settle(control.window)
                        name = f"{page}-{appearance}-{size}"
                        shot(name, scroll.documentView(), kind="full-page", page=page)
                        shot(name + "-viewport", control.window.contentView(), kind="viewport", page=page)
                    control._select_page("design")
                    picker = control.glow_style_select
                    shot(f"design-stage-{appearance}-{size}", control.design_preview_stage, kind="preview-stage")
                    shot(f"03-effects-hidden-{appearance}-{size}", control.pages["design"].documentView(),
                         kind="collapsed-design")
                    if appearance == "light" and size == "default":
                        shot("03-effects-hidden", control.pages["design"].documentView(), kind="requested-crop")
                    assert picker.content.isHidden()
                    picker.toggle_expanded()
                    settle(control.window)
                    assert set(picker.visible_families) == {"Two portals", "Selvedge"}
                    shot(f"04-seeded-favourites-{appearance}-{size}", control.pages["design"].documentView(),
                         kind="seeded-favourites")
                    if appearance == "light" and size == "default":
                        shot("04-seeded-favourites", control.pages["design"].documentView(), kind="requested-crop")
                        shot("mac-design-tiles-after", picker.view, kind="tile-crop")
                    if size == "default":
                        import previews
                        import effects_overlay
                        from core import effects
                        saved = picker.value
                        picker.value = "two_portals"
                        control._reflect()
                        for phase, at in (("departure", effects._P_PUSH + .1), ("arrival", effects._P_CROSS + .12)):
                            with mock.patch.object(previews, "_played", return_value=at):
                                control.design_preview.setNeedsDisplay_(True)
                                shot(f"design-{phase}-{appearance}-default", control.design_preview, kind="phase-preview")
                        with mock.patch.object(effects_overlay, "reduce_motion", return_value=True):
                            control.design_preview.setNeedsDisplay_(True)
                            shot(f"design-reduced-motion-{appearance}-default", control.design_preview, kind="reduced-motion")
                        picker.value = saved
                        control._reflect()
                    picker.toggle_expanded()
                    control._select_page("features")
                    control.feature_ledger.select("crossing-guard")
                    settle(control.window)
                    shot(f"01-light-submenu-{appearance}-{size}", control.feature_ledger.detail_well,
                         kind="drawer-boundary")
                    shot(f"02-narrow-header-{appearance}-{size}", control.feature_ledger.detail_header,
                         kind="clickable-header")
                    if appearance == "light" and size == "default":
                        shot("01-light-submenu", control.feature_ledger.detail_well, kind="requested-crop")
                    if appearance == "light" and size == "narrow":
                        shot("02-narrow-header", control.feature_ledger.detail_header, kind="requested-crop")
            if not panels:
                control._select_page("design")
                control.window.setFrame_display_(((100000, 100000), (480, 300)), False)
                control.windowDidResize_(None)
                settle(control.window)
                shot(f"design-{appearance}-minimum", control.pages["design"].documentView(),
                     kind="full-page", requested=[480, 300])
                shot(f"design-{appearance}-minimum-viewport", control.window.contentView(), kind="viewport")
        if panels:
            assert control.settings_store.current() == before, "Panel inspection changed saved settings"
        else:
            assert not feature_flags.BEAM_ENABLED and not feature_flags.HEADLESS_ENABLED
            assert not any(key.startswith("beam") or key == "vm-display" for key in control.feature_ledger.rows)
            assert not hasattr(control, "beam_workbench")
            assert not hasattr(control, "audio_page")
            assert "audio" not in control.feature_ledger.rows
            assert control.window.title() == "Beamer"
            assert alpha.BETA_SURFACES == {"page-mobile", "design-live-portals", "files-pinned-portal"}
            def mobile_badges(view):
                found = int(view.accessibilityIdentifier() == "alpha:page-mobile")
                return found + sum(mobile_badges(child) for child in view.subviews())
            assert mobile_badges(control.pages["mobile"].documentView()) == 1
        stem = "features" if panels else "pages"
        (destination / f"{stem}-measurements.json").write_text(json.dumps(records, indent=2) + "\n")
        write_index(destination)
        print(f"Captured {len(records)} {stem} images; all windows remained invisible")
    finally:
        control.window.close()


if __name__ == "__main__":
    render(sys.argv[1], "--panels" in sys.argv[2:])
