"""Audit real widget filter ownership before the first window stylesheet is applied."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import weakref

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QComboBox, QLabel, QVBoxLayout, QWidget
from shiboken6 import getCppPointer, isValid
import crossing_ledger
from crossing_page_qt import CrossingPage
import grouped_settings
import kvm_bridge_win
import test_map160 as acceptance
import widgets


class FilterLifetime(unittest.TestCase):
    setUpClass = classmethod(acceptance.PageMap.setUpClass.__func__)
    dispose = acceptance.PageMap.dispose

    def test_legacy_crossing_filters_retire_before_the_feature_ledger_is_built(self):
        removed, boundaries = set(), []
        remove = QObject.removeEventFilter
        page_shell = kvm_bridge_win.WindowsApplication._page_shell

        def unregister(watched, owner):
            removed.add((int(getCppPointer(watched)[0]), int(getCppPointer(owner)[0])))
            return remove(watched, owner)

        def build(window, title, purpose, scope=None, key=None, show_alpha=True):
            if key == 'features':
                previous = window.crossing_page
                targets = (previous, previous.mapping_tools, previous.mapping_tools.body)
                native_removals = tuple((int(getCppPointer(target)[0]), int(getCppPointer(previous)[0]))
                                        in removed for target in targets)
                boundaries.append((getattr(previous, '_retired', False) is True,
                                   not bool(previous._observed), native_removals))
            return page_shell(window, title, purpose, scope, key, show_alpha)

        self.enterContext(patch.object(QObject, 'removeEventFilter', unregister))
        self.enterContext(patch.object(kvm_bridge_win.WindowsApplication, '_page_shell', build))
        acceptance.PageMap.setUp(self)
        self.assertEqual(boundaries, [(True, True, (True, True, True))])

    def test_retirement_recovers_untracked_targets_under_unparented_roots(self):
        class LegacyPage(CrossingPage):
            def __init__(self, owner, scroll):
                QWidget.__init__(self)
                self.owner, self.scroll = owner, scroll
                self._observed = weakref.WeakSet()
                self._measuring = True

        class OtherFilter(QObject):
            calls = 0

            def eventFilter(self, watched, event):
                if event.type() == QEvent.Type.User:
                    self.calls += 1
                return False

        owner, scroll, outer, external = QWidget(), QWidget(), QWidget(), QWidget()
        owner._zoom_content = QWidget()
        owner.crossing_document = QWidget(owner._zoom_content)
        owner.crossing_scroll = outer
        previous = LegacyPage(owner, scroll)
        for root in (owner, owner._zoom_content, scroll, outer, external, previous):
            self.addCleanup(root.deleteLater)
        host = QWidget(previous)
        previous._observed.add(host)
        host.installEventFilter(previous)
        card = widgets.Card(parent=host)
        note = QLabel('Synthetic retained note', card)
        card.setParent(owner.crossing_document)
        outer_note = QLabel('Synthetic outer-page note', outer)
        outer_note.installEventFilter(previous)
        external_note = QLabel('Synthetic tracked-root note', external)
        for target in (external, external_note):
            target.installEventFilter(previous)
        # The generic ChildAdded wrappers can disappear while their native filters remain.
        previous._observed.clear()
        previous._observed.add(external)
        other = OtherFilter(owner)
        note.installEventFilter(other)
        removed = []
        remove = QObject.removeEventFilter

        def unregister(watched, observer):
            removed.append((int(getCppPointer(watched)[0]), observer is previous))
            return remove(watched, observer)

        with patch.object(QObject, 'removeEventFilter', unregister):
            previous.retire_observers()
            first_count = len(removed)
            previous.retire_observers()
        self.assertTrue(previous._retired)
        self.assertFalse(previous._observed)
        self.assertEqual(len(removed), first_count)
        self.assertTrue(all(is_previous for _pointer, is_previous in removed))
        for target in (host, card, card.body, note, outer_note, external, external_note):
            self.assertIn((int(getCppPointer(target)[0]), True), removed)
        QCoreApplication.sendEvent(note, QEvent(QEvent.Type.User))
        self.assertEqual(other.calls, 1)

    def test_moving_a_notes_column_retires_its_descendant_filters(self):
        host, destination = QWidget(), QWidget()
        self.addCleanup(host.deleteLater)
        self.addCleanup(destination.deleteLater)
        row = grouped_settings.NotesRow()
        QVBoxLayout(host).addWidget(row)
        notes = [QLabel('First synthetic note'), QLabel('Second synthetic note')]
        for note in notes:
            row.add_note(note)
        removed = []
        remove = QWidget.removeEventFilter
        def unregister(watched, owner):
            removed.append((watched, owner))
            return remove(watched, owner)
        with patch.object(QWidget, 'removeEventFilter', unregister):
            QVBoxLayout(destination).addWidget(row.column.parentWidget())
        self.assertEqual(row.notes, [])
        self.assertIsNone(row.content_only)
        self.assertTrue(row.isHidden())
        for note in notes:
            self.assertIn((note, row), removed)
            note.hide()
            note.show()
        self.assertTrue(row.isHidden())

    def test_notes_keep_visibility_and_release_a_directly_moved_note(self):
        host, destination = QWidget(), QWidget()
        self.addCleanup(host.deleteLater)
        self.addCleanup(destination.deleteLater)
        row = grouped_settings.NotesRow()
        QVBoxLayout(host).addWidget(row)
        note = QLabel('Synthetic changing note')
        row.add_note(note)
        self.assertFalse(row.isHidden())
        note.hide()
        self.assertTrue(row.isHidden())
        note.show()
        self.assertFalse(row.isHidden())
        QVBoxLayout(destination).addWidget(note)
        self.assertEqual(row.notes, [])
        self.assertTrue(row.isHidden())

    def test_sibling_details_stay_active_until_the_control_really_leaves(self):
        host = QWidget()
        self.addCleanup(host.deleteLater)
        layout = QVBoxLayout(host)
        combo = QComboBox()
        combo.addItems(['A long first choice', 'A different second choice'])
        combo.setMinimumHeight(60)
        pill = widgets.SettingValuePill(combo)
        layout.addWidget(pill)
        layout.addWidget(pill.details)
        self.assertFalse(pill.isAncestorOf(combo))
        self.assertTrue(pill.details.isAncestorOf(combo))
        QCoreApplication.sendEvent(combo, QEvent(QEvent.Type.FontChange))
        combo.setCurrentIndex(1)
        self.app.processEvents()
        self.assertFalse(pill._control_retired)
        self.assertEqual(pill.summary.text(), combo.currentText())
        new_owner = QWidget(host)
        QVBoxLayout(new_owner).addWidget(combo)
        self.assertTrue(pill._control_retired)
        self.assertFalse(pill._combo_fit_timer.isActive())
        summary = pill.summary.text()
        combo.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(pill.summary.text(), summary)

    def test_rehomed_controls_have_live_local_filter_owners_before_styling(self):
        pairs, snapshots = [], []
        install, remove = QObject.installEventFilter, QObject.removeEventFilter
        apply_theme = kvm_bridge_win.WindowsApplication._apply_theme
        classes = (QWidget,)

        def register(watched, owner):
            install(watched, owner)
            if isinstance(owner, classes):
                pairs.append([weakref.ref(watched), weakref.ref(owner), True])

        def unregister(watched, owner):
            remove(watched, owner)
            for pair in pairs:
                if pair[2] and pair[0]() is watched and pair[1]() is owner:
                    pair[2] = False

        def audit(window):
            records, faults = [], []
            def ancestry(view):
                result = []
                while view is not None and len(result) < 12:
                    result.append(type(view).__name__)
                    view = view.parent()
                return result
            for target, holder, active in pairs:
                watched, owner = target(), holder()
                if not active or watched is None or owner is None or not isValid(watched) or not isValid(owner):
                    continue
                cursor = watched
                while cursor is not None and cursor is not owner:
                    cursor = cursor.parent()
                record = dict(owner=type(owner).__name__, watched=type(watched).__name__,
                              watchedName=watched.accessibleName() if isinstance(watched, QWidget) else watched.objectName(),
                              ownerParent=type(owner.parentWidget()).__name__,
                              watchedParent=type(watched.parent()).__name__,
                              local=cursor is owner,
                              sameThread=owner.thread() == watched.thread(),
                              ownerInWindow=owner is window or window.isAncestorOf(owner),
                              watchedInWindow=watched is window or isinstance(watched, QWidget) and window.isAncestorOf(watched))
                if isinstance(owner, widgets.SettingValuePill):
                    record['local'] = record['local'] or watched is owner.details or isinstance(watched, QWidget) and owner.details.isAncestorOf(watched)
                record['ownerPath'], record['watchedPath'] = ancestry(owner), ancestry(watched)
                records.append(record)
                if not record['local'] or not record['sameThread']:
                    faults.append(record)
            snapshots.append(dict(filters=records, faults=faults))
            output = Path(os.environ.get('BEAMER_MAP160_EVIDENCE', self.folder))
            output.mkdir(parents=True, exist_ok=True)
            (output / 'filter-lifetime.json').write_text(json.dumps(snapshots, indent=2))
            self.assertFalse(faults, faults)
            apply_theme(window)

        self.enterContext(patch.object(QObject, 'installEventFilter', register))
        self.enterContext(patch.object(QObject, 'removeEventFilter', unregister))
        self.enterContext(patch.object(kvm_bridge_win.WindowsApplication, '_apply_theme', audit))
        acceptance.PageMap.setUp(self)
        self.assertTrue(snapshots)
        self.assertGreater(len(snapshots[0]['filters']), 20)
