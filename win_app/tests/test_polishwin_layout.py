"""Rendered regressions for the Windows beta.14 polish pass."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QStyle, QStyleOptionFrame, QVBoxLayout, QWidget

import app_config
import beam_page
import colour_choice
import design_library
import feature_ledger
import theme
import widgets
from core import beam_editor, design_presets
from files_view import FilesPage
import test_settings_layout_acceptance as acceptance


class PolishWinLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE['body']))
        cls.app.setStyleSheet(theme.stylesheet())

    def settle(self):
        for _ in range(8):
            self.app.processEvents()

    def test_inline_description_stays_next_to_its_heading(self):
        choice = widgets.Choice((('local', 'This computer'), ('follow', 'Follow the pointer'),
                                 ('send', 'Send only'), ('receive', 'Receive only')), 2, 'local')
        choice.view.set_cap(240)
        module = widgets.Module('Media keys')
        module.body.addWidget(choice.view)
        cap = feature_ledger.Capability('media-keys', 'Media keys', module, lambda: 'This computer',
                                       'This PC', 'Choose where media keys act.', 'input', lambda: '')
        ledger = feature_ledger.CapabilityLedgerPage(None, [('Input', [cap])], always_open=True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(ledger.deleteLater)
        for width in (430, 700, 430):
            ledger.resize(width, 500)
            ledger.show()
            self.settle()
            item = ledger._records[0][0]
            row = ledger._inline_controls[item][0]
            title = row.title_row.itemAt(0).widget()
            title_bottom = title.mapTo(row, QPoint(0, title.height())).y()
            description_top = row.description.mapTo(row, QPoint()).y()
            self.assertLessEqual(description_top - title_bottom, 8)
            if width == 430:
                self.assertGreaterEqual(row.control_well.y(), row.words.geometry().bottom())
            for button in choice.view.buttons:
                self.assertTrue(choice.view.rect().contains(button.geometry()),
                    f'{button.text()}: button={button.geometry()}, view={choice.view.rect()}, '
                    f'cap={choice.view.cap}, row={row.rect()}')

    def test_four_choices_use_two_equal_columns_before_a_single_column(self):
        choice = widgets.Choice((('a', 'This computer'), ('b', 'Follow the pointer'),
                                 ('c', 'Send only'), ('d', 'Receive only')), 4, 'a')
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(choice.view)
        self.addCleanup(host.deleteLater)
        host.resize(300, 300)
        host.show()
        self.settle()
        self.assertEqual(len({button.x() for button in choice.view.buttons}), 2)
        self.assertEqual(len({button.y() for button in choice.view.buttons}), 2)
        for button in choice.view.buttons:
            self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text()) + 16)

    def test_recorder_caption_is_not_copied_below_the_recorder(self):
        module = widgets.Module('Keys')
        recorder = widgets.InputRecorder('Add a key or button', lambda _: None, lambda _: None)
        module.body.addWidget(recorder)
        cap = feature_ledger.Capability('ignored-inputs', 'Keep keys here', module, lambda: '',
                                       'This PC', 'Keep selected keys here.', 'input', lambda: '')
        row = feature_ledger._InlineCapabilityRow(cap, recorder)
        self.addCleanup(row.deleteLater)
        self.assertFalse(any(recorder.isAncestorOf(source) for source, _copy in row.extra_notes))

    def test_colour_pack_has_complete_equal_rows(self):
        choice = colour_choice.PaletteChoice((), 'colourful', lambda _: None)
        choice.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(choice.view.deleteLater)
        for width in (260, 479, 740):
            choice.view.resize(width, 400)
            choice.view.show()
            self.settle()
            count = sum(not swatch.isHidden() for swatch in choice._swatches.values())
            self.assertEqual(count % choice._columns, 0)

    def test_destination_path_stays_on_one_line_and_exposes_the_full_path(self):
        path = str(Path(tempfile.gettempdir()) / ('long-folder-' * 12) / 'Incoming\u00a0& <files>')
        service = SimpleNamespace(snapshot=lambda: [])
        page = FilesPage(service, app_config.default_config(), lambda *_: True, path)
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(page.deleteLater)
        page.resize(430, 900)
        page.show()
        QApplication.setActiveWindow(page)
        page.receive.setFocus()
        self.settle()
        label = page.destination_note
        self.assertFalse(label.hasFocus())

        def text_rect():
            option = QStyleOptionFrame()
            label.initStyleOption(option)
            return label.style().subElementRect(QStyle.SubElement.SE_LineEditContents, option, label)

        idle_geometry = label.geometry()
        idle_text_rect = text_rect()
        def painted_text_start():
            image = label.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
            background = image.pixelColor(3, image.height() // 2)
            for x in range(3, image.width() - 3):
                for y in range(4, image.height() - 4):
                    colour = image.pixelColor(x, y)
                    distance = (abs(colour.red() - background.red())
                                + abs(colour.green() - background.green())
                                + abs(colour.blue() - background.blue()))
                    if distance > 36:
                        return x
            self.fail('Receive path text did not paint inside its field')

        idle_text_start = painted_text_start()
        self.assertGreaterEqual(idle_text_rect.left(), 9)
        self.assertGreaterEqual(label.width() - idle_text_rect.right() - 1, 9)
        self.assertTrue(label.isReadOnly())
        sentence = f"Save received files to {path}."
        self.assertEqual(label.toPlainText(), sentence)
        self.assertEqual(label.accessibleDescription(), sentence)
        self.assertEqual(label.toolTip(), sentence)
        self.assertNotIn("\n", label.displayed_text())
        self.assertIn("…", label.displayed_text())
        import json
        import os
        if os.environ.get('BEAMER_PAIRUI_RENDERS'):
            folder = Path(os.environ['BEAMER_PAIRUI_RENDERS'])
            folder.mkdir(parents=True, exist_ok=True)
            self.assertTrue(page.grab().save(str(folder / 'destination-page.png')))
            self.assertTrue(label.grab().save(str(folder / 'destination-label.png')))
            print(json.dumps(dict(kind='destination-label', text=path, displayed=label.displayed_text(),
                                  width=label.width(), height=label.height())), flush=True)
        self.assertLessEqual(label.fontMetrics().horizontalAdvance(label.displayed_text()),
                             idle_text_rect.width())
        self.assertNotIn(label, feature_ledger.row_controls(page.receive_module))
        label.setFocus(Qt.FocusReason.TabFocusReason)
        self.settle()
        self.assertTrue(label.hasFocus())
        self.assertEqual(label.geometry(), idle_geometry)
        label.setCursorPosition(0)
        self.settle()
        self.assertEqual(painted_text_start(), idle_text_start)
        focus_text_rect = text_rect()
        self.assertEqual(focus_text_rect.left(), idle_text_rect.left() - 2)
        self.assertEqual(focus_text_rect.right(), idle_text_rect.right())
        QTest.keyClick(label, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(label.selectedText(), sentence)
        page.refresh_destination()
        self.assertEqual(label.selectedText(), sentence)

    def test_saved_design_preview_uses_page_terms_and_omits_unchanged_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            values = dict(glow_style='glow', glow_colour='custom:0:#336699', effect_pace=1.,
                          effect_size_fraction=.045, effect_length='normal', effect_size='medium',
                          shortcut_arrival_style='match', shortcut_colour='match', surprise_style=False)
            flow = design_library.Flow(Path(folder), lambda: values, lambda _: True, lambda: False,
                                       app_config.palette_colours)
            preset = design_presets.from_settings(values, 'Synthetic')
            self.assertEqual(flow.changes(preset), 'Current choices stay in place.')
            preset['design']['style'] = 'beam'
            preview = flow.changes(preset)
            self.assertIn('Style: Glow', preview)
            self.assertIn('Beam', preview)
            self.assertNotIn('effect pace', preview)
            self.assertNotIn('False', preview)
            values['glow_colour'] = 'colourful'
            preset = design_presets.from_settings({**values, 'glow_colour': 'ocean'}, 'Ocean',
                                                  palette=app_config.palette_colours('ocean'))
            preview = flow.changes(preset)
            self.assertIn('Ocean', preview)
            self.assertNotIn('Custom', preview)
            preset['design']['colours'] = {'stops': ['#123456', '#abcdef'], 'angle': 90}
            preview = flow.changes(preset)
            self.assertIn('#123456, #abcdef', preview)
            self.assertIn('90°', preview)


class PolishWinBeamDialogTests(unittest.TestCase):
    setUpClass = PolishWinLayoutTests.__dict__['setUpClass']
    settle = PolishWinLayoutTests.settle

    def test_all_step_kinds_keep_labels_with_their_visible_fields(self):
        for kind in beam_editor.STEP_KINDS:
            dialog = beam_page._StepDialog(beam_editor.default_step(kind))
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            self.addCleanup(dialog.deleteLater)
            for width in (600, 960):
                dialog.resize(width, dialog.sizeHint().height())
                dialog.show()
                self.settle()
                with self.subTest(kind=kind, width=width):
                    self.assertEqual(dialog.value_for_save()['kind'], kind)
                    if kind == 'wait':
                        for mode in ('duration', 'condition', 'duration'):
                            dialog.controls['wait_mode'].setCurrentIndex(
                                dialog.controls['wait_mode'].findData(mode))
                            self.settle()
                            for text, visible in (('Wait duration (ms)', mode == 'duration'),
                                                  ('Condition timeout (ms)', mode == 'condition'),
                                                  ('Condition', mode == 'condition')):
                                label = next(label for label in dialog.findChildren(QLabel)
                                             if label.text() == text)
                                self.assertEqual(label.isVisibleTo(dialog), visible, (mode, text))
                    for control in dialog.controls.values():
                        if isinstance(control, QWidget):
                            form = dialog.layout().itemAt(0).layout()
                            label = form.labelForField(control)
                            if label is not None:
                                self.assertEqual(label.isVisibleTo(dialog), control.isVisibleTo(dialog),
                                                 label.text())
                dialog.hide()

    def test_all_predicate_changes_hide_complete_inactive_rows(self):
        for initial in beam_editor.PREDICATES:
            fields = beam_page._ConditionFields(beam_editor.default_condition(initial))
            fields.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            self.addCleanup(fields.deleteLater)
            fields.show()
            for predicate in (*beam_editor.PREDICATES, initial):
                fields.kind.setCurrentIndex(fields.kind.findData(predicate))
                self.settle()
                with self.subTest(initial=initial, predicate=predicate):
                    expected = {'Slot': predicate in ('machine', 'frontmost_app'),
                                'Result': predicate == 'last_result',
                                'Time': predicate == 'local_time', 'to': predicate == 'local_time'}
                    for label in fields.findChildren(QLabel):
                        if label.text() in expected:
                            self.assertEqual(label.isVisibleTo(fields), expected[label.text()], label.text())
                    for control, visible in ((fields.value, expected['Slot']),
                                             (fields.result, expected['Result']),
                                             (fields.start, expected['Time']),
                                             (fields.end, expected['Time'])):
                        self.assertEqual(control.isVisibleTo(fields), visible)
                    self.assertEqual(fields.value_for_save()['kind'], predicate)
            fields.hide()


class PolishWinWindowTests(unittest.TestCase):
    setUpClass = acceptance.SettingsLayoutAcceptance.__dict__['setUpClass']
    setUp = acceptance.SettingsLayoutAcceptance.setUp
    tearDown = acceptance.SettingsLayoutAcceptance.tearDown
    settle = acceptance.SettingsLayoutAcceptance.settle

    def test_transfer_rows_follow_content_after_state_and_width_changes(self):
        snapshot = []
        self.window.files.snapshot = lambda: snapshot
        self.window._select_page('transfers')
        ledger = self.window._page_ledgers['transfers']
        problems = []
        for states in (('offered', 'error', 'transferring'),
                       ('complete', 'paused', 'awaiting_accept'),
                       ('offered', 'error', 'transferring')):
            snapshot[:] = [dict(id=str(index), peer='synthetic-peer',
                name='Synthetic design pack with a long file name.zip',
                direction='receive' if index == 0 else 'send', state=state,
                total=204800, done=102400, path='C:/Synthetic/Received.zip',
                error='Synthetic connection interrupted.' if state == 'error' else '')
                for index, state in enumerate(states)]
            self.window.files_page.refresh([('synthetic-peer', 'Synthetic paired desktop')])
            ledger.select('file-activity')
            for width in (640, 1300, 640):
                self.window.resize(width, 700)
                self.settle()
                for row in self.window.files_page._rows.values():
                    name_height = row.name.heightForWidth(row.name.width())
                    status_height = row.status.heightForWidth(row.status.width())
                    buttons = [button for button in (row.accept, row.cancel, row.resume, row.reveal, row.copy)
                               if button.isVisibleTo(row)]
                    action_height = (sum(max(30, button.sizeHint().height()) for button in buttons)
                                     + max(0, len(buttons) - 1) * row.actions.spacing()
                                     if row.width() < 600 else
                                     max((max(30, button.sizeHint().height()) for button in buttons), default=0))
                    compact = 16 + name_height + status_height + action_height + 24
                    if row.progress.isVisibleTo(row):
                        compact += row.progress.height() + 6
                    metrics = dict(width=width, state=row.item['state'], row=row.size().toTuple(),
                        module=(self.window.files_page.transfers.size().toTuple(),
                                self.window.files_page.transfers.minimumHeight(),
                                self.window.files_page.transfers.sizeHint().toTuple(),
                                self.window.files_page.transfers.minimumSizeHint().toTuple(),
                                self.window.files_page.transfers.heightForWidth(self.window.files_page.transfers.width()),
                                getattr(self.window.files_page.transfers, '_column_fit_base_height', None),
                                getattr(self.window.files_page.transfers, '_column_fit_applied_height', None)),
                        minimum=row.minimumHeight(), hint=row.sizeHint().height(),
                        minimum_hint=row.minimumSizeHint().height(), hfw=row.heightForWidth(row.width()),
                        base=getattr(row, '_column_fit_base_height', None),
                        applied=getattr(row, '_column_fit_applied_height', None),
                        name=(row.name.height(), name_height, row.name.minimumHeight(),
                              getattr(row.name, '_column_fit_base_height', None),
                              getattr(row.name, '_column_fit_applied_height', None)),
                        status=(row.status.height(), status_height, row.status.minimumHeight(),
                                getattr(row.status, '_column_fit_base_height', None),
                                getattr(row.status, '_column_fit_applied_height', None)), compact=compact)
                    if (row.height() > compact or row.minimumHeight() > compact
                            or row.name.height() > name_height + 2
                            or row.status.height() > status_height + 2
                            or row.status.y() - row.name.geometry().bottom() > 12):
                        problems.append(metrics)
                    if buttons:
                        previous = row.progress if row.progress.isVisibleTo(row) else row.status
                        action_top = min(button.mapTo(row, QPoint()).y() for button in buttons)
                        if action_top - previous.geometry().bottom() > 12:
                            problems.append(dict(width=width, state=row.item['state'],
                                                 action_gap=action_top - previous.geometry().bottom()))
                module = self.window.files_page.transfers
                if module.height() > module.heightForWidth(module.width()) + 2:
                    problems.append(dict(width=width, module_height=module.height(),
                                         module_content_height=module.heightForWidth(module.width())))
                rows = sorted(self.window.files_page._rows.values(), key=lambda row: row.y())
                for previous, following in zip(rows, rows[1:]):
                    if following.y() - previous.geometry().bottom() > 20:
                        problems.append(dict(width=width, row_gap=following.y() - previous.geometry().bottom()))
        self.assertTrue(not problems, str(problems[:6]))

    def test_crossing_help_keeps_disclosure_buttons_compact(self):
        for width in (640, 1300, 640):
            self.window.resize(width, 700)
            self.window._select_page('crossing')
            page = self.window.crossing_page
            for _item, cap in page._records:
                page.select(cap.key)
                self.settle()
            page.show_extras(False)
            page.show_advanced_edges(True)
            for name in ('other_ways_button', 'ways_help_button'):
                button = getattr(page, name)
                button.setChecked(True)
                self.settle()
                # The disclosure animates open; measuring part-way reads the gap still closing.
                QTest.qWait(500)
                self.settle()
                with self.subTest(width=width, disclosure=name):
                    for action in (page.other_ways_button, page.ways_help_button):
                        self.assertLessEqual(action.height(), action.sizeHint().height() + 2,
                                             f'{action.text()}: {action.geometry()}')
                    section = page.sections['ways'][0]
                    body = section.layout()
                    visible = [body.itemAt(i) for i in range(body.count())
                               if not body.itemAt(i).isEmpty()]
                    used = sum(item.geometry().height() for item in visible)
                    used += body.spacing() * max(0, len(visible) - 1)
                    margins = body.contentsMargins()
                    used += margins.top() + margins.bottom()
                    self.assertLessEqual(section.height() - used, 12,
                                         f'Section height={section.height()}, used with card padding={used}')
                button.setChecked(False)
            page.show_advanced_edges(False)

    def test_custom_colour_reopen_matches_selected_mode(self):
        self.window._select_page('design')
        for _ in range(2):
            self.window._open_custom_colour()
            self.settle()
            gradient = self.window.custom_colour_mode.value == 'gradient'
            self.assertEqual(self.window.custom_colour_count_row.isVisible(), gradient)
            self.assertEqual(self.window.custom_colour_angle_row.isVisible(), gradient)
            self.window.custom_colour_mode.set_value('gradient')
            self.window._custom_colour_mode_changed('gradient')
            self.window.custom_colour_count.setValue(8)
            self.window._close_custom_colour()
            self.settle()

    def test_all_segmented_options_fit_after_page_and_width_changes(self):
        for width in (640, 1300, 640):
            self.window.resize(width, 700)
            for page in ('features', 'advanced', 'app', 'design'):
                self.window._select_page(page)
                self.settle()
                current = self.window.stack.currentWidget()
                for view in current.findChildren(widgets._SegmentedView):
                    if view.isVisibleTo(current):
                        for button in view.buttons:
                            with self.subTest(width=width, page=page, button=button.text()):
                                self.assertTrue(view.rect().contains(button.geometry()),
                                    f'button={button.geometry()}, view={view.rect()}, cap={view.cap}, '
                                    f'needed={view.heightForWidth(view.width())}')
                if page == 'design':
                    choice = self.window.glow_style_choice
                    rows = {}
                    for name, (card, _star, _preview) in choice._family_cards.items():
                        if not card.isHidden():
                            rows.setdefault(card.y(), []).append(choice._family_buttons[name])
                    for buttons in rows.values():
                        with self.subTest(width=width, card_row=True):
                            self.assertLessEqual(max(b.height() for b in buttons) - min(b.height() for b in buttons), 1)
                    columns = choice._family_layout_key[0]
                    for _title, families in choice._family_sections:
                        counts = {}
                        for family, _entries in families:
                            if family in choice._family_grid_positions:
                                row, _column = choice._family_grid_positions[family]
                                counts[row] = counts.get(row, 0) + 1
                        if counts:
                            self.assertLessEqual(max(counts.values()), columns)
                            self.assertTrue(all(counts[row] == columns for row in sorted(counts)[:-1]))
        self.window.resize(640, 700)
        self.window._select_page('crossing')
        page = self.window.crossing_page
        page.show_advanced_edges(True)
        page.ways_help_button.setChecked(True)
        self.settle()
        tools = page.mapping_tools
        needed = tools.heightForWidth(tools.width()) if tools.hasHeightForWidth() else tools.sizeHint().height()
        self.assertLessEqual(tools.height(), needed + 16)


if __name__ == '__main__':
    unittest.main()
