"""Exercise the Crossing Map through the offscreen Dries160Qt plan."""
import copy
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QRectF, Qt
from PySide6.QtTest import QTest
from test_winzone import WinzoneTests
from core import ways, return_edge
from core.tests.crossing_harness import per_screen_layout


class Dries160(unittest.TestCase):
    setUpClass = classmethod(WinzoneTests.setUpClass.__func__)
    setUp = WinzoneTests.setUp
    close_window = WinzoneTests.close_window
    settle = WinzoneTests.settle

    def test_map_tiles(self):
        import app_config
        import diagram
        w = self.window
        out = Path(os.environ['CROSSFIT_OUTPUT'])
        steps, timeline, scenes = [], [], []
        started = time.monotonic()
        def frame(name):
            filename=name+'.png'
            w.grab().save(str(out/filename))
            timeline.append(dict(file=filename,t=time.monotonic()-started,note=name))
            return filename
        def click(widget, point=None):
            self.assertTrue(widget.isVisibleTo(w))
            began=time.monotonic()
            QTest.mouseClick(widget,Qt.MouseButton.LeftButton,pos=point or widget.rect().center())
            elapsed=(time.monotonic()-began)*1000
            self.settle()
            return elapsed
        def record(name,action,observed,elapsed):
            steps.append(dict(id=name,status='PASS',action=action,
                expected='Per-screen names, numbers and selection; corners remain on their screen',
                observed=observed,frame=frame(name),latency_ms=elapsed,max_main_thread_gap_ms=elapsed))
        def finish():
            (out/'observations.json').write_text(json.dumps(dict(steps=steps,timeline=timeline),indent=2))
            (out/'geometry.json').write_text(json.dumps(dict(version=1,
                source=dict(sha=os.environ['TGDESK_SOURCE_SHA'],platform='Qt-offscreen-macOS',units='px'),
                expectedScenes=[f'{theme}-{state}' for theme in ('light','dark')
                    for state in ('single-map','multi-map','multi-arrange')],scenes=scenes),indent=2))
        self.addCleanup(finish)
        w.resize(1440,900)
        click(w.sidebar._buttons['overview'])
        elapsed=click(w.sidebar._buttons['crossing'])
        self.assertEqual(w._page,'crossing')
        record('open-crossing','Click Crossing sidebar',dict(page=w._page),elapsed)
        for appearance in ('light','dark'):
            w._apply_appearance(appearance)
            for multiple in (False,True):
                tiles=per_screen_layout(self.own,self.peer,a_sizes=((160,90),(160,90)),b_sizes=((160,90),(160,90))) if multiple else {
                    self.own:dict(x=0,y=0,w=160,h=90,displays={'0':dict(x=0,y=0,w=160,h=90)}),
                    self.peer:dict(x=160,y=0,w=160,h=90,displays={'0':dict(x=0,y=0,w=160,h=90)})}
                s=app_config.load_settings(self.path)
                s['layout']=copy.deepcopy(tiles)
                app_config.write_settings(self.path,s)
                w._window_settings_cache=copy.deepcopy(s)
                from dataclasses import replace
                w._config=replace(w._config,layout=copy.deepcopy(tiles))
                w._own_display_map={key:return_edge.Rect(v['x'],v['y'],v['w'],v['h']) for key,v in tiles[self.own]['displays'].items()}
                w._reflect_ways()
                states=ways.compile_layout(s,tiles,now=100)['tiles']
                states={key:dict(state,linked=True,crosses=True) for key,state in states.items()}
                states[self.own]=dict(state='this',linked=True)
                atlas=w.atlas_canvas
                atlas.set_tiles(tiles,{self.own:'This PC',self.peer:'Studio Mac'},states,self.peer,own_id=self.own)
                canvas=w.crossing_zone_editor.canvas
                canvas.atlas=copy.deepcopy(tiles)
                canvas.labels={self.own:'This PC',self.peer:'Studio Mac'}
                canvas._fit_map()
                self.settle()
                rows=canvas.map_frames()
                self.assertEqual(len(rows),4 if multiple else 2)
                latency=0
                for computer,display,label,rect in rows:
                    rect=next(row[3] for row in canvas.map_frames() if row[:2]==(computer,display))
                    latency=max(latency,click(canvas,rect.center().toPoint()))
                    self.assertEqual((canvas.computer,canvas.display),(computer,display))
                    self.assertIn('Screen ',label)
                    rect=next(row[3] for row in canvas.map_frames() if row[:2]==(computer,display))
                    self.assertTrue(QRectF(canvas.rect()).contains(rect.adjusted(-8,0,8,46)),
                        (computer,display,canvas.size(),rect))
                name=f'{appearance}-{"multi" if multiple else "single"}-map'
                texts = []
                for captions in canvas._map_captions.values():
                    for layout, origin, _height in captions:
                        for index in range(layout.lineCount()):
                            rect = layout.lineAt(index).naturalTextRect().translated(origin)
                            texts.append(dict(id=f'{len(texts)}:{layout.text()}',
                                              rect=[rect.x(), rect.y(), rect.width(), rect.height()]))
                self.assertGreaterEqual(len(texts), 3 * len(rows))
                frame(name+'-measured')
                scenes.append(dict(id=name,containers=[dict(id='map-labels',rect=[0,0,canvas.width(),canvas.height()],minInset=0,texts=texts)]))
                record(name,'Click each screen through Qt QTest events',dict(screens=[(a,b,label) for a,b,label,_ in rows],selected=[canvas.computer,canvas.display]),latency)
                rect=next(row[3] for row in canvas.map_frames() if row[0]==self.own)
                click(canvas,rect.center().toPoint())
                self.assertFalse(w._profile_remote())
                if not multiple:
                    continue
                # Edge owns automatic contact corners; use Edge off for the separate saved toggle.
                self.assertTrue(w._write_ways(peer=self.peer,edge=False,corners=[]))
                s=w._crossing_view_settings()
                states=ways.compile_layout(s,tiles,now=100)['tiles']
                states={key:dict(state,linked=True,corner_options=list(state.get('corner_displays',{})),crosses=True)
                        for key,state in states.items()}
                states[self.own]=dict(state='this',linked=True)
                elapsed=click(w.crossing_page.arrange_button)
                self.assertTrue(w.crossing_page.arranging)
                atlas.set_tiles(tiles,{self.own:'This PC',self.peer:'Studio Mac'},states,self.peer,own_id=self.own)
                self.settle()
                b1=atlas.display_rect(self.peer,'1')
                for corner,vertex in (('bottom_right',b1.topLeft()),('bottom_left',b1.topRight())):
                    point=atlas._corner_point(self.peer,corner)
                    self.assertAlmostEqual(point.x(),vertex.x(),delta=.5)
                    self.assertAlmostEqual(point.y(),vertex.y(),delta=.5)
                    self.assertEqual(atlas._corner_at(point),(self.peer,corner))
                self.assertFalse(atlas._tile_contains(self.own,atlas.display_rect(self.peer,'0').center()))
                corner='bottom_right'
                point=atlas._corner_point(self.peer,corner)
                before=corner in ways.ways(w._crossing_view_settings(),self.peer)['corners']
                click(atlas,point.toPoint())
                self.assertNotEqual(corner in ways.ways(w._crossing_view_settings(),self.peer)['corners'],before)
                self.assertEqual(corner in atlas.states[self.peer].get('corners',[]),not before)
                own_rect=atlas.tile_rect(self.own)
                from PySide6.QtCore import QPointF
                gap=QPointF(own_rect.left()+20,own_rect.bottom()+20)
                self.assertFalse(any(atlas._tile_contains(key,gap) for key in atlas.tiles))
                selected=atlas.selected
                click(atlas,gap.toPoint())
                self.assertEqual(atlas.selected,selected)
                self.assertIsNone(atlas._drag)
                # Qt's offscreen plugin has no OS window. Set only its process-local active
                # widget so hasFocus() can paint the same rings as an active user window.
                self.assertEqual(self.app.platformName(),'offscreen')
                self.assertTrue(w.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
                self.app.setActiveWindow(w)
                atlas.setFocus(Qt.FocusReason.TabFocusReason)
                QTest.keyClick(atlas,Qt.Key.Key_Tab if atlas.selected==self.own else Qt.Key.Key_Backtab)
                self.settle()
                self.assertTrue(atlas._keyboard_focus)
                self.assertTrue(atlas.hasFocus())
                name=f'{appearance}-multi-arrange'
                texts=[]
                outlines=[]
                class AtlasPainter(diagram.QPainter):
                    def drawRoundedRect(self,rect,*args):
                        outlines.append(QRectF(rect))
                        return super().drawRoundedRect(rect,*args)
                    def drawText(self,rect,*args):
                        if isinstance(rect,QRectF) and str(args[-1]).strip():
                            texts.append(dict(id=f'{len(texts)}:{args[-1]}',rect=[rect.x(),rect.y(),rect.width(),rect.height()]))
                        return super().drawText(rect,*args)
                with patch.object(diagram,'QPainter',AtlasPainter):
                    frame(name+'-measured')
                for rect in atlas._screen_rects(atlas.selected):
                    self.assertIn(rect.adjusted(-3,-3,3,3),outlines)
                containers=[dict(id='arrange-labels',rect=[0,0,atlas.width(),atlas.height()],minInset=0,texts=texts)]
                for key in atlas.tiles:
                    for index,screen in enumerate(atlas._screen_rects(key)):
                        labels=[dict(id=t['id'],rect=[t['rect'][0]-screen.x(),t['rect'][1]-screen.y(),*t['rect'][2:]])
                            for t in texts if screen.contains(QRectF(*t['rect']))]
                        self.assertGreaterEqual(len(labels),2)
                        containers.append(dict(id=f'{key}-{index}',rect=[0,0,screen.width(),screen.height()],minInset=2,texts=labels))
                scenes.append(dict(id=name,containers=containers))
                record(name,'Click Arrange computers; Tab within Map',dict(tiles=4,cornerPads='B1 contacts'),elapsed)
                click(w.crossing_page.arrange_button)
                self.assertFalse(w.crossing_page.arranging)
