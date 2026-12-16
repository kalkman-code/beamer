"""Native frame and card occupancy acceptance for every settings page."""
import json
import os
from pathlib import Path
import unittest

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractButton, QBoxLayout, QComboBox, QFrame, QLabel, QLayout, QLineEdit, QSlider,
                               QVBoxLayout, QWidget)
import test_complayout as previous
import widgets
import tokens
import effect_library
import feature_ledger
from grouped_settings import OptionRow, _DisclosureHeader
from core.row_descriptions import SETTINGS_ROW_HEIGHT, STATE_PILL_SIZE


def visible(widget):
    return widget.isVisible() and widget.height() > 0


def painted_state_pill(view):
    owner = view.parentWidget()
    while owner is not None and not isinstance(owner, OptionRow):
        owner = owner.parentWidget()
    if owner is None or getattr(owner, 'control_pill', None) is not view:
        return False
    control = owner.control
    if control is None or not view.isAncestorOf(control):
        return False
    rect = control.rect().translated(control.mapTo(view, QPoint()))
    return (view.size().toTuple() == STATE_PILL_SIZE and rect.width() > 0 and rect.height() > 0
            and view.contentsRect().contains(rect))


def leaves(widget, interactive=False):
    if not visible(widget):
        return []
    if not interactive and painted_state_pill(widget):
        return [widget]
    if isinstance(widget, (QAbstractButton, QComboBox, QSlider)):
        return [widget]
    if isinstance(widget, QLabel):
        return [] if interactive or not widget.text() and widget.pixmap().isNull() else [widget]
    if (not interactive and not type(widget).__module__.startswith('PySide6')
            and 'paintEvent' in type(widget).__dict__
            and not isinstance(widget, (widgets.FormRow, _DisclosureHeader))):
        return [widget]
    children = widget.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
    if not children and not interactive and widget.height() > 0 and widget.width() > 0:
        return [widget]
    return [leaf for child in children for leaf in leaves(child, interactive)]


def fills_to_taller_neighbour(view, page):
    """A card's last row deliberately takes the spare height so the card shares its bottom edge with a
    taller card in the same grid row; that row's height is then the neighbour's, not empty padding."""
    card = view.parentWidget()
    while card is not None and not hasattr(card, 'last_item'):
        card = card.parentWidget()
    last = getattr(card, 'last_item', None)
    if last is None or not (last is view or last.isAncestorOf(view)):
        return False
    grid = getattr(page, 'quick_grid', None)
    index = grid.indexOf(card) if grid is not None else -1
    if index < 0:
        return False
    row = grid.getItemPosition(index)[0]
    bottom = card.mapTo(page, QPoint(0, card.height())).y()
    return any(other is not card and visible(other) and grid.indexOf(other) >= 0
               and grid.getItemPosition(grid.indexOf(other))[0] == row
               and hasattr(other, 'last_item')
               and other.mapTo(page, QPoint(0, other.height())).y() == bottom
               and other.sizeHint().height() >= card.height()
               for other in page.groups.values())


def natural_layout_height(view):
    layout = view.layout()
    return max(0, layout.totalHeightForWidth(view.width()) if layout.hasHeightForWidth()
               else layout.totalSizeHint().height())


def layout_padding(card):
    layouts = [view.layout() for view in (card, *card.findChildren(QWidget))
               if visible(view) and view.layout() is not None]
    while layouts:
        layout = layouts.pop()
        owner = layout.parentWidget()
        rect = layout.geometry()
        if owner is None or not visible(owner) or not owner.rect().contains(rect):
            continue
        offset = owner.mapTo(card, QPoint()).y()
        margins = layout.contentsMargins()
        yield offset + rect.top(), offset + min(rect.bottom() + 1, rect.top() + margins.top())
        yield offset + max(rect.top(), rect.bottom() + 1 - margins.bottom()), offset + rect.bottom() + 1
        # Reach nested layouts as the layout's QObject children. A wrapper made from QLayoutItem.layout()
        # corrupted the heap on Windows when the window was deleted (0xC0000374 in ~QBoxLayout).
        layouts.extend(child for child in layout.children() if isinstance(child, QLayout))
        previous = None
        vertical = isinstance(layout, QBoxLayout) and layout.direction() in (
            QBoxLayout.Direction.TopToBottom, QBoxLayout.Direction.BottomToTop)
        for index in range(layout.count()):
            item = layout.itemAt(index)
            # A stretch or spacer does not declare padding between occupied controls.
            if not vertical or item.isEmpty() or item.spacerItem() is not None:
                previous = None
                continue
            current = item.geometry()
            if not rect.contains(current):
                previous = None
                continue
            if previous is not None and layout.spacing() > 0:
                first, second = sorted((previous, current), key=lambda value: value.top())
                start = first.bottom() + 1
                end = min(second.top(), start + layout.spacing())
                if end > start:
                    yield offset + start, offset + end
            previous = current


def band_metrics(card):
    if not type(card).__module__.startswith('PySide6') and 'paintEvent' in type(card).__dict__:
        return dict(gaps=[0], raw_gaps=[0], height_excess=[])
    intervals = []
    for child in card.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
        for leaf in leaves(child):
            y = leaf.mapTo(card, QPoint()).y()
            intervals.append((max(0, y), min(card.height(), y + leaf.height())))
    end, gaps = 0, []
    for first, last in sorted(intervals):
        if first > end:
            gaps.append([(end, first)])
        end = max(end, last)
    if card.height() > end:
        gaps.append([(end, card.height())])
    raw_gaps = [sum(last - first for first, last in parts) for parts in gaps]
    # Subtract the actual declared strips, not a budget usable elsewhere in the card.
    # Repeated/nested strips cannot be spent twice because their intervals are removed.
    for top, bottom in layout_padding(card):
        for parts in gaps:
            for index in range(len(parts) - 1, -1, -1):
                first, last = parts[index]
                start, end = max(first, top, 0), min(last, bottom, card.height())
                if end > start:
                    parts[index:index + 1] = ([(first, start)] if first < start else []) + (
                        [(end, last)] if end < last else [])
    excess, allowances = [], []
    rows = ([card] if isinstance(card, OptionRow) else []) + card.findChildren(OptionRow)
    for row in rows:
        if not visible(row):
            continue
        owners = [('row', row)]
        if visible(row.header):
            owners.append(('header', row.header))
        for kind, owner in owners:
            natural = natural_layout_height(owner)
            # The administrator row reserves more room for its two-line heading.
            authored = 64 if row.title.text() in ("Control administrator windows", "Run Beamer as administrator") else SETTINGS_ROW_HEIGHT
            required = max(authored, natural)
            if owner.height() > required:
                excess.append(dict(kind=kind, title=row.title.text(), actual=owner.height(),
                                   natural=natural, authored=authored,
                                   excess=owner.height() - required))
            slack = max(0, authored - natural)
            if slack:
                top = owner.mapTo(card, QPoint()).y()
                allowances.append([top, top + owner.height(), slack])
    # Spend only the independently authored floor, inside its own row/header. Padding
    # already admitted by the original guard does not consume that finite allowance.
    for top, bottom, budget in allowances:
        for parts in sorted(gaps, key=lambda value: sum(b - a for a, b in value), reverse=True):
            spare = max(0, sum(b - a for a, b in parts) - tokens.CARD_PADDING - 1)
            for index in range(len(parts) - 1, -1, -1):
                first, last = parts[index]
                limit = min(last, bottom)
                take = min(budget, spare, max(0, limit - max(first, top)))
                if take <= 0:
                    continue
                cut = limit - take
                parts[index:index + 1] = ([(first, cut)] if first < cut else []) + (
                    [(limit, last)] if limit < last else [])
                budget -= take
                spare -= take
    return dict(gaps=[sum(last - first for first, last in parts) for parts in gaps] or [0],
                raw_gaps=raw_gaps or [0], height_excess=excess)


def bands(card):
    return band_metrics(card)['gaps']


class Complayout2QtTests(unittest.TestCase):
    setUpClass = previous.ComplayoutQtTests.__dict__['setUpClass']
    setUp = previous.ComplayoutQtTests.setUp
    dispose = previous.ComplayoutQtTests.dispose

    def test_all_pages_reject_single_control_frames_and_empty_card_bands(self):
        # Evidence is optional, as in test_complayout: the checks below run without it.
        output = os.environ.get('COMPLAYOUT2_OUT')
        output = Path(output) if output else None
        records, failures = [], []
        keys = [key for key, _title, _purpose in previous.pages_win.PAGES]
        if 'parity' in self.window._page_indexes and 'parity' not in keys:
            keys.append('parity')
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (480, 640, 900):
                self.window.resize(width, 640)
                for key in keys:
                    self.window._select_page(key)
                    previous.settle(self.app)
                    scroll, page = previous.page_document(self.window)
                    if scroll:
                        scroll.verticalScrollBar().setValue(0)
                        previous.settle(self.app)
                    framed, blank, rows, overlaps, state_pills, inline_controls = [], [], [], [], [], []
                    for view in page.findChildren(QWidget):
                        if not visible(view) or isinstance(view, (QAbstractButton, QComboBox)):
                            continue
                        children = [child for child in view.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly) if visible(child)]
                        bordered = isinstance(view, QFrame) and view.frameWidth() > 0
                        wrapper = len(children) == 1 and len(leaves(children[0])) == 1
                        owner = view.parentWidget()
                        while owner is not None and not isinstance(owner, OptionRow):
                            owner = owner.parentWidget()
                        if isinstance(owner, OptionRow) and getattr(owner, 'control_pill', None) is view:
                            rect = owner.control.rect().translated(owner.control.mapTo(view, QPoint()))
                            if (not view.isAncestorOf(owner.control)
                                    or (view.width(), view.height()) != STATE_PILL_SIZE
                                    or rect.width() <= 0 or rect.height() <= 0
                                    or not view.contentsRect().contains(rect)):
                                framed.append(dict(problem='fixed state pill has an invalid control boundary',
                                    type=type(owner.control).__name__, title=owner.title.text(),
                                    pill=view.contentsRect().getRect(), control=rect.getRect(),
                                    minimum=owner.control.minimumSize().toTuple(), maximum=owner.control.maximumSize().toTuple()))
                            state_pills.append(dict(size=[view.width(), view.height()], control=rect.getRect()))
                            continue
                        if (view.property('vernier') == 'well' or bordered and wrapper) and len(leaves(view, True)) == 1:
                            framed.append(dict(type=type(view).__name__, control=type(leaves(view, True)[0]).__name__))
                        if view.property('vernier') in ('module', 'card'):
                            metrics = band_metrics(view)
                            gaps = metrics['gaps']
                            if ((max(gaps, default=0) > tokens.CARD_PADDING + 1 or metrics['height_excess'])
                                    and not fills_to_taller_neighbour(view, page)):
                                content = [dict(type=type(leaf).__name__, text=leaf.text() if isinstance(leaf, QLabel) else '',
                                                y=leaf.mapTo(view, QPoint()).y(), height=leaf.height())
                                           for child in view.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly) for leaf in leaves(child)]
                                blank.append(dict(type=type(view).__name__, rect=[view.x(), view.y(), view.width(), view.height()],
                                                  **metrics, content=content))
                    for row in page.findChildren(OptionRow):
                        control = row.control
                        if not visible(row) or control is None or not visible(control):
                            continue
                        rect = control.rect().translated(control.mapTo(row.header, QPoint()))
                        inline = dict(title=row.title.text(), control=rect.getRect(),
                                      header=row.header.contentsRect().getRect())
                        inline_controls.append(inline)
                        if control.parentWidget() is not row.header or not row.header.contentsRect().contains(rect):
                            rows.append(dict(problem='grouped control must sit bare inside its header', **inline))
                    for row in page.findChildren(widgets.FormRow):
                        if not visible(row) or not isinstance(row.control, QAbstractButton):
                            continue
                        value = row.holder.geometry()
                        reading = row.reading.geometry()
                        if (abs(value.center().y() - reading.center().y()) > 1
                                or reading.right() >= value.left()
                                or abs(value.right() + 1 - row._header.width()) > 1):
                            rows.append(dict(label=row.heading.text(), value=value.getRect(), reading=reading.getRect()))
                    interactive = [view for view in page.findChildren(QWidget)
                                   if visible(view) and isinstance(view, (QAbstractButton, QComboBox, QLineEdit, QSlider))]
                    rects = []
                    for view in interactive:
                        rect = view.rect()
                        rect.moveTopLeft(view.mapTo(page, QPoint()))
                        rects.append((view, rect))
                    for index, (first, a) in enumerate(rects):
                        for second, b in rects[index + 1:]:
                            if first.isAncestorOf(second) or second.isAncestorOf(first):
                                continue
                            if (first.parentWidget() is second.parentWidget()
                                    and {type(first), type(second)} == {effect_library._FamilyButton, effect_library._StarButton}
                                    and first.family == second.family):
                                # The favourite target is deliberately inset over its own design tile.
                                continue
                            overlap = a.intersected(b)
                            if overlap.width() > 1 and overlap.height() > 1:
                                overlaps.append(dict(first=first.accessibleName() or type(first).__name__,
                                                     second=second.accessibleName() or type(second).__name__,
                                                     a=a.getRect(), b=b.getRect()))
                    record = dict(page=key, appearance=appearance, width=width, framed=framed, bands=blank, rows=rows,
                                  overlaps=overlaps, state_pills=state_pills, inline_controls=inline_controls)
                    records.append(record)
                    if framed or blank or rows or overlaps:
                        failures.append(record)
                    if output is not None and os.environ.get('COMPLAYOUT2_CAPTURE') == '1':
                        stem = f'qt-{key}-{appearance}-{width}'
                        self.assertTrue(previous.capture_document(page).save(str(output / f'{stem}-page.png')))
                        self.assertTrue(self.window.grab().save(str(output / f'{stem}-viewport.png')))
        if output is not None:
            output.mkdir(parents=True, exist_ok=True)
            (output / 'qt-geometry.json').write_text(json.dumps(dict(records=records, failures=failures), indent=2), encoding='utf-8')
        self.assertGreater(sum(len(record['inline_controls']) for record in records), 0)
        self.assertEqual([], failures, json.dumps(failures[:8], indent=2))

    test_computer_row_actions_keep_their_existing_callbacks = previous.ComplayoutQtTests.test_computer_row_actions_keep_their_existing_callbacks
    test_one_and_five_computers_fit_each_card = previous.ComplayoutQtTests.test_one_and_five_computers_fit_each_card

    def test_frame_rate_keeps_its_natural_height_after_narrow_and_wide_reflow(self):
        self.window._select_page('design')
        row = self.window.settings_destinations['design', 'frame-rate'][0]
        menu = self.window.frame_rate_choice.view
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (480, 640, 900, 640, 480):
                with self.subTest(appearance=appearance, width=width):
                    self.window.resize(width, 640)
                    previous.settle(self.app)
                    self.assertTrue(menu.isVisibleTo(row))
                    self.assertTrue(row.rect().contains(menu.geometry()))
                    self.assertLessEqual(row.height(), menu.sizeHint().height() + 2)

    def test_machine_cards_keep_toggles_in_rows_and_only_actions_in_one_strip(self):
        """A mixed strip fails if its picker, buttons and labelled toggles wrap unevenly."""
        import machines_win
        failures = []
        for key in ('computers', 'mobile'):
            self.window._select_page(key)
            if key == 'computers':
                for row in self.window.machines.rows.values():
                    row.more.set_open(True)
                QTest.qWait(250)
            for width in (640, 900):
                self.window.resize(width, 640)
                previous.settle(self.app)
                _scroll, page = previous.page_document(self.window)
                for row in page.findChildren(machines_win.PeerRow):
                    if not visible(row):
                        continue
                    where = dict(page=key, width=width, card=row.name.text())
                    for switch in row.findChildren(QAbstractButton):
                        if not visible(switch) or not isinstance(switch, widgets.Switch):
                            continue
                        if switch in row.context_switches.values():
                            self.assertTrue(row.context_group.isAncestorOf(switch))
                            self.assertTrue(switch.text())
                            self.assertGreaterEqual(switch.width(), switch.minimumSizeHint().width())
                            continue
                        owner = switch.parentWidget()
                        while owner is not None and owner is not row and not isinstance(owner, (widgets.FormRow, OptionRow)):
                            owner = owner.parentWidget()
                        if not isinstance(owner, (widgets.FormRow, OptionRow)):
                            failures.append(dict(where, problem='toggle outside a label-left row',
                                                 control=switch.accessibleName() or switch.text()))
                        elif isinstance(owner, OptionRow):
                            self.assertIs(owner.control, switch)
                            self.assertTrue(owner.title.text())
                            self.assertTrue(owner.title.isVisible())
                    header = [button for button in row.findChildren(QAbstractButton) if visible(button)
                              and abs(button.mapTo(row, QPoint()).y() + button.height() / 2
                                      - row.name.mapTo(row, QPoint()).y() - row.name.height() / 2) <= 4]
                    # A computer card keeps Remove beside Rename; a phone card keeps it in its strip.
                    computer = getattr(row, '_computer_actions', None) is not None
                    allowed = [row.rename_button] + ([row.remove_button] if computer else [])
                    extra = [button.accessibleName() or button.text() for button in header if button not in allowed]
                    if extra:
                        failures.append(dict(where, problem='header holds more than its own actions', controls=extra))
                    if computer and row.remove_button not in header:
                        failures.append(dict(where, problem='Remove is not beside Rename'))
                    strip = getattr(row, '_computer_actions', None) or getattr(row, '_phone_actions', None)
                    if strip is None or not visible(strip):
                        failures.append(dict(where, problem='expected one actions strip'))
                        continue
                    shown = [button for button in strip.findChildren(QWidget)
                             if visible(button) and isinstance(button, (QAbstractButton, QComboBox))]
                    if any(isinstance(button, widgets.Switch) for button in shown):
                        failures.append(dict(where, problem='toggle inside the actions strip'))
                    middles = {round(button.mapTo(strip, QPoint()).y() + button.height() / 2) for button in shown}
                    if key == 'computers' and width == 900 and max(middles) - min(middles) > 3:
                        failures.append(dict(where, problem='actions not on one line at 900', lines=sorted(middles)))
                    last = max(shown, key=lambda button: (button.mapTo(strip, QPoint()).y(), button.mapTo(strip, QPoint()).x()))
                    if computer:
                        continue
                    if last is not row.remove_button:
                        failures.append(dict(where, problem='Remove is not last', last=last.text()))
                    elif abs(row.remove_button.mapTo(strip, QPoint()).x() + row.remove_button.width() - strip.width()) > 1:
                        failures.append(dict(where, problem='Remove not separated on the trailing edge'))
        self.assertEqual([], failures, json.dumps(failures, indent=2))

    def test_card_band_guard_rejects_an_unlabelled_empty_band(self):
        probe = QFrame()
        probe.resize(120, 140)
        child = QLabel('Synthetic content', probe)
        child.setGeometry(0, 60, 120, 20)
        probe.show()
        previous.settle(self.app)
        try:
            self.assertGreater(max(bands(probe)), tokens.CARD_PADDING)
            child.setGeometry(0, 0, 120, 140)
            self.assertEqual(max(bands(probe)), 0)
        finally:
            probe.close()
        padded = QFrame()
        padded.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        padded.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.addCleanup(padded.deleteLater)
        self.addCleanup(padded.close)
        outer = QVBoxLayout(padded)
        outer.setContentsMargins(0, 14, 0, 14)
        outer.setSpacing(0)
        content = QWidget()
        inner = QVBoxLayout(content)
        inner.setContentsMargins(0, 14, 0, 14)
        inner.setSpacing(0)
        label = QLabel('Synthetic content')
        label.setFixedHeight(20)
        inner.addWidget(label)
        outer.addWidget(content)
        padded.resize(120, 76)
        padded.show()
        previous.settle(self.app)
        declared = band_metrics(padded)
        self.assertEqual(max(declared['raw_gaps']), 28, declared)
        self.assertEqual(max(declared['gaps']), 0, declared)
        inner.insertStretch(0, 1)
        padded.resize(120, 160)
        previous.settle(self.app)
        stretched = band_metrics(padded)
        self.assertGreater(max(stretched['gaps']), tokens.CARD_PADDING + 1, stretched)

    def test_grouped_band_guard_rejects_height_beyond_the_authored_minimum(self):
        probe = OptionRow('Synthetic setting', widgets.Switch(''))
        probe.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        probe.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.addCleanup(probe.deleteLater)
        self.addCleanup(probe.close)
        probe.resize(640, SETTINGS_ROW_HEIGHT)
        probe.show()
        previous.settle(self.app)
        self.assertIs(probe.control.parentWidget(), probe.header)
        natural = max(SETTINGS_ROW_HEIGHT, natural_layout_height(probe))
        probe.resize(640, natural)
        previous.settle(self.app)
        compact = band_metrics(probe)
        self.assertEqual(compact['height_excess'], [], compact)
        self.assertLessEqual(max(compact['gaps']), tokens.CARD_PADDING + 1, compact)
        probe.resize(640, natural + 64)
        previous.settle(self.app)
        expanded = band_metrics(probe)
        row = next(item for item in expanded['height_excess'] if item['kind'] == 'row')
        self.assertEqual(row['excess'], 64, expanded)
        self.assertLessEqual(max(expanded['gaps']), tokens.CARD_PADDING + 1, expanded)
        self.assertTrue(expanded['height_excess'], expanded)

    def test_empty_note_updates_preserve_an_explicitly_hidden_source(self):
        automatic = widgets.label('', 'note')
        automatic.setText('Visible feedback')
        self.assertFalse(automatic.isHidden())
        automatic.setText('')
        self.assertTrue(automatic.isHidden())
        source = widgets.label('', 'note')
        source.hide()
        source.setText('Kept for the copied summary')
        self.assertTrue(source.isHidden())

    def test_retired_native_index_header_is_hidden_before_deferred_delete(self):
        controls = QWidget()
        layout = QVBoxLayout(controls)
        control = widgets.Switch('Synthetic setting')
        layout.addWidget(control)
        capability = feature_ledger.Capability('synthetic', 'Synthetic setting', controls,
            lambda: 'Off', 'This computer', 'Choose the setting.', 'app', lambda: '')
        ledger = feature_ledger.CapabilityLedgerPage(None, [('Settings', [capability])], always_open=True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.addCleanup(ledger.deleteLater)
        self.addCleanup(ledger.close)
        ledger.resize(640, 480)
        ledger.show()
        previous.settle(self.app)
        item, slot = next(iter(ledger._inline_controls.items()))
        header = slot[0]
        self.assertIs(ledger.register.itemWidget(item, 0), header)
        self.assertTrue(header.isAncestorOf(control))
        self.assertTrue(header.isVisibleTo(ledger.register))
        ledger._restore_inline(item)
        self.assertTrue(header.isHidden(), 'A removed index widget must stop painting in the same event turn')
        self.assertIs(control.parentWidget(), controls)

    def test_computer_three_zones_and_group_order(self):
        self.window._select_page('computers')
        for row in self.window.machines.rows.values():
            row.more.set_open(True)
        for width in (480, 640, 900):
            self.window.resize(width, 640)
            previous.settle(self.app)
            for row in self.window.machines.rows.values():
                self.assertTrue(hasattr(row, 'facts'), 'Computer facts must occupy their own text line')
                self.assertTrue(row.facts.isVisible())
                self.assertIn(str(row._entry['port']), row.facts.text())
                row.set_response_metrics(7, 9, 1)
                row.set_disk_usage('Synthetic disk · 10 GB free')
                self.assertIn('7 ms', row.response_metrics.text())
                self.assertIn('Synthetic disk', row.disk.text())
                self.assertTrue(row.response_metrics.isVisible())
                self.assertTrue(row.disk.isVisible())
                self.assertFalse(row.where.isVisible())
                self.assertFalse(row.state_pill.isVisible())
                self.assertTrue(row._toggles.isAncestorOf(row.direction_choice))
                for switch in (row.in_use, row.pin_address, row.left_out):
                    self.assertTrue(row._toggles.isAncestorOf(switch))
                flow = row._computer_actions.layout()
                self.assertTrue(row._name_line.isAncestorOf(row.remove_button))
                for group in (flow.itemAt(index).widget() for index in range(flow.count())
                              if not flow.itemAt(index).widget().isHidden()):
                    self.assertLessEqual(group.x() + group.width(), row._computer_actions.width())
                name = row.name.mapTo(row, QPoint())
                rename = row.rename_button.mapTo(row, QPoint())
                self.assertLessEqual(abs(name.y() + row.name.height() / 2 - rename.y() - row.rename_button.height() / 2), 1)
