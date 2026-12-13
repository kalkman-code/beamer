"""Overview fits the default window and stays in place after sidebar navigation."""

import json
import os
from pathlib import Path
import unittest
from unittest.mock import PropertyMock, patch

from core import feature_flags, overview as model
from core.tests.audio_page_fixture import AudioFixture
from core.tests.phone_features import phone_features
from mac_app.tests.design_offscreen import AppKit, capture, rect_list, settle
from mac_app.tests.test_click_focus import mouse
from mac_app.tests.test_window_geometry import offscreen_control_window
import kvm_bridge_app as app
import highlight_style
import overview_page
import theme


DEFAULT_SIZE = (900, 640)
FIT_SIZES = (DEFAULT_SIZE, (1440, 900), (1840, 2000), (2560, 1440))
COMPACT_SIZES = ((840, 600), theme.MIN_WINDOW)


def press_sidebar(control, key):
    row = control.sidebar.rows[key][1]
    bounds = row.bounds()
    point = row.convertPoint_toView_((AppKit.NSMidX(bounds), AppKit.NSMidY(bounds)), None)
    content = control.window.contentView()
    assert content.hitTest_(content.superview().convertPoint_fromView_(point, None)) == row, key
    for kind, action in ((AppKit.NSEventTypeLeftMouseDown, row.mouseDown_),
                         (AppKit.NSEventTypeLeftMouseUp, row.mouseUp_)):
        event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
            kind, point, 0, 0, control.window.windowNumber(), None, 1, 1, 1)
        action(event)
    assert control.page == key, (key, control.page)


def exercise_node_switch(control, click, capture_state=lambda _label, _view: None):
    from node_window import NodeWindow
    from core.tests.test_node_integration import NodeIntegrationTests, HERE, PARENT, node, policy

    paired = NodeIntegrationTests()
    paired.pair()
    paired.documents[HERE]['peers'][0].update(name='Synthetic parent', label='Synthetic parent')
    session = paired.sessions[HERE]
    settings = policy()
    settings['values']['resistance_px'] = 297
    paired.sessions[PARENT].request_parent(HERE, settings, local_consent=True)
    paired.drain()
    assert node.runtime_role(paired.documents[HERE]) == 'full'
    raw = control.settings_store.current()
    restarted = []
    page = control.overview_page
    with patch.object(control.settings_store, 'current', side_effect=lambda: {**raw, **paired.documents[HERE]}), \
            patch.object(control.controller, 'node_session', session, create=True), \
            patch.object(control, '_restart_for_node_mode', lambda: restarted.append('node')):
        page.refresh()
        settle(control.window)
        assert page.node_switch.enabled and not page.node_switch.value
        assert not page.groups['profile'].isHidden() and page.profile_manage.view.isEnabled()
        click(page.node_switch.view)
        paired.drain()
        assert node.load_record(paired.documents[HERE])['status'] == 'active'
        assert paired.documents[HERE]['crossing']['resistance_px'] == 297
        assert page.node_switch.value and not page.controls['send'].enabled
        # The readiness link is a local control too, so Node mode greys it like the others.
        assert not page.attention_link.view.enabled
        assert not page.attention_link.view.accessibilityPerformPress()
        assert control.page == 'overview', control.page
        assert page.groups['profile'].isHidden()
        assert not any(button.view.isEnabled() for button in page.profile_buttons)
        assert not page.profile_more.view.isEnabled()
        assert not page.profile_manage.view.isEnabled()
        assert 'Settings follow' in page.node_status.text
        capture_state('Parent policy applied and local controls are read-only', control.window.contentView())
        managed = NodeWindow(session, restart=lambda: restarted.append('full'))
        try:
            assert managed.leave_button.state() == AppKit.NSControlStateValueOn
            assert managed.following.stringValue() == 'Settings follow Synthetic parent.'
            capture_state('Managed Overview before turning Node mode off', managed.window.contentView())
            click(managed.leave_button)
            click(managed.keep_button)
            assert node.runtime_role(paired.documents[HERE]) == 'full'
            assert not managed.leave_button.state()
            page.refresh()
            settle(control.window)
            assert not page.node_switch.value and page.controls['send'].enabled
            assert page.attention_link.view.enabled
            assert not page.groups['profile'].isHidden() and page.profile_manage.view.isEnabled()
            capture_state('Full Overview after local control is restored', control.window.contentView())
        finally:
            managed.window.close()
    assert restarted == ['node', 'full'], restarted


def overview_viewport(control, *, profile=True, attention=False):
    """Measure the first layout in the viewport without moving its scroll position."""
    assert control.page == 'overview'
    window = control.window
    assert not window.isVisible() and not window.isKeyWindow() and not window.isMainWindow()
    window.contentView().layoutSubtreeIfNeeded()
    page = control.overview_page
    scroll = control.pages['overview']
    document = scroll.documentView()
    clip = scroll.contentView()
    viewport = clip.convertRect_toView_(clip.bounds(), document)
    whole_body = window.frame().size.width >= 1840
    if whole_body:
        assert document.frame().size.height <= viewport.size.height + 1, (document.frame(), viewport)
    assert abs(viewport.origin.x) <= 1 and abs(viewport.origin.y) <= 1, viewport
    assert page.attention.isHidden() != attention

    compact = page.column_width < 650 or viewport.size.height < 490
    groups = tuple(group for group, _title, _rows in model.GROUPS
                   if group == 'computers'
                   or (group != 'mobile' or feature_flags.PHONE_FEATURES)
                   and (group != 'audio' or page._audio_available))
    keys = [key for group, _title, rows in model.GROUPS if group in groups for key, _caption, _kind in rows]
    if 'app' in groups and 'tray' in page.controls:
        keys.append('tray')
    actual = {key for key, row in page.rows.items() if not row.isHiddenOrHasHiddenAncestor()}
    assert actual == set(keys) | {'computers', 'profile'} | ({'readiness'} if attention else set()), actual
    views = {'panel': page.panel, 'pair': page.pair.view, 'chart': page.spark, 'node': page.node_switch.view}
    if profile:
        keys.insert(0, 'profile')
        views.update({'group/profile': page.groups['profile'], 'heading/profile': page.headings['profile'].view,
                      'scope/profile': page.profile_scope.view,
                      'manage/profile': page.profile_manage.view})
    for key in groups:
        group = page.groups[key]
        views[f'group/{key}'] = group
        views[f'heading/{key}'] = page.headings[key].view
    for key in keys:
        if key == 'profile':
            views['control/profile'] = (page.profile_more.view if page.profile_chips.isHidden()
                                        else page.profile_chips)
            continue
        widget = page.controls.get(key)
        if widget is not None:
            views[f'control/{key}'] = getattr(widget, 'popup', widget.view)
    for key in (*keys, 'computers'):
        views[f'row/{key}'] = page.rows[key]
        if key in page.links:
            views[f'arrow/{key}'] = page.links[key].view
    if attention:
        views['attention'] = page.attention
        views['row/readiness'] = page.rows['readiness']
    for key, (card, _label) in page.live_fields.items():
        if not card.isHiddenOrHasHiddenAncestor() and card.superview() is not None:
            views[f'field/{key}'] = card
    bounds = {}
    for key, view in views.items():
        assert not view.isHiddenOrHasHiddenAncestor(), key
        rect = view.convertRect_toView_(view.bounds(), document)
        assert rect.size.width > 0 and rect.size.height > 0, (key, rect)
        assert AppKit.NSContainsRect(AppKit.NSInsetRect(document.bounds(), -1, -1), rect), (key, rect, document.bounds())
        if whole_body or key in ('chart', 'node', 'attention') or key.endswith('/profile'):
            assert AppKit.NSContainsRect(AppKit.NSInsetRect(viewport, -1, -1), rect), (key, rect, viewport)
        bounds[key] = rect_list(rect)
    assert abs(bounds['panel'][2] - (viewport.size.width - 2 * app.tokens.GROUPED['column_inset'])) <= 1, bounds['panel']
    if (window.frame().size.width, window.frame().size.height) == (1840, 2000):
        assert bounds['panel'][2] / viewport.size.width >= .60, bounds['panel']
    quick = [bounds[f'group/{group}'] for group in groups if group != 'computers']
    columns = model.section_columns(bounds['panel'][2], compact=compact or viewport.size.height < 700
                                    or bounds['panel'][2] >= 1180)
    assert not quick or len({round(rect[0]) for rect in quick}) == min(len(quick), columns), quick
    # Each card can keep its own height and never cover the next card.
    for index, first in enumerate(quick):
        for second in quick[index + 1:]:
            assert not AppKit.NSIntersectsRect(AppKit.NSInsetRect((first[:2], first[2:]), 1, 1),
                                              AppKit.NSInsetRect((second[:2], second[2:]), 1, 1)), (first, second)
    expected_chart = overview_page.chart_height_for_width(page.column_width - 2 * app.tokens.CARD_PADDING)
    assert overview_page.CHART_MIN_HEIGHT <= page.spark.frame().size.height <= overview_page.CHART_MAX_HEIGHT, bounds['chart']
    assert abs(page.spark.frame().size.height - expected_chart) <= 1, (bounds['chart'], expected_chart)
    if window.frame().size.width >= 1440 and quick:
        quick_rows = [row.convertRect_toView_(row.bounds(), document) for row in page.quick.arrangedSubviews()]
        for upper, lower in zip(quick_rows, quick_rows[1:]):
            assert AppKit.NSMinY(lower) - AppKit.NSMaxY(upper) <= 16, quick_rows
    if profile:
        top = bounds['group/profile']
        assert top[1] + top[3] <= bounds['panel'][1]
    return dict(document=rect_list(document.frame()), viewport=rect_list(viewport), column=bounds['panel'],
                sections={key: bounds[f'group/{key}'] for key in groups},
                attention=bounds.get('attention'), visible_items=len(bounds))


class OverviewDefaultTests(unittest.TestCase):
    def setUp(self):
        # These layouts include the Mobile group.
        self.enterContext(phone_features())

    maxDiff = None

    def test_overview_switch_accepts_the_parent_offer_and_leaves_locally(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)

        def click(view):
            if isinstance(view, AppKit.NSControl):
                view.performClick_(None)
            else:
                self.assertTrue(view.accessibilityPerformPress())

        exercise_node_switch(control, click)

    def test_manage_selected_computer_waits_for_the_first_node_refresh(self):
        import overview_page
        with patch.object(overview_page.OverviewPage, 'refresh_node', lambda *_args: None):
            control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
            self.addCleanup(control.window.close)
            self.addCleanup(control.previews.stop)
            self.addCleanup(control.appearance_watch.stop)
            self.addCleanup(control.tile_hover.stop)
            page = control.overview_page
            settle(control.window)
            button = page.node_policy.view
            # A click that lands before the Node state loads must not reach a missing computer.
            button.performClick_(None)
            self.assertTrue(button.isHiddenOrHasHiddenAncestor())
            self.assertIsNone(page._node_peer)

    def test_long_node_status_stays_visible_at_minimum_width(self):
        from core.node_overview import SwitchState
        import overview_page

        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        page = control.overview_page
        message = f"Settings follow {'W' * 48}."
        state = SwitchState('Node mode', message, checked=True, enabled=True)
        with patch.object(overview_page.node_overview, 'snapshot', return_value=state):
            control.window.setFrame_display_(((100000, 100000), theme.MIN_WINDOW), False)
            control.windowDidResize_(None)
            page.refresh()
            settle(control.window)
        status = page.node_status_detail.view
        self.assertTrue(page.node_status.view.isHidden())
        self.assertFalse(status.isHiddenOrHasHiddenAncestor())
        self.assertEqual(status.stringValue(), message)
        self.assertTrue(AppKit.NSContainsRect(status.visibleRect(), status.bounds()))

    def test_default_overview_exposes_every_group_in_responsive_columns(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        # A ready Mac: the attention row is for problems only.
        for name in ('accessibility_granted', 'input_monitoring_granted'):
            self.enterContext(patch.object(app, name, return_value=True))
        self.enterContext(patch.object(control, 'granted_at_launch', True))
        self.enterContext(patch.object(type(control.controller), 'input_ready', new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(type(control.controller.crossing), 'armed', new_callable=PropertyMock, return_value=True))
        window = control.window
        size = window.frame().size
        self.assertEqual((size.width, size.height), DEFAULT_SIZE)
        self.assertEqual(control.page, 'overview')
        page = control.overview_page
        kinds = {key: kind for _group, _name, rows in model.GROUPS for key, _caption, kind in rows}
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            scroll = control.pages['overview']
            clip = scroll.contentView()
            clip.scrollToPoint_((0, 0))
            scroll.reflectScrolledClipView_(clip)
            for size in (*FIT_SIZES, *COMPACT_SIZES):
                with self.subTest(appearance=appearance, size=size):
                    current = window.frame().size
                    if (current.width, current.height) != size:
                        window.setFrame_display_(((100000, 100000), size), False)
                        control.windowDidResize_(None)
                    page.refresh()
                    settle(window)
                    self.assertEqual((window.frame().size.width, window.frame().size.height), size)
                    initial = overview_viewport(control)
                    press_sidebar(control, 'features')
                    settle(window)
                    press_sidebar(control, 'overview')
                    settle(window)
                    returned = overview_viewport(control)
                    page.refresh()
                    settle(window)
                    refreshed = overview_viewport(control)
                    if size in FIT_SIZES:
                        self.assertEqual(returned, initial)
                        self.assertEqual(refreshed, initial)
            with self.subTest(appearance=appearance, controls=True):
                window.setFrame_display_(((100000, 100000), DEFAULT_SIZE), False)
                control.windowDidResize_(None)
                settle(window)
                links_only = {key for key, kind in kinds.items() if kind == 'link'}
                self.assertEqual(set(page.controls), (set(kinds) - links_only) | {'tray'})
                self.assertTrue(links_only.issubset(page.links))
                self.assertTrue(page.profile_buttons)
                self.assertTrue(all(button.view.isEnabled() for button in page.profile_buttons))
                self.assertTrue(page.profile_manage.view.isEnabled())
                for key, kind in kinds.items():
                    link = page.links[key].view
                    self.assertFalse(link.isHiddenOrHasHiddenAncestor(), key)
                    link.scrollRectToVisible_(link.bounds())
                    settle(window)
                    self.assertTrue(AppKit.NSContainsRect(link.visibleRect(), link.bounds()), key)
                    self.assertEqual(str(page.links[key].chevron.view.stringValue()), '›')
                    self.assertGreaterEqual(link.frame().size.height, 28, key)
                    self.assertTrue(page.links[key].words.text, key)
                    if kind == 'switch':
                        self.assertIsInstance(page.controls[key], app.widgets.Switch, key)
                for group, heading in page.headings.items():
                    self.assertFalse(heading.view.isHiddenOrHasHiddenAncestor(), group)
                    self.assertEqual(heading.view.accessibilityRole(), "AXHeading", group)
                    self.assertNotIn('›', str(heading.view.stringValue()), group)
                control.pages['overview'].documentView().scrollPoint_((0, 0))

    def test_audio_refusal_is_reflected_in_the_overview_routing_row(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        for name in ('accessibility_granted', 'input_monitoring_granted'):
            self.enterContext(patch.object(app, name, return_value=True))
        self.enterContext(patch.object(control, 'granted_at_launch', True))
        self.assertTrue(control.sidebar.rows['overview'][1].accessibilityPerformPress())
        peer = control.settings_store.current()['peers'][0]
        service = AudioFixture()
        service.fixture_model.update(peer=peer['id'], legacy_refusal=('sound', 'output_unavailable', 'remote'))
        control.audio_page._service = service
        status = (f"Older audio route with {peer['name']} was refused. "
                  "The saved output is unavailable.")
        page = control.overview_page
        page.refresh()
        settle(control.window)
        self.assertEqual(page.reasons['audio'].text, status)
        self.assertFalse(page.reasons['audio'].view.isHidden())
        self.assertEqual(page.controls['audio'].view.accessibilityHelp(), status)

    def test_response_time_title_and_chart_share_the_card_content_edges(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        window = control.window
        for stop in (window.close, control.previews.stop, control.appearance_watch.stop, control.tile_hover.stop):
            self.addCleanup(stop)
        page = control.overview_page
        heading = page.headings['computers']
        link = page.connection_link
        node = page.node_link.words
        card = page.groups['computers']
        scenes = []

        def rect(view, container=card):
            return view.convertRect_toView_(view.bounds(), container)

        def text_rect(view, container=card):
            alignment = view.alignmentRectForFrame_(view.frame())
            return view.superview().convertRect_toView_(alignment, container)

        with patch.object(control, '_header_response_time', return_value=('', None, False)):
            for size in ((1227, 1333), theme.MIN_WINDOW):
                with self.subTest(size=size):
                    window.setFrame_display_(((100000, 100000), size), False)
                    control.windowDidResize_(None)
                    page.refresh()
                    settle(window)
                    self.assertEqual(tuple(window.frame().size), size)
                    self.assertTrue(app.widgets.is_card(card))
                    self.assertEqual(heading.size, node.size)
                    self.assertGreater(heading.weight, node.weight)
                    self.assertGreater(heading.weight, link.words.weight)
                    self.assertGreater(heading.size, link.words.size)
                    inset = app.tokens.CARD_PADDING
                    title = text_rect(heading.view)
                    chart = rect(page.spark)
                    self.assertTrue(AppKit.NSContainsRect(card.bounds(), title))
                    self.assertAlmostEqual(AppKit.NSMinX(title), inset, delta=1)
                    self.assertAlmostEqual(AppKit.NSMinX(chart), inset, delta=1)
                    self.assertAlmostEqual(AppKit.NSMaxX(chart), AppKit.NSMaxX(card.bounds()) - inset, delta=1)
                    if size[0] >= 1200:
                        self.assertGreater(chart.size.width, 840)
                    self.assertGreaterEqual(AppKit.NSMinY(title) - AppKit.NSMaxY(chart), 0)
                    ranges, pair, way_in = rect(page.range_action.view), rect(page.pair.view), rect(link.view)
                    # One header row: the range sits beside the title, inside the card, at its trailing edge.
                    self.assertTrue(AppKit.NSContainsRect(card.bounds(), ranges))
                    self.assertAlmostEqual(AppKit.NSMidY(ranges), AppKit.NSMidY(title), delta=2)
                    self.assertAlmostEqual(AppKit.NSMaxX(ranges), AppKit.NSMaxX(card.bounds()) - inset, delta=1)
                    self.assertLessEqual(ranges.size.height, 32)
                    # One footer row below the chart: Connection details leads, Pair trails.
                    self.assertGreater(AppKit.NSMinY(chart), AppKit.NSMaxY(way_in))
                    self.assertGreater(AppKit.NSMinY(title), AppKit.NSMaxY(way_in))
                    self.assertAlmostEqual(AppKit.NSMidY(way_in), AppKit.NSMidY(pair), delta=2)
                    self.assertAlmostEqual(AppKit.NSMinX(way_in), inset - highlight_style.COMPACT_LINK_INSETS[1],
                                           delta=1)
                    self.assertAlmostEqual(AppKit.NSMinX(text_rect(link.words.view)), inset, delta=1)
                    self.assertAlmostEqual(AppKit.NSMaxX(pair), AppKit.NSMaxX(card.bounds()) - inset - 4, delta=1)
                    self.assertLessEqual(pair.size.height, 32)
                    self.assertTrue(AppKit.NSContainsRect(card.bounds(), pair))
                    self.assertGreaterEqual(AppKit.NSMinY(way_in), 8)
                    self.assertEqual(heading.view.accessibilityRole(), "AXHeading")
                    self.assertEqual(heading.text, 'Response time')
                    self.assertEqual(link.view.accessibilityLabel(), 'Connection details ›')
                    self.assertEqual(link.view.accessibilityHelp(), 'Open this setting')
                    self.assertTrue(page.identity.text.endswith(' · Offline'))
                    self.assertIn(page.identity.text, page.identity.view.toolTip())
                    self.assertEqual(page.spark.accessibilityLabel(), 'Response history · Not measured')
                    texts = []
                    for label in (heading, link.words, link.chevron, page.identity):
                        view = label.view
                        bounds = text_rect(view)
                        self.assertTrue(AppKit.NSContainsRect(card.bounds(), bounds), label.text)
                        natural = view.attributedStringValue().size()
                        self.assertGreaterEqual(bounds.size.width + 1, natural.width, label.text)
                        self.assertGreaterEqual(bounds.size.height + 1, natural.height, label.text)
                        item = dict(id=label.text, rect=rect_list(bounds))
                        if label is not link.chevron:
                            item['group'] = 'leading'
                        texts.append(item)
                    scenes.append(dict(id=f'overview/offline/{size[0]}x{size[1]}', containers=[
                        dict(id='response-time', rect=rect_list(card.bounds()), minInset=inset, texts=texts)]))
            with patch.object(control.settings_filter, 'open_destination') as destination:
                self.assertTrue(link.view.accessibilityPerformPress())
                destination.assert_called_once_with('computers', 'connection', peer=page._connection_peer_id)
        if output := os.environ.get('COMPLAYOUT2_OUT'):
            (Path(output) / 'response-geometry.json').write_text(json.dumps(scenes))

    def test_every_overview_link_and_range_keeps_padding_in_its_interaction_states(self):
        import Quartz
        from core import node_overview

        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        window = control.window
        page = control.overview_page
        self.enterContext(patch.object(node_overview, 'snapshot',
                                      return_value=node_overview.SwitchState('Node mode', manage=True)))
        self.enterContext(patch.object(app, 'accessibility_granted', return_value=False))
        press_sidebar(control, 'overview')
        page.refresh()
        settle(window)
        self.addCleanup(window.makeFirstResponder_, None)

        def same_colour(first, second):
            if first is None or second is None:
                return first is second
            return Quartz.CGColorEqualToColor(first, second)

        def check_states(view, words, horizontal, vertical):
            fill = view.layer().backgroundColor
            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
            view.scrollRectToVisible_(view.bounds())
            settle(window)

            box = view.bounds()
            label = words.alignmentRectForFrame_(words.frame())
            ink = words.superview().convertRect_toView_(label, view)
            self.assertGreaterEqual(AppKit.NSMinX(ink), horizontal)
            self.assertGreaterEqual(AppKit.NSWidth(box) - AppKit.NSMaxX(ink), horizontal)
            self.assertGreaterEqual(AppKit.NSMinY(ink), vertical)
            self.assertGreaterEqual(AppKit.NSHeight(box) - AppKit.NSMaxY(ink), vertical)

            settled_fill = fill()
            view.mouseEntered_(None)
            hovered_fill = fill()
            view.mouseDown_(mouse(window, view, AppKit.NSEventTypeLeftMouseDown))
            pressed_fill = fill()
            self.assertFalse(same_colour(settled_fill, hovered_fill))
            self.assertFalse(same_colour(settled_fill, pressed_fill))
            self.assertFalse(same_colour(hovered_fill, pressed_fill))
            view.mouseExited_(None)
            self.assertTrue(same_colour(fill(), settled_fill))
            view.mouseDragged_(mouse(window, view, AppKit.NSEventTypeLeftMouseDragged))
            self.assertTrue(same_colour(fill(), pressed_fill))
            view.mouseExited_(None)

            window.keyboard_navigation = True
            self.assertTrue(window.makeFirstResponder_(view))
            self.assertFalse(view.ring.isHidden())
            self.assertEqual(view.ring.frame(), highlight_style.focus_frame(box, view.ring_inset))
            window.makeFirstResponder_(None)

        links = (*page.links.items(), ('node', page.node_link), ('attention', page.attention_link))
        for name, link in links:
            with self.subTest(control=name):
                inset = (highlight_style.COMPACT_LINK_INSETS[1] if link is page.connection_link
                         else highlight_style.HORIZONTAL)
                check_states(link.view, link.words.view, inset, highlight_style.VERTICAL)

        ranges = page.range_action
        original = ranges.value
        self.addCleanup(setattr, ranges, 'value', original)
        for value, view, words in ranges.cells:
            with self.subTest(history_range=value):
                ranges.value = None
                unselected = view.layer().backgroundColor()
                ranges.value = value
                self.assertFalse(Quartz.CGColorEqualToColor(unselected, view.layer().backgroundColor()))
                check_states(view, words.view,
                             highlight_style.SEGMENT_HORIZONTAL, highlight_style.VERTICAL)

        self.addCleanup(control.sidebar.select, control.sidebar.selected)
        for key, (_name, row, _icon, words, _bar, _dot) in control.sidebar.rows.items():
            with self.subTest(sidebar_page=key):
                control.sidebar.select(key)
                check_states(row, words.view, 2, highlight_style.VERTICAL)

    def test_latency_updates_and_metrics_follow_the_viewport(self):
        from dataclasses import replace
        import link_state

        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        for name in ('accessibility_granted', 'input_monitoring_granted'):
            self.enterContext(patch.object(app, name, return_value=True))
        self.enterContext(patch.object(control, 'granted_at_launch', True))
        self.enterContext(patch.object(type(control.controller), 'input_ready', new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(type(control.controller.crossing), 'armed', new_callable=PropertyMock, return_value=True))
        window = control.window
        press_sidebar(control, 'features')
        settle(window)
        press_sidebar(control, 'overview')
        page = control.overview_page
        chart = page.spark
        output = os.environ.get('BEAMER_OVERVIEW_EVIDENCE')
        scenes = []
        control._response_peer_id = control.settings_store.current()['peers'][0]['id']
        response = self.enterContext(patch.object(control, '_header_response_time'))
        state = replace(link_state.describe(control.controller), word='Connected')
        self.enterContext(patch.object(link_state, 'describe', return_value=state))

        def refresh(sample, connected=True):
            response.return_value = ('Synthetic computer 1', sample, connected)
            control._refresh_response_time(state)
            page.refresh()

        def resize(width, height):
            window.setFrame_display_(((100000, 100000), (width, height)), False)
            control.windowDidResize_(None)
            settle(window)

        for scheme in ('light', 'dark'):
            control._apply_appearance(scheme)
            resize(*theme.MIN_WINDOW)
            refresh(None)
            settle(window)
            self.assertEqual(page.timing.text, 'Not measured')
            self.assertEqual(chart.samples, [])
            self.assertFalse(chart.isHiddenOrHasHiddenAncestor())
            overview_viewport(control)
            empty = capture(chart)
            for sample in (9, 14, 11, 22, 16, 13):
                refresh(sample)
            settle(window)
            self.assertIs(page.spark, chart)
            self.assertNotEqual(capture(chart), empty)
            self.assertEqual(chart.samples, [9, 14, 11, 22, 16, 13])
            self.assertEqual(page.timing.text, '13 ms')
            for width, height in ((640, 540), (900, 640), (1280, 800),
                                  (1440, 900), (1840, 2000), (2560, 1440), (640, 540)):
                resize(width, height)
                self.assertEqual((window.frame().size.width, window.frame().size.height), (width, height))
                overview_viewport(control)
                self.assertTrue(AppKit.NSContainsRect(chart.visibleRect(), chart.bounds()))
                fields = tuple(key for key, field in page.latency_fields.items()
                               if not field.view.isHiddenOrHasHiddenAncestor())
                if (width, height) == (1840, 2000):
                    self.assertFalse(page.metric_strip.isHiddenOrHasHiddenAncestor())
                elif (width, height) == theme.MIN_WINDOW:
                    self.assertTrue(page.metric_strip.isHiddenOrHasHiddenAncestor())
                if page.metric_strip.isHidden():
                    self.assertFalse(page.readout_line.view.isHiddenOrHasHiddenAncestor())
                    self.assertIn('13 ms', page.readout_line.text)
                    self.assertIn('Now: 13 ms', page.readout_line.view.toolTip())
                    self.assertTrue(AppKit.NSContainsRect(page.readout_line.view.visibleRect(),
                                                        page.readout_line.view.bounds()))
                else:
                    self.assertIn('now', fields)
                    self.assertTrue(page.readout_line.view.isHiddenOrHasHiddenAncestor())
                    if width >= 1440:
                        self.assertTrue({'average', 'range', 'jitter'}.issubset(fields), fields)
                live = tuple(key for key, (card, _) in page.live_fields.items()
                             if card.superview() is not None and not card.isHiddenOrHasHiddenAncestor())
                facts_height = (page.fields.fittingSize().height + model.FACT_GAP
                                if live else 0)
                room = (page.body_height - page.body.frame().size.height + chart.frame().size.height
                        + facts_height - 2 * model.PAGE_PADDING - 5)
                minimum = max((app.widgets.attributed(control._shown(value), theme.TYPE['body'], 600).size().width
                               for key, _, value in page._field_data if key == 'input'), default=0)
                _, capacity, _ = model.dashboard_space(page.column_width, room,
                                                       minimum + 2 * (app.tokens.CARD_PADDING + 2) + 2,
                                                       len(page._field_data), True)
                self.assertEqual(live, tuple(key for key, _, _ in page._field_data[:capacity]))
                if (width, height) == (1840, 2000):
                    self.assertTrue({'input', 'address'}.issubset(live), live)
                for key in live:
                    card = page.live_fields[key][0]
                    self.assertTrue(AppKit.NSContainsRect(card.visibleRect(), card.bounds()), key)
                if 'address' in live:
                    self.assertEqual(page.live_fields['address'][1].text, page.endpoint.text)
                for key in fields:
                    view = page.latency_fields[key].view
                    self.assertTrue(AppKit.NSContainsRect(view.visibleRect(), view.bounds()), key)
                if output:
                    ident = f'overview/live/{scheme}/{width}x{height}'
                    if ident not in {scene['id'] for scene in scenes}:
                        scenes.append(self.rendered_geometry(page, ident))
                        (Path(output) / f'{scheme}-{width}x{height}.png').write_bytes(capture(window.contentView()))
            first = control._response_peer_id
            control._response_peer_id = '14' * 16
            refresh(31)
            self.assertEqual(chart.samples, [31])
            self.assertEqual(page.latency_fields['average'].text, '31.0 ms')
            self.assertEqual(page.latency_fields['range'].text, 'Not measured')
            refresh(None, connected=False)
            self.assertEqual(chart.samples, [])
            self.assertEqual(page.timing.text, 'Not measured')
            control._response_peer_id = first
        if scenes:
            manifest = dict(version=1, source=dict(sha=os.environ['MAP160_SOURCE_SHA'],
                            platform='macOS-AppKit', units='pt'),
                            expectedScenes=[scene['id'] for scene in scenes], scenes=scenes)
            (Path(output) / 'live-geometry.json').write_text(json.dumps(manifest, indent=2))

    def test_narrow_overview_keeps_all_cards_readings_and_audio_caption_with_its_row(self):
        from dataclasses import replace
        import link_state

        narrow_sizes = ((640, 540), (680, 800), (700, 800), (840, 600))
        expected_cards = ('profile', 'computers', 'crossing', 'features',
                          'design', 'mobile', 'transfers', 'audio', 'app')

        def assert_card_visible_and_unclipped(window, scroll, view, name):
            document = scroll.documentView()
            clip = scroll.contentView()
            self.assertFalse(view.isHiddenOrHasHiddenAncestor(), name)
            self.assertTrue(view.isDescendantOf_(document), name)
            bounds = view.bounds()
            self.assertGreater(bounds.size.width, 0, name)
            self.assertGreater(bounds.size.height, 0, name)
            in_doc = view.convertRect_toView_(bounds, document)
            self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(document.bounds(), -1, -1), in_doc),
                            (name, rect_list(in_doc), rect_list(document.bounds())))
            view.scrollRectToVisible_(bounds)
            settle(window)
            self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(view.visibleRect(), -1, -1), bounds),
                            (name, rect_list(view.visibleRect()), rect_list(bounds)))
            in_clip = view.convertRect_toView_(bounds, clip)
            self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(clip.bounds(), -1, -1), in_clip),
                            (name, rect_list(in_clip), rect_list(clip.bounds())))

        # 1. Unpaired dark mode with default audio routing enabled:
        # every card stacks cleanly and the audio prompt stays inside the Audio card.
        unpaired = offscreen_control_window(paired=False, cleanup=self.addCleanup)
        for stop in (unpaired.window.close, unpaired.previews.stop,
                     unpaired.appearance_watch.stop, unpaired.tile_hover.stop):
            self.addCleanup(stop)
        unpaired.audio_page._service = AudioFixture()
        unpaired._apply_appearance('dark')
        unpaired._select_page('overview')
        page = unpaired.overview_page
        window = unpaired.window
        scroll = unpaired.pages['overview']
        with (patch.object(type(unpaired.audio_page._service), 'available', new_callable=PropertyMock, return_value=True),
              patch.object(unpaired.audio_page._service, 'snapshot', return_value={'outputs': []})):
            for size in narrow_sizes:
                with self.subTest(mode='unpaired', size=size):
                    window.setFrame_display_(((100000, 100000), size), False)
                    unpaired.windowDidResize_(None)
                    page.refresh()
                    settle(window)
                    self.assertEqual((window.frame().size.width, window.frame().size.height), size)
                    self.assertFalse(page.identity_row.isHiddenOrHasHiddenAncestor())
                    assert_card_visible_and_unclipped(window, scroll, page.identity.view, 'identity')
                    quick_xs = set()
                    for key in expected_cards:
                        card = page.groups[key]
                        assert_card_visible_and_unclipped(window, scroll, card, key)
                        if key not in ('profile', 'computers'):
                            quick_xs.add(round(card.convertRect_toView_(card.bounds(), page.quick).origin.x))
                    self.assertEqual(len(quick_xs), 1, 'Narrow quick cards must stack into one column')
                    reason = page.reasons['audio'].view
                    self.assertEqual(page.reasons['audio'].text, 'Pair a computer to hear its sound')
                    self.assertTrue(page.feedback.isHidden(), 'Routine audio prompt must not float between cards')
                    self.assertTrue(reason.isDescendantOf_(page.groups['audio']))
                    self.assertFalse(page.rows['audio'].isHiddenOrHasHiddenAncestor())
                    assert_card_visible_and_unclipped(window, scroll, reason, 'audio-caption')

            # 2. The audio caption must never be visible without its row or card.
            with patch.object(feature_flags, 'AUDIO_FOLLOW_ENABLED', False):
                page.refresh()
                settle(window)
                self.assertTrue(page.groups['audio'].isHiddenOrHasHiddenAncestor())
                self.assertTrue(page.reasons['audio'].view.isHiddenOrHasHiddenAncestor())
                self.assertTrue(page.feedback.isHidden())
            page.refresh()
            settle(window)
            self.assertFalse(page.groups['audio'].isHiddenOrHasHiddenAncestor())
            page.rows['audio'].setHidden_(True)
            try:
                with patch.object(type(unpaired.audio_page._service), 'available', new_callable=PropertyMock, return_value=False):
                    page._set_save_fault('The setting could not be saved. Try again.')
                    page.refresh()
                    settle(window)
                    self.assertTrue(page.reasons['audio'].view.isHiddenOrHasHiddenAncestor())
                    self.assertTrue(page.feedback.isHidden())
            finally:
                page.rows['audio'].setHidden_(False)
                page._set_save_fault()

        # 3. Paired with measured latency at narrow widths: readings row and all cards are visible and unclipped.
        paired = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        for stop in (paired.window.close, paired.previews.stop,
                     paired.appearance_watch.stop, paired.tile_hover.stop):
            self.addCleanup(stop)
        for name in ('accessibility_granted', 'input_monitoring_granted'):
            self.enterContext(patch.object(app, name, return_value=True))
        self.enterContext(patch.object(paired, 'granted_at_launch', True))
        self.enterContext(patch.object(type(paired.controller), 'input_ready', new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(type(paired.controller.crossing), 'armed', new_callable=PropertyMock, return_value=True))
        paired._apply_appearance('dark')
        paired._select_page('overview')
        page = paired.overview_page
        window = paired.window
        scroll = paired.pages['overview']
        paired._response_peer_id = paired.settings_store.current()['peers'][0]['id']
        state = replace(link_state.describe(paired.controller), word='Connected')
        with (patch.object(link_state, 'describe', return_value=state),
              patch.object(paired, '_header_response_time') as response):
            for sample in (9, 14, 11, 22, 16, 13):
                response.return_value = ('Synthetic computer 1', sample, True)
                paired._refresh_response_time(state)
            for size in narrow_sizes:
                with self.subTest(mode='measured', size=size):
                    scroll.contentView().scrollToPoint_((0, 0))
                    scroll.reflectScrolledClipView_(scroll.contentView())
                    window.setFrame_display_(((100000, 100000), size), False)
                    paired.windowDidResize_(None)
                    page.refresh()
                    settle(window)
                    readings = page.readout_line.view if page.metric_strip.isHidden() else page.metric_strip
                    self.assertFalse(readings.isHiddenOrHasHiddenAncestor())
                    if readings is page.readout_line.view:
                        self.assertIn('13 ms', page.readout_line.text)
                    card = page.groups['computers']
                    readings_in_card = readings.convertRect_toView_(readings.bounds(), card)
                    self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(card.bounds(), -1, -1), readings_in_card),
                                    (size, rect_list(readings_in_card), rect_list(card.bounds())))
                    assert_card_visible_and_unclipped(window, scroll, readings, 'readings')
                    for key in expected_cards:
                        assert_card_visible_and_unclipped(window, scroll, page.groups[key], key)

    @staticmethod
    def rendered_geometry(page, ident):
        from ui_geometry_beamer_mac import rectangle, text_records

        containers = []
        for key, group in page.groups.items():
            if group.isHiddenOrHasHiddenAncestor():
                continue
            if key == 'computers':
                containers.append(dict(id='overview-response-time', rect=rectangle(group, group),
                                       minInset=app.tokens.CARD_PADDING, texts=text_records(group, group, AppKit)))
                continue
            heading = page.headings[key].view
            containers.append(dict(id=f'overview-heading:{key}', rect=rectangle(heading, heading),
                                   minInset=0, texts=text_records(heading, heading, AppKit)))
        for key, row in page.options.items():
            if key == 'computers' or row.view.isHiddenOrHasHiddenAncestor():
                continue
            containers.append(dict(id=f'overview-card:{key}', rect=rectangle(row.view, row.view),
                                   minInset=row.side, texts=text_records(row.view, row.view, AppKit)))
        for key, (card, _label) in page.live_fields.items():
            if card.superview() is not None and not card.isHiddenOrHasHiddenAncestor():
                containers.append(dict(id=f'overview-field:{key}', rect=rectangle(card, card),
                                       minInset=12, texts=text_records(card, card, AppKit)))
        containers.append(dict(id='overview-node', rect=rectangle(page.node_card, page.node_card),
                               minInset=8, texts=text_records(page.node_card, page.node_card, AppKit)))
        return dict(id=ident, containers=containers)
