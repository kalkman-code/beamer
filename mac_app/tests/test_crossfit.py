"""Render Crossing geometry across the tested window sizes."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import copy
import time

from design_offscreen import AppKit, offscreen_control_window, settle as native_settle, capture, rect_list


def settle(window):
    for _ in range(12):
        native_settle(window)


class Crossfit(unittest.TestCase):
    @patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True)
    def test_window_sizes(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        for stop in (control.window.close, control.previews.stop, control.appearance_watch.stop):
            self.addCleanup(stop)
        def save(settings):
            control.settings_store._cache = copy.deepcopy(settings)
            return settings
        control.settings_store.save_settings = save
        control.controller.book._load = control.settings_store.current
        control.controller.book._save = save
        peer_id = control.settings_store.current()['peers'][0]['id']
        caps = frozenset(('layout', 'profiles', 'desk_zone_registers_v1'))
        control._live = lambda _peer: True
        control._gone = lambda _peer: False
        control._design_peer_caps = lambda: {peer_id: caps}
        control.controller._profiles_known_caps = {peer_id: caps}
        control.controller._crossing_known_caps = {peer_id: caps}
        from core import crossing_state
        control._profile_event(crossing_state.set_same_ways, True)
        self.assertTrue(__import__('core.profiles', fromlist=['same_ways_on']).same_ways_on(control.settings_store.current()))
        out_env = os.environ.get('CROSSFIT_OUTPUT')
        if out_env:
            out = Path(out_env)
        else:
            import tempfile
            td = tempfile.TemporaryDirectory()
            self.addCleanup(td.cleanup)
            out = Path(td.name)
        rows, steps, timeline, scenes = [], [], [], []
        started = time.monotonic()
        timing = dict(last=started, gap=0)
        def tick(_timer):
            now = time.monotonic()
            timing['gap'] = max(timing['gap'], (now - timing['last']) * 1000)
            timing['last'] = now
        from Foundation import NSTimer
        timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(.01, True, tick)
        self.addCleanup(timer.invalidate)
        def frame(ident):
            tick(None)
            filename = f'{ident}.png'
            (out / filename).write_bytes(capture(control.window.contentView()))
            timeline.append(dict(file=filename, t=time.monotonic() - started, note=ident))
            timing['last'] = time.monotonic()
            return filename
        control.window.setFrame_display_(((100000, 100000), (1440, 900)), False)
        settle(control.window)
        frame('before-open')
        began = time.monotonic()
        timing.update(last=began, gap=0)
        button = control.sidebar.rows['crossing'][1]
        button.keyDown_(AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, control.window.windowNumber(), None, ' ', ' ', False, 49))
        elapsed = (time.monotonic() - began) * 1000
        settle(control.window)
        self.assertEqual(control.page, 'crossing')
        control.crossing_page.show_advanced_edges(True)
        settle(control.window)
        steps.append(dict(id='open-crossing', status='PASS', action='Space key on Crossing sidebar row',
            expected='Crossing becomes the visible page', observed=dict(page=control.page),
            frame=frame('open-crossing'), latency_ms=elapsed, max_main_thread_gap_ms=timing['gap']))
        peer = next(row for row in control.edge_canvas.map_frames() if row[0] != control.own_id())
        x, y, w, h = peer[3]
        point = control.edge_canvas.convertPoint_toView_((x + w / 2, y + h / 2), None)
        frame('before-peer')
        began = time.monotonic()
        timing.update(last=began, gap=0)
        for kind, selector in ((AppKit.NSEventTypeLeftMouseDown, 'mouseDown_'), (AppKit.NSEventTypeLeftMouseUp, 'mouseUp_')):
            event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                kind, point, 0, 0, control.window.windowNumber(), None, 1, 1, 1.0)
            getattr(control.edge_canvas, selector)(event)
        elapsed = (time.monotonic() - began) * 1000
        settle(control.window)
        self.assertEqual(control.edge_canvas.computer, peer[0])
        self.assertTrue(control._editing_other())
        self.assertFalse(control.remote_changes_note.view.isHiddenOrHasHiddenAncestor())
        self.assertNotIn('older Beamer', control.profile_status.text)
        steps.append(dict(id='select-peer', status='PASS', action='Mouse down/up on the peer screen in the map',
            expected='Selected peer heading and shared desk options appear', observed=dict(peer=control.edge_canvas.computer, heading=control.ledger_heading.text),
            frame=frame('select-peer'), latency_ms=elapsed, max_main_thread_gap_ms=timing['gap']))
        def save_report():
            (out / 'observations.json').write_text(json.dumps(dict(steps=steps, timeline=timeline), indent=2))
            (out / 'geometry.json').write_text(json.dumps(dict(version=1,
                source=dict(sha=os.environ.get('TGDESK_SOURCE_SHA', 'working'), platform='macOS-AppKit', units='pt'),
                expectedScenes=[s['id'] for s in scenes], scenes=scenes), indent=2))
        self.addCleanup(save_report)
        def walk(view):
            if view.isHiddenOrHasHiddenAncestor():
                return
            yield view
            for child in view.subviews():
                yield from walk(child)
        def measure(ident):
            containers = []
            stage = control.crossing_stage_host
            heading_texts = []
            page_reading = (control.page_titles['crossing'].view,
                            stage.arrangedSubviews()[0].arrangedSubviews()[-1])
            for index, view in enumerate(walk(stage)):
                if isinstance(view, AppKit.NSTextField) and str(view.stringValue()).strip():
                    r = view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), stage)
                    text = dict(id=f'heading-{index}', rect=rect_list(r))
                    if view in page_reading:
                        text['group'] = 'page-reading'
                    heading_texts.append(text)
            containers.append(dict(id='page-heading', rect=rect_list(stage.bounds()), minInset=0, texts=heading_texts))
            for key, panel in control.crossing_page.sections.items():
                if panel.view.isHiddenOrHasHiddenAncestor():
                    continue
                for suffix, owner, inset in (('heading', panel.view, 0), ('card', panel.panel, 16)):
                    texts = []
                    for index, view in enumerate(walk(owner)):
                        if isinstance(view, AppKit.NSTextField) and not view.isEditable() and str(view.stringValue()).strip():
                            r = view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), owner)
                            texts.append(dict(id=f'{index}:{view.stringValue()}', rect=rect_list(r)))
                    if texts:
                        containers.append(dict(id=f'{key}-{suffix}', rect=rect_list(owner.bounds()), minInset=inset, texts=texts))
            canvas = control.edge_canvas
            drawn = []
            for index, (_computer, _display, _label, (x, y, w, h)) in enumerate(canvas.map_frames()):
                drawn.extend([dict(id=f'{index}-name', rect=[x - 8, y + h + 10, w + 16, 18]),
                    dict(id=f'{index}-number', rect=[x + 12, y + h / 2 - 9, w - 24, 18]),
                    dict(id=f'{index}-status', rect=[x - 8, y + h + 30, w + 16, 16])])
            containers.append(dict(id='drawn-map-labels', rect=rect_list(canvas.bounds()), minInset=0, texts=drawn))
            scenes.append(dict(id=ident, containers=containers))
        for appearance, width, height in ((a, w, h) for a in ('light', 'dark') for w, h in
                                          ((1100, 700), (1440, 900), (1830, 1640), (640, 700))):
            began = time.monotonic()
            timing.update(last=began, gap=0)
            control._apply_appearance(appearance)
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(control.window)
            control._reflow_nested_pairs()
            settle(control.window)
            page = control.crossing_page
            scroll = control.pages['crossing']
            clip = scroll.contentView()
            clip.scrollToPoint_((0, 0))
            ways = page.sections['ways'].view
            r = ways.convertRect_toView_(ways.bounds(), clip)
            visible = AppKit.NSContainsRect(clip.bounds(), r)
            row = dict(size=[width, height], appearance=appearance, column=rect_list(control.page_bodies['crossing'].frame()),
                       ways=rect_list(r), viewport=rect_list(clip.bounds()), visible=visible)
            rows.append(row)
            print(row, flush=True)
            ident = f'{appearance}-{width}'
            filename = f'{ident}.png'
            frame(ident)
            settle(control.window)
            after_raster = ways.convertRect_toView_(ways.bounds(), clip)
            row['ways_after_raster'] = rect_list(after_raster)
            canvas = control.edge_canvas
            row['canvas'] = dict(bounds=rect_list(canvas.bounds()), frame=rect_list(canvas.frame()),
                visible=rect_list(canvas.visibleRect()), height=canvas.map_height.constant(),
                screens=[list(item[3]) for item in canvas.map_frames()],
                toolbar=rect_list(control.crossing_toolbar.frame()))
            print(dict(scene=ident, canvas=row['canvas']), flush=True)
            if not os.environ.get('CROSSFIT_BASELINE'):
                self.assertAlmostEqual(canvas.bounds().size.height, canvas.map_height.constant(), delta=1, msg=row)
                for _computer, _display, _label, (x, y, w, h) in canvas.map_frames():
                    self.assertTrue(AppKit.NSContainsRect(canvas.bounds(), AppKit.NSMakeRect(x - 8, y, w + 16, h + 46)), row)
                for before, after in zip(rect_list(r), rect_list(after_raster)):
                    self.assertAlmostEqual(before, after, delta=1, msg=row)
            if not os.environ.get('CROSSFIT_BASELINE') and width >= 1440:
                self.assertTrue(control._editing_other())
                self.assertIn('Synthetic computer 1', control.ledger_heading.text)
            self.assertFalse(scroll.hasHorizontalScroller())
            measure(ident)
            if not visible:
                timing['last'] = time.monotonic()
                if ways.bounds().size.height <= clip.bounds().size.height:
                    targets = [ways]
                else:
                    # The section can be taller than the viewport; scroll to its individual rows.
                    panel = page.sections['ways']
                    targets = [panel.heading_row, *(item.view for item in panel.rows
                                                     if not item.view.isHidden())]
                    self.assertGreater(len(targets), 1)
                reachable = []
                for target in targets:
                    target.scrollRectToVisible_(target.bounds())
                    settle(control.window)
                    rect = target.convertRect_toView_(target.bounds(), clip)
                    reached = AppKit.NSContainsRect(clip.bounds(), rect)
                    if not os.environ.get('CROSSFIT_BASELINE'):
                        self.assertTrue(reached, (rect_list(rect), rect_list(clip.bounds())))
                    reachable.append(reached)
                row['scroll_reaches_edges'] = all(reachable)
                frame(ident + '-scrolled')
            steps.append(dict(id=ident, status='PASS', action='Open Crossing by keyboard and select peer by map event; resize window',
                expected='Complete peer edges visible at wide sizes; narrow document scrolls', observed=row,
                frame=filename, latency_ms=0, max_main_thread_gap_ms=timing['gap']))
        (out / 'sizes.json').write_text(json.dumps(rows, indent=2))
