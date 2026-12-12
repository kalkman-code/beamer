"""Synthetic native phone chooser geometry and keyboard checks; no window is ordered."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import AppKit
import phone_zone_mac
import widgets
import theme
from core import phone_zone
from mac_app.tests.design_offscreen import rect_list
from mac_app.tests.render_gate5 import opaque_capture, write_index


class _UnorderedGate5Chooser(phone_zone_mac._ChooserPanel):
    def makeKeyAndOrderFront_(self, sender):
        return None


class _AppKitFixture:
    def __init__(self, screens, origin):
        self.NSScreen = SimpleNamespace(screens=lambda: screens)
        self.NSEvent = SimpleNamespace(mouseLocation=lambda: AppKit.NSMakePoint(*origin))
        self.NSPointInRect = lambda point, rect: (
            rect.origin.x <= point.x < rect.origin.x + rect.size.width
            and rect.origin.y <= point.y < rect.origin.y + rect.size.height)

    def __getattr__(self, name):
        return getattr(AppKit, name)


def render(destination, *, capture=True):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    AppKit.NSApplication.sharedApplication()
    actual_screens = list(AppKit.NSScreen.screens())
    assert actual_screens
    primary = actual_screens[0]
    primary_frame = primary.frame()
    primary_visible = primary.visibleFrame()
    def fake_screen(frame, visible):
        return SimpleNamespace(frame=lambda: frame, visibleFrame=lambda: visible)

    primary_fixture = fake_screen(primary_frame, primary_visible)
    cases = [
        ("primary", [primary_fixture], primary_visible),
    ]
    controller = SimpleNamespace(clock=lambda: 10.0)
    target = phone_zone_mac.PhoneZoneTarget.alloc().init()
    target.configure(controller, SimpleNamespace(), SimpleNamespace(current=lambda: {}))
    records = []
    for label, screens, visible in cases:
        edge_origins = (
            (visible.origin.x + 4, visible.origin.y + 4),
            (visible.origin.x + visible.size.width - 4, visible.origin.y + 4),
            (visible.origin.x + 4, visible.origin.y + visible.size.height - 4),
            (visible.origin.x + visible.size.width - 4, visible.origin.y + visible.size.height - 4),
        )
        counts = (1, 6, 12, 100)
        for edge_index, origin, count in (
                (edge_index, origin, count)
                for edge_index, origin in enumerate(edge_origins)
                for count in counts):
            raw = [dict(id=bytes([index + 1]) * 16,
                        name=f"Synthetic phone {index + 1}: " + "A long wrapped name " * 3,
                        platform="ios", port=0, connected=index != count - 1 or count == 1,
                        caps=["files_v1"]) for index in range(count)]
            target.peers = lambda: raw
            target.panel = SimpleNamespace(frame=lambda: AppKit.NSMakeRect(*origin, 1, 1))
            target.choose = mock.Mock()
            with mock.patch.object(phone_zone_mac, "_ChooserPanel", _UnorderedGate5Chooser), \
                    mock.patch.object(phone_zone_mac, "AppKit", _AppKitFixture(screens, origin)):
                target._show_chooser(phone_zone.eligible_phones(raw))
            panel = target.chooser
            panel.setReleasedWhenClosed_(False)
            assert not panel.isVisible()
            assert AppKit.NSContainsRect(visible, panel.frame()), (label, count, panel.frame(), visible)
            assert len(target.chooser_rows) == count
            scroll = next(view for view in panel.contentView().subviews() if isinstance(view, AppKit.NSScrollView))
            document = scroll.documentView()
            first_show = rect_list(scroll.contentView().bounds())
            assert target.selected_peer is None and not target._chooser_send.isEnabled()
            first_button = target.chooser_rows[0][1]
            assert AppKit.NSContainsRect(scroll.contentView().bounds(),
                                        first_button.convertRect_toView_(first_button.bounds(), scroll.contentView()))
            if capture and edge_index == 0:
                for appearance in ("light", "dark"):
                    theme.set_dark(appearance == "dark")
                    panel.setAppearance_(AppKit.NSAppearance.appearanceNamed_(
                        AppKit.NSAppearanceNameAqua if appearance == "light" else AppKit.NSAppearanceNameDarkAqua))
                    path = destination / f"phone-chooser-{count}-{label}-{appearance}-first.png"
                    path.write_bytes(opaque_capture(panel.contentView()))
            final = target.chooser_rows[-1][1]
            final.scrollRectToVisible_(final.bounds())
            assert AppKit.NSIntersectsRect(final.convertRect_toView_(final.bounds(), scroll.contentView()),
                                          scroll.contentView().bounds())
            if count > 1:
                assert not final.isEnabled()
                assert target.chooser_rows[0][1].title() != target.chooser_rows[1][1].title()
            frame = rect_list(panel.frame())
            row_heights = [button.frame().size.height for _, button in target.chooser_rows]
            event = SimpleNamespace(charactersIgnoringModifiers=lambda: "", modifierFlags=lambda: 0,
                                    keyCode=lambda: 125)
            panel.keyDown_(event)
            assert target.selected_peer == raw[0]["id"]
            assert target._chooser_send.isEnabled()
            assert AppKit.NSContainsRect(scroll.contentView().bounds(),
                                        first_button.convertRect_toView_(first_button.bounds(), scroll.contentView()))
            final.scrollRectToVisible_(final.bounds())
            scrolled = tuple(scroll.contentView().bounds().origin)
            target._refresh_chooser(phone_zone.eligible_phones(raw))
            assert tuple(scroll.contentView().bounds().origin) == scrolled
            event.keyCode = lambda: 36
            panel.keyDown_(event)
            target.choose.assert_called_once_with(raw[0]["id"])
            event.charactersIgnoringModifiers = lambda: "\x1b"
            panel.keyDown_(event)
            assert target.chooser is None
            records.append(dict(screen=label, edge_index=edge_index, count=count, frame=frame, visible_frame=rect_list(visible),
                                origin=origin, origin_source="zone-panel",
                                first_show=first_show,
                                viewport=rect_list(scroll.contentView().bounds()),
                                document=rect_list(document.bounds()),
                                maximum_scroll=max(0, document.bounds().size.height - scroll.contentView().bounds().size.height),
                                row_heights=row_heights,
                                window_visible=False, keyboard_selection=True, send_stubbed=True, cancel=True,
                                refresh_preserved_manual_scroll=True))
            panel.setDelegate_(None)
            panel.close()
    style = AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
    synthetic_areas = (
        ("secondary-right", (primary_frame.origin.x + primary_frame.size.width,
                              primary_frame.origin.y - 260, 1280, 1024), (18, 34, 1240, 950)),
        ("secondary-left", (primary_frame.origin.x - 1600, primary_frame.origin.y + 120,
                             1600, 900), (22, 28, 1550, 835)),
        ("secondary-above", (primary_frame.origin.x + 220,
                              primary_frame.origin.y + primary_frame.size.height,
                              1920, 1080), (12, 38, 1880, 1018)),
        ("secondary-small", (primary_frame.origin.x - 80, primary_frame.origin.y - 60,
                              840, 640), (16, 32, 808, 592)),
    )
    for label, frame_values, visible_values in synthetic_areas:
        visible = AppKit.NSMakeRect(frame_values[0] + visible_values[0],
                                    frame_values[1] + visible_values[1],
                                    visible_values[2], visible_values[3])
        room_rect = phone_zone_mac._ChooserPanel.contentRectForFrameRect_styleMask_(visible, style)
        frame = AppKit.NSMakeRect(*frame_values)
        assert AppKit.NSContainsRect(frame, visible), (label, frame, visible)
        corners = (
            (visible.origin.x + 4, visible.origin.y + 4),
            (visible.origin.x + visible.size.width - 4, visible.origin.y + 4),
            (visible.origin.x + 4, visible.origin.y + visible.size.height - 4),
            (visible.origin.x + visible.size.width - 4, visible.origin.y + visible.size.height - 4),
        )
        for edge_index, origin in enumerate(corners):
            for count in (1, 6, 12, 100):
                content_geometry = phone_zone_mac._chooser_content_geometry(
                    origin,
                    (visible.origin.x, visible.origin.y, visible.size.width, visible.size.height),
                    (room_rect.origin.x, room_rect.origin.y, room_rect.size.width, room_rect.size.height),
                    count)
                content_rect = AppKit.NSMakeRect(*content_geometry)
                panel_frame = phone_zone_mac._ChooserPanel.frameRectForContentRect_styleMask_(
                    content_rect, style)
                assert AppKit.NSContainsRect(room_rect, content_rect), (label, edge_index, count, content_rect, room_rect)
                assert AppKit.NSContainsRect(visible, panel_frame), (label, edge_index, count, panel_frame, visible)
                records.append(dict(screen=label, edge_index=edge_index, count=count,
                                    display_frame=rect_list(frame), frame=rect_list(panel_frame),
                                    content_frame=rect_list(content_rect),
                                    visible_frame=rect_list(visible), room_frame=rect_list(room_rect),
                                    origin=origin, synthetic=True))

    choice = widgets.MenuChoice([(str(index), f"Synthetic computer {index}") for index in range(100)])
    assert choice.popup.numberOfItems() == 100
    menu = AppKit.NSMenu.alloc().initWithTitle_("Synthetic profiles")
    for index in range(100):
        menu.addItemWithTitle_action_keyEquivalent_(f"Synthetic profile {index}", None, "")
    assert menu.numberOfItems() == 100
    records.append(dict(native_popup_items=100, menu_bar_items=100,
                        native_secondary_checked=False,
                        synthetic_small_work_area=True,
                        actual_screens=[dict(frame=rect_list(screen.frame()), visible_frame=rect_list(screen.visibleFrame()),
                                             scale=screen.backingScaleFactor()) for screen in actual_screens]))
    (destination / "phone-measurements.json").write_text(json.dumps(records, indent=2) + "\n")
    if capture:
        write_index(destination)
    print("Phone chooser: 1/6/12/100 recipients fit titlebar-inclusive visible frames; last rows reachable")
    print("Keyboard selection/Send stub/Cancel passed; native MenuChoice and NSMenu retain 100 items")


if __name__ == "__main__":
    render(sys.argv[1])
