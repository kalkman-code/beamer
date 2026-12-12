"""Render and measure the complete Mac Overview at responsive sizes and states."""

from dataclasses import replace
from itertools import combinations, product
import json
import os
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

import kvm_bridge_app as app
import link_state
import overview_page
from core import feature_flags, i18n, overview
from mac_app.tests.design_offscreen import AppKit, capture, settle
from mac_app.tests.render_output import output_dir, source_sha
from mac_app.tests.test_click_focus import mouse
from mac_app.tests.test_window_geometry import offscreen_control_window
from window_zoom import ZoomContentView


SIZES = ((640, 540), (840, 600), (900, 636), (900, 640), (900, 644), (1440, 900), (2560, 1440))
FOLD_SIZES = ((900, 640), (1440, 900), (2560, 1440))
FOLD = json.loads((Path(__file__).parent / 'fixtures' / 'overview_fold.json').read_text())
SAMPLES = (9, 14, 11, 22, 16, 13)
AUDIO_STATUS = 'Audio forwarding is unavailable: the Opus audio codec is missing.'
AUDIO_SUMMARY = ('Audio summary: the selected output device is unavailable while connected '
                 'computers continue to reconnect and restore routing.')


def rect_list(rect):
    return [rect.origin.x, rect.origin.y, rect.size.width, rect.size.height]


def frame_in(view, root):
    return view.convertRect_toView_(view.bounds(), root)


def label_in(view, root):
    return view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), root)


def vertical_gap(upper, lower, root):
    if root.isFlipped():
        return AppKit.NSMinY(lower) - AppKit.NSMaxY(upper)
    return AppKit.NSMinY(upper) - AppKit.NSMaxY(lower)


def overview_elements(page):
    views = {}
    audio_status = page.reasons['audio'].view

    def visit(view, scope):
        if view.isHiddenOrHasHiddenAncestor():
            return
        identifier = str(view.identifier() or '')
        if view is audio_status:
            key = 'overview-audio-status'
        elif identifier.startswith('overview-'):
            key = scope = identifier
        elif isinstance(view, AppKit.NSTextField) and view.stringValue():
            key = f'{scope}/label:{view.stringValue()}'
        elif isinstance(view, (AppKit.NSControl, overview_page.widgets._LayoutPressable)):
            key = f'{scope}/{type(view).__name__}'
        else:
            key = None
        if key is not None:
            views.setdefault(key, []).append(view)
        for child in view.subviews():
            visit(child, scope)

    visit(page.body, 'overview')
    address = page.live_fields.get('address')
    if (address and address[1].view.isDescendantOf_(page.body)
            and not address[1].view.isHiddenOrHasHiddenAncestor()):
        views['overview-address-readout'] = [address[1].view]
    elif not page.endpoint.view.isHiddenOrHasHiddenAncestor():
        views['overview-address-readout'] = [page.endpoint.view]
    readout = page.readout_line.view
    if not readout.isHiddenOrHasHiddenAncestor():
        for key, caption in (('now', 'Now'), ('average', 'Average'), ('range', 'Range'), ('jitter', 'Jitter')):
            if caption + ' ' in page.readout_line.text:
                views.setdefault('overview-latency-' + key, [readout])
    return views


def chart_draw_calls(chart):
    """Observe the chart's native draw inputs without swizzling selectors or drawing outside a context."""
    text_rects, strokes, curves = [], [], []
    attributed = overview_page.widgets.attributed
    stroke_ink = None

    def measure_text(*args, **kwargs):
        value = attributed(*args, **kwargs)

        def draw(point):
            x, y = point
            size = value.size()
            text_rects.append((str(value.string()), AppKit.NSMakeRect(x, y, size.width, size.height)))

        return SimpleNamespace(size=value.size, drawAtPoint_=draw)

    def stroke_line(start, end):
        strokes.append((stroke_ink, tuple(start), tuple(end)))

    def colour(ink):
        def set_stroke():
            nonlocal stroke_ink
            stroke_ink = ink

        return SimpleNamespace(setStroke=set_stroke, setFill=lambda: None)

    def make_curve():
        points = []

        def line_to(point):
            points.append(tuple(point))

        def stroke():
            curves.append(tuple(points))

        return SimpleNamespace(setLineWidth_=lambda _width: None,
                               moveToPoint_=line_to, lineToPoint_=line_to, stroke=stroke,
                               closePath=lambda: None, fill=lambda: None)

    class DrawingKit:
        NSBezierPath = Mock(strokeLineFromPoint_toPoint_=stroke_line, bezierPath=make_curve)

        def __getattr__(self, name):
            return getattr(AppKit, name)

    theme = SimpleNamespace(TYPE=overview_page.theme.TYPE, colour=colour)
    with (patch.object(overview_page, 'AppKit', DrawingKit()),
          patch.object(overview_page.widgets, 'attributed', side_effect=measure_text),
          patch.object(overview_page, 'theme', theme)):
        chart.drawRect_(chart.bounds())
    return text_rects, strokes, curves


def chart_trace_pixel_count(chart, root, points, strokes):
    png = capture(root)
    image = AppKit.NSBitmapImageRep.imageRepWithData_(
        AppKit.NSData.dataWithBytes_length_(png, len(png)))
    rgb_space = AppKit.NSColorSpace.deviceRGBColorSpace()
    panel = overview_page.theme.colour('panel').colorUsingColorSpace_(rgb_space)
    background = (panel.redComponent(), panel.greenComponent(), panel.blueComponent())
    signal = overview_page.theme.colour('signal').colorUsingColorSpace_(rgb_space)
    ink = (signal.redComponent(), signal.greenComponent(), signal.blueComponent())
    x_scale = image.pixelsWide() / root.bounds().size.width
    y_scale = image.pixelsHigh() / root.bounds().size.height
    safe_points = [point for point in points if all(
        not ((ink == 'rule' and
              (x1 == x2 and abs(point[0] - x1) <= 4 or y1 == y2 and abs(point[1] - y1) <= 4)) or
             (ink == 'ink_3' and y1 == y2 and abs(point[1] - y1) <= 4))
        for ink, (x1, y1), (x2, y2) in strokes)]
    found = 0
    for point in safe_points:
        root_point = chart.convertPoint_toView_(AppKit.NSMakePoint(*point), root)
        px, py = round(root_point.x * x_scale), round(root_point.y * y_scale)
        hit = False
        image_y = py if root.isFlipped() else image.pixelsHigh() - 1 - py
        for offset_y in range(-3, 4):
            for offset_x in range(-3, 4):
                x, y = px + offset_x, image_y + offset_y
                if not (0 <= x < image.pixelsWide() and 0 <= y < image.pixelsHigh()):
                    continue
                colour = image.colorAtX_y_(x, y).colorUsingColorSpace_(rgb_space)
                actual = (colour.redComponent(), colour.greenComponent(), colour.blueComponent())
                distance_to_fill = sum((a - b) ** 2 for a, b in zip(actual, background))
                distance_to_trace = sum((a - b) ** 2 for a, b in zip(actual, ink))
                if distance_to_fill > .18 ** 2 and distance_to_trace < distance_to_fill:
                    hit = True
                    break
            if hit:
                break
        found += hit
    return found, len(safe_points)


def geometry_scene(page, ident):
    containers = []

    def texts(root, leading=()):
        records, pending, seen = [], [root], set()
        while pending:
            view = pending.pop()
            if view in seen:
                continue
            seen.add(view)
            if view.isHiddenOrHasHiddenAncestor():
                continue
            if isinstance(view, AppKit.NSTextField) and not view.isEditable():
                value = str(view.stringValue())
                if value:
                    bounds = label_in(view, root)
                    record = dict(id=f'{view.identifier() or "text"}-{len(records)}', rect=rect_list(bounds))
                    if view in leading:
                        record['group'] = 'leading'
                    records.append(record)
            pending.extend(view.subviews())
            if hasattr(view, 'arrangedSubviews'):
                pending.extend(view.arrangedSubviews())
        return records

    containers.append(dict(id='overview-page', rect=rect_list(page.body.bounds()), minInset=0, texts=texts(page.body)))
    for key, group in page.groups.items():
        if key in page.sections or group.isHiddenOrHasHiddenAncestor():
            continue
        leading = (page.identity.view, page.headings['computers'].view) if key == 'computers' else ()
        containers.append(dict(id=f'overview-group:{key}', rect=rect_list(group.bounds()),
                               minInset=app.tokens.CARD_PADDING if key == 'computers' else 0,
                               texts=texts(group, leading)))
    drawn_text, _strokes, _curves = chart_draw_calls(page.spark)
    containers.append(dict(id='overview-chart', rect=rect_list(page.spark.bounds()), minInset=0,
                           texts=[dict(id=label, rect=rect_list(rect)) for label, rect in drawn_text]))
    for key, section in page.sections.items():
        if section.view.isHiddenOrHasHiddenAncestor():
            continue
        containers.append(dict(id=f'overview-panel:{key}', rect=rect_list(section.panel.bounds()),
                               minInset=8, texts=texts(section.panel)))
    for key, row in page.options.items():
        if key != 'computers' and not row.view.isHiddenOrHasHiddenAncestor():
            containers.append(dict(id=f'overview-row:{key}', rect=rect_list(row.view.bounds()),
                                   minInset=row.side, texts=texts(row.view)))
    for key, inset, view in (('node', 8, page.node_card), ('attention', 8, page.attention),
                            ('feedback', 0, page.feedback),
                            ('save-fault', 12, getattr(page, 'save_fault', None))):
        if view is not None and not view.isHiddenOrHasHiddenAncestor():
            containers.append(dict(id=f'overview-{key}', rect=rect_list(view.bounds()),
                                   minInset=inset, texts=texts(view)))
    return dict(id=ident, containers=containers)


class OverviewLayoutRenderTests(unittest.TestCase):
    def test_response_history_draws_one_spike_caption_that_fits_after_updates(self):
        previous_language, previous_dark = i18n.language(), overview_page.theme.is_dark()
        self.addCleanup(i18n.install, previous_language)
        self.addCleanup(overview_page.theme.set_dark, previous_dark)
        template = '{value} ms'
        for language, dark, zoom in product(i18n.LANGUAGES, (False, True), (1.0, 3.0)):
            with self.subTest(language=language, dark=dark, zoom=zoom):
                self.assertEqual(i18n.install(language), language)
                overview_page.theme.set_dark(dark)
                chart = overview_page._LatencyHistory.alloc().initWithFrame_(((0, 0), (320, 110)))
                chart.events = []
                host = ZoomContentView.alloc().initWithFrame_(((0, 0), (320 * zoom, 110 * zoom)))
                host.set_zoom(zoom)
                host.canvas_view().addSubview_(chart)
                known = {i18n.tr(template).format(value=value) for value in (388, 9999, 1234)}
                # The last two samples are close together at the right edge of the plot.
                for spikes, expected in (((388, 9999), 9999), ((388, 1234), 1234), ((), None)):
                    chart.samples = [2] * 40 + list(spikes)
                    chart.ages = list(range(len(chart.samples) - 1, -1, -1))
                    chart.setNeedsDisplay_(True)
                    text_rects, _, _ = chart_draw_calls(chart)
                    captions = [(text, rect) for text, rect in text_rects if text in known]
                    if expected is None:
                        self.assertEqual(captions, [])
                        continue
                    self.assertEqual([text for text, _ in captions], [i18n.tr(template).format(value=expected)])
                    text, rect = captions[0]
                    self.assertTrue(AppKit.NSContainsRect(chart.bounds(), rect), (text, rect))
                    self.assertTrue(AppKit.NSContainsRect(host.bounds(), chart.convertRect_toView_(rect, host)))
                    for other, other_rect in text_rects:
                        if other != text:
                            self.assertFalse(AppKit.NSIntersectsRect(rect, other_rect), (text, other))

    def assert_fully_visible(self, view, viewport):
        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(view.isDescendantOf_(viewport))
        bounds = view.bounds()
        self.assertGreater(bounds.size.width, 0)
        self.assertGreater(bounds.size.height, 0)
        self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(view.visibleRect(), -.5, -.5), bounds),
                        (view.identifier(), rect_list(view.visibleRect()), rect_list(bounds)))
        self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(viewport.bounds(), -.5, -.5),
                                             frame_in(view, viewport)),
                        (view.identifier(), rect_list(frame_in(view, viewport)), rect_list(viewport.bounds())))

    def assert_single_line(self, label):
        text = label.attributedStringValue()
        drawing = label.cell().drawingRectForBounds_(label.bounds())
        self.assertLessEqual(text.size().width, drawing.size.width + 1,
                             f'{label.stringValue()} must fit on one line')

    def check_response_heading(self, page):
        card = page.groups['computers']
        title = page.headings['computers'].view
        title_rect = label_in(title, card)
        chart_rect = frame_in(page.spark, card)
        self.assertEqual(page.headings['computers'].text, 'Response time')
        self.assertTrue(title.isDescendantOf_(card))
        self.assertAlmostEqual(AppKit.NSMinX(title_rect), app.tokens.CARD_PADDING, delta=2)
        self.assertAlmostEqual(AppKit.NSMinX(title_rect), AppKit.NSMinX(chart_rect), delta=2)
        self.assertTrue(AppKit.NSContainsRect(card.bounds(), title_rect))
        preceding = title_rect
        for block in (page.range_action.view, page.identity_row, page.metric_strip, page.readout_line.view, page.spark):
            if block.isHiddenOrHasHiddenAncestor():
                continue
            rect = frame_in(block, card)
            if vertical_gap(preceding, rect, card) < 0 and block is page.range_action.view:
                continue
            gap = vertical_gap(preceding, rect, card)
            self.assertGreaterEqual(gap, 0)
            self.assertLessEqual(gap, 36, 'Response time must sit above its chart')
            preceding = rect
        if not page.metric_strip.isHiddenOrHasHiddenAncestor():
            # The readings are centred in their columns, not left aligned.
            for key, cell in page.readout_cells.items():
                if cell.isHiddenOrHasHiddenAncestor():
                    continue
                column = frame_in(cell, card)
                for view in cell.arrangedSubviews():
                    rect = label_in(view, card)
                    # A label stretched across the column draws its text from the left edge.
                    self.assertLessEqual(rect.size.width, view.attributedStringValue().size().width + 8,
                                         f'{key} reading must hug its text')
                    self.assertAlmostEqual(AppKit.NSMidX(rect), AppKit.NSMidX(column), delta=2,
                                           msg=f'{key} reading must be centred in its column')

    def check_quick_sections(self, page, clip, width):
        for key, section in page.sections.items():
            if section.view.isHiddenOrHasHiddenAncestor():
                continue
            with self.subTest(check='section heading', section=key):
                heading = label_in(section.title.view, section.view)
                panel = frame_in(section.panel, section.view)
                self.assertIsNone(getattr(section, 'inline_heading', None))
                self.assertAlmostEqual(AppKit.NSMinX(heading), AppKit.NSMinX(panel), delta=1)
                self.assertGreaterEqual(vertical_gap(heading, panel, section.view), -1)
            if width == 900 and AppKit.NSIntersectsRect(label_in(section.title.view, clip), clip.bounds()):
                with self.subTest(check='heading has its card in the viewport', section=key):
                    self.assertTrue(AppKit.NSIntersectsRect(frame_in(section.panel, clip), clip.bounds()),
                                    f'{key} heading is stranded above its card in the viewport')
                with self.subTest(check='first control row fits under the heading', section=key):
                    first = frame_in(section.rows[0].view, clip)
                    self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(clip.bounds(), -.5, -.5), first),
                                    (key, rect_list(first), rect_list(clip.bounds())))
        for key in ('appearance', 'input'):
            link = page.links[key]
            if not link.view.isHiddenOrHasHiddenAncestor():
                with self.subTest(check='one line', label=key):
                    self.assert_single_line(link.words.view)
        summary = page.live_fields.get('audio_summary')
        if summary and not summary[0].isHiddenOrHasHiddenAncestor():
            with self.subTest(check='audio summary'):
                label = summary[1].view
                self.assertEqual(label.stringValue(), AUDIO_SUMMARY)
                self.assertTrue(label.cell().wraps())
                self.assertEqual(label.lineBreakMode(), AppKit.NSLineBreakByWordWrapping)

    def check_sections_above_fold(self, page, clip, scene):
        self.assertAlmostEqual(clip.bounds().origin.y, 0, delta=.5)
        # Keep the measured reference inventory even when a control is now hidden or detached.
        expected = FOLD['common'] + [
            element for variant in FOLD['variants'] if scene in variant['scenes']
            for element in variant['elements']
        ]
        views = overview_elements(page)
        for name, value in (('overview-node-caption', 'Node: hand every control to Synthetic computer 1'),
                            ('overview-profile-scope', 'Profile and Node set every page: Crossing to Computers.'),
                            ('overview-node-status', 'Unavailable'),
                            ('overview-identity', 'Synthetic computer 1 · Connected'),
                            ('overview-address-readout', '192.0.2.20:24820'),
                            ('overview-latency-now', '13 ms'), ('overview-latency-average', '14.2 ms'),
                            ('overview-latency-range', '9–22 ms'), ('overview-latency-jitter', '5.6 ms')):
            if name in expected and name in views:
                with self.subTest(check='fold text', element=name):
                    self.assertIn(value, views[name][0].stringValue())
        for name in expected:
            with self.subTest(check='visible above the fold', element=name):
                self.assertIn(name, views, f'{name} is missing or hidden')
                self.assertEqual(len(views[name]), 1)
                view = views[name][0]
                self.assertTrue(view.isDescendantOf_(clip))
                # Native controls can reserve frame outsets beyond the content Auto Layout aligns.
                content = label_in(view, clip)
                visible = view.convertRect_toView_(view.visibleRect(), clip)
                self.assertFalse(AppKit.NSIsEmptyRect(content), name)
                self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(visible, -.5, -.5), content),
                                (name, rect_list(content), rect_list(visible)))
                self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(clip.bounds(), -.5, -.5), content),
                                (name, rect_list(content), rect_list(clip.bounds())))
        for name in FOLD['partiallyVisible'].get(scene, []):
            with self.subTest(check='partly visible above the fold in the reference', element=name):
                self.assertIn(name, views, f'{name} is missing or hidden')
                self.assertEqual(len(views[name]), 1)
                view = views[name][0]
                self.assertTrue(AppKit.NSIntersectsRect(frame_in(view, clip), clip.bounds()))
                self.assertFalse(AppKit.NSIsEmptyRect(view.visibleRect()))

    def check_bottom_gap(self, page, clip, *, at_end):
        viewport = clip.bounds()
        groups = [*page.groups.values(), *(field for field, _label in page.live_fields.values())]
        sections = [frame_in(view, clip) for view in groups
                    if view.isDescendantOf_(clip) and not view.isHiddenOrHasHiddenAncestor()]
        gap = (AppKit.NSMaxY(viewport) - max(map(AppKit.NSMaxY, sections)) if clip.isFlipped()
               else min(map(AppKit.NSMinY, sections)) - AppKit.NSMinY(viewport))
        if at_end:
            self.assertGreaterEqual(gap, -1, 'The last Overview section must fit at the scroll limit')
        self.assertLessEqual(gap, 10, f'Unused space under the final Overview section: {gap:g} pt')

    def check_wide_quick_sections(self, page):
        with self.subTest(check='App heading and Appearance proximity'):
            section = page.sections['app']
            appearance = page.links['appearance'].words.view
            self.assertFalse(appearance.isHiddenOrHasHiddenAncestor())
            gap = vertical_gap(label_in(section.title.view, section.view),
                               label_in(appearance, section.view), section.view)
            self.assertGreaterEqual(gap, 0)
            self.assertLessEqual(gap, app.tokens.GROUPED['title_gap'] + 10)
            for index, row in enumerate(page.quick.arrangedSubviews()):
                if section.view.isDescendantOf_(row) and index:
                    preceding = page.quick.arrangedSubviews()[index - 1]
                    gap = vertical_gap(frame_in(preceding, page.quick), frame_in(row, page.quick), page.quick)
                    self.assertLessEqual(gap, 16, 'App and Appearance must stay near the preceding controls')
                    break
        with self.subTest(check='Mobile and Audio row alignment'):
            self.assertFalse(page.sections['mobile'].view.isHiddenOrHasHiddenAncestor())
            self.assertFalse(page.sections['audio'].view.isHiddenOrHasHiddenAncestor())
            mobile_title, audio_title = (page.headings[key].view for key in ('mobile', 'audio'))
            self.assertAlmostEqual(AppKit.NSMidY(label_in(mobile_title, page.quick)),
                                   AppKit.NSMidY(label_in(audio_title, page.quick)), delta=2)
            # An explicit-link row is a setting with its link beside or below it, so rows align by top.
            mobile, audio = (page.rows[key] for key in ('phones', 'audio'))
            top = AppKit.NSMinY if page.quick.isFlipped() else AppKit.NSMaxY
            self.assertAlmostEqual(top(frame_in(mobile, page.quick)), top(frame_in(audio, page.quick)), delta=2)
            for key in ('phones', 'audio', 'output'):
                with self.subTest(row=key):
                    control = page.controls[key]
                    view = control.popup if hasattr(control, 'popup') else control.view
                    label = page.options[key].reading
                    self.assertAlmostEqual(AppKit.NSMidY(label_in(label, page.quick)),
                                           AppKit.NSMidY(frame_in(view, page.quick)), delta=2)
        with self.subTest(check='Receive clipboard fits one line'):
            receive = page.captions['receive'].view
            self.assertFalse(receive.isHiddenOrHasHiddenAncestor())
            self.assert_single_line(receive)

    def check_chart(self, chart, samples, width, height, save_fault, capture_root):
        self.assertEqual(chart.samples, list(samples))
        self.assertFalse(chart.isHiddenOrHasHiddenAncestor())
        bounds = chart.bounds()
        self.assertGreater(bounds.size.width, 0)
        if width < 900:
            return
        if width == 2560:
            minimum = 400
        elif not samples:
            minimum = 44
        elif width == 900:
            minimum = 80 if save_fault else 96
        else:
            minimum = 200
        with self.subTest(check='chart frame height'):
            self.assertGreaterEqual(bounds.size.height, minimum)
        if width == 2560 and not samples:
            with self.subTest(check='empty chart uses the wide card'):
                self.assertGreaterEqual(bounds.size.width, 1200,
                                        'The no-data plot must use the Overview card width')
        text_rects, strokes, curves = chart_draw_calls(chart)
        grid = [(start, end) for ink, start, end in strokes if ink == 'rule']
        with self.subTest(check='horizontal grid'):
            self.assertTrue(any(y1 == y2 and x2 - x1 >= 8 for (x1, y1), (x2, y2) in grid),
                            'The chart must draw horizontal grid lines')
        with self.subTest(check='vertical grid'):
            self.assertTrue(any(x1 == x2 and y2 - y1 >= 8 for (x1, y1), (x2, y2) in grid),
                            'The chart must draw vertical grid lines')
        with self.subTest(check='drawable plot height'):
            grid_height = max((y2 - y1 for (x1, y1), (x2, y2) in grid if x1 == x2), default=0)
            label_height = overview_page.widgets.attributed('Now', overview_page.theme.TYPE['small']).size().height
            # The plot sits below half a value label and above a full time label, with 12 pt of padding.
            event_lane = 22 if samples and chart.show_events else 0
            self.assertGreaterEqual(grid_height, minimum - 1.5 * label_height - 12 - .5 - event_lane)

        axis_names = overview.latency_axis_labels()
        labels = [(text, rect) for text, rect in text_rects if text in axis_names or text.endswith(' ms')]
        with self.subTest(check='axis label clearance'):
            self.assertIn('Now', dict(labels))
            self.assertTrue(any(text.endswith(' ms') for text, _ in labels), labels)
            for text, rect in labels:
                self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(bounds, -.5, -.5), rect),
                                (text, rect_list(rect), rect_list(bounds)))
            for (first, first_rect), (second, second_rect) in combinations(labels, 2):
                self.assertFalse(AppKit.NSIntersectsRect(first_rect, second_rect), (first, second))
        with self.subTest(check='plotted samples or empty caption'):
            if samples:
                self.assertEqual(len(curves), 1, 'Measured samples must produce a visible response-time curve')
                self.assertEqual(len(curves[0]), len(samples))
                self.assertGreater(len(set(curves[0])), 1)
                if not save_fault and (width, height) in FOLD_SIZES:
                    segments = [(x1 + (x2 - x1) * ratio, y1 + (y2 - y1) * ratio)
                                for (x1, y1), (x2, y2) in zip(curves[0], curves[0][1:])
                                for ratio in (.25, .5, .75)]
                    pixels, safe_points = chart_trace_pixel_count(chart, capture_root, segments, strokes)
                    self.assertGreaterEqual(safe_points, 1, 'The plot must have a trace segment clear of grid lines')
                    self.assertGreaterEqual(pixels, 1,
                                            'The response-time trace must appear in the captured plot pixels')
            else:
                self.assertEqual(curves, [], 'The empty state must not invent a response-time curve')
                self.assertIn('Not measured', dict(text_rects))
                empty_rect = dict(text_rects)['Not measured']
                self.assertTrue(AppKit.NSContainsRect(bounds, empty_rect), rect_list(empty_rect))
        with self.subTest(check='grid lines stay clear of all chart labels'):
            for _ink, (x1, y1), (x2, y2) in strokes:
                stroke_rect = AppKit.NSMakeRect(min(x1, x2) - .5, min(y1, y2) - .5,
                                                abs(x2 - x1) + 1, abs(y2 - y1) + 1)
                for text, label in text_rects:
                    self.assertFalse(AppKit.NSIntersectsRect(label, stroke_rect),
                                     (text, rect_list(label), rect_list(stroke_rect)))

    def test_whole_overview_layout_matrix(self):
        output = output_dir('BEAMER_PAIRUI_RENDERS', self.addCleanup)
        repo = os.environ.get('BEAMER_SUITE_REPO') or str(Path(__file__).resolve().parents[2])
        sha = source_sha(repo)
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        self.enterContext(patch.object(app, 'accessibility_granted', return_value=True))
        self.enterContext(patch.object(app, 'input_monitoring_granted', return_value=True))
        self.enterContext(patch.object(control, 'granted_at_launch', True))
        self.enterContext(patch.object(type(control.controller), 'input_ready', new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(type(control.controller.crossing), 'armed', new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(feature_flags, 'PHONE_FEATURES', True))
        from core import audio_page_model

        page_model = audio_page_model.audio_page_model

        def model_with_sound_fault(settings, service):
            raw, peer, sound, mic, prompt, incoming = page_model(settings, service)
            return raw, peer, replace(sound, message=AUDIO_STATUS, action='fix'), mic, prompt, incoming

        self.enterContext(patch.object(audio_page_model, 'audio_page_model', side_effect=model_with_sound_fault))
        now = monotonic()
        self.enterContext(patch.object(overview, 'monotonic', return_value=now))
        dashboard_facts = overview.dashboard_facts
        self.enterContext(patch.object(overview, 'dashboard_facts', side_effect=lambda *args, **kwargs: (
            ('audio_summary', 'Audio', AUDIO_SUMMARY), *dashboard_facts(*args, **kwargs))))

        control._select_page('overview')
        page = control.overview_page
        window = control.window
        content = window.contentView()
        scroll = control.pages['overview']
        clip = scroll.contentView()
        control._response_peer_id = control.settings_store.current()['peers'][0]['id']
        response = self.enterContext(patch.object(control, '_header_response_time'))
        state = replace(link_state.describe(control.controller), word='Connected')
        self.enterContext(patch.object(link_state, 'describe', return_value=state))

        def scroll_to(offset):
            clip.scrollToPoint_((0, offset))
            scroll.reflectScrolledClipView_(clip)
            settle(window)

        def resize(width, height):
            window.setFrame_display_(((100000, 100000), (width, height)), False)
            control.windowDidResize_(None)
            page.refresh()
            scroll_to(0)

        def click(view):
            if isinstance(view, AppKit.NSButton):
                view.performClick_(None)
            else:
                view.mouseDown_(mouse(window, view, AppKit.NSEventTypeLeftMouseDown))
                view.mouseUp_(mouse(window, view, AppKit.NSEventTypeLeftMouseUp))
            settle(window)

        def press_send(saved):
            resize(*SIZES[-1])
            switch = page.controls['send']
            view = switch.view
            view.scrollRectToVisible_(view.bounds())
            settle(window)
            self.assert_fully_visible(view, clip)
            before = switch.value
            with patch.object(control.controller, 'set_clipboard_settings', return_value=saved) as save:
                click(view)
            save.assert_called_once_with(send_enabled=not before)
            self.assertEqual(switch.value, before)
            return not before

        scenes = []
        extras = []
        expected = [f'overview/{appearance}/{width}x{height}/{data}/{state}/top'
                    for appearance, (width, height), data, state in product(
                        ('light', 'dark'), SIZES, ('empty', 'populated'), ('ready', 'save-fault'))]

        def render(ident):
            scenes.append(geometry_scene(page, ident))
            if not ident.endswith('/top'):
                extras.append(ident)
            (output / f'{ident.replace("/", "-")}.png').write_bytes(capture(content))

        for appearance, (data, samples) in product(('light', 'dark'), (('empty', ()), ('populated', SAMPLES))):
            control._apply_appearance(appearance)
            response.return_value = ('Synthetic computer 1', samples[-1] if samples else None, True)
            control._refresh_response_time(state, measurement=False)
            control.overview_latency.clear()
            for index, sample in enumerate(samples):
                control.overview_latency.append(sample, at=now - 30 * (len(samples) - index - 1))
            for save_fault in (False, True):
                if save_fault:
                    attempted = press_send(saved=False)
                elif page.message.text:
                    press_send(saved=True)
                fault_state = 'save-fault' if save_fault else 'ready'
                for width, height in SIZES:
                    resize(width, height)
                    base = f'overview/{appearance}/{width}x{height}/{data}/{fault_state}'
                    render(f'{base}/top')
                    maximum = max(0, scroll.documentView().frame().size.height - clip.bounds().size.height)
                    with self.subTest(appearance=appearance, size=f'{width}x{height}', data=data, state=fault_state):
                        with self.subTest(check='requested viewport'):
                            self.assertEqual((window.frame().size.width, window.frame().size.height), (width, height))
                            if width == 640:
                                self.assertTrue(control.sidebar.collapsed)
                                self.assertTrue(control.sidebar.rows['features'][3].view.isHidden(),
                                                'The narrow sidebar must not wrap page names')
                        with self.subTest(check='Response time heading'):
                            self.check_response_heading(page)
                        with self.subTest(check='chart'):
                            self.check_chart(page.spark, samples, width, height, save_fault, content)
                            self.assert_fully_visible(page.spark, clip)
                            if width >= 1440:
                                preceding = page.card if page.fields.isHidden() else page.fields
                                gap = vertical_gap(frame_in(preceding, page.panel),
                                                   frame_in(page.quick, page.panel), page.panel)
                                self.assertGreaterEqual(gap, 0)
                                self.assertLessEqual(gap, 28,
                                                     'The last Overview group must meet the quick controls without an empty spacer')
                        with self.subTest(check='save feedback'):
                            self.assertEqual(bool(page.message.text), save_fault)
                            if save_fault:
                                self.assertIn('could not be saved', page.message.text)
                                self.assert_fully_visible(page.message.view, content)
                        if save_fault:
                            with self.subTest(check='Retry visible alongside save fault'):
                                self.assert_fully_visible(page.retry.view, content)
                                self.assertTrue(page.retry.view.isEnabled())
                                text = label_in(page.message.view, page.save_fault)
                                retry = frame_in(page.retry.view, page.save_fault)
                                self.assertLessEqual(AppKit.NSMinX(retry) - AppKit.NSMaxX(text), 16)
                        if width == 900:
                            with self.subTest(check='Save fault preserves the quick controls'):
                                self.assertFalse(page.sections['crossing'].view.isHiddenOrHasHiddenAncestor())
                        self.check_quick_sections(page, clip, width)
                        if (width, height) in FOLD_SIZES:
                            self.check_sections_above_fold(page, clip, f'{width}x{height}/{data}/{fault_state}')
                            with self.subTest(check='actual bottom gap at the top'):
                                self.check_bottom_gap(page, clip, at_end=maximum <= 1)
                        if width == 2560:
                            self.check_wide_quick_sections(page)
                    if maximum > 1:
                        scroll_to(maximum)
                        render(f'{base}/bottom')
                        if (width, height) in FOLD_SIZES:
                            with self.subTest(appearance=appearance, size=f'{width}x{height}', data=data,
                                              state=fault_state, check='actual bottom gap at the scroll limit'):
                                self.check_bottom_gap(page, clip, at_end=True)
                        if save_fault:
                            with self.subTest(appearance=appearance, width=width, data=data,
                                              check='Retry stays visible while scrolling'):
                                self.assert_fully_visible(page.retry.view, content)
                        scroll_to(0)
                if save_fault:
                    retry = page.retry.view
                    resize(900, 640)
                    with self.subTest(appearance=appearance, data=data, check='Retry reapplies the failed change'):
                        self.assert_fully_visible(retry, content)
                        for saved in (False, True):
                            with patch.object(control.controller, 'set_clipboard_settings', return_value=saved) as save:
                                click(retry)
                            save.assert_called_once_with(send_enabled=attempted)
                            self.assertEqual(bool(page.message.text), not saved)
                            self.assertEqual(retry.isHiddenOrHasHiddenAncestor(), saved)

        if page.message.text:
            press_send(saved=True)
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            resize(*SIZES[-1])
            link = page.links['appearance'].view
            text_rect = page.links['appearance'].words.view.convertRect_toView_(
                page.links['appearance'].words.view.bounds(), link)
            self.assertGreaterEqual(text_rect.origin.x, 7,
                                    'Hover fill needs inner horizontal padding before the label')
            self.assertGreaterEqual(link.bounds().size.width - text_rect.origin.x - text_rect.size.width, 7,
                                    'Hover fill needs inner horizontal padding after the label')
            link.set_hovered(True)
            render(f'overview/{appearance}/2560x1440/hover')
            link.set_hovered(False)
            control.window.keyboard_navigation = True
            focused = page.links['input'].view
            control.window.makeFirstResponder_(focused)
            self.assertFalse(focused.ring.isHidden(), 'Keyboard focus must stay visible in both appearances')
            render(f'overview/{appearance}/2560x1440/focus')
            control.window.makeFirstResponder_(None)
            control.window.keyboard_navigation = False

        manifest = dict(version=1, source=dict(sha=sha, platform='macOS-AppKit', units='pt'),
                        expectedScenes=expected + extras, scenes=scenes)
        (output / 'overview-geometry.json').write_text(json.dumps(manifest, indent=2) + '\n')
