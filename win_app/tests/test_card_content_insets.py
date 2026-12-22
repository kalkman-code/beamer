"""The shared Qt renderer gives card text and controls the same edge clearance."""
import json
import os
import re
from pathlib import Path
import unittest

import test_complayout as fixture
from test_card_insets import page_states as crossing_states
from PySide6.QtCore import QPoint, Qt
from grouped_settings import OptionRow, SectionPanel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QWidget, QLabel, QAbstractButton, QComboBox, QAbstractSpinBox,
                              QLineEdit, QSlider, QPlainTextEdit, QTextEdit, QAbstractItemView,
                              QPushButton, QStyle, QStyleOptionButton)
import feature_ledger
import overview_page
import tokens
import widgets


def page_states(window, page):
    yield from crossing_states(window, page)
    if page == 'design':
        QTest.mouseClick(window.design_extra_button, Qt.MouseButton.LeftButton)
        assert window.design_extra_button.text() == 'Back to controls'
        yield 'additional'
        QTest.mouseClick(window.design_extra_button, Qt.MouseButton.LeftButton)
        assert window.design_extra_button.text() == 'Additional features'


def cards(document):
    for view in (document, *document.findChildren(QWidget)):
        if (isinstance(view, widgets.Card) and view.property('vernier') != 'plain'
                or view.property('vernier') in ('module', 'card')
                or view.property('grouped') == 'card'
                or isinstance(view, (feature_ledger._FlatCapabilityHeader, feature_ledger._InlineCapabilityRow))
                ) and view.isVisibleTo(document) and view.height() > 0:
            yield view
    for ledger in document.findChildren(feature_ledger.CapabilityLedgerPage):
        if not ledger.isVisibleTo(document):
            continue
        for item, capability in ledger._records:
            header = ledger.register.itemWidget(item, 0)
            if header is capability.controls and header.isVisibleTo(document):
                yield header


def content(root):
    kinds = (QLabel, QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QSlider,
             QPlainTextEdit, QTextEdit, QAbstractItemView, widgets._SegmentedView)
    def visit(view):
        if not view.isVisibleTo(root) or view.height() <= 0:
            return
        # An Overview link is a hover well set 8 px inside the card; its text is what takes the inset.
        if isinstance(view, kinds) and not isinstance(view, overview_page._Link):
            if not isinstance(view, QLabel) or view.text():
                yield view
            return
        for child in view.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            yield from visit(child)
    for child in root.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
        yield from visit(child)


def text_rect(view):
    """A settings link is a hover well that may reach into the card gutter; its text takes the inset."""
    if isinstance(view, QPushButton) and view.property('settings_link'):
        option = QStyleOptionButton()
        view.initStyleOption(option)
        return view.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, view)
    return view.rect()


def record(card, view, origin=None):
    boundary = origin if origin is not None else card
    rect = text_rect(view)
    point = view.mapTo(boundary, rect.topLeft())
    return dict(card=type(card).__name__, type=type(view).__name__,
                card_id=card.objectName(),
                text=view.text() if isinstance(view, (QLabel, QAbstractButton, QLineEdit)) else view.accessibleName(),
                left=point.x(), right=boundary.width() - point.x() - rect.width(),
                rect=[point.x(), point.y(), rect.width(), rect.height()], inset=tokens.CARD_PADDING)


def measurements(document):
    for card in cards(document):
        for view in content(card):
            yield record(card, view)
    # Flat headers and attached bodies are sibling index widgets, not a parent/child card.
    for ledger in document.findChildren(feature_ledger.CapabilityLedgerPage):
        for item, capability in ledger._records:
            header = ledger.register.itemWidget(item, 0)
            detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
            body = ledger._inline_detail_containers.get(detail)
            if header is None or body is None or not body.isVisibleTo(document):
                continue
            for view in content(body):
                row = record(body, view, ledger.register.viewport())
                row['left'] -= header.mapTo(ledger.register.viewport(), QPoint()).x()
                row['card'] = f'section:{capability.key}'
                yield row


def alignments(document):
    for ledger in document.findChildren(feature_ledger.CapabilityLedgerPage):
        for item, capability in ledger._records:
            header = ledger.register.itemWidget(item, 0)
            detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
            body = ledger._inline_detail_containers.get(detail)
            if header is None or body is None or not body.isVisibleTo(document):
                continue
            header_content, body_content = list(content(header)), list(content(body))
            if header_content and body_content:
                origin = header.mapTo(ledger.register.viewport(), QPoint()).x()
                left = lambda view: view.mapTo(ledger.register.viewport(), QPoint()).x() - origin
                yield dict(section=capability.key, header=min(map(left, header_content)), body=min(map(left, body_content)))


def readiness_anchors(window, page_key='readiness'):
    from grouped_settings import ChildWell, GroupCaption, OptionRow, SectionPanel

    page = window._page_ledgers[page_key]
    records = []
    for section in page.sections.values():
        if not isinstance(section, SectionPanel):
            continue
        key = next((key for key, candidate in page.sections.items() if candidate is section), '')
        records.append(dict(kind='section', name=key, text=section.title.text(),
                            left=section.title.mapTo(section, QPoint()).x(), expected=0))
        for row in section.rows:
            if isinstance(row, GroupCaption):
                records.append(dict(kind='card-caption', name=key, text=row.label.text(),
                                    left=row.label.mapTo(section, QPoint()).x(), expected=tokens.CARD_PADDING + 1))
            elif isinstance(row, OptionRow) and row.title.text():
                records.append(dict(kind='card-title', name=key, text=row.title.text(),
                                    left=row.title.mapTo(section, QPoint()).x(), expected=tokens.CARD_PADDING + 1))
        if key == 'settings-sharing':
            well = window.same_table
            for child in well.rows:
                for label in (child.title, child.description):
                    if label.text():
                        records.append(dict(kind='nested-text', name=key, text=label.text(),
                            left=label.mapTo(well, QPoint()).x(),
                            expected=tokens.CARD_PADDING + tokens.GROUPED['child_inset_win']))
    return records


class CardContentInsetsTests(unittest.TestCase):
    maxDiff = None
    setUpClass = fixture.ComplayoutQtTests.__dict__['setUpClass']
    setUp = fixture.ComplayoutQtTests.setUp
    dispose = fixture.ComplayoutQtTests.dispose

    def overview_measurements(self, width, *, connection_details=False):
        self.window._apply_appearance('light')
        self.window.resize(width, 860)
        button = self.window.sidebar._buttons.get('overview')
        QTest.mouseClick(button, Qt.MouseButton.LeftButton) if button is not None else self.window._select_page('overview')
        if connection_details and hasattr(self.window, 'overview_page'):
            self.window.settings_filter.navigate('computers', 'connection')
            QTest.qWait(250)
        fixture.settle(self.app)
        _scroll, document = fixture.page_document(self.window)
        return list(measurements(document))

    def assert_card_inset(self, records, name):
        self.assertTrue(records, name)
        failures = [row for row in records if row['left'] < tokens.CARD_PADDING]
        self.assertEqual(failures, [], name)

    def test_card_title_clearance_at_normal_and_large_text(self):
        output = os.environ.get('CARD_TITLE_RENDERS')
        failures = []
        self.window.resize(1300, 860)
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            stylesheet = self.window.styleSheet()
            self.assertRegex(stylesheet, r"font-size:\s*\d")
            for scale in (1, 2):
                # Scale font declarations alone. Device scaling would also enlarge the spacing.
                self.window.setStyleSheet(re.sub(
                    r'(font-size:\s*)(\d+(?:\.\d+)?)px',
                    lambda match: f'{match[1]}{float(match[2]) * scale:g}px', stylesheet))
                for page in self.window._page_indexes:
                    self.window._select_page(page)
                    count = 0
                    for state in page_states(self.window, page):
                        fixture.settle(self.app)
                        _scroll, document = fixture.page_document(self.window)
                        for card in document.findChildren(QWidget):
                            if isinstance(card, SectionPanel):
                                if card.property('grouped') != 'audio-section':
                                    continue  # Its title sits outside the individual row cards.
                                title, inset = card.title, tokens.GROUPED['option_inset']
                            elif isinstance(card, widgets.Module):
                                if card.property('vernier') != 'module':
                                    continue
                                title, inset = card.eyebrow, tokens.CARD_PADDING
                            elif isinstance(card, OptionRow):
                                if card.property('grouped') != 'card':
                                    continue
                                title, inset = card.title, tokens.CARD_PADDING
                            elif isinstance(card, (feature_ledger._FlatCapabilityHeader,
                                                   feature_ledger._InlineCapabilityRow)):
                                title = card.words.layout().itemAt(0).layout().itemAt(0).widget()
                                inset = tokens.CARD_PADDING
                            elif card.objectName() == 'overview-group-computers':
                                title, inset = card.title, overview_page.WORDS_INSET
                            else:
                                continue
                            if not title.text() or not title.isVisibleTo(document):
                                continue
                            count += 1
                            point = title.mapTo(card, title.contentsRect().topLeft())
                            if point.x() < inset or point.y() < tokens.GROUPED['title_gap']:
                                failures.append((page, state, appearance, scale, title.text(),
                                                 point.x(), point.y(), inset))
                        if output:
                            path = Path(output, f'{page}-{state}-{appearance}-{scale}x.png')
                            self.assertTrue(fixture.capture_document(document).save(str(path)))
                    if page == 'audio':
                        self.assertGreaterEqual(count, 1, 'The simplified Audio page must still measure a card title.')
            self.window.setStyleSheet(stylesheet)
        self.assertEqual(failures, [])


    def test_compact_option_rows_keep_the_card_inset(self):
        for width in (640, 1227):
            rows = [row for row in self.overview_measurements(width) if row['card'] == 'OptionRow']
            self.assert_card_inset(rows, f'Overview OptionRow at {width}')

    def test_overview_live_fields_keep_the_card_inset(self):
        rows = [row for row in self.overview_measurements(1227, connection_details=True)
                if row['card_id'].startswith('overview-field-')]
        self.assert_card_inset(rows, 'Overview live fields at 1227')

    def test_overview_node_status_keeps_the_card_inset(self):
        for width in (640, 1227):
            rows = [row for row in self.overview_measurements(width, connection_details=True)
                    if row['text'] == 'Waiting for an offer from a paired computer.']
            self.assert_card_inset(rows, f'Overview node status at {width}')

    def test_every_page_text_and_controls_share_the_card_inset(self):
        records, failures = [], []
        output = os.environ.get('LEFTINSET_OUT')
        renders = os.environ.get('LEFTINSET_RENDERS')
        keys = list(self.window._page_indexes)
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (640, 900, 1300):
                self.window.resize(width, 860)
                self.assertEqual(self.window.width(), width)
                for page in keys:
                    button = self.window.sidebar._buttons.get(page)
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton) if button is not None else self.window._select_page(page)
                    self.assertEqual(self.window._page, page)
                    if page == 'computers':
                        self.window.groups_more.set_open(True)
                        self.window.sharing_more.set_open(True)
                        self.window.connection_more.set_open(True)
                    for state in page_states(self.window, page):
                        fixture.settle(self.app)
                        _scroll, document = fixture.page_document(self.window)
                        measured = list(measurements(document))
                        context = dict(page=page, appearance=appearance, width=width, state=state)
                        aligned = list(alignments(document))
                        readiness = readiness_anchors(self.window, page) if page in ('readiness', 'computers') else []
                        records.append(dict(**context, cards=len(list(cards(document))), measurements=measured,
                                            alignments=aligned, readiness_anchors=readiness))
                        self.assertTrue(measured, context)
                        failures.extend(dict(**context, **row) for row in measured if row['left'] < row['inset'])
                        if renders:
                            stem = f'qt-{page}-{state}-{appearance}-{width}'
                            self.assertTrue(fixture.capture_document(document).save(str(Path(renders, stem + '-page.png'))))
                            self.assertTrue(self.window.grab().save(str(Path(renders, stem + '-viewport.png'))))
        if output:
            Path(output, 'geometry.json').write_text(json.dumps(dict(records=records, failures=failures), indent=2))
        self.assertEqual({row['page'] for row in records}, set(keys))
        for record in records:
            for aligned in record['alignments']:
                self.assertEqual(aligned['header'], tokens.CARD_PADDING, aligned)
                self.assertEqual(aligned['body'], aligned['header'], aligned)
        self.assertGreater(sum(len(row['measurements']) for row in records), 500)
        readiness_records = [row for row in records if row['page'] == 'readiness']
        self.assertEqual(len(readiness_records), 6)
        for record in readiness_records:
            anchors = record['readiness_anchors']
            self.assertEqual(len([row for row in anchors if row['kind'] == 'section']), 2)
            self.assertEqual(sum(row['kind'] == 'nested-text' for row in anchors), 0)
            for anchor in anchors:
                self.assertAlmostEqual(anchor['left'], anchor['expected'], delta=1,
                                       msg=f"{record['appearance']} {record['width']} {anchor}")
        self.assertEqual(len(failures), 0, json.dumps(failures[:12], indent=2))
        computer_records = [row for row in records if row['page'] == 'computers']
        self.assertEqual(len(computer_records), 6)
        for record in computer_records:
            anchors = record['readiness_anchors']
            self.assertGreaterEqual(sum(row['kind'] == 'section' for row in anchors), 5)
            self.assertGreaterEqual(sum(row['kind'] == 'nested-text' for row in anchors), 10)
            for anchor in anchors:
                self.assertAlmostEqual(anchor['left'], anchor['expected'], delta=1,
                                       msg=f"{record['appearance']} {record['width']} {anchor}")
