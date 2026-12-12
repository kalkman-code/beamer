"""All Qt settings pages enforce the same logical card clearance as AppKit."""
import json
import os
from pathlib import Path
import unittest
from unittest import mock

import test_qtport_pages as fixture
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QFrame, QWidget, QAbstractButton, QComboBox, QAbstractSpinBox,
                              QLineEdit, QSlider, QAbstractItemView, QPlainTextEdit, QTextEdit)
import app_config
import tokens
import widgets


def controls(root):
    kinds = (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QSlider,
             QAbstractItemView, QPlainTextEdit, QTextEdit, widgets._SegmentedView)
    def visit(view):
        if not view.isVisibleTo(root):
            return
        if isinstance(view, kinds):
            yield view
            return
        for child in view.children():
            if isinstance(child, QWidget):
                yield from visit(child)
    for child in root.children():
        if isinstance(child, QWidget):
            yield from visit(child)


def page_states(window, page):
    yield 'main'
    if page == 'crossing':
        deck = window.crossing_page
        QTest.mouseClick(deck.advanced_edges_button, Qt.MouseButton.LeftButton)
        assert deck.showing_advanced_edges
        yield 'advanced'
        QTest.mouseClick(deck.advanced_back_button, Qt.MouseButton.LeftButton)
        assert not deck.showing_advanced_edges
        QTest.mouseClick(window.crossing_extra_button, Qt.MouseButton.LeftButton)
        assert deck.showing_extras
        yield 'additional'
        QTest.mouseClick(deck.back_button, Qt.MouseButton.LeftButton)
        assert not deck.showing_extras


def measure(window, page, width, dark, state):
    root = window.stack.currentWidget()
    for card in [*root.findChildren(QWidget), root]:
        owner = card.parentWidget()
        while owner is not None and getattr(owner, 'control_pill', None) is not card:
            owner = owner.parentWidget()
        # A fixed state pill is a control container; its row owns the card clearance.
        if owner is not None:
            continue
        if card is not root and (not card.isVisibleTo(root)
                or isinstance(card, widgets.SettingValuePill)
                or card.property('balanced_value_well')
                or card.property('vernier') not in ('module', 'well', 'panel')):
            continue
        for view in controls(card):
            boundary = window if card is root else card
            origin = view.mapTo(boundary, QPoint())
            edges = [origin.x(), origin.y(), boundary.width() - origin.x() - view.width(),
                     boundary.height() - origin.y() - view.height()]
            if card is root:
                edges = edges[::2]
            text = view.accessibleName()
            if not text and isinstance(view, (QAbstractButton, QLineEdit)):
                text = view.text()
            elif not text and isinstance(view, QComboBox):
                text = view.currentText()
            yield dict(page=page, width=width, dark=dark, state=state,
                       card=type(boundary).__name__, control=type(view).__name__, edges=edges,
                       text=text, card_size=[boundary.width(), boundary.height()])


class CardInsetsTests(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        self.enterContext(mock.patch.object(fixture.responder_harness, 'free_port', return_value=24820))
        fixture.QtPortPages.setUp(self)
        settings = app_config.load_settings(self.window.config_path)
        settings['crossing_desk']['on']['value'] = True
        app_config.write_settings(self.window.config_path, settings)
        self.window._read_crossing()
        self.window._reflect_profiles(settings)
        self.assertFalse(self.window.overview_page.groups['profile'].isHidden())

    def test_wrapping_layout_counts_margins_in_placement_and_height(self):
        from crossing_ledger import _Flow
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = _Flow(host, gap=8)
        layout.setContentsMargins(16, 16, 16, 16)
        for title in ('First control', 'Second control', 'Third control'):
            layout.addWidget(widgets.ActionButton(title))
        self.addCleanup(host.deleteLater)
        host.resize(240, layout.heightForWidth(240))
        host.show()
        fixture.settle(self.app)
        buttons = list(controls(host))
        self.assertEqual(len(buttons), 3)
        for button in buttons:
            origin = button.mapTo(host, QPoint())
            self.assertGreaterEqual(min(origin.x(), origin.y(),
                host.width() - origin.x() - button.width(),
                host.height() - origin.y() - button.height()), 16)
        self.assertEqual(host.height(), max(button.y() + button.height() for button in buttons) + 16)

    def test_compact_crossing_keeps_safe_edges(self):
        self.window._select_page('crossing')
        records = []
        for dark in (False, True):
            self.window._apply_appearance('dark' if dark else 'light')
            for width, height in ((640, 600), (900, 700)):
                self.window.resize(width, height)
                for state in page_states(self.window, 'crossing'):
                    fixture.settle(self.app)
                    records.extend(measure(self.window, 'crossing', width, dark, state))
        failures = [row for row in records if min(row['edges']) < getattr(tokens, 'CONTROL_EDGE_CLEARANCE', 12)]
        if os.environ.get('CARDINSET_OUT'):
            Path(os.environ['CARDINSET_OUT'], 'compact-geometry.json').write_text(json.dumps(
                dict(controls=len(records), failures=failures, records=records), indent=2))
        self.assertEqual(len(failures), 0, json.dumps(failures[:10], indent=2))

    def test_every_page_has_safe_control_edges(self):
        clearance = getattr(tokens, 'CONTROL_EDGE_CLEARANCE', 12)
        records, failures, pages = [], [], set()
        for dark in (False, True):
            self.window._apply_appearance('dark' if dark else 'light')
            for width in (640, 900):
                self.window.resize(width, 860)
                for page, *_ in fixture.pages_win.PAGES:
                    self.window._select_page(page)
                    self.assertEqual(self.window._page, page)
                    pages.add(page)
                    for state in page_states(self.window, page):
                        fixture.settle(self.app)
                        measured = list(measure(self.window, page, width, dark, state))
                        records.extend(measured)
                        failures.extend(row for row in measured if min(row['edges']) < clearance)
                        if (os.environ.get('CARDINSET_OUT') and os.environ.get('CARDINSET_CAPTURE') == '1'
                                and page in ('crossing', 'design', 'features', 'mobile')):
                            name = f'qt-{page}-{state}-{width}-{"dark" if dark else "light"}.png'
                            self.window.grab().save(str(Path(os.environ['CARDINSET_OUT'], name)))
        out = os.environ.get('CARDINSET_OUT')
        if out:
            Path(out, 'geometry.json').write_text(json.dumps(dict(pages=sorted(pages),
                controls=len(records), failures=failures, records=records), indent=2))
        self.assertGreater(len(pages), 6)
        self.assertGreater(len(records), 100)
        self.assertEqual(len(failures), 0, json.dumps(failures[:20], indent=2))
