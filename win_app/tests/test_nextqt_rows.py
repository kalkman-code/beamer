"""Current flat/compact row journeys, using isolated settings and offscreen Qt events."""

import unittest

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

import test_qtport_pages as fixture
import app_config
import feature_ledger
import widgets


class NextQtRows(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_every_available_row_retains_its_actual_controls_after_page_return(self):
        before = self.window.config_path.read_bytes()
        rows = controls = informational = 0
        pages = {}
        expected = {(page, capability.key) for page, ledger in self.window._page_ledgers.items()
                    for _item, capability in ledger._records
                    if feature_ledger.is_available(capability.controls)}
        covered = set()
        for page, ledger in self.window._page_ledgers.items():
            self.window._select_page(page)
            if hasattr(ledger, 'set_visible_keys'):
                ledger.set_visible_keys(None)
            for item, capability in ledger._records:
                if not feature_ledger.is_available(capability.controls):
                    continue
                with self.subTest(page=page, row=capability.key):
                    ledger.select(capability.key)
                    fixture.settle(self.app)
                    if capability.key == 'crossing-profile':
                        self.assertTrue(ledger.showing_extras)
                        self.assertTrue(self.window.profile_controls.isVisibleTo(self.window))
                    actual = (ledger.row_controls(item) if item is not None and hasattr(ledger, 'register')
                              else feature_ledger.row_controls(capability.controls))
                    visible = [control for control in actual if control.isVisibleTo(self.window)]
                    if actual:
                        self.assertTrue(visible, capability.key)
                    else:
                        informational += 1
                    self.window._select_page('app' if page != 'app' else 'readiness')
                    self.window._select_page(page)
                    ledger.select(capability.key)
                    fixture.settle(self.app)
                    for control in visible:
                        self.assertTrue(control.isVisibleTo(self.window), capability.key)
                    rows += 1
                    controls += len(visible)
                    pages[page] = pages.get(page, 0) + 1
                    covered.add((page, capability.key))
        self.assertEqual(covered, expected)
        self.assertGreater(controls, 0)
        self.assertEqual(self.window.config_path.read_bytes(), before)
        print(f'NEXTQT actual rows={rows} visible controls={controls} informational={informational} pages={pages}',
              flush=True)

    def test_emergency_return_records_saves_and_survives_narrow_page_returns(self):
        page, ledger, capability = next(
            (page, ledger, capability) for page, ledger in self.window._page_ledgers.items()
            for _item, capability in ledger._records if capability.key == 'home-shortcut')
        self.window._select_page(page)
        ledger.select(capability.key)
        fixture.settle(self.app)
        recorder = self.window.home_chord_recorder
        self.assertIsInstance(recorder, widgets.JumpKeyRecorder)
        self.assertTrue(recorder.isVisibleTo(self.window))
        QTest.mouseClick(recorder, Qt.MouseButton.LeftButton, pos=QPoint(8, recorder.height() // 2))
        self.assertTrue(recorder.armed)
        QTest.keyClick(recorder, Qt.Key.Key_J,
                       Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier)
        self.assertFalse(recorder.armed)
        self.assertEqual(recorder.value, 'alt+shift+j')
        self.assertEqual(app_config.load_config(self.window.config_path).home_chord, recorder.value)
        for width in (640, 1300, 640):
            self.window._select_page('app')
            self.window.resize(width, 720)
            self.window._select_page(page)
            ledger.select(capability.key)
            fixture.settle(self.app)
            self.assertTrue(recorder.isVisibleTo(self.window))
            self.assertEqual(recorder.value, 'alt+shift+j')
            QTest.mouseClick(recorder, Qt.MouseButton.LeftButton)
            self.assertTrue(recorder.armed)
            self.window._select_page('app')
            fixture.settle(self.app)
            self.assertFalse(recorder.armed)
        self.assertEqual(app_config.load_config(self.window.config_path).home_chord, 'alt+shift+j')


if __name__ == '__main__':
    unittest.main()
