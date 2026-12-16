"""Render the shared Qt Crossing layout across the tested window sizes."""
import json
import os
import time
import unittest
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel
from test_winzone import WinzoneTests, setUpModule  # noqa: F401 - both layouts include painted zones


class Crossfit(unittest.TestCase):
    setUpClass = classmethod(WinzoneTests.setUpClass.__func__)
    setUp = WinzoneTests.setUp
    close_window = WinzoneTests.close_window
    settle = WinzoneTests.settle

    # The Crossing tap plan (mac_app/tap-plans/crossfit.py) names the render folder; the build's
    # per-module loop does not, so it reports a skip rather than a KeyError.
    @unittest.skipUnless(os.environ.get('CROSSFIT_OUTPUT'), 'CROSSFIT tap plan output folder not set')
    def test_window_sizes(self):
        out = Path(os.environ['CROSSFIT_OUTPUT'])
        rows = []
        steps, timeline, scenes = [], [], []
        started = time.monotonic()
        timing = dict(last=started, gap=0)
        def tick():
            now = time.monotonic()
            timing['gap'] = max(timing['gap'], (now - timing['last']) * 1000)
            timing['last'] = now
        timer = QTimer()
        timer.setInterval(10)
        timer.timeout.connect(tick)
        timer.start()
        self.addCleanup(timer.stop)
        def save_report():
            (out / 'observations.json').write_text(json.dumps(dict(steps=steps, timeline=timeline), indent=2))
            (out / 'geometry.json').write_text(json.dumps(dict(version=1,
                source=dict(sha=os.environ.get('TGDESK_SOURCE_SHA', 'working'), platform='Qt-offscreen-macOS', units='px'),
                expectedScenes=[s['id'] for s in scenes], scenes=scenes), indent=2))
        self.addCleanup(save_report)
        QTest.mouseClick(self.window.sidebar._buttons['overview'], Qt.MouseButton.LeftButton)
        self.window.resize(1440, 900)
        self.settle()
        def frame(ident):
            tick()
            filename = f'{ident}.png'
            self.window.grab().save(str(out / filename))
            timeline.append(dict(file=filename, t=time.monotonic() - started, note=ident))
            timing['last'] = time.monotonic()
            return filename
        frame('before-open')
        began = time.monotonic()
        timing.update(last=began, gap=0)
        QTest.mouseClick(self.window.sidebar._buttons['crossing'], Qt.MouseButton.LeftButton)
        elapsed = (time.monotonic() - began) * 1000
        self.settle()
        QTest.qWait(30)
        self.assertEqual(self.window._page, 'crossing')
        steps.append(dict(id='open-crossing', status='PASS', action='Click Crossing sidebar row',
            expected='Crossing becomes the visible page', observed=dict(page=self.window._page),
            frame=frame('open-crossing'), latency_ms=elapsed, max_main_thread_gap_ms=timing['gap']))
        canvas = self.window.crossing_zone_editor.canvas
        peer = next(row for row in canvas.map_frames() if row[0] != self.own)
        frame('before-peer')
        began = time.monotonic()
        timing.update(last=began, gap=0)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=peer[3].center().toPoint())
        elapsed = (time.monotonic() - began) * 1000
        self.settle()
        QTest.qWait(30)
        self.assertTrue(self.window._profile_remote())
        steps.append(dict(id='select-peer', status='PASS', action='Click peer screen in the map',
            expected='Selected peer heading and shared desk options appear', observed=dict(peer=canvas.computer, heading=self.window.crossing_page.sections['ways'][1].text()),
            frame=frame('select-peer'), latency_ms=elapsed, max_main_thread_gap_ms=timing['gap']))
        for appearance, width, height in ((a, w, h) for a in ('light', 'dark') for w, h in
                                          ((1100, 700), (1440, 900), (1830, 1640), (640, 700))):
            began = time.monotonic()
            timing.update(last=began, gap=0)
            self.window._apply_appearance(appearance)
            self.window.resize(width, height)
            self.settle()
            QTest.qWait(30)
            page = self.window.crossing_page
            scroll = page.scroll
            scroll.verticalScrollBar().setValue(0)
            ways = page.sections['ways'][0]
            r = QRect(ways.mapTo(scroll.viewport(), QPoint()), ways.size())
            visible = scroll.viewport().rect().contains(r)
            row = dict(size=[width, height], appearance=appearance, column=page.width(),
                       ways=[r.x(), r.y(), r.width(), r.height()], viewport=[scroll.viewport().width(), scroll.viewport().height()], visible=visible)
            rows.append(row)
            print(row, flush=True)
            ident = f'{appearance}-{width}'
            filename = frame(ident)
            mapping = page.sections['map'][0]
            if not os.environ.get('CROSSFIT_BASELINE'):
                self.assertEqual(ways.x(), mapping.x())
                self.assertEqual(ways.width(), mapping.width())
                self.assertGreater(ways.y(), mapping.geometry().bottom())
            containers = []
            column = scroll.column_fit.column
            header_texts = []
            for i, label in enumerate([*self.window.crossing_title_row.findChildren(QLabel), self.window.page_subtitles['crossing']]):
                if label.text().strip() and label.isVisibleTo(self.window):
                    rect = label.contentsRect()
                    point = label.mapTo(column, rect.topLeft())
                    header_texts.append(dict(id=f'heading-{i}', rect=[point.x(), point.y(), rect.width(), rect.height()], group='page-reading'))
            containers.append(dict(id='page-heading', rect=[0, 0, column.width(), column.height()], minInset=0, texts=header_texts))
            from grouped_settings import OptionRow
            for key, (panel, _, _, _) in page.sections.items():
                if not panel.isVisibleTo(page):
                    continue
                owners = [('section', panel, 0)] + [(f'row-{i}', widget, 16) for i, widget in enumerate(panel.findChildren(OptionRow))
                    if widget.property('grouped') == 'card' and widget.isVisibleTo(page)]
                for suffix, owner, inset in owners:
                    texts = []
                    for i, label in enumerate(owner.findChildren(QLabel)):
                        if not label.text().strip() or not label.isVisibleTo(page):
                            continue
                        r2 = label.contentsRect()
                        p = label.mapTo(owner, r2.topLeft())
                        texts.append(dict(id=f'{i}:{label.text()}', rect=[p.x(), p.y(), r2.width(), r2.height()]))
                    if texts:
                        containers.append(dict(id=f'{key}-{suffix}', rect=[0, 0, owner.width(), owner.height()], minInset=inset, texts=texts))
            scenes.append(dict(id=ident, containers=containers))
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
            timing['last'] = time.monotonic()
            heading = page.sections['ways'][1]
            scroll.ensureWidgetVisible(heading)
            self.settle()
            heading_rect = QRect(heading.mapTo(scroll.viewport(), QPoint()), heading.size())
            self.assertTrue(scroll.viewport().rect().contains(heading_rect), heading_rect)
            row['scroll_reaches_edges'] = True
            frame(ident + '-scrolled')
            steps.append(dict(id=ident, status='PASS', action='Open Crossing by sidebar clicks and select peer by map click; resize window',
                expected='The page scroller reaches the peer edges section at every width', observed=row,
                frame=filename, latency_ms=0, max_main_thread_gap_ms=timing['gap']))
        (out / 'sizes.json').write_text(json.dumps(rows, indent=2))

    def test_edges_move_up_when_the_map_is_hidden(self):
        page = self.window.crossing_page
        page.show_advanced_edges(True)
        self.window.resize(1440, 900)
        self.settle()
        preceding = [page.sections[key][0] for key in ('advanced-mode', 'advanced-zones', 'vm-display', 'display-size')
                     if key in page.sections]
        ways = page.sections['ways'][0]
        self.assertGreater(ways.y(), preceding[0].y())
        page.advanced_back_button.hide()
        for panel in preceding:
            panel.hide()
        self.settle()
        self.assertEqual(ways.y(), page.advanced_edges.layout().contentsMargins().top())
        self.assertEqual(ways.width(), page.advanced_edges.width())
        page.advanced_back_button.show()
        for panel in preceding:
            panel.show()
