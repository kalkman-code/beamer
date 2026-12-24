"""Measured list-row census and repeatable synthetic offscreen row walk."""

import json
import math
import os
import threading
import time
import unittest
import objc
from pathlib import Path
from unittest.mock import patch

from core.tests.phone_features import phone_features
from core import i18n
from core.tests import waiting
from core.row_descriptions import SETTINGS_ROW_HEIGHT
from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
from mac_app.tests import test_batch02_rows as batch_geometry
from mac_app.tests.test_click_focus import mouse
from mac_app.tests.test_row_interaction import _shown
from feature_details import _DisclosureStack
from tokens import GROUPED
import overview_page
from grouped_settings import DisclosureRow, OptionRow
from tools.page_switch_benchmark import instructions

FOLD_WORK = 137
ALLOWANCE = 1.25

_DISCLOSURE_TITLES = set()


def native_switch(view):
    if not isinstance(view, AppKit.NSButton) or isinstance(view, AppKit.NSPopUpButton):
        return False
    cell = view.cell()
    signature = lambda item: (item.showsStateBy(), item.highlightsBy(), item.isBordered(), item.imagePosition())
    if not hasattr(native_switch, "signature"):
        reference = AppKit.NSButton.alloc().initWithFrame_(((0, 0), (0, 0)))
        reference.setButtonType_(AppKit.NSButtonTypeSwitch)
        native_switch.signature = signature(reference.cell())
    # NSButtonCell has no buttonType getter; offscreen accessibility reports AXUnknown.
    return signature(cell) == native_switch.signature


def walk(root):
    yield root
    for child in root.subviews():
        yield from walk(child)


def stable_views(root):
    """The tree without the parts AppKit makes for a pop-up, which it replaces during layout."""
    yield root
    if isinstance(root, AppKit.NSPopUpButton):
        return
    for child in root.subviews():
        yield from stable_views(child)


def following_sibling(view):
    parent = view.superview()
    if isinstance(parent, AppKit.NSStackView) and parent.orientation() == AppKit.NSUserInterfaceLayoutOrientationVertical:
        children = list(parent.arrangedSubviews())
        if view in children:
            return next((child for child in children[children.index(view) + 1:] if _shown(child)), None)
    return None


def distance_from_parent_top(view):
    parent, frame = view.superview(), view.frame()
    return (frame.origin.y if parent.isFlipped() else
            parent.bounds().size.height - frame.origin.y - frame.size.height)


def rect_values(rect):
    return (rect.origin.x, rect.origin.y, rect.size.width, rect.size.height)


class _GeometryRecorder(AppKit.NSObject):
    @objc.python_method
    def begin(self, root):
        self.views = list(walk(root))
        self.root_ids = {id(view) for view in stable_views(root)}
        scroll = root.enclosingScrollView()
        for extra in (following_sibling(root), root.superview(), scroll.documentView() if scroll else None):
            if extra is not None and extra not in self.views:
                self.views.append(extra)
        self.cache, self.changes, self.flags, self.registered = {}, [], [], []
        self.layers = []
        self.closed = False
        centre = AppKit.NSNotificationCenter.defaultCenter()
        try:
            for view in self.views:
                self.cache[id(view)] = self.snapshot(view)
                self.flags.append((view, view.postsFrameChangedNotifications(), view.postsBoundsChangedNotifications()))
                view.setPostsFrameChangedNotifications_(True)
                view.setPostsBoundsChangedNotifications_(True)
                centre.addObserver_selector_name_object_(self, "frameChanged:", AppKit.NSViewFrameDidChangeNotification, view)
                centre.addObserver_selector_name_object_(self, "boundsChanged:", AppKit.NSViewBoundsDidChangeNotification, view)
                for key in ("hidden", "alphaValue"):
                    view.addObserver_forKeyPath_options_context_(self, key, 0, None)
                    self.registered.append((view, key))
                if view.layer() is not None:
                    self.layers.append(view.layer())
        except BaseException:
            self.close()
            raise

    @objc.python_method
    def snapshot(self, view):
        return dict(frame=rect_values(view.frame()), bounds=rect_values(view.bounds()),
                    hidden=bool(view.isHidden()), alphaValue=view.alphaValue())

    @objc.python_method
    def record(self, view, key, value):
        before = self.cache[id(view)][key]
        if before != value:
            self.cache[id(view)][key] = value
            self.changes.append((time.monotonic(), type(view).__name__, key, before, value))

    def frameChanged_(self, notification):
        view = notification.object()
        self.record(view, "frame", rect_values(view.frame()))
        # A frame resize can change bounds without a separate bounds notification.
        self.record(view, "bounds", rect_values(view.bounds()))

    def boundsChanged_(self, notification):
        view = notification.object()
        self.record(view, "bounds", rect_values(view.bounds()))

    def observeValueForKeyPath_ofObject_change_context_(self, key, view, change, context):
        self.record(view, str(key), bool(view.isHidden()) if key == "hidden" else view.alphaValue())

    @objc.python_method
    def close(self):
        if self.closed:
            return
        self.closed = True
        AppKit.NSNotificationCenter.defaultCenter().removeObserver_(self)
        for view, key in self.registered:
            view.removeObserver_forKeyPath_(self, key)
        for view, frames, bounds in self.flags:
            view.setPostsFrameChangedNotifications_(frames)
            view.setPostsBoundsChangedNotifications_(bounds)


def list_rows(root):
    for view in walk(root):
        if not _shown(view):
            continue
        for attribute in ("property_owner", "field_owner", "list_row_owner"):
            owner = getattr(view, attribute, None)
            if owner is None:
                continue
            try:
                owner.view
            except ReferenceError as exc:
                raise AssertionError(f"Visible {type(view).__name__} has a dead {attribute}") from exc
            yield owner
            break


def owning_section(view):
    from settings_ledger import CapabilitySection
    parent = view.superview()
    while parent is not None:
        try:
            owner = vars(parent).get("owner")
        except TypeError:
            owner = None
        if isinstance(owner, CapabilitySection):
            return owner
        parent = parent.superview()


def mouse_tracking_click(window, view):
    view.scrollRectToVisible_(view.bounds())
    down = mouse(window, view, AppKit.NSEventTypeLeftMouseDown)
    up = mouse(window, view, AppKit.NSEventTypeLeftMouseUp)
    click.last_started = time.monotonic()
    if isinstance(view, AppKit.NSButton):
        name = str(view.accessibilityLabel() or view.title())

        def timeout():
            print(f"Native mouse tracking timeout: {name}", flush=True)
            os._exit(124)

        watchdog = threading.Timer(waiting.HANG_SECONDS, timeout)
        watchdog.daemon = True
        watchdog.start()
        try:
            # Native tracking waits for an app-local release even when its window is unordered.
            AppKit.NSApplication.sharedApplication().postEvent_atStart_(up, True)
            view.mouseDown_(down)
        finally:
            watchdog.cancel()
    else:
        view.mouseDown_(down)
        view.mouseUp_(up)
    return click.last_started


def click(window, view):
    before = instructions()
    if isinstance(view, AppKit.NSButton):
        # Tracking requires an ordered window. This harness proves native target/action
        # dispatch; mouse delivery remains a separate attended acceptance gate.
        view.scrollRectToVisible_(view.bounds())
        click.last_started = time.monotonic()
        view.performClick_(None)
    else:
        click.last_started = mouse_tracking_click(window, view)
    window.contentView().layoutSubtreeIfNeeded()
    click.last_layout = time.monotonic()
    click.last_work = (instructions() - before) / 1e6
    return click.last_started


def values(root):
    found = {}
    for view in walk(root):
        identity = objc.pyobjc_id(view)
        if isinstance(view, AppKit.NSPopUpButton):
            found[identity] = (view.state(), str(view.titleOfSelectedItem() or ""))
        elif isinstance(view, AppKit.NSTextField):
            parent = view.superview()
            while parent is not None and not isinstance(parent, (AppKit.NSTextField, AppKit.NSButton)):
                parent = parent.superview()
            if parent is None:
                found[identity] = str(view.stringValue())
        elif isinstance(view, AppKit.NSSlider):
            found[identity] = view.doubleValue()
        elif isinstance(view, AppKit.NSButton):
            if identity not in _DISCLOSURE_TITLES:
                found[identity] = (view.state(), str(view.title()))
        else:
            owner = (getattr(view, "segmented_owner", None) or
                     getattr(getattr(view, "callback", None), "__self__", None) or getattr(view, "owner", None))
            if owner is not None and hasattr(owner, "value"):
                found[identity] = owner.value
            field = getattr(view, "field_owner", None)
            if field is not None and hasattr(field, "value_words"):
                found[identity] = field.value_words.text
    return found


class StableViewsTests(unittest.TestCase):
    def test_a_popup_squeezed_to_nothing_and_back_is_the_same_control(self):
        AppKit.NSApplication.sharedApplication()
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (400, 200)), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        popup = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(((10, 10), (135, 28)), False)
        popup.addItemWithTitle_("Both directions")
        window.contentView().addSubview_(popup)
        window.contentView().layoutSubtreeIfNeeded()
        before = list(stable_views(window.contentView()))
        for width in (0, 135):
            popup.setFrameSize_((width, 28))
            window.contentView().layoutSubtreeIfNeeded()
        self.assertEqual({id(view) for view in stable_views(window.contentView())}, {id(view) for view in before})
        self.assertEqual(popup.titleOfSelectedItem(), "Both directions")
        added = AppKit.NSView.alloc().init()
        window.contentView().addSubview_(added)
        self.assertIn(id(added), {id(view) for view in stable_views(window.contentView())})


class ND1RowsTests(unittest.TestCase):
    def observe_fold(self, view):
        observer = _GeometryRecorder.alloc().init()
        observer.begin(view)
        self.addCleanup(observer.close)
        return observer
    @classmethod
    def setUpClass(cls):
        cls.features = phone_features()
        cls.features.__enter__()
        from core import feature_flags
        cls.audio_flag = patch.object(feature_flags, "AUDIO_FOLLOW_ENABLED", True)
        cls.audio_flag.start()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window
        from mac_app.tests.test_mobile_page import paired_settings
        store = cls.control.settings_store
        store._cache["peers"].extend(paired_settings()["peers"])
        book = cls.control.controller.book
        cls.book_read = patch.object(book, "read", side_effect=lambda: store._cache["peers"])
        cls.book_peers = patch.object(book, "peers", side_effect=lambda: store._cache["peers"])
        cls.book_read.start()
        cls.book_peers.start()
        cls.control.panel.refresh()
        cls.control.mobile_workbench.refresh()
        from types import SimpleNamespace
        group_view = dict(enabled=True, groups=[], peers=[], pending=[dict(
            id='synthetic-fold-request', group='Synthetic desk', name='Synthetic computer',
            detail='Approval requested', kind='invite')])
        cls.group_runtime = patch.object(cls.control.panel.groups, 'runtime',
                                         SimpleNamespace(view=lambda: group_view))
        cls.group_runtime.start()
        cls.control.panel.groups.refresh(force=True)
        _DISCLOSURE_TITLES.clear()
        _DISCLOSURE_TITLES.update(
            objc.pyobjc_id(view.feature_button.view) for scroll in cls.control.pages.values()
            for view in walk(scroll.documentView()) if isinstance(view, _DisclosureStack))
        _DISCLOSURE_TITLES.add(objc.pyobjc_id(cls.control.crossing_page.other_ways_button.view))

    @classmethod
    def tearDownClass(cls):
        cls.control.previews.stop()
        cls.window.close()
        cls.group_runtime.stop()
        cls.book_peers.stop()
        cls.book_read.stop()
        cls.audio_flag.stop()
        cls.features.__exit__(None, None, None)
        _DISCLOSURE_TITLES.clear()

    def test_read_only_state_and_recorder_text_mutations_are_detected(self):
        store = self.control.settings_store
        store.path.write_text(json.dumps(store._cache, sort_keys=True))
        baseline = store.path.read_bytes()
        cache = json.dumps(store._cache, sort_keys=True)
        saves = (store.save.call_count, store.save_settings.call_count)
        state = self.control.modifier_select.value
        key = self.control.home_chord.value
        for page, label in (("features", self.control.modifier_note), ("crossing", self.control.home_chord.key)):
            with self.subTest(readout=page):
                self.control._select_page(page)
                settle(self.window)
                root = self.control.pages[page].documentView()
                before = values(root)
                self.assertFalse(label.view.isEditable())
                self.assertIn(objc.pyobjc_id(label.view), before)
                try:
                    label.view.setStringValue_("ND1 read-only mutation")
                    changed = values(root)
                    self.assertNotEqual(changed, before)
                    self.assertEqual(changed[objc.pyobjc_id(label.view)], "ND1 read-only mutation")
                    self.assertEqual(self.control.modifier_select.value, state)
                    self.assertEqual(self.control.home_chord.value, key)
                    self.assertEqual(store.path.read_bytes(), baseline)
                    self.assertEqual(json.dumps(store._cache, sort_keys=True), cache)
                    self.assertEqual((store.save.call_count, store.save_settings.call_count), saves)
                finally:
                    label._render()
                self.assertEqual(values(root), before)

    def test_every_list_row_uses_balanced_geometry(self):
        records, failures = [], []
        for width in (640, 900):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for page, scroll in self.control.pages.items():
                if page in {"crossing", "design"}:
                    continue
                self.control._select_page(page)
                for _ in range(3):
                    settle(self.window)
                self.assertAlmostEqual(self.window.frame().size.width, width, delta=1,
                                       msg=f"{page}: window grew beyond requested width")
                self.assertLessEqual(scroll.documentView().frame().size.width,
                                     scroll.contentView().bounds().size.width + 1,
                                     f"{page}: document wider than viewport")
                import widgets
                for view in walk(scroll.documentView()):
                    switch = getattr(getattr(view, "callback", None), "__self__", None)
                    setting = (isinstance(switch, widgets.Switch) or native_switch(view) or isinstance(view, AppKit.NSPopUpButton)
                               or isinstance(view, AppKit.NSSlider) or isinstance(view, widgets._RulerView)
                               or isinstance(view, AppKit.NSTextField) and view.isEditable())
                    if setting and _shown(view):
                        ancestor = view.superview()
                        while ancestor is not None:
                            if (getattr(ancestor, "property_owner", None) is not None or
                                    getattr(ancestor, "field_owner", None) is not None or
                                    getattr(ancestor, "list_row_owner", None) is not None or
                                    getattr(ancestor, "row_ref", None) is not None):
                                break
                            ancestor = ancestor.superview()
                        # Compact Overview controls have no row title; the control itself carries the name.
                        if ancestor is None and not (page == "overview" and str(view.accessibilityLabel() or "").strip()):
                            failures.append(dict(page=page, width=width, kind=type(view).__name__,
                                                 bare_control=str(view.accessibilityLabel() or "")))
                for row in list_rows(scroll.documentView()):
                    if getattr(row, "summary_editor", None) is not None and not hasattr(row, "value_pill"):
                        section = owning_section(row.view)
                        self.assertIsNotNone(section, f"{page}: captionless editor lost its title band")
                        if getattr(row, "use_balanced_row", True):
                            self.assertIsNone(row.caption)
                        else:
                            self.assertTrue(row.caption, "An explicit plain row keeps its inline caption")
                        self.assertTrue(_shown(row.control))
                        self.assertGreaterEqual(section.row.view.frame().size.height, SETTINGS_ROW_HEIGHT - .5)
                        continue
                    value = getattr(row, "value_pill", None)
                    if value is None:
                        value = getattr(row, "control", None)
                    if value is None:
                        continue
                    frame = row.view.frame()
                    pill = value.frame()
                    raw_caption = (getattr(row, "caption", None)
                                   or getattr(getattr(row, "words", None), "text", "")
                                   or getattr(getattr(row, "title", None), "text", ""))
                    caption = (raw_caption if isinstance(raw_caption, str)
                               else str(raw_caption.accessibilityLabel() or "")
                               if hasattr(raw_caption, "accessibilityLabel") else str(raw_caption))
                    record = dict(page=page, width=width, title=caption,
                                  height=frame.size.height, pill=[pill.size.width, pill.size.height])
                    records.append(record)
                    if hasattr(row, "help") and not row.help.view.isHidden():
                        # A grouped row's words sit in its reading column and the description
                        # under the whole line, so both are measured in the row's own space.
                        title = row.words.view.convertRect_toView_(row.words.view.bounds(), row.view)
                        description = row.help.view.convertRect_toView_(row.help.view.bounds(), row.view)
                        gap = title.origin.y - description.origin.y - description.size.height
                        if not hasattr(row, "line"):
                            self.assertAlmostEqual(gap, 8, delta=.5, msg=f"{page}/{caption}: title/description gap")
                        elif row.line.orientation() == AppKit.NSUserInterfaceLayoutOrientationHorizontal:
                            # The words are centred in the line, the description follows the line.
                            line = row.line.convertRect_toView_(row.line.bounds(), row.view)
                            self.assertAlmostEqual(gap, row.body.spacing() + (line.size.height - title.size.height) / 2,
                                                   delta=.5, msg=f"{page}/{caption}: title/description gap")
                        else:
                            self.assertGreaterEqual(gap, row.body.spacing() - .5,
                                                    f"{page}/{caption}: description overlaps the row above it")
                    # Overview rows are the compact variant, with their own authored row height.
                    row_floor = (24 if isinstance(row, widgets.FieldRow) and
                                 (not hasattr(row, "value_pill") or row.summary_editor is not None)
                                 else overview_page.QUICK_ROW_HEIGHT if page == "overview" else SETTINGS_ROW_HEIGHT)
                    if not isinstance(row, OptionRow):
                        # A module hosted as the content of a grouped row keeps its own row sizes;
                        # the grouped row around it carries the floor.
                        host = row.view.superview()
                        while host is not None and getattr(host, "list_row_owner", None) is None:
                            host = host.superview()
                        if host is not None and host.list_row_owner.content_only is not None:
                            row_floor = 0
                    relaunch = self.control.relaunch_button.view
                    empty_optional_action = value is relaunch.superview() and relaunch.isHidden()
                    missing_size = pill.size.width <= 0 or pill.size.height <= 0
                    if frame.size.height < row_floor - .5 or (missing_size and not empty_optional_action):
                        failures.append(record)
                    if _shown(value):
                        # The alignment rect is what a native control draws; its frame adds bezel insets.
                        rect = value.superview().convertRect_toView_(value.alignmentRectForFrame_(value.frame()), row.view)
                        bounds = row.view.bounds()
                        if (rect.origin.x < -.5 or rect.origin.y < -.5 or
                                AppKit.NSMaxX(rect) > bounds.size.width + .5 or
                                AppKit.NSMaxY(rect) > bounds.size.height + .5):
                            failures.append(dict(record, clipped_pill=str(rect)))
                    holder = getattr(row, "value_pill", None)
                    if holder is not None and row.control.isDescendantOf_(holder):
                        if not _shown(row.control):
                            failures.append(dict(record, empty_hidden_control=True))
                        rect = row.control.convertRect_toView_(row.control.bounds(), holder)
                        if (rect.origin.x < -.5 or rect.origin.y < -.5 or
                                AppKit.NSMaxX(rect) > holder.bounds().size.width + .5 or
                                AppKit.NSMaxY(rect) > holder.bounds().size.height + .5):
                            failures.append(dict(record, overflow=str(rect)))
                for section in batch_geometry.Batch02RowGeometryTests.sections(scroll.documentView()):
                    row = section.row
                    if not _shown(row.view):
                        continue
                    frame, pill = row.view.frame(), row.state_well.frame()
                    record = dict(page=page, width=width, title=section.key,
                                  height=frame.size.height, pill=[pill.size.width, pill.size.height])
                    records.append(record)
                    if frame.size.height < SETTINGS_ROW_HEIGHT - .5 or pill.size.width <= 0 or pill.size.height <= 0:
                        failures.append(record)
                    if _shown(row.state_well):
                        rect = row.state_well.convertRect_toView_(row.state_well.bounds(), row.view)
                        bounds = row.view.bounds()
                        if (rect.origin.x < -.5 or rect.origin.y < -.5 or
                                AppKit.NSMaxX(rect) > bounds.size.width + .5 or
                                AppKit.NSMaxY(rect) > bounds.size.height + .5):
                            failures.append(dict(record, clipped_pill=str(rect)))
        output = os.environ.get("ND1_MAC_CENSUS")
        if output:
            Path(output).write_text(json.dumps(records, indent=2) + "\n")
        self.assertGreater(len(records), 0)
        if not os.environ.get("ND1_BASELINE"):
            self.assertEqual(failures, [], json.dumps(failures, indent=2))

    def test_sharing_switches_preserve_binding_on_their_own_pages(self):
        records = []
        for width in (640, 900, 1400):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            self.assertAlmostEqual(self.window.frame().size.width, width, delta=1)
            self.assertEqual(set(self.control.same_checks),
                             {"crossing", "design", "shortcut", "names", "ways", "everything"})
            for key, switch in self.control.same_checks.items():
                self.control._select_page("computers")
                if key != "everything":
                    self.control.sharing_more.set_open(True)
                    settle(self.window)
                    click(self.window, self.control.same_group_rows[key].home_link.view)
                for _ in range(3):
                    settle(self.window)
                button = switch.view
                self.assertTrue(_shown(button), key)
                self.assertEqual(button.accessibilityRole(), AppKit.NSAccessibilityCheckBoxRole)
                scroll = button.enclosingScrollView()
                self.assertIsNotNone(scroll, key)
                root = scroll.documentView()
                self.assertLessEqual(root.frame().size.width,
                                     scroll.contentView().bounds().size.width + 1)
                rect = button.convertRect_toView_(button.bounds(), root)
                self.assertGreater(rect.size.width, 0, key)
                self.assertGreater(rect.size.height, 0, key)
                self.assertGreaterEqual(rect.origin.x, -.5, key)
                self.assertLessEqual(AppKit.NSMaxX(rect), root.bounds().size.width + .5, key)
                record = dict(key=key, width=width, button=str(button.frame()),
                              parent=str(button.superview().frame()))
                records.append(record)
                callback = switch.on_change
                state = switch.value
                with patch.object(self.control, "_set_same_groups") as changed, \
                        patch.object(self.control, "_profile_event") as profile, \
                        patch.object(self.control, "_show_same"):
                    click(self.window, button)
                    self.assertTrue(changed.called or profile.called, key)
                self.assertNotEqual(switch.value, state)
                self.assertIs(switch.on_change, callback)
                switch.value = state
            print(json.dumps(dict(sharing_switches=records[-6:])), flush=True)
        self.assertEqual(len(records), 18)

    def test_folds_attach_and_survive_rapid_real_clicks(self):
        measured, pushed = 0, 0
        self.fold_work = []
        for width in (640, 900, 1400):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            visits = [(key, False) for key in self.control.pages] + [("crossing", True)]
            for page, extra in visits:
                scroll = self.control.pages[page]
                self.control._select_page(page)
                if page == "crossing":
                    crossing = self.control.crossing_page
                    if extra and not crossing.showing_extras:
                        click(self.window, self.control.crossing_extra_button.view)
                    elif not extra and crossing.showing_extras:
                        click(self.window, crossing.back_button.view)
                settle(self.window)
                for section in batch_geometry.Batch02RowGeometryTests.sections(scroll.documentView()):
                    if section.inline_control is not None or not _shown(section.row.view):
                        continue
                    if not section.always_open:
                        observer = self.observe_fold(section.view)
                        expected = section.is_open
                        for _ in range(20):
                            click(self.window, section.row.view)
                        settle(self.window)
                        self.assertEqual(section.is_open, expected, f"{page}/{section.key}: rapid clicks")
                        self.assert_fold_animation(section.view, observer)
                        if section.is_open:
                            click(self.window, section.row.view)
                            settle(self.window)
                        closed_height = section.view.frame().size.height
                        following = following_sibling(section.view)
                        following_before = distance_from_parent_top(following) if following is not None else None
                        click(self.window, section.row.view)
                    else:
                        section.set_open(True)
                    settle(self.window)
                    header, body = section.row.view.frame(), section.body.frame()
                    self.assertAlmostEqual(header.origin.x, body.origin.x, delta=1, msg=f"{page}/{section.key}")
                    self.assertAlmostEqual(header.size.width, body.size.width, delta=1, msg=f"{page}/{section.key}")
                    gap = (body.origin.y - header.origin.y - header.size.height if section.view.isFlipped() else
                           header.origin.y - body.origin.y - body.size.height)
                    self.assertAlmostEqual(gap, 0, delta=1, msg=f"{page}/{section.key}")
                    if not section.always_open:
                        self.assertAlmostEqual(section.view.frame().size.height - closed_height,
                                               body.size.height, delta=1,
                                               msg=f"{page}/{section.key}: content displacement")
                        if following is not None:
                            self.assertAlmostEqual(distance_from_parent_top(following) - following_before,
                                                   section.view.frame().size.height - closed_height,
                                                   delta=1, msg=f"{page}/{section.key}: following sibling")
                            self.assertGreater(distance_from_parent_top(following), following_before)
                            pushed += 1
                    self.assertTrue(batch_geometry.Batch02RowGeometryTests.has_body_content(section.body))
                    toggle = section.row.toggle
                    if toggle is not None:
                        target = toggle.find()
                        button = toggle.view if _shown(toggle.view) else target.view if target is not None else None
                        if target is not None and button is not None and _shown(button) and target.enabled:
                            value, expanded = target.value, section.is_open
                            click(self.window, button)
                            self.assertNotEqual(target.value, value, f"{page}/{section.key}: title toggle")
                            self.assertEqual(section.is_open, expanded, f"{page}/{section.key}: title toggle opened row")
                            click(self.window, button)
                            self.assertEqual(target.value, value)
                    measured += 1
                for row in list_rows(scroll.documentView()):
                    from grouped_settings import DisclosureRow
                    if isinstance(row, DisclosureRow):
                        parent = row.view.superview()
                        while parent is not None and not isinstance(parent, _DisclosureStack):
                            parent = parent.superview()
                        if parent is None:
                            self.assert_grouped_fold(row, f"{page}/{row.button.view.accessibilityLabel()}@{width}")
                            measured += 1
                            pushed += following_sibling(row.view) is not None
                    if not hasattr(row, "value_header"):
                        continue
                    header, body = row.value_header.frame(), row.option_body.frame()
                    self.assertAlmostEqual(header.origin.x, body.origin.x, delta=1, msg=page)
                    self.assertAlmostEqual(header.size.width, body.size.width, delta=1, msg=page)
                    self.assertAlmostEqual(header.origin.y - body.origin.y - body.size.height, 0, delta=1, msg=page)
                    self.assertGreater(body.size.height, 0, page)
                    self.assertTrue(_shown(row.control), page)
                    self.assertAlmostEqual(row.view.frame().size.height,
                                           header.size.height + body.size.height, delta=1, msg=page)
                    measured += 1
                for disclosure in [view for view in walk(scroll.documentView()) if isinstance(view, _DisclosureStack)]:
                    import widgets
                    if disclosure.refresh_disclosure() or not _shown(disclosure.feature_button.view):
                        continue
                    if not disclosure.feature_body.isHidden():
                        click(self.window, disclosure.feature_button.view)
                        settle(self.window)
                    closed_height = disclosure.frame().size.height
                    grouped = disclosure.grouped_row
                    closed_title_height = grouped.line.frame().size.height
                    self.assertAlmostEqual(closed_height, closed_title_height + 2 * GROUPED["option_padding_mac"], delta=1, msg=page)
                    following = following_sibling(disclosure)
                    following_before = distance_from_parent_top(following) if following is not None else None
                    click(self.window, disclosure.feature_button.view)
                    settle(self.window)
                    header = grouped.line.convertRect_toView_(grouped.line.bounds(), disclosure)
                    body = disclosure.feature_body.convertRect_toView_(disclosure.feature_body.bounds(), disclosure)
                    well = grouped.well.view.convertRect_toView_(grouped.well.view.bounds(), disclosure)
                    name = f"{page}/{disclosure.feature_button.view.accessibilityLabel()}@{width}"
                    self.assertTrue(AppKit.NSContainsRect(well, body), (name, well, body, grouped.is_open))
                    self.assertGreater(body.origin.x, header.origin.x, name)
                    self.assertAlmostEqual(header.origin.y - well.origin.y - well.size.height, GROUPED["well_gap"], delta=1, msg=name)
                    title_delta = header.size.height - closed_title_height
                    if abs(title_delta) > .5:
                        print(json.dumps(dict(displacement=name, closed_height=closed_height,
                                              closed_title=closed_title_height, opened_title=header.size.height,
                                              opened_height=disclosure.frame().size.height,
                                              body=body.size.height)), flush=True)
                    self.assertAlmostEqual(disclosure.frame().size.height - closed_height,
                                           well.size.height + GROUPED["well_gap"] + title_delta, delta=1,
                                           msg=f"{name}: content displacement including title reflow")
                    if following is not None:
                        self.assertAlmostEqual(distance_from_parent_top(following) - following_before,
                                               disclosure.frame().size.height - closed_height,
                                               delta=1, msg=f"{name}: following sibling")
                        self.assertGreater(distance_from_parent_top(following), following_before)
                        pushed += 1
                    self.assertTrue(batch_geometry.Batch02RowGeometryTests.has_body_content(disclosure.feature_body), name)
                    opened_height = body.size.height
                    observer = self.observe_fold(disclosure)
                    for _ in range(20):
                        click(self.window, disclosure.feature_button.view)
                    settle(self.window)
                    self.assertFalse(disclosure.feature_body.isHidden(), name)
                    self.assertAlmostEqual(disclosure.feature_body.frame().size.height, opened_height, delta=1, msg=name)
                    self.assert_fold_animation(disclosure, observer)
                    click(self.window, disclosure.feature_button.view)
                    settle(self.window)
                    self.assertTrue(disclosure.feature_body.isHidden(), name)
                    self.assertAlmostEqual(disclosure.frame().size.height,
                                           closed_height, delta=1, msg=name)
                    measured += 1
                self.assertEqual(scroll.scrollerStyle(), AppKit.NSScrollerStyleOverlay, page)
        self.assertGreater(pushed, 0)
        print(f"Measured {measured} attached fold states and {pushed} following-sibling movements at 640, 900 and 1400pt", flush=True)
        print(f"Maximum required-layout work: {max(self.fold_work):.1f} million instructions", flush=True)

    def assert_grouped_fold(self, row, name):
        _DISCLOSURE_TITLES.add(objc.pyobjc_id(row.button.view))
        if row.is_open:
            click(self.window, row.button.view)
            settle(self.window)
        self.assertFalse(row.is_open, name)
        closed_height = row.view.frame().size.height
        closed_title = row.line.frame().size.height
        following = following_sibling(row.view)
        before = distance_from_parent_top(following) if following is not None else None
        display = values(row.view)
        click(self.window, row.button.view)
        settle(self.window)
        self.assertTrue(row.is_open, name)
        header = row.line.convertRect_toView_(row.line.bounds(), row.view)
        well = row.well.view.convertRect_toView_(row.well.view.bounds(), row.view)
        self.assertGreater(well.size.height, 0, name)
        self.assertAlmostEqual(header.origin.y - well.origin.y - well.size.height,
                               GROUPED['well_gap'], delta=1, msg=name)
        delta = row.view.frame().size.height - closed_height
        # The spacing after the header stays when the closed well detaches, so a row that has
        # content under its well already paid the gap closed and gains only the body spacing.
        follower = any(_shown(view) for view in row.body.arrangedSubviews()
                       if view is not row.line and view is not row.well.view)
        spacing = row.body.spacing() if follower else GROUPED['well_gap']
        self.assertAlmostEqual(delta, well.size.height + spacing
                               + header.size.height - closed_title, delta=1,
                               msg=f"{name}: well {well.size.height} spacing {spacing}")
        if following is not None:
            self.assertAlmostEqual(distance_from_parent_top(following) - before, delta, delta=1, msg=name)
            self.assertGreater(distance_from_parent_top(following), before, name)
        self.assertTrue(batch_geometry.Batch02RowGeometryTests.has_body_content(row.well.view), name)
        self.assertEqual(values(row.view), display, name)
        opened_height = row.view.frame().size.height
        observer = self.observe_fold(row.view)
        for _ in range(200):
            click(self.window, row.button.view)
        settle(self.window)
        self.assert_fold_animation(row.view, observer)
        self.assertTrue(row.is_open, name)
        self.assertAlmostEqual(row.view.frame().size.height, opened_height, delta=1, msg=name)
        self.assertEqual(values(row.view), display, name)
        click(self.window, row.button.view)
        settle(self.window)
        self.assertFalse(row.is_open, name)
        self.assertAlmostEqual(row.view.frame().size.height, closed_height, delta=1, msg=name)
        self.assertEqual(values(row.view), display, name)

    def assert_fold_animation(self, view, observer):
        for _ in range(3):
            settle(self.window)
            for layer in observer.layers:
                for key in layer.animationKeys() or ():
                    animation = layer.animationForKey_(key)
                    total = animation.duration() * max(1, animation.repeatCount())
                    self.assertLessEqual(total * (2 if animation.autoreverses() else 1), .25,
                                         f"{key}: descendant animation")
                    self.assertLessEqual(animation.repeatDuration(), .25)
        late = [change for change in observer.changes if change[0] > click.last_layout]
        self.assertEqual({id(child) for child in stable_views(view)}, observer.root_ids, "unobserved dynamic descendants")
        for child in observer.views:
            self.assertEqual(observer.snapshot(child), observer.cache[id(child)],
                             f"{type(child).__name__}: observer endpoint mismatch")
        self.assertEqual(late, [], f"{type(view).__name__}: geometry changed after the click returned")
        print(f"ND1 fold {type(view).__name__}: {click.last_work:.1f} million instructions", flush=True)
        self.assertLessEqual(click.last_work, FOLD_WORK * ALLOWANCE, f"{type(view).__name__}: required layout")
        if hasattr(self, "fold_work"):
            self.fold_work.append(click.last_work)
        observer.close()

    def test_render_list_pages(self):
        destination = os.environ.get("ND1_MAC_RENDERS")
        if not destination and (suite_renders := os.environ.get("BEAMER_PAIRUI_RENDERS")):
            destination = Path(suite_renders) / "nd1-list-pages"
        if not destination:
            self.skipTest("ND1_MAC_RENDERS not set")
        from mac_app.tests.settings_layout_offscreen import render
        root = Path(destination)
        root.mkdir(parents=True, exist_ok=True)
        stages_only = bool(os.environ.get("ND1_MAC_RENDER_STAGES_ONLY"))
        for dark in (False, True):
            appearance = "dark" if dark else "light"
            self.control._apply_appearance(appearance)
            for width in (640, 900):
                self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                for page, scroll in self.control.pages.items():
                    if (page in {"crossing", "design"}) != stages_only:
                        continue
                    self.control._select_page(page)
                    settle(self.window)
                    settle(self.window)
                    # Overview budgets its live fields from the visible height, so its document
                    # grows with the window; grow again until the page fits, three times at most.
                    for _ in range(3):
                        height = scroll.documentView().bounds().size.height
                        viewport = scroll.contentView().bounds().size.height
                        if viewport + 1 >= height:
                            break
                        self.window.setFrame_display_(((100000, 100000), (
                            width, self.window.frame().size.height + height - viewport + 10)), False)
                        for _ in range(3):
                            settle(self.window)
                    self.assertGreaterEqual(scroll.contentView().bounds().size.height + 1,
                                            scroll.documentView().bounds().size.height, page)
                    render(scroll.documentView(), 1, root / f"mac-{page}-{width}-{appearance}.png")
                    self.window.setFrame_display_(((100000, 100000), (width, 900)), False)

    def test_setting_captions_and_disclosure_gaps_at_desktop_widths(self):
        translations = [i18n.load(language) for language in i18n.LANGUAGES]
        self.addCleanup(self.window.setFrame_display_, self.window.frame(), False)
        for width in (1280, 1840, 2560):
            self.window.setFrame_display_(((100000, 100000), (width, 2000 if width == 1840 else 1200)), False)
            for page, scroll in self.control.pages.items():
                self.control._select_page(page)
                settle(self.window)
                links = {id(link.view): link for link in self.control.overview_page.links.values()
                         if isinstance(link, overview_page._Link)}
                for row in list_rows(scroll.documentView()):
                    if not isinstance(row, OptionRow):
                        continue
                    link = links.get(id(getattr(row, 'caption', None)))
                    if isinstance(row, DisclosureRow):
                        title, view, arrow = row.button.view.title(), row.button.view, row.chevron
                    elif link is not None:
                        title, view, arrow = link.words.text, link.words.view, link.chevron.view
                    else:
                        title, view, arrow = row.title.text, row.title.view, None
                    if not title:
                        continue
                    if isinstance(view, AppKit.NSTextField):
                        self.assertFalse(view.cell().wraps(), (width, page, title))
                        original = view.attributedStringValue()
                        def measure(text):
                            return AppKit.NSAttributedString.alloc().initWithString_attributes_(
                                text, original.attributesAtIndex_effectiveRange_(0, None)[0]).size().width
                        longest = max((catalogue.gettext(title) for catalogue in translations), key=measure)
                        with self.subTest(width=width, page=page, caption=title):
                            wrap_width = row.title_wrap_width
                            try:
                                alternative = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                                    longest, original.attributesAtIndex_effectiveRange_(0, None)[0])
                                view.setAttributedStringValue_(alternative)
                                if wrap_width:
                                    # OptionRow measures the installed language at construction.
                                    # Swapping only the string left the English breakpoint in use.
                                    row.title_wrap_width = alternative.size().width + 4
                                    row.arrange(row.view.bounds().size.width)
                                settle(self.window)
                                if wrap_width and view.cell().wraps():
                                    bounds = view.bounds()
                                    available = view.cell().drawingRectForBounds_(bounds).size.width
                                    ink = alternative.boundingRectWithSize_options_(
                                        (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                                    self.assertGreaterEqual(bounds.size.height + 1, ink.size.height)
                                    self.assertGreaterEqual(available + 1, ink.size.width)
                                else:
                                    self.assertGreaterEqual(view.frame().size.width + 1, alternative.size().width)
                            finally:
                                view.setAttributedStringValue_(original)
                                if wrap_width:
                                    row.title_wrap_width = wrap_width
                                    row.arrange(row.view.bounds().size.width)
                                settle(self.window)
                    if arrow is not None:
                        caption_rect = view.convertRect_toView_(view.bounds(), row.view)
                        arrow_rect = arrow.convertRect_toView_(arrow.bounds(), row.view)
                        self.assertLessEqual(abs(arrow_rect.origin.x - AppKit.NSMaxX(caption_rect)), 8,
                                             (width, page, title))

    def test_export_settings_geometry_at_desktop_widths(self):
        destination = os.environ.get("BEAMER_PAIRUI_RENDERS")
        if not destination:
            self.skipTest("The suite render destination is required")
        from widgets import is_card

        def rectangle(view, container, *, text=False):
            if text:
                aligned = view.alignmentRectForFrame_(view.frame())
                return rect_values(view.superview().convertRect_toView_(aligned, container))
            return rect_values(view.convertRect_toView_(view.bounds(), container))

        def record(root, container):
            return [dict(id=str(index) + ':' + str(view.stringValue())[:70], rect=rectangle(view, container, text=True))
                    for index, view in enumerate(walk(root)) if isinstance(view, AppKit.NSTextField)
                    and not view.isEditable() and _shown(view) and view.stringValue().strip()]

        self.addCleanup(self.window.setFrame_display_, self.window.frame(), False)
        self.addCleanup(self.control._apply_appearance, self.control.settings_store.current().get("appearance", "system"))
        suite = Path(destination).parents[1]
        manifest = suite / "manifest.json"
        sha = json.loads(manifest.read_text(encoding="utf-8"))["sha"] if manifest.exists() else "local"
        scenes = []
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            for width, height in ((1280, 1200), (1840, 2000), (2560, 1400)):
                self.window.setFrame_display_(((100000, 100000), (width, height)), False)
                for page, scroll in self.control.pages.items():
                    self.control._select_page(page)
                    settle(self.window)
                    document = scroll.documentView()
                    texts = record(document, document)
                    self.assertTrue(texts, (page, appearance, width))
                    containers = [dict(id="page", rect=rectangle(document, document), minInset=0, texts=texts)]
                    for index, view in enumerate(walk(document)):
                        if _shown(view) and is_card(view):
                            fields = record(view, view)
                            if fields:
                                containers.append(dict(id=f"card:{index}", rect=rectangle(view, view),
                                                       minInset=16, texts=fields))
                    for index, row in enumerate(list_rows(document)):
                        if not isinstance(row, OptionRow) or not row.title.text or not row.description.text:
                            continue
                        fields = [dict(id=key, group="row-reading", rect=rectangle(label.view, row.view, text=True))
                                  for key, label in (("caption", row.title), ("description", row.description))
                                  if _shown(label.view)]
                        if fields:
                            containers.append(dict(id=f"setting:{index}", rect=rectangle(row.view, row.view),
                                                   minInset=row.side, texts=fields))
                    scenes.append(dict(id=f"{page}/{appearance}/{width}", containers=containers))
        manifest = dict(version=1, source=dict(sha=sha, platform="macOS-AppKit", units="pt"),
                        expectedScenes=[f"{page}/{scheme}/{width}" for scheme in ("light", "dark")
                                        for width in (1280, 1840, 2560) for page in self.control.pages],
                        scenes=scenes)
        (Path(destination) / "settings-geometry.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_transfer_destination_keeps_the_complete_wrapped_path(self):
        store = self.control.settings_store
        original = store._cache.get("files_destination")
        path = "/Synthetic receive location/" + "a-very-long-preserved-directory-name/" * 8 + "final-folder"
        store._cache["files_destination"] = path
        try:
            for width in (640, 900):
                self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                self.control._select_page("transfers")
                self.control._refresh_files()
                for _ in range(3):
                    settle(self.window)
                label = self.control.files_destination.view
                self.assertEqual(str(label.stringValue()), f"Save received files to {path}.")
                self.assertNotIn("…", str(label.stringValue()))
                self.assertEqual(label.cell().lineBreakMode(), AppKit.NSLineBreakByWordWrapping)
                size = label.attributedStringValue().boundingRectWithSize_options_(
                    (label.bounds().size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin
                    | AppKit.NSStringDrawingUsesFontLeading).size
                self.assertGreaterEqual(label.bounds().size.height + 1, size.height)
                print(f"Complete destination path @{width}: {label.bounds().size.width:.1f} x "
                      f"{label.bounds().size.height:.1f}pt; required text height={size.height:.1f}pt", flush=True)
        finally:
            if original is None:
                store._cache.pop("files_destination", None)
            else:
                store._cache["files_destination"] = original
            self.control._refresh_files()

    def test_rich_value_pills_follow_their_editor_changes(self):
        self.window.setFrame_display_(((100000, 100000), (900, 900)), False)
        self.control._select_page("features")
        settle(self.window)
        # Grouped rows echo a Ruler in the figure on its row, and mark a Segmented choice on its cells.
        for ruler, figure in ((self.control.pointer_ruler, self.control.pointer_numeral),
                              (self.control.scroll_ruler, self.control.scroll_numeral)):
            self.assertTrue(_shown(ruler.view))
            before = ruler.value
            ruler._set(before + ruler.step)
            settle(self.window)
            self.assertEqual(figure.text, str(ruler.value))
            ruler._set(before)
            self.assertEqual(figure.text, str(before))
        for selector in (self.control.input_mode_select, self.control.modifier_select):
            before = selector.value
            wanted, cell, _ = next(item for item in selector.cells if item[0] != before)
            self.assertTrue(_shown(selector.view))
            click(self.window, cell)
            settle(self.window)
            self.assertEqual(selector.value, wanted)
            for value, other, _words in selector.cells:
                self.assertEqual(other.accessibilityValue(), 1 if value == wanted else 0)
            selector._choose(before)

    def test_wide_editors_remain_visible_at_their_native_size(self):
        from mac_app.tests.settings_layout_offscreen import render
        records, failures = [], []
        for width in (640, 900, 1400):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for page, scroll in self.control.pages.items():
                if page in {"crossing", "design"}:
                    continue
                self.control._select_page(page)
                for _ in range(3):
                    settle(self.window)
                import widgets
                # Grouped rows hold each Segmented or Ruler as their own control or content, with
                # no value header or summary band in front of it.
                for control in walk(scroll.documentView()):
                    metadata = widgets.view_metadata(control)
                    selector = metadata.get("segmented_owner")
                    ruler = metadata.get("owner")
                    ruler = ruler if isinstance(ruler, widgets.Ruler) else None
                    editor = selector or ruler
                    if editor is None or editor.view is not control or not _shown(control):
                        continue
                    container = control.superview().bounds().size.width
                    native_width = min(selector.cap, container) if selector is not None else container
                    required_height = 50 if ruler is not None else control.fittingSize().height
                    record = dict(page=page, window=width, title=control.accessibilityLabel() or type(editor).__name__,
                                  kind=type(editor).__name__, shown=_shown(control),
                                  width=control.bounds().size.width, height=control.bounds().size.height,
                                  native_width=native_width, native_height=required_height,
                                  body_width=container)
                    records.append(record)
                    if (control.bounds().size.width < native_width - 1
                            or control.bounds().size.height < required_height - 1):
                        failures.append(record)
                        continue
                    if selector is not None:
                        for _, cell, words in selector.cells:
                            self.assertTrue(_shown(cell))
                            self.assertTrue(cell.isDescendantOf_(control))
                            label = words.view.convertRect_toView_(words.view.bounds(), cell)
                            needed = words.view.cell().cellSizeForBounds_(((0, 0), (label.size.width, 10000))).height
                            self.assertGreaterEqual(label.size.height + 1, needed)
                            self.assertGreaterEqual(label.origin.x, -.5)
                            self.assertLessEqual(label.origin.x + label.size.width, cell.bounds().size.width + .5)
                    bitmap = render(control, 1)
                    pixels = bytes(bitmap.bitmapData())
                    colours = {pixels[index:index + 3] for index in range(0, len(pixels), bitmap.samplesPerPixel())}
                    self.assertGreater(len(colours), 8, f"{page}/{record['title']}: empty native editor painting")
                self.assertAlmostEqual(self.window.frame().size.width, width, delta=1)
                self.assertLessEqual(scroll.documentView().frame().size.width,
                                     scroll.contentView().bounds().size.width + 1)
        print(json.dumps(dict(wide_editors=records)), flush=True)
        if output := os.environ.get("ND1_MAC_WIDE_CENSUS"):
            Path(output).write_text(json.dumps(dict(wide_editors=records), indent=2) + "\n")
        self.assertTrue(records)
        self.assertEqual(failures, [], json.dumps(failures, indent=2))

    def test_every_pill_preserves_native_control_intrinsic_size(self):
        from mac_app.tests.settings_layout_offscreen import render

        def assert_painted(control, name, require_ink=True):
            control.scrollRectToVisible_(control.bounds())
            settle(self.window)
            # The bezel insets of a native control draw nothing, so the alignment rect must be visible.
            drawn = control.convertRect_fromView_(control.alignmentRectForFrame_(control.frame()), control.superview())
            drawn = AppKit.NSIntersectionRect(drawn, control.bounds())
            visible = AppKit.NSIntersectionRect(drawn, control.visibleRect())
            self.assertGreaterEqual(visible.size.height + 1, drawn.size.height, name)
            self.assertGreaterEqual(visible.size.width + 1, drawn.size.width, name)
            control.setNeedsDisplay_(True)
            control.displayIfNeeded()
            bitmap = render(control, 1)
            pixels = bytes(bitmap.bitmapData())
            colours = {pixels[index:index + 3] for index in range(0, len(pixels), bitmap.samplesPerPixel())}
            if require_ink:
                self.assertGreater(len(colours), 2, f"{name}: empty native painting")
            return bitmap

        checked = 0
        records, input_probes = [], []
        for width in (640, 900, 1400):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for page, scroll in self.control.pages.items():
                self.control._select_page(page)
                for disclosure in self.control.grouped_disclosures.get(page, ()):
                    disclosure.set_open(True)
                for _ in range(3):
                    settle(self.window)
                pills = [row.value_pill for row in list_rows(scroll.documentView()) if hasattr(row, "value_pill")]
                pills.extend(section.row.state_well for section in
                             batch_geometry.Batch02RowGeometryTests.sections(scroll.documentView()))
                seen = set(pills)
                for view in walk(scroll.documentView()):
                    if getattr(view, "field_control", None) is not None and view not in seen:
                        pills.append(view)
                        seen.add(view)
                for pill in pills:
                    if not _shown(pill):
                        continue
                    for control in walk(pill):
                        if not isinstance(control, AppKit.NSControl) or not _shown(control):
                            continue
                        intrinsic, actual = control.intrinsicContentSize(), control.bounds().size
                        name = f"{page}/{control.accessibilityLabel() or type(control).__name__}@{width}"
                        if intrinsic.width >= 0:
                            self.assertGreaterEqual(actual.width + 1, intrinsic.width, name)
                        if intrinsic.height >= 0:
                            self.assertGreaterEqual(actual.height + 1, intrinsic.height, name)
                        if isinstance(control, AppKit.NSTextField) and control.isEditable():
                            self.assertGreater(actual.width, 4, f"{name}: collapsed scrollable native input")
                            store, root = self.control.settings_store, scroll.documentView()
                            original = str(control.stringValue())
                            shown_before, cache_before = values(root), json.dumps(store._cache, sort_keys=True)
                            file = Path(store.path)
                            file_before = file.read_bytes() if file.exists() else None
                            calls_before = (store.save.call_count, store.save_settings.call_count)
                            try:
                                self.assertIsNone(control.currentEditor(), f"{name}: active field editor")
                                control.setStringValue_("")
                                self.assertEqual(control.stringValue(), "", name)
                                empty = assert_painted(control, name, require_ink=False)
                                empty_bounds = rect_values(control.bounds())
                                control.setStringValue_("123")
                                needed = AppKit.NSString.stringWithString_("123").sizeWithAttributes_(
                                    {AppKit.NSFontAttributeName: control.font()}).width
                                drawing = control.cell().drawingRectForBounds_(control.bounds())
                                self.assertGreaterEqual(drawing.size.width + 1, needed, name)
                                numeric = assert_painted(control, name)
                                self.assertEqual(rect_values(control.bounds()), empty_bounds, name)
                                self.assertIsNone(control.currentEditor(), f"{name}: active field editor")
                                before_pixels, after_pixels = bytes(empty.bitmapData()), bytes(numeric.bitmapData())
                                left, top = max(0, math.floor(drawing.origin.x)), max(0, math.floor(drawing.origin.y))
                                right = min(numeric.pixelsWide(), math.ceil(drawing.origin.x + drawing.size.width))
                                bottom = min(numeric.pixelsHigh(), math.ceil(drawing.origin.y + drawing.size.height))
                                stride, channels = numeric.bytesPerRow(), numeric.samplesPerPixel()
                                changed = sum(before_pixels[y * stride + x * channels:y * stride + x * channels + 3]
                                              != after_pixels[y * stride + x * channels:y * stride + x * channels + 3]
                                              for y in range(top, bottom) for x in range(left, right))
                                self.assertGreater(changed, 0, f"{name}: numeric glyphs did not paint inside native cell")
                                input_probes.append(dict(name=name, originally_blank=not original,
                                                         drawing_width=drawing.size.width, glyph_width=needed,
                                                         changed_rgb_pixels=changed))
                                control.setStringValue_("")
                                self.assertEqual(control.stringValue(), "", name)
                            finally:
                                control.setStringValue_(original)
                            self.assertEqual(values(root), shown_before, name)
                            self.assertEqual(json.dumps(store._cache, sort_keys=True), cache_before, name)
                            self.assertEqual(file.read_bytes() if file.exists() else None, file_before, name)
                            self.assertEqual((store.save.call_count, store.save_settings.call_count), calls_before, name)
                        # A native control's frame includes its bezel shadow insets; the
                        # alignment rect is the part that draws and must sit inside the pill.
                        rect = control.superview().convertRect_toView_(
                            control.alignmentRectForFrame_(control.frame()), pill)
                        records.append(dict(page=page, window=width, name=name,
                                            kind=type(control).__name__,
                                            bounds=[actual.width, actual.height],
                                            intrinsic=[intrinsic.width, intrinsic.height],
                                            pill_rect=rect_values(rect)))
                        self.assertGreaterEqual(rect.origin.x, -.5, name)
                        self.assertGreaterEqual(rect.origin.y, -.5, name)
                        self.assertLessEqual(rect.origin.x + rect.size.width, pill.bounds().size.width + .5, name)
                        self.assertLessEqual(rect.origin.y + rect.size.height, pill.bounds().size.height + .5, name)
                        parent = control.superview()
                        while parent is not None and parent != pill and not isinstance(parent, AppKit.NSControl):
                            parent = parent.superview()
                        if isinstance(control, AppKit.NSTextField) and not control.isEditable():
                            if not isinstance(parent, AppKit.NSControl):
                                self.assertTrue(str(control.stringValue()).strip(), name)
                        elif isinstance(control, AppKit.NSTextField) and not str(control.stringValue()).strip():
                            self.assertTrue(str(control.placeholderString() or control.accessibilityLabel() or "").strip(), name)
                            self.assertTrue(control.cell().isEditable(), name)
                            original = False
                            ancestor = control.superview()
                            while ancestor is not None:
                                try:
                                    metadata = vars(ancestor)
                                except TypeError:
                                    metadata = {}
                                original |= metadata.get("field_control") is control
                                for key in ("field_owner", "property_owner", "list_row_owner"):
                                    owner = metadata.get(key)
                                    original |= owner is not None and owner.control is control
                                ancestor = ancestor.superview()
                            self.assertTrue(original, f"{name}: original empty text editor is missing")
                        elif not isinstance(parent, AppKit.NSControl):
                            assert_painted(control, name)
                        checked += 1
        self.assertGreater(checked, 0)
        if output := os.environ.get("ND1_MAC_PILL_CENSUS"):
            Path(output).write_text(json.dumps(records, indent=2) + "\n")
        if output := os.environ.get("ND1_MAC_INPUT_CENSUS"):
            Path(output).write_text(json.dumps(input_probes, indent=2) + "\n")
        self.assertTrue(input_probes)
        print(f"Probed {len(input_probes)} native inputs through empty/numeric/original states without saves", flush=True)
        print(f"Checked {checked} native controls inside fixed pills without intrinsic compression", flush=True)

    def test_visible_wide_editors_keep_original_click_and_drag_bindings(self):
        store = self.control.settings_store

        def save_synthetic(settings):
            store._cache = json.loads(json.dumps(settings))

        saver = patch.object(store, "save_settings", side_effect=save_synthetic)
        saver.start()
        self.addCleanup(saver.stop)
        for page in ("features", "transfers", "app"):
            self.control._select_page(page)
            settle(self.window)
            for row in list_rows(self.control.pages[page].documentView()):
                editor = getattr(row, "summary_editor", None)
                if editor is None:
                    continue
                self.assertTrue(_shown(editor.view))
                before, original = editor.value, editor.on_change
                cache_before = json.dumps(self.control.settings_store._cache, sort_keys=True)
                with patch.object(editor, "on_change", wraps=original) as changed:
                    if row.selector is not None:
                        wanted, cell, _ = next(item for item in editor.cells if item[0] != before)
                        click(self.window, cell)
                        self.assertEqual(editor.value, wanted)
                        self.assertTrue(changed.called)
                    else:
                        view = editor.view
                        view.scrollRectToVisible_(view.bounds())
                        settle(self.window)
                        self.assertTrue(editor.enabled, editor.title)
                        first = .5 if abs(editor.fraction() - .3) < .15 else .3
                        last = .1 if editor.fraction() > .7 else .9
                        for fraction, kind in ((first, AppKit.NSEventTypeLeftMouseDown),
                                               (last, AppKit.NSEventTypeLeftMouseDragged),
                                               (last, AppKit.NSEventTypeLeftMouseUp)):
                            point = view.convertPoint_toView_((view.bounds().size.width * fraction, 20), None)
                            event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                                kind, point, 0, 0, self.window.windowNumber(), None, 0, 1, 1)
                            if kind == AppKit.NSEventTypeLeftMouseDown:
                                view.mouseDown_(event)
                            elif kind == AppKit.NSEventTypeLeftMouseDragged:
                                view.mouseDragged_(event)
                            else:
                                view.mouseUp_(event)
                        self.assertNotEqual(editor.value, before,
                                            f"{page}/{editor.title}: {before} unchanged after drag to {last}; callback count {changed.call_count}")
                        self.assertGreaterEqual(changed.call_count, 2)
                    self.assertTrue(_shown(editor.view))
                    if hasattr(row, "value_words"):
                        expected = (dict(editor.choices)[editor.value] if row.selector is not None
                                    else f"{editor.value}%")
                        self.assertEqual(row.value_words.text, str(expected))
                    else:
                        self.assertEqual(owning_section(row.view).row.state.text, str(dict(editor.choices)[editor.value]))
                self.assertIs(editor.on_change, original)
                if row.selector is not None:
                    editor._choose(before)
                else:
                    editor._set(before)
                settle(self.window)
                self.assertEqual(editor.value, before)
                self.assertEqual(json.dumps(self.control.settings_store._cache, sort_keys=True), cache_before)

    def test_other_crossing_controls_are_an_attached_fold(self):
        failures = []
        for width in (640, 900, 1400):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            self.control._select_page("crossing")
            page = self.control.crossing_page
            page.show_extras(False)
            row = page.grouped_other
            if not row.is_open:
                click(self.window, row.button.view)
            for _ in range(3):
                settle(self.window)
            self.assertAlmostEqual(self.window.frame().size.width, width, delta=1)
            scroll = self.control.pages["crossing"]
            self.assertLessEqual(scroll.documentView().frame().size.width,
                                 scroll.contentView().bounds().size.width + 1)
            self.assertIs(page.other_ways_button, row.button)
            self.assertTrue(self.control.crossing_ledger.isDescendantOf_(row.well.view))
            header = row.line.convertRect_toView_(row.line.bounds(), page.main)
            body = self.control.crossing_ledger.convertRect_toView_(self.control.crossing_ledger.bounds(), page.main)
            well = row.well.view.convertRect_toView_(row.well.view.bounds(), page.main)
            gap = header.origin.y - well.origin.y - well.size.height
            print(f"Other crossing controls @{width}: header={header}, body={body}, gap={gap}", flush=True)
            if (not AppKit.NSContainsRect(well, body) or body.origin.x <= header.origin.x
                    or abs(gap - GROUPED["well_gap"]) > 1):
                failures.append(dict(width=width, header=str(header), body=str(body), gap=gap))
            self.assertTrue(batch_geometry.Batch02RowGeometryTests.has_body_content(self.control.crossing_ledger))
            opened_height = page.other_ways_fold.frame().size.height
            click(self.window, page.other_ways_button.view)
            settle(self.window)
            closed_height = page.other_ways_fold.frame().size.height
            self.assertAlmostEqual(opened_height - closed_height, well.size.height + GROUPED["well_gap"], delta=1,
                                   msg=f"Other crossing controls @{width}: content displacement")
            self.assertAlmostEqual(closed_height, header.size.height + 2 * GROUPED["option_padding_mac"], delta=1)
            click(self.window, page.other_ways_button.view)
            settle(self.window)
            observer = self.observe_fold(page.other_ways_fold)
            for _ in range(200):
                click(self.window, page.other_ways_button.view)
            settle(self.window)
            self.assertFalse(page.other_ways_box.isHidden())
            self.assertGreater(page.other_ways_box.frame().size.height, 0)
            self.assert_fold_animation(page.other_ways_fold, observer)
        self.assertEqual(failures, [], json.dumps(failures, indent=2))

    def test_every_fold_repeatedly_preserves_values_and_settings(self):
        seconds = float(os.environ.get("ND1_MAC_SOAK_SECONDS", "0"))
        deadline = time.monotonic() + seconds
        cycles, rows = 0, {}
        store = self.control.settings_store
        store.path.write_text(json.dumps(store._cache, sort_keys=True))
        baseline = store.path.read_bytes()
        baseline_cache = json.dumps(store._cache, sort_keys=True)
        saves = (store.save.call_count, store.save_settings.call_count)
        while True:
            visits = [(key, False) for key in self.control.pages] + [("crossing", True)]
            for page, extra in visits:
                scroll = self.control.pages[page]
                self.control._select_page(page)
                if page == "crossing":
                    crossing = self.control.crossing_page
                    if extra and not crossing.showing_extras:
                        click(self.window, self.control.crossing_extra_button.view)
                    elif not extra and crossing.showing_extras:
                        click(self.window, crossing.back_button.view)
                settle(self.window)
                document = scroll.documentView()
                sections = {id(section.view): section for section in
                            batch_geometry.Batch02RowGeometryTests.sections(document)}
                page_display = values(document)
                visited, clicked = [], []

                def verify(view, name, display):
                    self.assertIsNotNone(view.superview(), f"{page}/{name}: detached")
                    self.assertEqual(values(view), display, f"{page}/{name}: shown values")
                    self.assertEqual(store.path.read_bytes(), baseline, f"{page}/{name}: file")
                    self.assertEqual(json.dumps(store._cache, sort_keys=True), baseline_cache,
                                     f"{page}/{name}: cache")
                    self.assertEqual((store.save.call_count, store.save_settings.call_count), saves,
                                     f"{page}/{name}: saves")
                    if page == "crossing" and not extra:
                        self.assertTrue(_shown(self.control.home_chord.view), "Emergency return shortcut disappeared")

                def descend(view, scope=""):
                    if not _shown(view):
                        return
                    section = sections.get(id(view))
                    field = getattr(view, "field_owner", None)
                    button, body, name = None, None, None
                    if section is not None:
                        scope = section.key
                        name = f"Capability/{section.key}"
                        if not section.always_open and section.inline_control is None:
                            button, body = section.row.view, section.body
                    elif field is not None and getattr(field, "summary_editor", None) is not None:
                        if hasattr(field, "value_pill"):
                            label = (field.caption or field.control.accessibilityLabel() or
                                     field.value_pill.accessibilityLabel() or "Rich editor")
                            name = f"Field/{scope or page}/{label}"
                    elif isinstance(view, _DisclosureStack):
                        if not view.refresh_disclosure():
                            button, body = view.feature_button.view, view.feature_body
                            name = f"Disclosure/{button.accessibilityLabel()}"
                    elif page == "crossing" and not extra and view == self.control.crossing_page.other_ways_fold:
                        button = self.control.crossing_page.other_ways_button.view
                        body = self.control.crossing_page.other_ways_box
                        name = "Custom/Other crossing controls"
                    if name is not None:
                        visited.append(name)
                    was_open = body is not None and not body.isHidden()
                    display = values(view) if button is not None else None
                    if button is not None:
                        self.assertTrue(_shown(button), f"{page}/{name}: hidden parent")
                        if was_open:
                            click(self.window, button)
                            settle(self.window)
                            self.assertTrue(body.isHidden(), f"{page}/{name}: close")
                            verify(view, name, display)
                        click(self.window, button)
                        settle(self.window)
                        self.assertFalse(body.isHidden(), f"{page}/{name}: open")
                        verify(view, name, display)
                        clicked.append(name)
                    for child in list(view.subviews()):
                        descend(child, scope)
                    if button is not None:
                        click(self.window, button)
                        settle(self.window)
                        self.assertTrue(body.isHidden(), f"{page}/{name}: close after children")
                        verify(view, name, display)
                        if was_open:
                            click(self.window, button)
                            settle(self.window)
                            self.assertFalse(body.isHidden(), f"{page}/{name}: restore")
                            verify(view, name, display)

                descend(document)
                rows[page + ("-additional" if extra else "")] = dict(
                    visited=len(visited), clicked=len(clicked), targets=clicked)
                print(json.dumps(dict(page=page + ("-additional" if extra else ""),
                                      cycle=cycles + 1, visited=visited, clicked=clicked)), flush=True)
                self.assertEqual(store.path.read_bytes(), baseline, page)
                self.assertEqual(json.dumps(store._cache, sort_keys=True), baseline_cache, page)
                self.assertEqual((store.save.call_count, store.save_settings.call_count), saves)
                self.assertEqual(values(scroll.documentView()), page_display, f"{page}: page shown values")
            cycles += 1
            print(json.dumps(dict(cycles=cycles, rows=rows, remaining=max(0, deadline-time.monotonic()))), flush=True)
            if time.monotonic() >= deadline:
                break


if __name__ == "__main__":
    unittest.main()
