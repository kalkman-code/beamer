import sys
import unittest
import logging
import threading
import time
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if not __package__:  # Also used as a standalone helper by render scripts.
    import tcc_guard  # noqa: F401
    import automation_guard  # noqa: F401
else:
    from . import tcc_guard

import objc
from window_teardown import release_window  # before the app: its queued calls go through the guard
import closed_rows
import kvm_bridge_app
import settings_store
from bridge_fakes import FakeClipboard, FakeQuartz, stop_controller
from fake_link import FakeLink
from core import profiles
from core.tests import waiting


class _SyntheticActionsEditor(kvm_bridge_app.local_actions_ui.Editor):
    def refresh_shell_choices(self):
        from core.shell_targets import SESSION
        synthetic = dict(platform='mac', app='com.apple.Terminal', pid=424242,
            started='synthetic-start', window='synthetic-shell', session=SESSION,
            title='Synthetic terminal')
        with mock.patch.object(kvm_bridge_app.local_actions_ui.shell_windows_mac, 'windows',
                               return_value=[synthetic]):
            return super().refresh_shell_choices()


def offscreen_control_window(*, paired=False, computers=None, cleanup=None, preload=True,
                             grants=(True, True), configure=None):
    AppKit = kvm_bridge_app.AppKit
    AppKit.NSApplication.sharedApplication()
    token = "synthetic-render-only"
    cfg = settings_store.editable_default_config()
    cfg.host = "192.0.2.20"
    cfg.port = 24820
    cfg.auth_token = token
    cfg.pc_name = "Windows PC"
    if configure is not None:
        configure(cfg)
    store = object.__new__(settings_store.SettingsStore)
    store._test_directory = tempfile.TemporaryDirectory()
    if cleanup is not None:
        cleanup(store._test_directory.cleanup)
    store.path = Path(store._test_directory.name) / "settings.json"
    store.lock = threading.RLock()
    store.on_change = None
    store._handed_token = token
    store.profile_load_notes = set()
    store._profile_load_notes_seen = set()
    # The profile state a real read adds (SettingsStore._read), which the Crossing page needs.
    settings = {
        **store._fresh(),
        "peers": [],
        "files_destination": str(Path(store._test_directory.name) / "Downloads" / "Beamer"),
    }
    if paired or computers is not None:
        from core import pairing

        for index in range((computers - 1) if computers is not None else 1):
            peer = pairing.peer_entry(bytes([19 + index]) * 16,
                                      f"Synthetic computer {index + 1}", "windows", cfg.port,
                                      token if computers is None else f"{token}-{index}", cfg.host, int(time.time()))
            peer["side"] = "right"
            settings["peers"].append(peer)
    settings, _notes = profiles.before_load(settings)
    store._cache, _changes = profiles.after_load(
        store._complete(settings), platform="mac", capable=(), now=time.time(), app=settings_store.PROFILE_APP_VERSION)
    if not preload and not paired and computers is None:
        from core import first_setup
        first_setup.SetupRecord(first_setup.record_path(store.path)).save({"pair"}, False)
        cfg.host = cfg.auth_token = ""
    store.save = mock.Mock(return_value=cfg)
    store.save_settings = mock.Mock()
    logger = logging.getLogger("test-window-geometry")
    from wake import WakingController

    controller = WakingController(cfg, logger=logger, quartz=FakeQuartz, clipboard=FakeClipboard(),
                                  link_factory=FakeLink, desktop_bounds=lambda: (0, 0, 1920, 1080))
    if cleanup is not None:
        cleanup(stop_controller, controller)
    controller.start_input_capture = lambda: None
    controller._set_cursor_follows_mouse = mock.Mock()
    import shell_windows_mac
    synthetic_shells = [dict(platform='mac', app='com.apple.Terminal', pid=42, started='123',
                            window='opaque-window', session='synthetic-session', title='Work shell')]
    post_event = grants[2] if len(grants) > 2 else grants[0]
    screen_recording = grants[3] if len(grants) > 3 else True
    permission_stack = tcc_guard.stub_mac_permissions(
        cleanup=cleanup,
        accessibility=grants[0],
        post_event=post_event,
        input_monitoring=grants[1],
        screen_recording=screen_recording,
    )
    try:
        with objc.autorelease_pool():
            with mock.patch.object(shell_windows_mac, 'windows', return_value=synthetic_shells), \
                mock.patch.object(kvm_bridge_app.local_actions_ui, 'Editor', _SyntheticActionsEditor):
                window = kvm_bridge_app.ControlWindow.alloc().initWithController_settingsStore_logger_(
                    controller, store, logger
                )
                if cleanup is not None:
                    cleanup(release_window, window)
                build_crossing = window._page_builders['crossing']

                def build_synthetic_crossing(body):
                    steps = build_crossing(body)
                    while True:
                        with mock.patch.object(kvm_bridge_app.local_actions_ui, 'Editor', _SyntheticActionsEditor):
                            if next(steps, False) is False:
                                return
                        yield

                window._page_builders['crossing'] = build_synthetic_crossing
                if preload:
                    preload_pages(window)
            # Layout previews have no backing path, so the debounced save must stay inert.
            window._apply_settings = lambda: None
            select_page = window._select_page
            legacy_routes = {
                "crossing": ("crossing", "crossing"),
                "keyboard": ("features", "input-mode"),
                "files": ("transfers", "receiving"),
                "design": ("design", None),
            }

            class RoutePages(dict):
                def __missing__(self, key):
                    route = legacy_routes.get(key)
                    if route is None:
                        raise KeyError(key)
                    return self[route[0]]

            def select_current_route(key):
                page, capability = legacy_routes.get(key, (key, None))
                result = select_page(page)
                if capability is not None and page in window.capability_ledgers:
                    window.capability_ledgers[page].select(capability)
                return result

            window._select_page = select_current_route
            window.pages = RoutePages(window.pages)
    finally:
        if cleanup is None:
            permission_stack.close()
    return window


def preload_pages(window):
    """Expose detached pages to tests that inspect several pages' controls directly."""
    for key in (*kvm_bridge_app.pages.KEYS, "parity"):
        window._ensure_page(key)
        if key != "parity" and key not in window._visited_pages:
            window._attach_page(key)
            # Tests look inside details that nobody has opened.
            closed_rows.bring_back_all(window.pages[key])
    window.panel.build_sheet()
    window._show_host_field()
    window.refresh()


class WindowGeometryTests(unittest.TestCase):
    def test_automation_guard_outlives_offscreen_windows_and_their_cleanups(self):
        from contextlib import ExitStack
        from Foundation import NSDate, NSRunLoop
        from mac_app.tests import automation_guard, design_offscreen

        for preload in (False, True):
            with self.subTest(preload=preload):
                self.assertTrue(automation_guard.installed())
                callbacks = []
                with ExitStack() as cleanup:
                    # Queue this last, after the window, controller and store have gone.
                    cleanup.callback(kvm_bridge_app.AppHelper.callAfter,
                                     lambda: callbacks.append(automation_guard.installed()))
                    control = offscreen_control_window(paired=True, preload=preload, cleanup=cleanup.callback)
                    cleanup.callback(control.dispose)
                    design_offscreen.settle(control.window)
                    self.assertTrue(automation_guard.installed())
                self.assertEqual(len(vars(control)), 0)
                deadline = time.monotonic() + waiting.HANG_SECONDS
                while not callbacks and time.monotonic() < deadline:
                    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(.01))
                self.assertEqual(callbacks, [True])
                automation_guard.assert_no_requests()

    def test_connection_fields_keep_their_insets_and_fit_at_large_text_sizes(self):
        from core import i18n
        AppKit = kvm_bridge_app.AppKit
        theme = kvm_bridge_app.theme
        self.addCleanup(i18n.install, "en")
        for language in ("en", "de"):
            i18n.install(language)
            control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
            control._select_page("computers")
            control.connection_more.set_open(True)
            window = control.window
            self.addCleanup(window.close)
            for field, value in ((control.host_field, "192.168.100.200"), (control.port_field, "24820")):
                normal = field.font()
                box = field.superview()
                for dark in (False, True):
                    window.setAppearance_(theme.appearance_named(dark))
                    for scale in (1, 2):
                        with self.subTest(language=language, dark=dark, scale=scale, value=value):
                            enlarged = AppKit.NSFontManager.sharedFontManager().convertFont_toSize_(
                                normal, normal.pointSize() * scale)
                            field.setFont_(enlarged)
                            field.setStringValue_(value)
                            window.contentView().layoutSubtreeIfNeeded()
                            frame = field.convertRect_toView_(field.bounds(), box)
                            # The field is pinned 8px in by its alignment rect; its frame bleeds 2px past it.
                            inner = field.alignmentRectForFrame_(field.frame())
                            self.assertGreaterEqual(inner.origin.x, 7)
                            self.assertGreaterEqual(box.bounds().size.width - AppKit.NSMaxX(inner), 7)
                            text = field.attributedStringValue().size()
                            self.assertGreaterEqual(frame.size.width + 1, text.width)
                            self.assertGreaterEqual(frame.size.height + 1, text.height)

    def test_offscreen_shell_choices_never_read_the_live_window_provider(self):
        import shell_windows_mac
        with mock.patch.object(shell_windows_mac, 'windows', side_effect=AssertionError('live window enumeration')) as live:
            window = offscreen_control_window(cleanup=self.addCleanup)
            self.addCleanup(window.previews.stop)
            self.addCleanup(window.window.close)
            self.assertIs(shell_windows_mac.windows, live)
            window.local_actions_editor.refresh_shell_choices()
            self.assertIs(shell_windows_mac.windows, live)
            live.assert_not_called()

    def _assert_side_by_side_layout(self, window, attribute, width, height, expected_orientation):
        AppKit = kvm_bridge_app.AppKit
        from Foundation import NSDate, NSRunLoop

        window.window.setFrame_display_(((100000, 100000), (width, height)), False)
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.25))
        self.assertEqual(window.window.frame().size.width, width)
        pair = getattr(window, attribute, None)
        self.assertIsNotNone(pair, f"{attribute} was not built")
        self.assertEqual(
            pair.orientation(), expected_orientation,
            f"pair width {pair.bounds().size.width}, threshold {pair.needed()}, window {window.window.frame().size.width}",
        )
        self.assertFalse(pair.isHidden())
        self.assertFalse(pair.first.isHidden())
        self.assertFalse(pair.second.isHidden())
        self.assertEqual(pair.first.superview(), pair.view)
        self.assertEqual(pair.second.superview(), pair.view)
        self.assertEqual(tuple(pair.view.arrangedSubviews()), (pair.first, pair.second))
        return pair

    def test_resizable_window_keeps_a_requested_full_screen_width(self):
        AppKit = kvm_bridge_app.AppKit
        window = offscreen_control_window(cleanup=self.addCleanup)
        # The window takes its largest size from every constraint above WindowSizeStayPut (500),
        # so one page's rigid row or reading-width note used to cap it at 773 to 837 pt.
        screen = AppKit.NSScreen.mainScreen()
        screen_width = screen.visibleFrame().size.width if screen else 1728

        window.window.setFrame_display_(((100000, 100000), (screen_width, 900)), False)
        from Foundation import NSDate, NSRunLoop

        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.25))

        self.assertEqual(window.window.frame().size.width, screen_width)

    def test_page_column_scales_with_free_width_and_stays_centred(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        from Foundation import NSDate, NSRunLoop

        for width in (1366, 1920, 2560, 3440, 7680):
            window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.25))
            self.assertEqual(window.window.frame().size.width, width)

            for key, scroll in window.pages.items():
                window._select_page(key)
                window.window.contentView().layoutSubtreeIfNeeded()
                page = scroll.documentView()
                body = page.subviews()[0]
                free = page.frame().size.width
                # The Overview fills the window by design; every other page keeps its token maximum.
                maximum = (free if key == 'overview'
                           else kvm_bridge_app.tokens.CROSSING_CONTENT_MAX if key == 'crossing'
                           else kvm_bridge_app.tokens.PAGE_CONTENT_MAX)
                expected = kvm_bridge_app.page_column_width(free, key in window.grouped_pages, maximum)
                with self.subTest(window_width=width, page=key):
                    if key == "design":
                        # Design's catalogue and editor have their own geometry checks below.
                        available = page.frame().size.width - sum(kvm_bridge_app.theme.PAGE_PADDING_NARROW[1::2])
                        self.assertLessEqual(body.frame().size.width, available + 1)
                    else:
                        self.assertAlmostEqual(body.frame().size.width, expected, delta=1)
                    left = body.frame().origin.x
                    right = page.frame().size.width - left - body.frame().size.width
                    self.assertAlmostEqual(left, right, delta=1)

    def test_ledger_uses_blocks_under_its_least_table_width_and_columns_above(self):
        from mac_app.tests.test_crossing_page_machines import Page, BEE, token
        fixture = Page()
        fixture.setUp()
        try:
            window = fixture.build([(BEE, token(100), "Bee", {"side": "left"})],
                                   [{"peer": BEE, "kind": "edge"}])
            window._select_page("crossing")
            # The ledger sits in the collapsed "Other crossing controls" disclosure of the grouped page.
            if not window.crossing_page.grouped_other.is_open:
                window.crossing_page.toggle_other_ways()
            for width in (640, 900, 1366, 1920):
                window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                window.window.contentView().layoutSubtreeIfNeeded()
                ledger = window.crossing_ledger
                ledger.reflow()
                row = ledger.rows[BEE]
                narrow = ledger.bounds().size.width < ledger.narrow_below()
                self.assertEqual(ledger.headers[0].view.isHidden(), narrow)
                machine, edge = row.cells["machine"].frame(), row.cells["edge"].frame()
                stacked = narrow and ledger.bounds().size.width - 24 < 320
                self.assertGreater(edge.origin.y, machine.origin.y) if stacked else self.assertEqual(
                    edge.origin.y, machine.origin.y)
                for cell in row.cells.values():
                    self.assertLessEqual(cell.frame().origin.x + cell.frame().size.width,
                                         ledger.bounds().size.width + 1)
                self.assertFalse(window.pages["crossing"].hasHorizontalScroller())
        finally:
            fixture.doCleanups()

    def test_design_page_picker_and_preview_fit_at_every_width(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        window._select_page("design")
        _title, style_list = window.grouped_design_anchors["styles"]
        self.assertFalse(style_list.isHiddenOrHasHiddenAncestor())
        window._reflect()
        library = window.glow_style_select
        self.assertTrue(library.entries)
        if not library.expanded:
            library.toggle_expanded()
        library.value = library.entries[-1][0]
        from Foundation import NSDate, NSRunLoop

        for width in (640, 1366, 2560, 1366, 640):
            window.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
            with self.subTest(width=width):
                for view, owner in ((library.view, window.design_library),
                                    (window.design_preview, window.design_preview_stage)):
                    bounds = kvm_bridge_app.AppKit.NSInsetRect(owner.bounds(), -1, -1)
                    rect = view.convertRect_toView_(view.bounds(), owner)
                    self.assertTrue(kvm_bridge_app.AppKit.NSContainsRect(bounds, rect))
                    self.assertGreater(rect.size.width, 0)
                    self.assertGreater(rect.size.height, 0)
                stage = window.design_preview_stage
                owner = window.design_stage_host if stage.superview() == window.design_stage_host else window.design_browse
                self.assertTrue(kvm_bridge_app.AppKit.NSContainsRect(
                    kvm_bridge_app.AppKit.NSInsetRect(owner.bounds(), -1, -1),
                    stage.convertRect_toView_(stage.bounds(), owner)))
                self.assertFalse(window.pages["design"].hasHorizontalScroller())
                self.assertFalse(window.window.isVisible())

    def test_narrow_page_uses_its_current_padding_for_available_width(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        window._select_page("crossing")
        from Foundation import NSDate, NSRunLoop

        window.window.setFrame_display_(((100000, 100000), (640, 700)), False)
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
        page = window.pages["crossing"].documentView()
        body = page.subviews()[0]
        # The padding the page carries now: _apply_page_width sets it (narrower below a 640 column).
        top, leading, bottom, trailing = (constraint.constant() for constraint in window.page_paddings["crossing"][:4])
        expected = min(
            kvm_bridge_app.page_column_width(page.frame().size.width),
            page.frame().size.width - leading - trailing,
        )
        self.assertAlmostEqual(body.frame().size.width, expected, delta=1)

    def test_switch_mode_keeps_the_full_selected_title_available(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        window._select_page("design")
        window.landing_box.value = True
        window.style_for_select.value = "switch"
        window._reflect()
        from Foundation import NSDate, NSRunLoop

        window.window.setFrame_display_(((100000, 100000), (640, 700)), False)
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
        library = window.switch_style_select
        library.value = "match"
        self.assertEqual(library.value, "match")
        self.assertTrue(any(value == "match" for value, _title, _detail in library.entries))
        self.assertFalse(window.pages["design"].hasHorizontalScroller())

    def test_a_full_screen_remove_chip_keeps_its_own_width(self):
        # 4c197a443 moved the removal question into an alert opened from the header chip, so the
        # card has no inline Confirm and Keep buttons; Remove and Rename stay their own width.
        from types import SimpleNamespace
        from Foundation import NSDate, NSRunLoop

        window = offscreen_control_window(cleanup=self.addCleanup)
        window._select_page("computers")
        state = SimpleNamespace(key="connected", word="Connected", led="signal", blink=False, tone="signal", detail="")
        row = SimpleNamespace(label="Windows PC", state=state, token="t1", platform="Windows", address="192.0.2.20",
                              in_use=True, drives=True, driven=True, phone=False, left_out=False)
        window.panel._build_rows([row])
        window.window.setFrame_display_(((100000, 100000), (1728, 900)), False)
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.25))

        def walk(view):
            yield view
            for sub in view.subviews():
                yield from walk(sub)

        names = ("Forget Windows PC", "Rename Windows PC", "Confirm forgetting Windows PC", "Keep Windows PC")
        chips = {view.accessibilityLabel(): view for view in walk(window.panel.list)
                 if view.accessibilityLabel() in names}
        self.assertEqual(sorted(chips), ["Forget Windows PC", "Rename Windows PC"])
        for name, chip in chips.items():
            with self.subTest(chip=name):
                self.assertAlmostEqual(chip.frame().size.width, chip.fittingSize().width, delta=1)

    def test_zoom_uses_the_visible_screen_frame(self):
        frame = ((40.0, 24.0), (1440.0, 940.0))
        screen = mock.Mock()
        screen.visibleFrame.return_value = frame
        window = mock.Mock()
        window.screen.return_value = screen
        fill_frame = getattr(kvm_bridge_app, "window_fill_frame", lambda _window: None)

        self.assertEqual(fill_frame(window), frame)

    def test_the_global_titlebar_setting_selects_fill_or_minimise(self):
        action = getattr(kvm_bridge_app, "titlebar_action", lambda _setting: None)

        self.assertEqual(action(None), "fill")
        self.assertEqual(action(""), "fill")
        self.assertEqual(action("Maximize"), "fill")
        self.assertEqual(action("Fill"), "fill")
        self.assertEqual(action("Zoom"), "fill")
        self.assertEqual(action("Minimise"), "minimise")
        self.assertEqual(action("Minimize"), "minimise")
        self.assertIsNone(action("None"))
        self.assertIsNone(action("Do Nothing"))
        self.assertEqual(action("Unexpected"), "fill")

    def test_double_click_applies_the_selected_titlebar_action(self):
        perform = getattr(kvm_bridge_app, "perform_titlebar_double_click", lambda *_args: None)
        window = mock.Mock()

        perform(window, "Fill")
        window.zoom_.assert_called_once_with(None)

        window.reset_mock()
        perform(window, "Minimise")
        window.miniaturize_.assert_called_once_with(None)

    def test_single_click_on_the_top_strip_starts_a_window_drag(self):
        strip = kvm_bridge_app.TitlebarStrip.alloc().initWithFrame_(((0, 0), (1, 1)))
        event = mock.Mock()
        event.clickCount.return_value = 1

        with mock.patch.object(kvm_bridge_app, "perform_titlebar_drag") as drag:
            strip.mouseDown_(event)

        drag.assert_called_once_with(strip.window(), event)


if __name__ == "__main__":
    unittest.main()
