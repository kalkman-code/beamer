"""Every settings page keeps interactive controls inside its card's safe area."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from mac_app.tests import design_offscreen as fixture
from mac_app.row_controls import _takes_mouse
import highlight_style
import tokens


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


def overview_card(view):
    identifier = str(view.identifier() or '')
    # Section headings sit beside their panel. The panel itself is found by widgets.is_card().
    # The Response time card (overview-group-computers) uses its own 10/8 pt vertical insets.
    return identifier in ('overview-attention', 'overview-group-computers')


def cards(document):
    widgets = fixture.kvm_bridge_app.widgets
    for view in walk(document):
        ancestor = view.superview()
        while ancestor is not None:
            metadata = vars(ancestor) if type(ancestor).__hasdict__ else {}
            owner = metadata.get('list_row_owner')
            row_control = getattr(owner, 'control', None) if owner is not None else None
            if row_control is not None and (row_control is view or view.isDescendantOf_(row_control)):
                break
            ancestor = ancestor.superview()
        # The grouped row's outer card owns clearance; a rounded face inside its bare control
        # (an inline menu's own face) is part of that control, not a card.
        if ancestor is not None:
            continue
        layer = view.layer() if view.wantsLayer() else None
        if ((getattr(widgets, 'is_card', lambda _view: False)(view)
             or type(view).__name__ in ('_MachineRowView', '_FamilyCard', '_CapabilityHeader')
             or layer is not None and layer.cornerRadius() >= 6)
                and not isinstance(view, fixture.AppKit.NSControl)):
            yield view


def controls(root):
    widgets = fixture.kvm_bridge_app.widgets
    def visit(view):
        if view.isHiddenOrHasHiddenAncestor():
            return
        if isinstance(view, fixture.AppKit.NSTextField):
            if view.isEditable():
                yield view
            return
        if (type(view).__name__ not in ('_CapabilityHeader', '_DisclosureHeader')
                and (isinstance(view, (fixture.AppKit.NSControl, widgets.Pressable))
                     or _takes_mouse(type(view)))):
            yield view
            return
        for child in view.subviews():
            yield from visit(child)
    for child in root.subviews():
        yield from visit(child)


def page_states(control, page):
    yield 'main'
    if page == 'crossing':
        deck = control.crossing_page
        deck.advanced_edges_button.view.performClick_(None)
        assert deck.showing_advanced_edges
        yield 'advanced'
        disclosure = deck.grouped_vm
        if not disclosure.button.view.isHidden():
            disclosure.button.view.performClick_(None)
            assert disclosure.is_open
            yield 'vm-screen'
            disclosure.button.view.performClick_(None)
            assert not disclosure.is_open
        deck.advanced_back_button.view.performClick_(None)
        assert not deck.showing_advanced_edges
        control.crossing_extra_button.view.performClick_(None)
        assert deck.showing_extras
        yield 'additional'
        deck.back_button.view.performClick_(None)
        assert not deck.showing_extras


def measure(control, page, width, dark, state):
    document = control.pages[page].documentView()
    overview_panels = (tuple(section.panel for section in control.overview_page.sections.values())
                       if page == 'overview' else ())
    for card in [*cards(document), document]:
        if card.isHiddenOrHasHiddenAncestor():
            continue
        for view in controls(card):
            boundary = control.window.contentView() if card is document else card
            # The visible face: a popup's frame carries bezel outsets beyond its alignment rect.
            rect = view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), boundary)
            bounds = boundary.bounds()
            edges = [rect.origin.x, rect.origin.y,
                     bounds.size.width - fixture.AppKit.NSMaxX(rect),
                     bounds.size.height - fixture.AppKit.NSMaxY(rect)]
            if card is document:
                # A scroll viewport clips length by design; sides must stay inside the window.
                edges = edges[::2]
            padded_link = str(view.identifier() or '') == 'overview-connection-link'
            text_leading = None
            if padded_link:
                words = control.overview_page.connection_link.words.view
                text_leading = words.superview().convertRect_toView_(
                    words.alignmentRectForFrame_(words.frame()), boundary).origin.x
            yield dict(page=page, width=width, dark=dark, state=state,
                       card=type(boundary).__name__, control=type(view).__name__, edges=edges,
                       text=str(view.accessibilityLabel() or ''),
                       card_size=[bounds.size.width, bounds.size.height],
                       compact_overview=overview_card(card), overview_panel=card in overview_panels,
                       padded_link=padded_link, text_leading=text_leading)


class CardInsetsTests(unittest.TestCase):
    maxDiff = None

    def test_compact_crossing_keeps_safe_edges(self):
        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control.settings_store._cache['crossing_desk']['on']['value'] = True
        control._refresh_crossing_tool_visibility()
        control._select_page('crossing')
        records = []
        for dark in (False, True):
            control._apply_appearance('dark' if dark else 'light')
            for width, height in ((640, 540), (900, 640)):
                control.window.setFrame_display_(((100000, 100000), (width, height)), False)
                for state in page_states(control, 'crossing'):
                    fixture.settle(control.window)
                    records.extend(measure(control, 'crossing', width, dark, state))
        failures = [row for row in records if min(row['edges']) < getattr(tokens, 'CONTROL_EDGE_CLEARANCE', 12)]
        if os.environ.get('CARDINSET_OUT'):
            Path(os.environ['CARDINSET_OUT'], 'compact-geometry.json').write_text(json.dumps(
                dict(controls=len(records), failures=failures, records=records), indent=2))
        self.assertEqual(len(failures), 0, json.dumps(failures, indent=2))

    @patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True)
    def test_segments_keep_whole_words_inside_the_padded_card(self):
        widgets = fixture.kvm_bridge_app.widgets
        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control._select_page('crossing')
        control.window.setFrame_display_(((100000, 100000), (640, 860)), False)
        control.crossing_page.show_advanced_edges(True)
        fixture.settle(control.window)
        self.assertIs(control.crossing_tool.view.window(), control.window)
        self.assertFalse(control.crossing_tool.view.isHiddenOrHasHiddenAncestor())
        for _value, cell, words in control.crossing_tool.cells:
            if cell.isHiddenOrHasHiddenAncestor():
                continue
            longest = max(widgets.attributed(word, widgets.theme.TYPE['small'], 600).size().width
                          for word in words.text.split())
            self.assertGreaterEqual(words.view.bounds().size.width + 1, longest, words.text)

    def test_every_page_has_safe_control_edges(self):
        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control.settings_store._cache['crossing_desk']['on']['value'] = True
        control._refresh_crossing_tool_visibility()
        clearance = getattr(tokens, 'CONTROL_EDGE_CLEARANCE', 12)
        self.assertTrue(set(fixture.kvm_bridge_app.pages.KEYS).issubset(control.pages))
        records, failures, pages = [], [], set()
        for dark in (False, True):
            control._apply_appearance('dark' if dark else 'light')
            for width in (640, 900):
                control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                for page in control.pages:
                    control._select_page(page)
                    self.assertEqual(control.page, page)
                    pages.add(page)
                    for state in page_states(control, page):
                        fixture.settle(control.window)
                        measured = list(measure(control, page, width, dark, state))
                        records.extend(measured)
                        for row in measured:
                            edges = row['edges']
                            if row['overview_panel']:
                                # Overview rows take an 8-point inset below the 650-point compact width.
                                side = 8 if width < 650 else tokens.GROUPED['option_inset']
                                if min(edges[::2]) < side or min(edges[1::2]) < 2:
                                    failures.append(row)
                            elif row['compact_overview']:
                                if row['padded_link']:
                                    min_leading = tokens.CARD_PADDING - highlight_style.COMPACT_LINK_INSETS[1] - 0.5
                                    if (edges[0] < min_leading or edges[2] < 8 or min(edges[1::2]) < 4
                                            or row['text_leading'] < tokens.CARD_PADDING - 0.5):
                                        failures.append(row)
                                elif min(edges[::2]) < 8 or min(edges[1::2]) < 4:
                                    failures.append(row)
                            elif min(edges) < clearance:
                                failures.append(row)
                        if (os.environ.get('CARDINSET_OUT') and os.environ.get('CARDINSET_CAPTURE') == '1'
                                and page in ('crossing', 'design', 'features', 'mobile') and state != 'vm-screen'):
                            name = f'mac-{page}-{state}-{width}-{"dark" if dark else "light"}.png'
                            Path(os.environ['CARDINSET_OUT'], name).write_bytes(
                                fixture.capture(control.window.contentView()))
        out = os.environ.get('CARDINSET_OUT')
        if out:
            Path(out, 'geometry.json').write_text(json.dumps(dict(pages=sorted(pages),
                controls=len(records), failures=failures, records=records), indent=2))
        self.assertGreater(len(pages), 6)
        self.assertGreater(len(records), 100)
        self.assertEqual(len(failures), 0, json.dumps(failures, indent=2))
