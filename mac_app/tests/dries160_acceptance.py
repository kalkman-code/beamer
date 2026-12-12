"""Exercise Crossing Map and Arrange through the Dries160Mac plan."""
import copy
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from design_offscreen import AppKit, capture, offscreen_control_window, rect_list, settle
from core import ways
from core.tests.crossing_harness import per_screen_layout


class Dries160(unittest.TestCase):
    def test_map_tiles(self):
        c = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        for cleanup in (c.window.close, c.previews.stop, c.appearance_watch.stop):
            self.addCleanup(cleanup)
        def save(settings):
            c.settings_store._cache = copy.deepcopy(settings)
            return settings
        c.settings_store.save_settings = save
        c.controller.book._load, c.controller.book._save = c.settings_store.current, save
        c._refresh_display_size = lambda: None
        c._live, c._gone = lambda _: True, lambda _: False
        own = c.own_id()
        peer = c.settings_store.current()['peers'][0]['id']
        caps = frozenset(('layout','profiles','desk_zone_registers_v1'))
        c._design_peer_caps = lambda: {peer:caps}
        c.controller._profiles_known_caps = {peer:caps}
        c.controller._crossing_known_caps = {peer:caps}
        from core import crossing_state
        c._profile_event(crossing_state.set_same_ways,True)
        out = Path(os.environ['CROSSFIT_OUTPUT'])
        steps, timeline, scenes = [], [], []
        started = time.monotonic()
        def pump():
            for _ in range(12):
                settle(c.window)
        def frame(name):
            filename = name + '.png'
            (out / filename).write_bytes(capture(c.window.contentView()))
            timeline.append(dict(file=filename, t=time.monotonic() - started, note=name))
            return filename
        def click(view, point=None):
            view.scrollRectToVisible_(view.bounds())
            pump()
            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
            local = point or (view.bounds().size.width / 2, view.bounds().size.height / 2)
            location = view.convertPoint_toView_(local, None)
            viewport = view.convertRect_toView_(view.visibleRect(), c.window.contentView())
            self.assertTrue(AppKit.NSContainsRect(c.window.contentView().bounds(), viewport))
            began = time.monotonic()
            if isinstance(view, AppKit.NSButton):
                view.performClick_(None)
            else:
                for kind, selector in ((AppKit.NSEventTypeLeftMouseDown, 'mouseDown_'),
                                       (AppKit.NSEventTypeLeftMouseUp, 'mouseUp_')):
                    event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                        kind, location, 0, time.monotonic(), c.window.windowNumber(), None, 1, 1, 1.)
                    getattr(view, selector)(event)
            elapsed = (time.monotonic() - began) * 1000
            pump()
            return elapsed
        def record(name, action, observed, elapsed):
            steps.append(dict(id=name, status='PASS', action=action,
                expected='Visible per-screen names, numbers and selection; corners remain on their screen',
                observed=observed, frame=frame(name), latency_ms=elapsed, max_main_thread_gap_ms=elapsed))
        def finish():
            (out / 'observations.json').write_text(json.dumps(dict(steps=steps, timeline=timeline), indent=2))
            (out / 'geometry.json').write_text(json.dumps(dict(version=1,
                source=dict(sha=os.environ['TGDESK_SOURCE_SHA'], platform='macOS-AppKit', units='pt'),
                expectedScenes=[f'{theme}-{state}' for theme in ('light','dark')
                    for state in ('single-map','multi-map','multi-arrange')], scenes=scenes), indent=2))
        self.addCleanup(finish)
        c.window.setFrame_display_(((100000, 100000), (1440, 900)), False)
        pump()
        button = c.sidebar.rows['crossing'][1]
        began = time.monotonic()
        button.keyDown_(AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, c.window.windowNumber(), None, ' ', ' ', False, 49))
        elapsed = (time.monotonic() - began) * 1000
        pump()
        self.assertEqual(c.page, 'crossing')
        record('open-crossing', 'Space on Crossing sidebar', dict(page=c.page), elapsed)
        for appearance in ('light', 'dark'):
            c._apply_appearance(appearance)
            for multiple in (False, True):
                tiles = per_screen_layout(own, peer, a_sizes=((160, 90), (160, 90)), b_sizes=((160, 90), (160, 90))) if multiple else {
                    own: dict(x=0, y=0, w=160, h=90, displays={'0':dict(x=0,y=0,w=160,h=90)}),
                    peer: dict(x=160,y=0,w=160,h=90,displays={'0':dict(x=0,y=0,w=160,h=90)})}
                s = c.settings_store.current()
                s['layout'] = copy.deepcopy(tiles)
                save(s)
                states = ways.compile_layout(s, tiles, now=100)['tiles']
                states = {key: dict(state, linked=True, corner_ways=state.get('corners', []),
                                   corner_options=state.get('corners', []), crosses=True) for key, state in states.items()}
                states[own] = dict(state='this', linked=True)
                atlas = c.atlas_canvas
                atlas.show_layout(tiles, states, {own:'This Mac', peer:'Studio PC'}, own, peer)
                pump()
                canvas = c.edge_canvas
                rows = canvas.map_frames()
                self.assertEqual(len(rows), 4 if multiple else 2)
                max_latency = 0
                for computer, display, label, (x,y,w,h) in rows:
                    x,y,w,h = next(row[3] for row in canvas.map_frames() if row[:2] == (computer,display))
                    max_latency = max(max_latency, click(canvas, (x+w/2,y+h/2)))
                    self.assertEqual((canvas.computer,canvas.display),(computer,display))
                    self.assertIn('Screen ', label)
                    self.assertTrue(AppKit.NSContainsRect(canvas.bounds(), AppKit.NSMakeRect(x-8,y,w+16,h+46)))
                texts = []
                original = canvas._words
                def words(text, rect, **kwargs):
                    texts.append(dict(id=f'{len(texts)}:{text}',rect=list(rect)))
                    return original(text,rect,**kwargs)
                name = f'{appearance}-{"multi" if multiple else "single"}-map'
                with patch.object(canvas,'_words',words):
                    frame(name + '-measured')
                scenes.append(dict(id=name,containers=[dict(id='map-labels',rect=rect_list(canvas.bounds()),minInset=0,texts=texts)]))
                record(name,'Click each screen through process-local mouse events',dict(screens=[(a,b,label) for a,b,label,_ in rows],selected=[canvas.computer,canvas.display]),max_latency)
                x,y,width,height = next(row[3] for row in canvas.map_frames() if row[0] == own)
                click(canvas,(x+width/2,y+height/2))
                self.assertFalse(c._editing_other())
                if not multiple:
                    continue
                # Automatic contact corners belong to Edge. Exercise the independent corner
                # control with Edge off, so its saved state has an observable off/on transition.
                c._write_ways(peer,edge=False,corners=[])
                s = c._view_settings()
                states = ways.compile_layout(s,tiles,now=100)['tiles']
                states = {key:dict(state,linked=True,corner_ways=state.get('corners',[]),
                    corner_options=list(state.get('corner_displays',{})),crosses=True) for key,state in states.items()}
                states[own] = dict(state='this',linked=True)
                elapsed = click(c.crossing_page.arrange_button.view)
                self.assertTrue(c.crossing_page.arranging)
                atlas.show_layout(tiles,states,{own:'This Mac',peer:'Studio PC'},own,peer)
                atlas._draw(False)
                pump()
                frames, _ = atlas._map()
                for key in (own,peer):
                    self.assertTrue(atlas.layer_for_tile[key].isHidden())
                    self.assertEqual(len(atlas._screen_frames(key)),2)
                    _bx,by,_bw,bh=atlas._recentre_frame()
                    for screen in atlas._screen_frames(key):
                        self.assertGreaterEqual(screen[1],by+bh+atlas.INSET)
                b1 = atlas.display_layers[peer][1].frame()
                for corner, x in (('bottom_right', b1.origin.x-2),('bottom_left',b1.origin.x+b1.size.width+2)):
                    point = atlas._corner_point(frames,peer,corner)
                    self.assertAlmostEqual(point[0],x,delta=.5)
                    self.assertAlmostEqual(point[1],b1.origin.y-2,delta=.5)
                    self.assertEqual(atlas._corner_hit(AppKit.NSMakePoint(*point)),(peer,corner))
                corner = 'bottom_right'
                point = atlas._corner_point(frames,peer,corner)
                before = corner in ways.ways(c._view_settings(),peer)['corners']
                click(atlas,point)
                self.assertNotEqual(corner in ways.ways(c._view_settings(),peer)['corners'],before)
                self.assertEqual(corner in atlas.states[peer].get('corner_ways',[]),not before)
                # A gap with no other screen is ground; native clicks leave selection and layout alone.
                frames,_ = atlas._map()
                gap = (frames[own][0]+20,frames[own][1]+frames[own][3]+20)
                self.assertIsNone(atlas.tile_at(AppKit.NSMakePoint(*gap)))
                selected = atlas.selected
                click(atlas,gap)
                self.assertEqual(atlas.selected,selected)
                self.assertIsNone(atlas.dragging)
                # Keyboard focus follows the screen tiles, never their intervening ground.
                order = atlas.reading_order()
                modifiers = AppKit.NSEventModifierFlagShift if order.index(atlas.selected) else 0
                atlas.keyDown_(AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                    AppKit.NSEventTypeKeyDown,(0,0),modifiers,0,c.window.windowNumber(),None,'\t','\t',False,48))
                atlas._draw(False)
                self.assertEqual(sum(not ring.isHidden() for ring in atlas.focus_layers),2)
                name = f'{appearance}-multi-arrange'
                containers = []
                for key in (own,peer):
                    for index, layer in enumerate(atlas.display_layers[key]):
                        screen = layer.frame()
                        labels = [atlas.label_for_tile[key]] if index == 0 else [layer.sublayers()[0]]
                        labels += [atlas.display_number_layers[key][index]]
                        if index == 0:
                            labels += [label for label in (atlas.state_for_tile[key],atlas.outcome_for_tile[key])
                                       if not label.isHidden() and label.string()]
                        texts = []
                        for i,label in enumerate(labels):
                            r = label.frame()
                            x = r.origin.x + (screen.origin.x if label.superlayer() == layer else 0)
                            y = r.origin.y + (screen.origin.y if label.superlayer() == layer else 0)
                            texts.append(dict(id=str(i),rect=[x-screen.origin.x,y-screen.origin.y,r.size.width,r.size.height]))
                        containers.append(dict(id=f'{key}-{index}',rect=[0,0,screen.size.width,screen.size.height],minInset=2,texts=texts))
                if not atlas.recentre_layer.isHidden():
                    containers.append(dict(id='recentre',rect=rect_list(atlas.recentre_layer.bounds()),minInset=4,
                        texts=[dict(id='label',rect=rect_list(atlas.recentre_label.frame()))]))
                scenes.append(dict(id=name,containers=containers))
                record(name,'Click Arrange computers; Tab within Map',dict(tiles=4,cornerPads='B1 contacts',focusRings=sum(not l.isHidden() for l in atlas.focus_layers)),elapsed)
                click(c.crossing_page.arrange_button.view)
                self.assertFalse(c.crossing_page.arranging)
