"""Search reveals nested Grouped bodies inside the matched section only."""
import unittest
from types import SimpleNamespace

from PySide6.QtCore import QObject, QPoint
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QVBoxLayout, QWidget
import grouped_settings as grouped
import settings_filter
from feature_details import details
from core.settings_catalogue import SearchEntry, search_settings


class GroupedSearchReveal(unittest.TestCase):
    def test_search_opens_nested_bodies_before_revealing_the_destination(self):
        app = QApplication.instance() or QApplication([])
        host = QWidget()
        self.addCleanup(host.deleteLater)
        layout = QVBoxLayout(host)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        document = QWidget()
        body = QVBoxLayout(document)
        target = QPushButton('Needle grouped option')
        inner = grouped.DisclosureRow('Nested details', target, nested=True)
        outer = grouped.DisclosureRow('Extra details', inner)
        matched = grouped.SectionPanel('Matched section')
        matched.add(outer)
        legacy, legacy_body = details('Legacy details')
        legacy_body.addWidget(QPushButton('Legacy first'))
        legacy_body.addWidget(QPushButton('Legacy second'))
        matched.add(grouped.OptionRow(content=legacy))
        unrelated = grouped.DisclosureRow('Unrelated details', QPushButton('Other section content'))
        other = grouped.SectionPanel('Other section')
        other.add(unrelated)
        body.addWidget(matched)
        body.addWidget(other)
        scroll.setWidget(document)
        host.resize(640, 860)
        host.show()
        for _ in range(8):
            app.processEvents()
        self.assertFalse(target.isVisibleTo(document))
        self.assertFalse(legacy.toggle.isChecked())

        entry = SearchEntry('app', 'grouped-section', 'Matched section', '', settings_filter.labels(matched))
        self.assertEqual(search_settings([entry], 'Needle grouped option'), [entry])
        selected = []
        search = settings_filter.SettingsFilter.__new__(settings_filter.SettingsFilter)
        QObject.__init__(search, host)
        search.query = ''
        search._reveal_serial = 0
        # The constructor starts with no highlight; focusing a result clears the previous one.
        search.highlighted = None
        search._highlight_chain = ()
        search.targets = {(entry.page, entry.key): (matched, None)}
        search.window = SimpleNamespace(_page='app', _select_page=selected.append,
                                        stack=SimpleNamespace(currentWidget=lambda: scroll))
        search._remember = lambda: None
        search.set_query = lambda query: setattr(search, 'query', query)
        search.open_result(entry)
        for _ in range(8):
            app.processEvents()

        self.assertEqual(selected, ['app'])
        self.assertTrue(outer.is_open)
        self.assertTrue(inner.is_open)
        self.assertFalse(unrelated.is_open)
        self.assertTrue(legacy.toggle.isChecked())
        self.assertTrue(legacy.content.isVisibleTo(document))
        self.assertTrue(target.isVisibleTo(document))
        rect = target.rect().translated(target.mapTo(scroll.viewport(), QPoint()))
        self.assertTrue(scroll.viewport().rect().intersects(rect))
        self.assertGreater(rect.height(), 0)
