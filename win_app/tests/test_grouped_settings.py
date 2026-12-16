"""Real-event checks for Grouped disclosure ownership and the Readiness reference page."""
import sys
from pathlib import Path
from unittest import mock
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt, QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QLabel, QLineEdit, QWidget, QVBoxLayout, QScrollArea
from PySide6.QtTest import QTest
import test_qtport_pages as fixture
settle = fixture.settle
import grouped_settings as grouped
from core.row_descriptions import SETTINGS_ROW_HEIGHT
import widgets
import tokens
import theme


class GroupedTransferLifetime(unittest.TestCase):
    def test_required_status_pill_uses_the_outline_treatment(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        required = grouped.StatusPill(QLabel("Required"))
        granted = grouped.StatusPill(QLabel("Granted"))
        self.assertEqual(required.property("status_variant"), "required")
        self.assertEqual(granted.property("status_variant"), "status")
        self.assertIn('QFrame[grouped="status"][status_variant="required"]', theme.stylesheet())
        self.assertIn('QFrame[grouped="status"] { background:', theme.stylesheet())

    def test_wide_choice_fits_a_narrow_row_and_recovers_its_localisation_width(self):
        import shiboken6
        from PySide6.QtWidgets import QApplication, QComboBox
        app = QApplication.instance() or QApplication([])
        combo = QComboBox()
        combo.addItem('Synthetic destination computer with a long localised name')
        row = grouped.OptionRow('Destination computer', combo, child=True)
        row._control_room = widgets.CHOICE_CAP
        widgets.cap_choice_to_contents(combo, 120)
        row.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        try:
            for width in (280, 480, 280):
                with self.subTest(width=width):
                    row.setFixedWidth(width)
                    row.show()
                    settle(app)
                    origin = combo.mapTo(row, QPoint())
                    self.assertGreaterEqual(origin.x(), 0)
                    self.assertLessEqual(origin.x() + combo.width(), row.width())
                    self.assertLessEqual(combo.width(), widgets.CHOICE_CAP)
                    if width == 480:
                        self.assertGreater(combo.width(), 246)
                    self.assertEqual(combo.currentText(), 'Synthetic destination computer with a long localised name')
        finally:
            shiboken6.delete(row)

    def test_small_switch_keeps_reading_space_beside_fixed_state_pill(self):
        import shiboken6
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        row = grouped.OptionRow('Synthetic setting', widgets.Switch(''), 'Synthetic explanation')
        try:
            for width in (300, 360, 640):
                with self.subTest(width=width):
                    row.setFixedWidth(width)
                    row.show()
                    settle(app)
                    self.assertGreaterEqual(row.title.width(), 120)
                    origin = row.control.mapTo(row, QPoint())
                    self.assertGreaterEqual(origin.x(), 0)
                    self.assertLessEqual(origin.x() + row.control.width(), width)
        finally:
            shiboken6.delete(row)

    def test_a_note_reads_inside_the_card_of_the_setting_it_follows(self):
        import shiboken6
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        host = QWidget()
        layout = QVBoxLayout(host)
        setting = grouped.OptionRow('Synthetic setting', widgets.Switch(''))
        layout.addWidget(setting)
        first, second, orphan = (widgets.label(text, 'note', wrap=True) for text in
                                 ('Synthetic note', 'Synthetic second note', 'Synthetic lone note'))
        try:
            self.assertTrue(grouped.is_note(first))
            self.assertFalse(grouped.is_note(QLabel('Synthetic plain label')))
            # A note after a setting joins that setting's card: no row, so no card, of its own.
            self.assertIsNone(grouped.place_note(setting, first))
            self.assertIsNone(grouped.place_note(setting, second))
            self.assertEqual(setting.notes, [first, second])
            # A note that follows no setting starts one card, and the notes after it share it.
            notes = grouped.place_note(None, orphan)
            self.assertIsInstance(notes, grouped.NotesRow)
            layout.addWidget(notes)
            # Spare height goes to the stretch, so each row keeps the height of what it shows.
            layout.addStretch(1)
            host.resize(480, 600)
            host.show()
            settle(app)
            for note in (first, second):
                self.assertTrue(setting.isAncestorOf(note))
                self.assertTrue(note.isVisibleTo(host))
            before = setting.height()
            second.hide()
            settle(app)
            self.assertTrue(second.parentWidget().isHidden(), 'A hidden note must leave no gap in the card')
            self.assertLess(setting.height(), before)
            orphan.hide()
            settle(app)
            self.assertTrue(notes.isHidden(), 'A card whose notes are all hidden must not show')
            orphan.show()
            settle(app)
            self.assertFalse(notes.isHidden())
        finally:
            shiboken6.delete(host)

    def test_content_only_rows_follow_explicit_visibility_and_keep_ancestor_hides(self):
        import shiboken6
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        host = QWidget()
        layout = QVBoxLayout(host)
        fresh = QLabel('Synthetic fresh content')
        hidden = QLabel('Synthetic hidden content')
        hidden.hide()
        rows = [grouped.OptionRow(content=view) for view in (fresh, hidden)]
        try:
            for row in rows:
                self.assertFalse(row.isVisible(), 'Constructing a row must not show a top-level window')
                layout.addWidget(row)
            host.show()
            settle(app)
            self.assertTrue(fresh.isVisibleTo(host))
            self.assertTrue(rows[1].isHidden())
            hidden.show()
            settle(app)
            self.assertTrue(hidden.isVisibleTo(host))
            fresh.hide()
            settle(app)
            self.assertTrue(rows[0].isHidden())
            fresh.show()
            settle(app)
            self.assertTrue(fresh.isVisibleTo(host))
            host.hide()
            settle(app)
            self.assertFalse(rows[0].isHidden())
            host.show()
            rows[0].hide()
            settle(app)
            self.assertTrue(rows[0].isHidden(), 'Ancestor hiding must not re-show an unavailable row')
        finally:
            shiboken6.delete(host)

    def test_legacy_combo_change_cannot_reclaim_transferred_control(self):
        import shiboken6
        from PySide6.QtWidgets import QApplication, QComboBox
        app = QApplication.instance() or QApplication([])
        combo = QComboBox()
        combo.addItems(('Synthetic first', 'Synthetic second'))
        old = widgets.FormRow(widgets.label('Synthetic setting', 'body'), combo)
        old.setProperty('balanced_setting_rows', True)
        row = grouped.OptionRow('Synthetic setting', combo)
        try:
            combo.setCurrentIndex(1)
            old.resize(640, 100)
            old._adapt()
            app.processEvents()
            self.assertTrue(row.isAncestorOf(combo))
            self.assertFalse(old.isAncestorOf(combo))
            self.assertEqual(combo.currentText(), 'Synthetic second')
        finally:
            shiboken6.delete(row)
            shiboken6.delete(old)

    def test_moving_observed_control_and_content_invalidates_old_items_immediately(self):
        import shiboken6
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        for part in ('control', 'content'):
            with self.subTest(part=part):
                parent = QWidget()
                old_layout = QVBoxLayout(parent)
                nested = QVBoxLayout()
                old_layout.addLayout(nested)
                control = QLabel('Synthetic transfer')
                nested.addWidget(control)
                old_item = nested.itemAt(0)
                row = grouped.OptionRow('Transfer', **{part: control})
                try:
                    self.assertEqual(nested.indexOf(control), -1)
                    self.assertFalse(shiboken6.isValid(old_item), 'Deleted native item must lose its Python binding')
                    self.assertTrue(shiboken6.isValid(control))
                    self.assertTrue(row.isAncestorOf(control))
                finally:
                    shiboken6.delete(row)
                    shiboken6.delete(parent)
        app.processEvents()


    def test_rows_outlive_destroyed_parts_through_palette_changes(self):
        # An exception that escapes a Qt override leaves an error pending. Shiboken then drops a
        # reference to the next Python override it looks up, which later frees that function and
        # crashes a palette change. A row must never touch a part that was destroyed elsewhere.
        import gc
        import sys
        import shiboken6
        from PySide6.QtGui import QColor, QFont, QPalette
        from PySide6.QtWidgets import QApplication, QComboBox, QFrame
        app = QApplication.instance() or QApplication([])

        class Witness(QFrame):
            def eventFilter(self, watched, event):
                return False

        overrides = [vars(cls)[name] for cls, name in (
            (grouped.OptionRow, 'eventFilter'), (grouped.OptionRow, 'resizeEvent'),
            (grouped.NotesRow, 'eventFilter'), (Witness, 'eventFilter'))]
        references = [sys.getrefcount(function) for function in overrides]
        root = QWidget()
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        column = QVBoxLayout(root)
        survivor = QLabel('Synthetic survivor')
        column.addWidget(survivor)
        survivor.installEventFilter(Witness(root))
        root.show()
        try:
            for index in range(200):
                combo = QComboBox()
                combo.addItems(('Synthetic first', 'Synthetic second'))
                chosen = grouped.OptionRow('Synthetic choice', combo)
                value = grouped.OptionRow('Synthetic value', QLabel('Synthetic'))
                content = grouped.OptionRow(content=QLabel('Synthetic content'))
                notes = grouped.NotesRow()
                kept, lost = QLabel('Synthetic kept note'), QLabel('Synthetic lost note')
                kept.setWordWrap(True)
                notes.add_note(kept).add_note(lost)
                filtered = QLabel('Synthetic filtered')
                column.addWidget(filtered)
                frame = grouped.OptionRow(content=QWidget())
                filtered.installEventFilter(frame)
                for row in (chosen, value, content, notes, frame):
                    column.addWidget(row)
                settle(app)
                for part in (combo, value.control, content.content_only, lost):
                    shiboken6.delete(part)
                shiboken6.delete(frame)
                gc.collect()
                for row in (chosen, value, content):
                    row.resize(row.width() + 1 + index % 5, row.height())
                    row.setFont(QFont(row.font().family(), 11 + index % 4))
                kept.hide()
                kept.show()
                shade = 20 + index % 200
                root.setPalette(QPalette(QColor(shade, shade, shade)))
                filtered.setPalette(QPalette(QColor(shade, 0, 0)))
                settle(app)
                self.assertIsNone(chosen.control)
                self.assertIsNone(value.control)
                self.assertEqual(notes.notes, [kept])
                # A card whose column leaves it releases its notes, a destroyed one included.
                spare = QLabel('Synthetic spare note')
                spare.setWordWrap(True)
                notes.add_note(spare)
                shiboken6.delete(spare)
                notes.content_only.setParent(root)
                settle(app)
                self.assertEqual(notes.notes, [])
                for row in (chosen, value, content, notes):
                    shiboken6.delete(row)
                shiboken6.delete(filtered)
            self.assertEqual([sys.getrefcount(function) for function in overrides], references)
        finally:
            shiboken6.delete(root)
        app.processEvents()


class GroupedRowInset(unittest.TestCase):
    def test_compact_rows_keep_the_standard_card_text_inset(self):
        row = grouped.OptionRow("Crossing enabled", compact=True)
        self.addCleanup(row.deleteLater)
        self.assertEqual(row.line.contentsMargins().left(), round(tokens.GROUPED["option_inset"]))


class GroupedReadiness(fixture.QtPortPages):
    def setUp(self):
        self.pending_transfer_observed = []
        self.header_items = []
        if self._testMethodName == 'test_moving_page_heading_disposes_the_removed_layout_items':
            import readiness_page
            original = readiness_page.ReadinessPage.__init__

            def observe_header(page, owner, *args, **kwargs):
                layout = owner.page_subtitles['readiness'].parentWidget().layout()
                self.header_items.extend(layout.itemAt(index) for index in (0, 1))
                original(page, owner, *args, **kwargs)

            self.enterContext(mock.patch.object(readiness_page.ReadinessPage, '__init__', observe_header))
        if self._testMethodName == 'test_pending_requests_present_at_construction_belong_to_disclosure':
            import readiness_page
            initial = fixture.GroupFixture()
            self.enterContext(mock.patch.object(fixture.layout_fixture.kvm.group_runtime.GroupRuntime,
                                               'view', side_effect=initial.view))
            original = readiness_page.ReadinessPage.__init__

            def observe(page, owner, *args, **kwargs):
                layout = owner.machines.groups.pending
                pending = [layout.itemAt(index).widget() for index in range(layout.count())]
                original(page, owner, *args, **kwargs)
                self.pending_transfer_observed.extend(page.disclosures[0].well.isAncestorOf(widget)
                                                      for widget in pending)

            self.enterContext(mock.patch.object(readiness_page.ReadinessPage, '__init__', observe))
        super().setUp()

    def test_moving_page_heading_disposes_the_removed_layout_items(self):
        import shiboken6
        self.assertEqual(len(self.header_items), 2)
        self.assertTrue(all(not shiboken6.isValid(item) for item in self.header_items))
        heading = self.window.page_subtitles['readiness']
        self.assertTrue(shiboken6.isValid(heading))
        self.assertTrue(self.window._page_ledgers['readiness'].parentWidget().isAncestorOf(heading))

    def test_pending_requests_present_at_construction_belong_to_disclosure(self):
        self.assertGreater(len(self.pending_transfer_observed), 0)
        self.assertTrue(all(self.pending_transfer_observed))
        page = self.window._page_ledgers['readiness']
        pending = self.window.machines.groups.pending
        for index in range(pending.count()):
            self.assertTrue(page.disclosures[0].well.isAncestorOf(pending.itemAt(index).widget()))

    def test_readiness_shows_the_cosmic_deb_recommendation_when_present(self):
        import platform_parts
        page = self.window._page_ledgers["readiness"]
        self.addCleanup(platform_parts.clear_readiness_diagnostics)
        platform_parts.clear_readiness_diagnostics()
        page.refresh_states()
        self.assertFalse(page.platform_note.isVisibleTo(page))
        diagnostic = platform_parts.wayland_clipboard_diagnostic(
            False, sandboxed=True, environ={"XDG_CURRENT_DESKTOP": "COSMIC"})
        platform_parts.report_readiness_diagnostic("clipboard", diagnostic)
        page.refresh_states()
        self.assertTrue(page.platform_note.isVisibleTo(page))
        self.assertIn(".deb", page.platform_detail.text())
        self.assertIn("COSMIC", page.platform_detail.text())
        platform_parts.report_readiness_diagnostic("clipboard", None)
        page.refresh_states()
        self.assertFalse(page.platform_note.isVisibleTo(page))

    def test_readiness_links_use_descriptive_actions_inside_rows(self):
        page = self.window._page_ledgers["readiness"]
        labels = {button.text() for button in page.findChildren(widgets.ActionButton)
                  if button.property("settings_link")}
        self.assertTrue({"Check connection in Computers ›", "Change startup in App ›",
                         "Review pending requests in Computers ›"}.issubset(labels))

    def test_grouped_reference_and_real_disclosure_events(self):
        window = self.window
        window._select_page('computers')
        page = window._page_ledgers['computers']
        self.assertEqual(set(page.sections), {'paired', 'this-computer', 'connection', 'groups', 'settings-sharing'})
        self.assertFalse(page.findChildren(QScrollArea))
        self.assertTrue(window.machines.groups.isVisibleTo(page))
        self.assertFalse(window.groups_more.is_open)
        self.assertFalse(window.sharing_more.is_open)
        self.assertFalse(window.machines.groups.create.isVisibleTo(page))
        window.groups_more.set_open(True)
        window.sharing_more.set_open(True)
        settle(self.app)
        self.assertTrue(window.machines.groups.create.isVisibleTo(page))
        sharing = page.sections['settings-sharing']
        master = next(row for row in sharing.rows if row.control is window.same_master_switch)
        resize_row = window.settings_destinations['crossing', 'map/display-size'][0]
        self.assertFalse(master.isAncestorOf(resize_row))
        self.assertTrue(window.crossing_page.sections['display-size'][0].isAncestorOf(resize_row))
        before = window.config_path.read_bytes()
        disclosure = page.disclosures[0]
        for width in (640, 900, 1800):
            window.resize(width, 860)
            settle(self.app)
            self.assertLessEqual(page.width(), tokens.PAGE_CONTENT_MAX)
            scroll = window.stack.currentWidget()
            self.assertAlmostEqual(page.width(), min(tokens.PAGE_CONTENT_MAX, scroll.viewport().width() - 56), delta=1)
            self.assertAlmostEqual(window.footer_note.mapTo(window._zoom_content, QPoint()).x(),
                                   page.mapTo(window._zoom_content, QPoint()).x(), delta=1)
            for row in window.same_table.rows:
                self.assertGreaterEqual(row.height(), 48)
                self.assertAlmostEqual(row.title.mapTo(window.same_table, QPoint()).x(), 40, delta=1)
            for section in page.sections.values():
                self.assertEqual(section.title.mapTo(section, QPoint()).x(), 0)
                self.assertEqual(section.title.font().pixelSize(), 15)
                for row in section.rows:
                    if not row.isHidden() and isinstance(row, grouped.OptionRow):
                        if row.header.isVisible():
                            self.assertGreaterEqual(row.header.height(), SETTINGS_ROW_HEIGHT)
                        if row.title.text():
                            self.assertAlmostEqual(row.title.mapTo(row, QPoint()).x(), 16, delta=1)
            for _ in range(2):
                QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
                settle(self.app)
                self.assertEqual(disclosure.is_open, not disclosure.well.isHidden())
            self.assertFalse(disclosure.is_open)
        for _ in range(200):
            QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
        settle(self.app)
        self.assertFalse(disclosure.is_open)
        window._select_page('app')
        window._select_page('computers')
        settle(self.app)
        self.assertFalse(disclosure.is_open)
        self.assertTrue(window.same_master_switch.isVisibleTo(page))
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_grouped_inventory_measures_rows_and_visible_state_pills_at_all_widths(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        from grouped_settings import DisclosureRow, OptionRow
        from overview_page import ROW_HEIGHT

        deviations = []
        measured_rows = measured_pills = 0
        for width in (640, 900, 1100):
            self.window.resize(width, 860)
            for page_key in self.window._page_indexes:
                self.window._select_page(page_key)
                settle(self.app)
                page = self.window.stack.currentWidget()
                minimum = SETTINGS_ROW_HEIGHT
                if page_key == 'overview':
                    # Overview rows are compact quick controls; every one declares this height at every width.
                    minimum = ROW_HEIGHT
                disclosures = [(row, row.is_open) for row in page.findChildren(DisclosureRow)]
                for row, _was_open in disclosures:
                    row.set_open(True)
                settle(self.app)
                for row in page.findChildren(OptionRow):
                    if row.isHidden() or not row.isVisibleTo(page):
                        continue
                    identity = f"{page_key}/{row.title.text() or row.objectName()} {type(row).__name__}"
                    row_minimum = 42 if page_key == 'design' and row.property('grouped') == 'child' else minimum
                    measured_rows += 1
                    if row.content_only is None and row.height() < row_minimum:
                        deviations.append(f"{identity}: row={row.width()}x{row.height()} at {width}")
                    # A row whose note sits under its title line in the same card (App's Language)
                    # reaches the row height as a whole card; its header is only the title line.
                    noted = not row.header.isHidden() and any(
                        note.isVisibleTo(row) for note in getattr(row, "notes", ()))
                    if noted and row.height() < row_minimum:
                        deviations.append(f"{identity}: noted row={row.width()}x{row.height()} at {width}")
                    if not noted and not row.header.isHidden() and row.header.height() < row_minimum:
                        deviations.append(f"{identity}: header={row.header.width()}x{row.header.height()} "
                                          f"fixed={row.header.minimumHeight()}/{row.header.maximumHeight()} at {width}")
                    if row.control is not None:
        # A single control sits bare in its row, not in a box.
                        measured_pills += 1
                        if row.control.parentWidget() is not row.header:
                            deviations.append(f"{identity}/{type(row.control).__name__}: wrapped in "
                                              f"{type(row.control.parentWidget()).__name__} at {width}")
                        control_rect = row.control.mapTo(row.header, QPoint())
                        if (control_rect.x() < 0 or control_rect.y() < 0
                                or control_rect.x() + row.control.width() > row.header.width()
                                or control_rect.y() + row.control.height() > row.header.height()):
                            deviations.append(f"{identity}/{type(row.control).__name__}: "
                                              f"control={control_rect.x()},{control_rect.y()},"
                                              f"{row.control.width()}x{row.control.height()} "
                                              f"header={row.header.width()}x{row.header.height()} at {width}")
                    for button in row.findChildren(widgets.ActionButton):
                        if button.isHidden() or not button.isVisibleTo(row):
                            continue
                        button_rect = button.mapTo(row, QPoint())
                        if (button_rect.x() < 0 or button_rect.y() < 0
                                or button_rect.x() + button.width() > row.width()
                                or button_rect.y() + button.height() > row.height()):
                            deviations.append(f"{identity}/{button.text()}: button="
                                              f"{button_rect.x()},{button_rect.y()},"
                                              f"{button.width()}x{button.height()} "
                                              f"row={row.width()}x{row.height()} at {width}")
                for row, was_open in reversed(disclosures):
                    row.set_open(was_open)
                settle(self.app)
        self.assertGreater(measured_rows, 0)
        self.assertGreater(measured_pills, 0)
        self.assertFalse(deviations, "Grouped geometry deviations:\n" + "\n".join(deviations))

    def test_hidden_content_leaves_no_empty_card(self):
        self.window._select_page('computers')
        page = self.window._page_ledgers['computers']
        self.window.same_note.setText('Synthetic feedback')
        self.window.same_note.show()
        page.refresh_states()
        # The note sits in the card of the switch it explains; its place there takes no room when hidden.
        master = next(row for row in page.sections['settings-sharing'].rows
                      if self.window.same_note in getattr(row, 'notes', ()))
        place = self.window.same_note.parentWidget()
        self.assertTrue(master.isAncestorOf(place))
        self.assertFalse(place.isHidden())
        self.window.same_note.hide()
        page.refresh_states()
        self.assertTrue(place.isHidden())
        self.assertFalse(master.isHidden())

    def test_design_frame_rate_is_one_titled_menu(self):
        for width in (640, 900, 1400):
            with self.subTest(width=width):
                self.window.resize(width, 860)
                self.window._select_page('design')
                settle(self.app)
                choice = self.window.frame_rate_choice
                row = self.window._page_ledgers['design'].frame_rate
                self.assertEqual([label.text() for label in row.findChildren(QLabel)], ['Animation frame rate'])
                self.assertIs(choice.view.parentWidget(), row)
                self.assertTrue(row.rect().contains(choice.view.geometry()))
                self.assertEqual(choice.view.count(), 3)

    def test_tall_grouped_reading_does_not_stretch_native_control(self):
        self.window._select_page('computers')
        self.window.resize(640, 860)
        settle(self.app)
        control = self.window.same_master_switch
        # Bare in its row, so it keeps its own height, not the row's.
        self.assertEqual(control.height(), max(control.sizeHint().height(), control.minimumHeight()))
        self.assertLess(control.height(), 60)

    def test_legacy_balancing_preserves_grouped_header_ownership(self):
        from list_rows import balance_switches
        self.window.settings_filter.navigate('crossing', 'map/display-size')
        page = self.window.crossing_page
        row = self.window.settings_destinations['crossing', 'map/display-size'][0]
        for _ in range(5):
            balance_switches(page)
            self.window._select_page('app')
            self.window.settings_filter.navigate('crossing', 'map/display-size')
            settle(self.app)
            self.assertGreaterEqual(row.line.indexOf(row.control), 0)
            self.assertIs(self.window.display_size_machine.parentWidget(), row.header)
            self.assertEqual([label.text() for label in row.findChildren(QLabel)].count('Screen size on the map'), 1)
            self.assertNotIn('Computer display size', [label.text() for label in row.findChildren(QLabel)])

    def test_search_indexes_and_reveals_grouped_section(self):
        search = self.window.settings_filter
        entry = next(entry for entry in search.entries() if entry.page == 'computers' and entry.key == 'settings-sharing')
        search.open_result(entry)
        settle(self.app)
        self.assertEqual(self.window._page, 'computers')
        self.assertTrue(self.window.same_master_switch.isVisible())


    def test_master_edit_persists_and_status_text_stays_neutral(self):
        self.window._select_page('computers')
        QTest.mouseClick(self.window.same_master_switch, Qt.MouseButton.LeftButton)
        settle(self.app)
        self.window._show_same()
        self.assertTrue(self.window.same_master_switch.isChecked())
        for state in self.window.same_state_labels.values():
            self.assertIn(state.property('vernier'), ('grouped-child', 'grouped-child-muted'))
            self.assertFalse(state.styleSheet())
        self.window._select_page('app')
        self.window._select_page('computers')
        settle(self.app)
        self.assertTrue(self.window.same_master_switch.isChecked())

    def test_deferred_theme_refresh_skips_deleted_native_widget(self):
        import shiboken6
        from PySide6.QtCore import QTimer

        theme.apply_window_appearance(self.window)
        appearance = self.window._beamer_appearance
        target = QLineEdit()
        callbacks = []
        with mock.patch.object(QTimer, 'singleShot', side_effect=lambda _delay, _context, callback: callbacks.append(callback)):
            appearance.defer_refresh(target)
        shiboken6.delete(target)
        self.assertFalse(shiboken6.isValid(target))
        callbacks[0]()
