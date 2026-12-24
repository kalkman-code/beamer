"""Guard the actual frame prohibition and empty card bands, not well padding."""
import json
import os
from pathlib import Path
import unittest

import objc
from core.row_descriptions import SETTINGS_ROW_HEIGHT
from core.tests.phone_features import phone_features
from mac_app.tests import test_complayout as previous
from mac_app.tests import design_offscreen as fixture
from mac_app.tests.render_output import output_dir
from diagram import AtlasCanvas
from grouped_settings import OptionRow

AppKit, widgets = previous.AppKit, previous.widgets


def visible(view):
    return not view.isHiddenOrHasHiddenAncestor() and view.bounds().size.height > 0


def controls(view):
    if not visible(view):
        return []
    if ((isinstance(view, widgets.Pressable) and view.accessibilityRole() != AppKit.NSAccessibilityGroupRole)
            or isinstance(view, (AppKit.NSButton, AppKit.NSSlider, AppKit.NSTextView))):
        return [view]
    if isinstance(view, AppKit.NSTextField) and view.isEditable():
        return [view]
    return [item for child in view.subviews() for item in controls(child)]


def occupied(view):
    if not visible(view):
        return []
    if (isinstance(view, (widgets.Pressable, AppKit.NSControl, AppKit.NSTextView, AppKit.NSImageView, AtlasCanvas))
            or any('drawRect_' in base.__dict__ for base in type(view).__mro__ if base.__module__ not in ('AppKit', 'Foundation'))
            or not view.subviews() and 0 < view.bounds().size.height <= 2 and view.layer() is not None
            and view.layer().backgroundColor() is not None
            or not view.subviews() and view.layer() is not None and bool(view.layer().sublayers())):
        if isinstance(view, AppKit.NSTextField) and not view.isEditable() and not view.stringValue():
            return []
        return [view]
    return [item for child in view.subviews() for item in occupied(child)]


def headed_section_card(view):
    """A grouped section's own card, named by the visible section heading just above it. Since
    29-11-2026 every Design section keeps that card even round one control (Saved designs' surface,
    Shuffle styles and Window appearance without a repeated row title), so it is not a stray frame."""
    parent = view.superview()
    for container in (parent, parent.superview() if parent is not None else None):
        if not isinstance(container, AppKit.NSStackView):
            continue
        for sibling in container.arrangedSubviews():
            if sibling == view or view.isDescendantOf_(sibling):
                break
            if any(isinstance(leaf, AppKit.NSTextField) and visible(leaf) and leaf.stringValue()
                   and leaf.accessibilityRole() == "AXHeading"
                   for leaf in previous.walk(sibling)):
                return True
    return False


def span(view, root):
    rect = view.convertRect_toView_(view.bounds(), root)
    return rect.origin.y, AppKit.NSMaxY(rect)


def empty_intervals(intervals, height):
    end = 0
    for first, last in sorted(intervals):
        first, last = max(0, first), min(height, last)
        if last <= first:
            continue
        if first > end:
            yield end, first
        end = max(end, last)
    if end < height:
        yield end, height


def declared_padding(view, card, populated):
    if isinstance(view, AppKit.NSStackView) and (
            view.orientation() == AppKit.NSUserInterfaceLayoutOrientationVertical):
        arranged = [child for child in view.arrangedSubviews() if visible(child)]
        for first, second in zip(arranged, arranged[1:]):
            if first not in populated or second not in populated:
                continue
            gap = view.customSpacingAfterView_(first)
            if gap == AppKit.NSStackViewSpacingUseDefault:
                gap = view.spacing()
            before, after = sorted((span(first, card), span(second, card)))
            if 0 < gap < AppKit.NSStackViewSpacingUseDefault:
                yield before[1], min(after[0], before[1] + gap)

    children = set(view.subviews()) & populated
    outer = span(view, card)
    for pin in view.constraints():
        edge = pin.firstAttribute()
        if (edge not in (AppKit.NSLayoutAttributeTop, AppKit.NSLayoutAttributeBottom)
                or pin.secondAttribute() != edge or pin.relation() != AppKit.NSLayoutRelationEqual
                or pin.multiplier() != 1 or pin.constant() == 0):
            continue
        first, second = pin.firstItem(), pin.secondItem()
        if first != view and second != view:
            continue
        child = second if first == view else first
        if child not in children:
            continue
        inner = span(child, card)
        low_edge = (edge == AppKit.NSLayoutAttributeTop) == card.isFlipped()
        start, stop = (outer[0], inner[0]) if low_edge else (inner[1], outer[1])
        if abs(stop - start - abs(pin.constant())) <= 1:
            yield start, stop


def card_bands(card):
    leaves = [leaf for child in card.subviews() for leaf in occupied(child)]
    content = [span(leaf, card) for leaf in leaves]
    populated = set()
    for leaf in leaves:
        while leaf is not None and leaf not in populated:
            populated.add(leaf)
            if leaf == card:
                break
            leaf = leaf.superview()

    padding = []
    for nested in populated:
        metadata = widgets.view_metadata(nested)
        field = metadata.get('field_owner')
        # A prescribed row's centred content leaves deliberate space inside its 120pt extent.
        if (isinstance(field, widgets.FieldRow) and field.view is nested
                and hasattr(field, 'value_pill') and field.summary_editor is None
                and visible(field.words.view) and field.words.text.strip() and controls(field.control)
                and abs(nested.bounds().size.height - SETTINGS_ROW_HEIGHT) <= 1):
            padding.append(span(nested, card))
        row = metadata.get('list_row_owner')
        if isinstance(row, OptionRow) and row.line in populated:
            # The grouped header can centre its contents inside the authored floor.
            for floor in row.line.constraints():
                if (floor.firstItem() == row.line and floor.secondItem() is None
                        and floor.firstAttribute() == AppKit.NSLayoutAttributeHeight
                        and floor.relation() == AppKit.NSLayoutRelationGreaterThanOrEqual
                        and 0 < floor.constant() <= SETTINGS_ROW_HEIGHT
                        and row.line.bounds().size.height <= floor.constant() + 1):
                    padding.append(span(row.line, card))
                    break
        padding.extend(declared_padding(nested, card, populated))

    for nested in previous.walk(card):
        if nested == card or not visible(nested) or nested.layer() is None or nested.layer().borderWidth() <= 0:
            continue
        if isinstance(nested, (widgets.Pressable, AppKit.NSControl)):
            continue
        first, last = span(nested, card)
        content.extend(((first, first + 1), (last - 1, last)))
    height = card.bounds().size.height
    unexplained = tuple(empty_intervals(padding, height))
    return [sum(max(0, min(last, stop) - max(first, start)) for start, stop in unexplained)
            for first, last in empty_intervals(content, height)] or [0]


def tree_record(view, root):
    rect = view.convertRect_toView_(view.bounds(), root)
    metadata = vars(view) if type(view).__hasdict__ else {}
    return dict(type=type(view).__name__, text=str(view.stringValue()) if isinstance(view, AppKit.NSTextField) else str(view.accessibilityLabel() or ''),
                rect=fixture.rect_list(rect), fitting=[view.fittingSize().width, view.fittingSize().height],
                owner=type(metadata.get('owner')).__name__, children=[tree_record(child, root) for child in view.subviews() if visible(child)])


class Complayout2Tests(unittest.TestCase):
    make_window = previous.ComplayoutTests.make_window

    def test_all_pages_reject_single_control_frames_and_empty_card_bands(self):
        control = self.make_window(cleanup=self.addCleanup)
        records, failures = [], []
        output = output_dir('COMPLAYOUT2_OUT', self.addCleanup)
        for appearance in (('dark',) if os.environ.get('COMPLAYOUT2_FAST') else ('light', 'dark')):
            control._apply_appearance(appearance)
            for width in ((900,) if os.environ.get('COMPLAYOUT2_FAST') else (640, 900)):
                previous.set_size(control, width, 640)
                for page in control.pages:
                    control._select_page(page)
                    fixture.settle(control.window)
                    scroll = control.pages[page]
                    document = scroll.documentView()
                    wells, _ = previous.page_wells(document)
                    framed, rows = [], []
                    for view in previous.walk(document):
                        if not visible(view) or isinstance(view, (widgets.Pressable, AppKit.NSControl)):
                            continue
                        layer = view.layer()
                        if layer is None or layer.borderWidth() == 0:
                            continue
                        children = [child for child in view.subviews() if visible(child)]
                        lone = len(controls(view)) == 1
                        metadata = vars(view) if type(view).__hasdict__ else {}
                        captions = [leaf for leaf in previous.walk(view) if isinstance(leaf, AppKit.NSTextField)
                                    and visible(leaf) and not leaf.isEditable() and leaf.stringValue()]
                        if lone and not metadata.get('field_control') and not headed_section_card(view) and (view in wells or len(children) == 1 and len(occupied(children[0])) == 1 and len(captions) <= 1):
                            framed.append(dict(type=type(view).__name__, control=type(controls(view)[0]).__name__))
                    for view in previous.walk(document):
                        metadata = vars(view) if type(view).__hasdict__ else {}
                        owner = metadata.get('property_owner')
                        if owner is None or not visible(view):
                            continue
                        reading = owner.reading.convertRect_toView_(owner.reading.bounds(), view)
                        value = owner.value_pill.convertRect_toView_(owner.value_pill.bounds(), view)
                        if (abs(AppKit.NSMaxX(value) - view.bounds().size.width) > 1
                                or abs(AppKit.NSMidY(value) - AppKit.NSMidY(reading)) > 1
                                or AppKit.NSMaxX(reading) > value.origin.x + 1):
                            rows.append(dict(label=owner.words.text, reading=fixture.rect_list(reading), value=fixture.rect_list(value)))
                    bands = []
                    for view in previous.walk(document):
                        if visible(view) and widgets.is_card(view):
                            padding = float(objc.getAssociatedObject(view, widgets.CARD_PADDING_KEY))
                            gaps = card_bands(view)
                            if max(gaps, default=0) > padding + 1:
                                bands.append(dict(card=str(view.accessibilityLabel() or ''), rect=fixture.rect_list(view.convertRect_toView_(view.bounds(), document)),
                                                  gaps=gaps, padding=padding))
                    context = dict(page=page, appearance=appearance, width=width)
                    records.append(dict(**context, framed=framed, bands=bands, rows=rows))
                    if os.environ.get('COMPLAYOUT2_FAST'):
                        (output / f'mac-{page}-tree.json').write_text(json.dumps(tree_record(document, document), indent=2))
                    if framed or bands or rows:
                        failures.append(dict(**context, framed=framed, bands=bands, rows=rows))
                    if os.environ.get('COMPLAYOUT2_CAPTURE') == '1':
                        widgets.paint(document, 'ground')
                        stem = f'mac-{page}-{appearance}-{width}'
                        (output / f'{stem}-page.png').write_bytes(fixture.capture(document))
                        (output / f'{stem}-viewport.png').write_bytes(fixture.capture(control.window.contentView()))
        (output / 'mac-geometry.json').write_text(json.dumps(dict(records=records, failures=failures), indent=2))
        self.assertEqual([], failures, json.dumps(failures[:8], indent=2))

    def test_computer_three_zones_wrap_whole_groups_and_keep_header_actions_trailing(self):
        control = self.make_window(cleanup=self.addCleanup)
        control._select_page('computers')
        for more in control.panel.computer_more.values():
            more.set_open(True)
        for width in (640, 900):
            previous.set_size(control, width, 640)
            row = control.panel.list.arrangedSubviews()[0]
            body = row.subviews()[0]
            shown = [child for child in body.arrangedSubviews() if visible(child)]
            header = shown[0]
            more = next(iter(control.panel.computer_more.values()))
            details = more.well.rows[0].content_only
            detail_shown = [child for child in details.arrangedSubviews() if visible(child)]
            # The separate 'Change map size in Crossing' link left the card on 28-11-2026 (a2ba5215c);
            # Arrange in Crossing is the card's one link to the map. Details fold into More in 1.6.2.
            facts, arrange, _toggles, actions, *notes = detail_shown
            self.assertTrue(all(isinstance(note, AppKit.NSTextField) for note in notes),
                            [type(child).__name__ for child in detail_shown])
            self.assertIsInstance(facts, AppKit.NSStackView)
            self.assertIn('Arrange in Crossing', str(arrange.accessibilityLabel()))
            self.assertFalse(any('map size' in str(child.accessibilityLabel() or '') for child in detail_shown))
            rename = next(view for view in previous.walk(header) if isinstance(view, widgets.Pressable)
                          and 'Rename' in str(view.accessibilityLabel() or ''))
            remove = next(view for view in controls(header) if str(view.accessibilityLabel()).startswith('Forget '))
            self.assertEqual(rename.superview(), remove.superview())
            rename_rect = rename.convertRect_toView_(rename.bounds(), header)
            remove_rect = remove.convertRect_toView_(remove.bounds(), header)
            self.assertLessEqual(AppKit.NSMaxX(rename_rect), remove_rect.origin.x)
            self.assertAlmostEqual(AppKit.NSMidY(rename_rect), AppKit.NSMidY(remove_rect), delta=1)
            self.assertAlmostEqual(AppKit.NSMaxX(remove_rect), header.bounds().size.width, delta=1)
            self.assertTrue(any('port' in str(view.stringValue())
                                for view in facts.arrangedSubviews()
                                if isinstance(view, AppKit.NSTextField)))
            groups = list(actions.subviews())
            self.assertTrue(groups)
            for group in groups:
                rect = group.convertRect_toView_(group.bounds(), actions)
                self.assertGreaterEqual(rect.origin.x, -1)
                self.assertLessEqual(AppKit.NSMaxX(rect), actions.bounds().size.width + 1)
                children = [item for item in controls(group) if visible(item)]
                for first, second in zip(children, children[1:]):
                    # Native control frames can include asymmetric padding outside their alignment rects.
                    a, b = (
                        view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), group)
                        for view in (first, second)
                    )
                    self.assertAlmostEqual(AppKit.NSMidY(a), AppKit.NSMidY(b), delta=1)

    def test_machine_cards_keep_toggles_in_rows_and_only_actions_in_one_strip(self):
        """A mixed strip fails if its picker, buttons and labelled toggles wrap unevenly."""
        control = self.make_window(cleanup=self.addCleanup)
        failures = []
        def switch(view):
            return isinstance(view, widgets.Pressable) and view.accessibilityRole() == AppKit.NSAccessibilityCheckBoxRole
        def toggle_row(view):
            control = view
            while view is not None:
                row = widgets.view_metadata(view).get('list_row_owner')
                if isinstance(row, OptionRow) and row.control == control:
                    return row
                view = view.superview()
        for page, rows in (('computers', lambda: control.panel.list.arrangedSubviews()),
                           ('mobile', lambda: control.panel.phone_list.arrangedSubviews())):
            control._select_page(page)
            if page == 'computers':
                for more in control.panel.computer_more.values():
                    more.set_open(True)
            for width in (640, 900):
                previous.set_size(control, width, 640)
                for card in rows():
                    if not visible(card):
                        continue
                    where = dict(page=page, width=width, card=str(card.accessibilityLabel() or ''))
                    switches = [view for view in previous.walk(card) if visible(view) and switch(view)]
                    self.assertTrue(switches, where)
                    for view in switches:
                        row = toggle_row(view)
                        if row is None or not visible(row.title.view) or not row.title.text.strip():
                            failures.append(dict(where, problem='toggle outside a label-left row',
                                                 control=str(view.accessibilityLabel() or '')))
                            continue
                        reading = row.reading.convertRect_toView_(row.reading.bounds(), row.line)
                        value = view.convertRect_toView_(view.bounds(), row.line)
                        if (AppKit.NSMaxX(reading) > value.origin.x + 1
                                or abs(AppKit.NSMidY(reading) - AppKit.NSMidY(value)) > 1
                                or abs(AppKit.NSMaxX(value) - row.line.bounds().size.width) > 1):
                            failures.append(dict(where, problem='toggle does not align with its caption',
                                                 control=str(view.accessibilityLabel() or '')))
                    body = card.subviews()[0]
                    header = next(child for child in body.arrangedSubviews() if visible(child))
                    # Computer removal moved beside Rename in 4c197a443.
                    if page == 'computers':
                        labels = [str(view.accessibilityLabel() or '') for view in controls(header)]
                        self.assertEqual([label.partition(' ')[0] for label in labels], ['Rename', 'Forget'], where)
                    else:
                        extra = [str(view.accessibilityLabel() or type(view).__name__) for view in controls(header)
                                 if 'Rename' not in str(view.accessibilityLabel() or '')]
                        if extra:
                            failures.append(dict(where, problem='header holds more than Rename', controls=extra))
                    strips = [view for view in previous.walk(card) if visible(view)
                              and view.__class__.__name__ == '_ComputerActions']
                    if len(strips) != 1:
                        failures.append(dict(where, problem='expected one actions strip', count=len(strips)))
                        continue
                    strip = strips[0]
                    groups = [group for group in strip.subviews() if visible(group)]
                    tops = sorted({round(group.convertRect_toView_(group.bounds(), strip).origin.y
                                         + group.bounds().size.height / 2) for group in groups})
                    if page == 'computers' and width == 900 and len(tops) != 1:
                        failures.append(dict(where, problem='actions not on one line at 900', lines=tops))
                    self.assertTrue(groups, where)
                    if page == 'computers':
                        self.assertFalse(any(str(view.accessibilityLabel()).startswith('Remove ')
                                             for view in controls(strip)), where)
                        continue
                    last = groups[-1]
                    if 'Remove' not in str(last.accessibilityLabel() or ''):
                        failures.append(dict(where, problem='Remove is not last'))
                    elif abs(AppKit.NSMaxX(last.convertRect_toView_(last.bounds(), strip)) - strip.bounds().size.width) > 1:
                        failures.append(dict(where, problem='Remove not separated on the trailing edge'))
        self.assertEqual([], failures, json.dumps(failures[:12], indent=2))

    test_one_and_five_computers_fit_each_card = previous.ComplayoutTests.test_one_and_five_computers_keep_all_actions_inside_each_card

    def test_card_band_guard_rejects_an_unlabelled_empty_band(self):
        AppKit.NSApplication.sharedApplication()
        probe = widgets.card()
        probe.setFrame_(((0, 0), (120, 140)))
        child = widgets.Label('Synthetic content', 12).view
        probe.addSubview_(child)
        child.setFrame_(((0, 60), (120, 20)))
        self.assertGreater(max(card_bands(probe)), 16)
        child.setFrame_(((0, 0), (120, 140)))
        self.assertEqual(max(card_bands(probe)), 0)

    def test_card_band_guard_accepts_only_a_populated_prescribed_row(self):
        AppKit.NSApplication.sharedApplication()
        probe = widgets.card()
        probe.setFrame_(((0, 0), (432, SETTINGS_ROW_HEIGHT + 32)))
        switch = widgets.Switch('Synthetic setting', lambda _value: None)
        field = widgets.FieldRow('Synthetic setting', switch.view)
        field.set_balanced()
        probe.addSubview_(field.view)
        field.view.setFrame_(((16, 16), (400, SETTINGS_ROW_HEIGHT)))
        field.words.view.setFrame_(((0, 45), (180, 30)))
        switch.view.setFrame_(((356, 45), (44, 30)))
        self.assertLessEqual(max(card_bands(probe)), 16)
        self.assertNotEqual(occupied(field.view), [field.view])
        field.words.view.setHidden_(True)
        self.assertGreater(max(card_bands(probe)), 16)
        field.words.view.setHidden_(False)
        field.view.setFrame_(((16, 16), (400, SETTINGS_ROW_HEIGHT + 60)))
        probe.setFrame_(((0, 0), (432, SETTINGS_ROW_HEIGHT + 92)))
        self.assertGreater(max(card_bands(probe)), 16)

    def test_rename_and_permissions_keep_native_events(self):
        self.enterContext(phone_features())
        control = self.make_window(cleanup=self.addCleanup)
        def save_context(token, **choices):
            peer = next(peer for peer in control.controller.book.peers() if peer['token'] == token)
            control.settings_store.set_peer_desktop_context(peer['id'], **choices)
        control.desktop_context_handler = save_context
        control.settings_store.save_settings.side_effect = lambda value: setattr(control.settings_store, '_cache', value)
        control._select_page('computers')
        callback = unittest.mock.Mock()
        control.panel._begin_rename = callback
        row = control.panel.list.arrangedSubviews()[0]
        rename = next(view for view in previous.walk(row) if isinstance(view, widgets.Pressable)
                      and 'Rename' in str(view.accessibilityLabel() or ''))
        previous.click(rename)
        callback.assert_called_once()
        control._select_page('mobile')
        def find(field):
            fixture.settle(control.window)
            return next(view for view in previous.walk(control.panel.phone_list)
                        if (vars(view) if type(view).__hasdict__ else {}).get('focus_id', ('', ''))[1] == field)
        master = find('context_enabled')
        master_owner = master.callback.__self__
        original_master = master_owner.value
        if not original_master:
            previous.click(master)
        for field in ('context_window_titles', 'context_media', 'context_presentation', 'context_notes'):
            if field == 'context_notes' and not find('context_presentation').callback.__self__.value:
                previous.click(find('context_presentation'))
            switch = find(field)
            owner = switch.callback.__self__
            before = owner.value
            previous.click(switch)
            self.assertEqual(find(field).callback.__self__.value, not before,
                             (field, find(field).callback.__self__.enabled,
                              [peer.get('desktop_context') for peer in control.settings_store.current()['peers'] if peer.get('port') == 0]))
            previous.click(find(field))
            self.assertEqual(find(field).callback.__self__.value, before)
        if not original_master:
            previous.click(find('context_enabled'))
