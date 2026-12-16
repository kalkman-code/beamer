"""Text and control frames share their card header's inset on every native page."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from core.tests.audio_page_fixture import switch_on_for
from mac_app.tests import test_complayout as fixture
from mac_app.tests.test_card_insets import overview_card, page_states
from mac_app.tests.test_group_controls import Runtime as GroupFixture
from mac_app.row_controls import _takes_mouse
import grouped_settings
import overview_page
import tokens

AppKit, widgets = fixture.AppKit, fixture.widgets
OVERVIEW_CARD_INSET = 16


def cards(document):
    for view in fixture.walk(document):
        if widgets.is_card(view) or type(view).__name__ == '_CapabilitySectionStack' or overview_card(view):
            if not view.isHiddenOrHasHiddenAncestor() and view.bounds().size.height > 0:
                yield view


def content(card):
    def visit(view):
        if view.isHiddenOrHasHiddenAncestor() or view.bounds().size.height <= 0:
            return
        if isinstance(view, AppKit.NSTextField):
            if view.stringValue() or view.isEditable():
                yield view
            return
        elif isinstance(view, (AppKit.NSControl, AppKit.NSTextView)):
            yield view
            return
        elif (type(view).__name__ not in ('_CapabilityHeader', '_DisclosureHeader') and not isinstance(view, overview_page._Hover)
              and (isinstance(view, widgets.Pressable) and view.accessibilityRole() != AppKit.NSAccessibilityGroupRole
                   or _takes_mouse(type(view)) or isinstance(view, widgets._PreviewCaption))):
            yield view
            return
        for child in view.subviews():
            yield from visit(child)
    for child in card.subviews():
        yield from visit(child)


def measurements(document):
    for card in cards(document):
        for view in content(card):
            # AppKit label frames overhang their Auto Layout alignment rect by two points.
            rect = view.convertRect_toView_(view.alignmentRectForFrame_(view.bounds()), card)
            yield dict(card=type(card).__name__, card_label=str(card.accessibilityLabel() or ''),
                       type=type(view).__name__, text=str(view.stringValue()) if isinstance(view, AppKit.NSTextField)
                       else str(view.accessibilityLabel() or ''), left=rect.origin.x,
                       right=card.bounds().size.width - AppKit.NSMaxX(rect),
                       rect=fixture.fixture.rect_list(rect), inset=tokens.CARD_PADDING)


def alignments(document):
    for card in cards(document):
        section = getattr(card, 'owner', None)
        if type(card).__name__ != '_CapabilitySectionStack' or section.body.isHiddenOrHasHiddenAncestor():
            continue
        body = list(content(section.body))
        if not body:
            continue
        def left(view):
            return view.convertRect_toView_(view.alignmentRectForFrame_(view.bounds()), card).origin.x
        yield dict(section=section.key, header=left(section.row.title.view), body=min(map(left, body)))


def grouped_anchors(panels):
    records = []

    def left(view, boundary):
        rect = view.convertRect_toView_(view.alignmentRectForFrame_(view.bounds()), boundary)
        return rect.origin.x

    for key, panel in panels.items():
        records.append(dict(kind='section', name=key, text=panel.title.text,
                            left=left(panel.title.view, panel.view), expected=0.0))
        for row in panel.rows:
            if isinstance(row, grouped_settings.GroupCaption):
                records.append(dict(kind='card-caption', name=key, text=row.label.stringValue(),
                                    left=left(row.label, panel.panel), expected=tokens.CARD_PADDING))
            elif isinstance(row, grouped_settings.OptionRow) and row.title.text:
                records.append(dict(kind='card-title', name=key, text=row.title.text,
                                    left=left(row.title.view, panel.panel), expected=tokens.CARD_PADDING))
            for well in getattr(row, 'wells', ()):
                for child in well.rows:
                    for label in (child.title, child.description):
                        if label.text:
                            records.append(dict(kind='nested-text', name=key, text=label.text,
                                left=left(label.view, well.view), expected=tokens.GROUPED['child_inset_mac']))
    return records


class CardContentInsetsTests(unittest.TestCase):
    make_window = fixture.ComplayoutTests.make_window

    def test_card_headings_at_normal_and_large_text(self):
        switch_on_for(self)
        title_gap = tokens.GROUPED['title_gap']
        attributed = widgets.attributed

        def scaled_text(text, size, *args, **kwargs):
            return attributed(text, size * scale, *args, **kwargs)

        def alignment_rect(title, card):
            return title.convertRect_toView_(title.alignmentRectForFrame_(title.bounds()), card)

        for scale in (1, 2):
            with patch.object(widgets, 'attributed', scaled_text):
                control = self.make_window(cleanup=self.addCleanup)
                fixture.set_size(control, 1300, 860)
                for appearance in ('light', 'dark'):
                    control._apply_appearance(appearance)
                    heading_count = 0
                    for page in control.pages:
                        control._select_page(page)
                        for state in page_states(control, page):
                            fixture.fixture.settle(control.window)
                            document = control.pages[page].documentView()
                            for card in cards(document):
                                for title in content(card):
                                    if not isinstance(title, AppKit.NSTextField):
                                        continue
                                    if title.accessibilityRole() != "AXHeading":
                                        continue
                                    rect = alignment_rect(title, card)
                                    bounds = card.bounds()
                                    top = (rect.origin.y - bounds.origin.y if card.isFlipped()
                                           else AppKit.NSMaxY(bounds) - AppKit.NSMaxY(rect))
                                    heading_count += 1
                                    with self.subTest(page=page, state=state, appearance=appearance,
                                                      scale=scale, title=title.stringValue()):
                                        self.assertGreaterEqual(rect.origin.x, tokens.CARD_PADDING - .5)
                                        self.assertGreaterEqual(top, title_gap - .5)
                            if page == 'audio':
                                self.assertFalse(control.audio_page.local_row.play_on_popup.isHiddenOrHasHiddenAncestor())
                                self.assertFalse(control.audio_page.output.isHiddenOrHasHiddenAncestor())
                                self.assertFalse(control.audio_page.automatic.mic.view.isHiddenOrHasHiddenAncestor())
                    self.assertGreater(heading_count, 0)

    def test_every_page_text_and_controls_share_the_card_inset(self):
        control = self.make_window(cleanup=self.addCleanup)
        control.controller.book.group_runtime = GroupFixture()
        control.panel.groups.runtime = control.controller.book.group_runtime
        control.panel.groups.refresh(force=True)
        grouped_pages = {'readiness': control.readiness_panels,
                         'computers': control.computer_settings_panels}
        records, failures = [], []
        output = os.environ.get('LEFTINSET_OUT')
        renders = os.environ.get('LEFTINSET_RENDERS')
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            for width in (640, 900, 1300):
                fixture.set_size(control, width, 860)
                self.assertEqual(control.window.frame().size.width, width)
                for page in control.pages:
                    fixture.click(control.sidebar.rows[page][1]) if page in control.sidebar.rows else control._select_page(page)
                    self.assertEqual(control.page, page)
                    if page == 'computers':
                        control.groups_more.set_open(True)
                        control.sharing_more.set_open(True)
                        control.connection_more.set_open(True)
                    for state in page_states(control, page):
                        fixture.fixture.settle(control.window)
                        if page == 'computers':
                            self.assertFalse(control.panel.groups.form.isHiddenOrHasHiddenAncestor())
                        document = control.pages[page].documentView()
                        measured = list(measurements(document))
                        context = dict(page=page, appearance=appearance, width=width, state=state)
                        aligned = list(alignments(document))
                        anchors = grouped_anchors(grouped_pages.get(page, {}))
                        records.append(dict(**context, cards=len(list(cards(document))), measurements=measured,
                                            alignments=aligned, readiness_anchors=anchors))
                        self.assertTrue(measured, context)
                        if page == 'overview':
                            measured = [dict(row, inset=OVERVIEW_CARD_INSET) for row in measured]
                        failures.extend(dict(**context, **row) for row in measured if row['left'] < row['inset'] - .5)
                        if renders:
                            widgets.paint(document, 'ground')
                            stem = f'mac-{page}-{state}-{appearance}-{width}'
                            Path(renders, stem + '-page.png').write_bytes(fixture.fixture.capture(document))
                            Path(renders, stem + '-viewport.png').write_bytes(fixture.fixture.capture(control.window.contentView()))
        if output:
            Path(output, 'geometry.json').write_text(json.dumps(dict(records=records, failures=failures), indent=2))
        self.assertEqual({row['page'] for row in records}, set(control.pages))
        for record in records:
            for aligned in record['alignments']:
                if record['page'] == 'app':
                    # App's property groups have their own labels; the capability header is hidden.
                    continue
                self.assertAlmostEqual(aligned['header'], tokens.CARD_PADDING, delta=.5, msg=str(aligned))
                self.assertAlmostEqual(aligned['body'], aligned['header'], delta=1, msg=str(aligned))
        self.assertGreater(sum(len(row['measurements']) for row in records), 500)
        for page, sections in (('readiness', ['access', 'link']),
                               ('computers', ['groups', 'settings-sharing'])):
            grouped_records = [row for row in records if row['page'] == page]
            self.assertEqual(len(grouped_records), 6)
            for record in grouped_records:
                anchors = record['readiness_anchors']
                self.assertEqual([row['name'] for row in anchors if row['kind'] == 'section'], sections)
                if page == 'computers':
                    self.assertGreaterEqual(sum(row['kind'] == 'nested-text' for row in anchors), 10)
                for anchor in anchors:
                    self.assertAlmostEqual(anchor['left'], anchor['expected'], delta=1,
                                           msg=f"{record['appearance']} {record['width']} {anchor}")
        self.assertEqual(len(failures), 0, json.dumps(failures[:12], indent=2))
