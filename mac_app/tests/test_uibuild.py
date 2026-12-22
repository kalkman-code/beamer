"""Direction B acceptance on synthetic native windows, never ordered on screen."""

import copy
import json
import os
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle, rect_list
from mac_app.tests.test_click_focus import mouse
from mac_app.tests.render_gate5 import opaque_capture
import settings_store
import widgets
import theme
from core import pairing
from core.tests.phone_features import phone_features


def click(window, view):
    view.scrollRectToVisible_(view.bounds())
    settle(window)
    if isinstance(view, AppKit.NSButton):
        view.performClick_(None)
    else:
        view.mouseDown_(mouse(window, view, AppKit.NSEventTypeLeftMouseDown))
        view.mouseUp_(mouse(window, view, AppKit.NSEventTypeLeftMouseUp))
    settle(window)
    assert not window.isVisible()


def walk(view):
    if view.isHidden():
        return
    yield view
    if isinstance(view, (AppKit.NSButton, AppKit.NSTextField)):
        return
    for child in view.subviews():
        yield from walk(child)


class UIBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        theme.init_fonts()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window
        cls.records = []
        store = cls.control.settings_store
        store.legacy_path = store.path.with_name("legacy.json")
        store.save_settings = settings_store.SettingsStore.save_settings.__get__(store)
        store.save_settings(copy.deepcopy(store.current()))
        cls.control.controller.book = store.book()
        store.add_peer(pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                                         pairing._b64(bytes([3]) * 32), "", 100))
        cls.control.peers_changed()
        from mac_app.tests.test_group_controls import Runtime
        cls.control.controller.book.group_runtime = Runtime()
        cls.control.panel.groups.runtime = cls.control.controller.book.group_runtime
        cls.control.panel.groups.refresh(force=True)
        cls.audio_events = []
        cls.control.audio_page._service = SimpleNamespace(
            available=True, snapshot=lambda *, discover=True: dict(
                status="The audio route changed. Choose your headphones again and resume audio.",
                sources=[dict(id=101, name="Synthetic music player")],
                outputs=[dict(id="headphones", name="Synthetic headphones", available=True)]),
            resume=lambda: cls.audio_events.append("resume"))
        cls.control.audio_page.automatic.service = cls.control.audio_page._service
        cls.control.audio_page.refresh()
        context = SimpleNamespace(controller=cls.control.controller, settings_store=store,
            windows_input=SimpleNamespace(server=SimpleNamespace(peers_changed=lambda: None)),
            desktop_context=None, control_window=cls.control,
            notify_user=Mock(side_effect=AssertionError("Synthetic settings save failed")))
        cls.control.desktop_context_handler = lambda token, **choices: (
            kvm_bridge_app.TrayApp._set_desktop_context(context, token, **choices))

    @classmethod
    def tearDownClass(cls):
        destination = os.environ.get("BEAMER_UIBUILD_RENDER_DIR")
        if destination:
            path = Path(destination)
            path.mkdir(parents=True, exist_ok=True)
            (path / "measurements.json").write_text(json.dumps(cls.records, indent=2) + "\n")
        # The class cleanup registered by offscreen_control_window stops the clocks, releases every
        # preview surface and closes the window; it needs the content view still in place to walk it.

    def show(self, key, width=640, height=720):
        self.window.setFrame_display_(((100000, 100000), (width, height)), False)
        if key == "parity":
            click(self.window, self.control.sidebar.rows["app"][1])
            section = self.control.capability_ledgers.get("app")
            if section is not None:
                section.select("support")
            click(self.window, self.control.parity_button.view)
        else:
            click(self.window, self.control.sidebar.rows[key][1])
        self.assertEqual(self.control.page, key)

    def shot(self, name, view, window=None):
        window = window or self.window
        self.assertFalse(window.isVisible())
        destination = os.environ.get("BEAMER_UIBUILD_RENDER_DIR")
        record = dict(name=name, bounds=rect_list(view.bounds()),
                      window=rect_list(window.frame()), visible=False)
        self.records.append(record)
        if destination:
            path = Path(destination)
            path.mkdir(parents=True, exist_ok=True)
            (path / (name + ".png")).write_bytes(opaque_capture(view))

    def test_all_pages_render_at_narrow_and_wide_in_both_appearances(self):
        for appearance in ("dark", "light"):
            self.control._apply_appearance(appearance)
            for width, height in ((640, 720), (1300, 900)):
                for key, scroll in self.control.pages.items():
                    with self.subTest(appearance=appearance, width=width, page=key):
                        self.show(key, width, height)
                        scroll.contentView().scrollToPoint_((0, 0))
                        settle(self.window)
                        self.assertAlmostEqual(self.window.frame().size.width, width, delta=1)
                        self.assertFalse(scroll.hasHorizontalScroller())
                        self.assertLessEqual(scroll.documentView().frame().size.width,
                                             scroll.contentView().bounds().size.width + 1)
                        for child in walk(scroll.documentView()):
                            focus = getattr(child, "focus_id", None)
                            # Left out is a toggle row. Only a button form hugs its words.
                            if (focus is not None and focus[-1] == "left_out"
                                    and any(isinstance(label, AppKit.NSTextField) for label in child.subviews())):
                                words = next(label for label in child.subviews()
                                             if isinstance(label, AppKit.NSTextField))
                                self.assertLessEqual(child.bounds().size.width,
                                    words.attributedStringValue().size().width + 25)
                            if isinstance(child, widgets._WrappingButton):
                                title_width = child.attributedTitle().size().width
                                if title_width <= 216:
                                    self.assertGreaterEqual(child.bounds().size.width + .5, title_width + 24)
                        self.shot(f"{key}-{appearance}-{width}-viewport", self.window.contentView())
                        self.shot(f"{key}-{appearance}-{width}-page", scroll.documentView())

    def test_rows_keep_one_axis_and_the_value_hugs_its_text(self):
        import grouped_settings
        from core.row_descriptions import SETTINGS_ROW_HEIGHT
        for width in (640, 900, 1300):
            for page in ("transfers", "features"):
                self.show(page, width)
                settle(self.window)
                checked = 0
                for view in walk(self.control.pages[page]):
                    row = getattr(view, "list_row_owner", None)
                    if (not isinstance(row, grouped_settings.OptionRow) or row.control is None
                            or row.view.isHiddenOrHasHiddenAncestor()
                            or row.control.isHiddenOrHasHiddenAncestor()):
                        continue
                    checked += 1
                    with self.subTest(width=width, page=page, row=row.title.text):
                        self.assertGreaterEqual(row.view.bounds().size.height, SETTINGS_ROW_HEIGHT)
                        title = row.title.view.convertRect_toView_(row.title.view.bounds(), row.view)
                        self.assertLessEqual(AppKit.NSMaxY(title), row.view.bounds().size.height)
                        control = row.control.superview().convertRect_toView_(
                            row.control.alignmentRectForFrame_(row.control.frame()), row.line)
                        self.assertGreaterEqual(control.origin.x, -1)
                        self.assertLessEqual(AppKit.NSMaxX(control), row.line.bounds().size.width + 1)
                        # A row stacks only when its words and control cannot share one line.
                        natural = (row.selector.single_line_width if row.selector is not None
                                   else row.control.fittingSize().width)
                        required = natural + row.reading_minimum + row.line.spacing() + 2 * row.side
                        has_reading = any(not item.isHidden() for item in row.reading.arrangedSubviews())
                        if row.view.bounds().size.width >= required + 1 or not has_reading:
                            self.assertEqual(row.line.orientation(),
                                             AppKit.NSUserInterfaceLayoutOrientationHorizontal)
                        elif row.view.bounds().size.width < required - 1:
                            self.assertEqual(row.line.orientation(),
                                             AppKit.NSUserInterfaceLayoutOrientationVertical)
                        if row.line.orientation() == AppKit.NSUserInterfaceLayoutOrientationHorizontal:
                            # A control beside its words sits at the row's end, and a text value
                            # takes only its own width.
                            self.assertAlmostEqual(AppKit.NSMaxX(control), row.line.bounds().size.width, delta=1)
                            if isinstance(row.control, AppKit.NSTextField):
                                needed = row.control.attributedStringValue().size().width
                                self.assertGreaterEqual(row.control.bounds().size.width + .5, needed)
                                self.assertLessEqual(row.control.bounds().size.width, needed + 22)
                self.assertGreater(checked, 0, (width, page))

    def test_new_switch_changes_once_through_native_mouse_events(self):
        calls = []
        switch = widgets.Switch("Synthetic switch", calls.append)
        host = kvm_bridge_app.SettingsWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (240, 60)), 0, AppKit.NSBackingStoreBuffered, False)
        host.setReleasedWhenClosed_(False)
        host.keyboard_navigation = False
        self.addCleanup(host.close)
        host.contentView().addSubview_(switch.view)
        widgets.pin(switch.view, host.contentView(), (10, 10, 10, 10))
        settle(host)
        self.assertEqual(rect_list(switch.track.bounds())[2:], [36, 20])
        off = opaque_capture(switch.track)
        click(host, switch.view)
        self.assertTrue(switch.value)
        self.assertEqual(calls, [True])
        self.assertNotEqual(off, opaque_capture(switch.track))
        switch.set_enabled(False)
        click(host, switch.view)
        self.assertEqual(calls, [True])

    def test_flat_cards_remain_open_after_repeated_native_clicks(self):
        self.show("transfers", 640)
        section = next(item for item in self.control.page_sections["transfers"] if item.key == "receiving")

        def assert_open():
            self.assertFalse(section.view.isHiddenOrHasHiddenAncestor())
            self.assertFalse(section.content.isHiddenOrHasHiddenAncestor())
            self.assertGreater(section.content.bounds().size.height, 0)

        assert_open()
        for _ in range(200):
            click(self.window, section.row.view)
        self.assertFalse(section.row.view.accessibilityPerformPress())
        assert_open()
        self.show("features", 640)
        self.show("transfers", 640)
        assert_open()

    def test_design_scope_is_on_each_flat_card(self):
        self.show("design", 640)
        for section in self.control.design_sections:
            # The preview and sharing cards carry no scope chip.
            self.assertEqual(section.scope_chip.isHidden(), section.key in {"preview", "sharing"}, section.key)
            if section.key in {"preview", "sharing"}:
                continue
            expected = ("This window" if section.key == "appearance" else "This Mac"
                        if section.key in {"on-screen", "trackpad", "follow-design"} else "Shared desk")
            self.assertEqual(section.scope.text, expected, section.key)

    def test_group_creation_uses_the_compact_form_action(self):
        self.show("readiness", 640)
        group = self.control.panel.groups
        before = len(group.runtime.calls)
        group.name.setStringValue_("Synthetic desk")
        click(self.window, group.create.view)
        self.assertEqual(len(group.runtime.calls), before + 1)
        self.assertEqual(group.runtime.calls[-1], ("create_group", ("Synthetic desk",), {}))

    def test_crossing_header_and_help_clear_five_computers_after_resize(self):
        from mac_app.tests.test_window_geometry import offscreen_control_window as fixture
        control = fixture(computers=5, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.tile_hover.stop)
        self.addCleanup(control.appearance_watch.stop)
        for width in (640, 1300, 640, 1300):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            click(control.window, control.sidebar.rows["crossing"][1])
            control.crossing_page.show_advanced_edges(True)
            settle(control.window)
            section = control.crossing_page.sections["ways"]
            table = control.crossing_ledger
            common = control.pages["crossing"].documentView()
            header = section.heading_row.convertRect_toView_(section.heading_row.bounds(), common)
            ledger = table.convertRect_toView_(table.bounds(), common)
            self.assertAlmostEqual(table.frame().size.height, table.height.constant(), delta=.5)
            self.assertFalse(AppKit.NSIntersectsRect(header, ledger))
            self.assertEqual(len(table.order), 4)
            for peer in table.order:
                row = table.rows[peer]
                rect = row.convertRect_toView_(row.bounds(), common)
                self.assertFalse(AppKit.NSIntersectsRect(header, rect))
            # The edge-editing help is two sentences, so Grouped shows it as fine print in place
            # of a fold-out; it must still clear the ledger at every width.
            help_row = control.crossing_page.grouped_help
            self.assertTrue(help_row.fine_print)
            help_body = help_row.view
            self.assertFalse(help_body.isHiddenOrHasHiddenAncestor())
            help_rect = help_body.convertRect_toView_(help_body.bounds(), common)
            self.assertGreater(help_rect.size.height, 0)
            ledger = table.convertRect_toView_(table.bounds(), common)
            self.assertFalse(AppKit.NSIntersectsRect(help_rect, ledger))
            self.shot(f"crossing-five-computers-{width}", common, control.window)

    def test_mobile_permission_changes_once_and_survives_return(self):
        self.show("mobile", 640)
        def permission():
            return next(view for view in walk(self.control.pages["mobile"])
                        if view.accessibilityLabel() == "Synthetic phone: Share desktop context")
        view = permission()
        click(self.window, view)
        peer = next(peer for peer in self.control.settings_store.current()["peers"]
                    if peer.get("platform") == "ios")
        self.assertTrue(peer["desktop_context"]["enabled"])
        self.show("app", 640)
        self.show("mobile", 640)
        self.assertEqual(permission().accessibilityValue(), 1)
        click(self.window, permission())

    def test_audio_resume_and_consent_use_independent_native_actions(self):
        self.show("audio", 640)
        page = self.control.audio_page
        before = len(self.audio_events)
        page._resume()
        self.assertEqual(self.audio_events[before:], ["resume"])
        click(self.window, page.automatic.mic.view)
        self.assertTrue(self.control.settings_store.current()["audio_follow"]["mic_enabled"])
        self.show("app", 640)
        self.show("audio", 640)
        self.assertTrue(page.automatic.mic.value)
        click(self.window, page.automatic.mic.view)


if __name__ == "__main__":
    unittest.main()
