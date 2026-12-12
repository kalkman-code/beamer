"""Qt badge ink must stay centred across content, themes and display scales."""
import json
import math
import os
from collections import Counter
from pathlib import Path
import unittest
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication
import theme
import widgets
from grouped_settings import SectionPanel, StatusPill


def measure_badge(pill, ink='ink', border=0):
    image = pill.grab().toImage()
    capture = {}
    if os.environ.get('BEAMER_PAIRUI_RENDERS'):
        folder = Path(os.environ['BEAMER_PAIRUI_RENDERS'])
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f'badge-{len(list(folder.glob("badge-*.png"))):04d}.png'
        if not image.save(str(path)):
            raise AssertionError('badge capture could not be saved')
        capture['image'] = str(path)
    target = QColor(theme.colour(ink))
    scale = image.devicePixelRatio()
    colours = [[image.pixelColor(x, y).getRgb()[:3] for x in range(image.width())]
               for y in range(image.height())]
    background = Counter(colour for row in colours[2:-2] for colour in row[2:-2]).most_common(1)[0][0]
    foreground = target.getRgb()[:3]
    direction = tuple(f - b for f, b in zip(foreground, background))
    length = sum(value * value for value in direction)
    if not length:
        raise AssertionError('badge foreground has no contrast with its background')
    pixels = set()
    # Solid-colour matching loses antialiased stems and dots at normal/fractional scale.
    for y, row in enumerate(colours):
        for x, colour in enumerate(row):
            coverage = sum((p - b) * d for p, b, d in zip(colour, background, direction)) / length
            residual = max(abs(p - (b + coverage * d)) for p, b, d in zip(colour, background, direction))
            if .05 <= coverage <= 1.01 and residual <= 2:
                pixels.add((x, y))
    edge = math.ceil(max(2, border) * scale)
    outline = {p for p in pixels if p[0] < edge or p[0] >= image.width() - edge
               or p[1] < edge or p[1] >= image.height() - edge}
    pending = list(outline)
    while pending:
        x, y = pending.pop()
        neighbours = {(x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
        added = (neighbours & pixels) - outline
        outline.update(added)
        pending.extend(added)
    pixels -= outline
    if not pixels:
        raise AssertionError('badge has no painted glyph ink')
    rows = sorted({y for x, y in pixels})
    columns = [x for x, y in pixels]
    return dict(scale=scale, top=min(rows) / scale, bottom=(image.height() - max(rows) - 1) / scale,
                left=min(columns) / scale, right=(image.width() - max(columns) - 1) / scale,
                bands=1 + sum(b - a > 1 for a, b in zip(rows, rows[1:])), **capture)


class BadgeCentring(unittest.TestCase):
    def setUp(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.addCleanup(app.setFont, app.font())
        app.setFont(theme.font(theme.TYPE['body']))

    def test_required_ink_stays_centred_when_the_row_stretches_the_pill(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        label = widgets.label('REQUIRED', 'body')
        label.setFont(theme.mono_font(theme.TYPE['small']))
        pill = StatusPill(label)
        pill.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                theme.apply_stylesheet(app)
                for height in (32, 48):
                    pill.setFixedSize(150, height)
                    pill.show()
                    app.processEvents()
                    measured = measure_badge(pill)
                    print(json.dumps(dict(kind='stretched-required', dark=dark,
                                          height=pill.height(), **measured)), flush=True)
                    with self.subTest(dark=dark, height=height):
                        self.assertEqual(pill.height(), height)
                        self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
                        self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
                        self.assertGreaterEqual(min(measured['top'], measured['bottom']), 2)
        finally:
            pill.close()

    def test_scope_chip_ink_is_centred(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        section = SectionPanel('Permissions', 'This PC')
        section.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        section.resize(400, 150)
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                theme.apply_stylesheet(app)
                section.show()
                app.processEvents()
                measured = measure_badge(section.scope_chip, 'ink_3')
                print(json.dumps(dict(kind='scope', dark=dark, **measured)), flush=True)
                self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
                self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
        finally:
            section.close()

    def test_shifted_glyphs_are_rejected_with_borders_stationary(self):
        app = QApplication.instance() or QApplication([])
        label = widgets.label('REQUIRED', 'body')
        label.setFont(theme.mono_font(theme.TYPE['small']))
        status = StatusPill(label)
        section = SectionPanel('Permissions', 'This PC')
        section.resize(400, 150)
        alpha = widgets.AlphaBadge('beam')
        fixtures = [('status', status, status, 'ink', 0),
                    ('scope', section, section.scope_chip, 'ink_3', 1),
                    ('alpha', alpha, alpha, 'amber', 2)]
        original = widgets.paint_badge_text
        try:
            for _kind, owner, _pill, _ink, _border in fixtures:
                owner.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                owner.show()
            for dark in (False, True):
                theme.set_dark(dark)
                theme.apply_stylesheet(app)
                app.processEvents()
                for axis, dx, dy, first, last in [('x', 2, 0, 'left', 'right'), ('y', 0, 2, 'top', 'bottom')]:
                    def shifted(painter, *args, **kwargs):
                        painter.save()
                        painter.translate(dx, dy)
                        try:
                            original(painter, *args, **kwargs)
                        finally:
                            painter.restore()
                    for kind, _owner, pill, ink, border in fixtures:
                        with self.subTest(axis=axis, kind=kind, dark=dark):
                            with mock.patch.object(widgets, 'paint_badge_text', shifted):
                                pill.repaint()
                                app.processEvents()
                                measured = measure_badge(pill, ink, border)
                            print(json.dumps(dict(kind='shifted', surface=kind, axis=axis, dark=dark, **measured)), flush=True)
                            self.assertGreater(abs(measured[first] - measured[last]), 1, measured)
        finally:
            for _kind, owner, _pill, _ink, _border in fixtures:
                owner.close()

    def test_wrapped_status_preserves_all_lines_and_centres_the_glyph_block(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        label = widgets.label('Ready to share one app with another computer', 'body', wrap=True)
        pill = StatusPill(label)
        pill.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        pill.setFixedSize(140, 100)
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                theme.apply_stylesheet(app)
                pill.show()
                app.processEvents()
                measured = measure_badge(pill)
                print(json.dumps(dict(kind='wrapped-status', dark=dark, **measured)), flush=True)
                self.assertGreaterEqual(measured['bands'], 2)
                self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
                self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
                self.assertGreaterEqual(min(measured['left'], measured['right']), 7)
        finally:
            pill.close()

    def test_alpha_badge_ink_is_centred_inside_its_outline(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        badge = widgets.AlphaBadge('beam')
        badge.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                theme.apply_stylesheet(app)
                badge.show()
                app.processEvents()
                measured = measure_badge(badge, 'amber', border=2)
                print(json.dumps(dict(kind='alpha', dark=dark, **measured)), flush=True)
                self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
                self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
        finally:
            badge.close()

    def test_status_badges_keep_equal_ink_insets_after_text_and_theme_changes(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        label = widgets.label('REQUIRED', 'body')
        label.setFont(theme.mono_font(theme.TYPE['small']))
        pill = StatusPill(label)
        pill.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        evidence = []
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                theme.apply_stylesheet(app)
                for text in ('REQUIRED', 'GRANTED', 'Pending', 'gyjp'):
                    label.setText(text)
                    pill.adjustSize()
                    pill.show()
                    app.processEvents()
                    measured = dict(theme='dark' if dark else 'light', text=text, **measure_badge(pill))
                    evidence.append(measured)
                    print(json.dumps(measured), flush=True)
            if os.environ.get('UI8773_EVIDENCE'):
                Path(os.environ['UI8773_EVIDENCE']).write_text(json.dumps(evidence, indent=2) + '\n')
            for measured in evidence:
                with self.subTest(**measured):
                    self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
                    self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
                    self.assertGreaterEqual(min(measured['top'], measured['bottom']), 2)
        finally:
            pill.close()
