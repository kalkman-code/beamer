"""Measure the custom-painted Crossing labels at their actual arranged widths."""

import os
from pathlib import Path
import unittest

from PySide6.QtCore import QPoint, QRect, Qt

import test_qtport_pages as fixture
from core.tests.audio_page_fixture import AudioFixture, route


class CrossingFlowGeometry(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_painted_labels_and_rows_fit_after_repeated_width_changes(self):
        self.window._select_page("crossing")
        self.window.crossing_page.show_advanced_edges(True)
        self.window.crossing_page.other_ways_button.setChecked(True)
        ledger = self.window.crossing_ledger
        measured = {}
        for width in (640, 1300, 640, 1300, 640):
            self.window.resize(width, 720)
            fixture.settle(self.app)
            help_button = self.window.crossing_page.ways_help_button
            self.assertGreaterEqual(help_button.height(), help_button.heightForWidth(help_button.width()))
            rows = []
            for row in ledger.rows.values():
                self.assertAlmostEqual(row.height(), row.heightForWidth(row.width()), delta=1)
                for cue in (row.design_link, row.rename):
                    self.assertGreaterEqual(cue.height(), cue.heightForWidth(cue.width()))
                    self.assertLessEqual(cue.mapTo(row.machine, QPoint()).x() + cue.width(), row.machine.width())
                chips = [chip for chip in row.edge_chips.chips.values() if not chip.isHidden()]
                for index, chip in enumerate(chips):
                    room = chip.width() - 18 - (28 if chip.kind == "contact" else 0)
                    painted = chip.fontMetrics().boundingRect(
                        QRect(0, 0, room, 10000), int(Qt.TextFlag.TextWordWrap), chip.text_)
                    self.assertLessEqual(painted.width(), room, chip.text_)
                    self.assertLessEqual(painted.height() + 10, chip.height(), chip.text_)
                    self.assertAlmostEqual(chip.height(), chip.heightForWidth(chip.width()), delta=1)
                    self.assertFalse(any(chip.geometry().intersects(other.geometry()) for other in chips[index + 1:]))
                self.assertGreaterEqual(row.drawn_line.y(), row.edge_chips.geometry().bottom() + 1)
                rows.append((row.height(), tuple(chip.geometry().getRect() for chip in chips)))
            self.assertAlmostEqual(ledger.height(), sum(row.height() for row in ledger.rows.values())
                                   + (0 if ledger.header.isHidden() else ledger.header.height()), delta=1)
            if width in measured:
                details = []
                for row in ledger.rows.values():
                    cells = {}
                    for name in ('machine', 'edge', 'corner_cell', 'keys', 'status', 'design_link', 'rename', 'edge_note', 'drawn_line'):
                        widget = getattr(row, name)
                        cells[name] = dict(rect=widget.geometry().getRect(), minimum=widget.minimumSize().toTuple(),
                                           hint=widget.sizeHint().toTuple(),
                                           height_for_width=widget.heightForWidth(widget.width()))
                    details.append(dict(peer=row.peer, rect=row.geometry().getRect(), narrow=row.narrow, cells=cells))
                self.assertEqual(rows, measured[width], details)
            measured[width] = rows
        output = os.environ.get("BEAMER_QTPORT_ROW_CROP")
        if output:
            path = Path(output)
            path.parent.mkdir(parents=True, exist_ok=True)
            section = self.window.crossing_page.sections["ways"][0]
            height = ledger.mapTo(section, QPoint()).y() + ledger.height()
            self.assertTrue(fixture.capture_document(section).copy(0, 0, section.width(), height).save(str(path)))

    def test_audio_action_keeps_natural_height_below_wrapped_status(self):
        self.window._select_page("audio")
        page = self.window.audio_page
        audio = AudioFixture()
        audio.active(sound=route('blocked', 'output_missing', 'local'))
        audio.fix['sound'] = dict(
            action='retry', label='Try again',
            message='Synthetic audio status with enough complete text to wrap across several lines. ' * 4,
        )
        page._service = page.automatic.service = audio
        page._settings = lambda: audio.settings
        page.refresh()
        row = page.automatic.routes['sound']
        status, action = row.description, row.buttons[0]
        for width in (1300, 640):
            self.window.resize(width, 720)
            fixture.settle(self.app)
            self.assertTrue(action.isVisible())
            self.assertEqual(action.text(), 'Try again')
            self.assertAlmostEqual(action.height(), action.heightForWidth(action.width()), delta=1)
            status_rect = status.rect().translated(status.mapTo(row, QPoint()))
            action_rect = action.rect().translated(action.mapTo(row, QPoint()))
            self.assertLess(status_rect.bottom(), action_rect.top())
            self.assertTrue(row.contentsRect().contains(status_rect))
            self.assertTrue(row.contentsRect().contains(action_rect))
            self.assertGreaterEqual(status.height(), status.heightForWidth(status.width()))
        action.click()
        self.assertEqual(audio.calls, [('retry', 'sound')])
        audio.active()
        page.refresh()
        self.assertTrue(action.isHidden())
        output = os.environ.get("BEAMER_QTPORT_AUDIO_CROP")
        if output:
            path = Path(output)
            path.parent.mkdir(parents=True, exist_ok=True)
            self.assertTrue(fixture.capture_document(row).save(str(path)))


if __name__ == "__main__":
    unittest.main()
