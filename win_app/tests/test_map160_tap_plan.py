"""Run the committed Qt tap plan and validate the real frame/timing evidence."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


class TapPlan(unittest.TestCase):
    def test_committed_plan_produces_complete_native_evidence(self):
        if not os.environ.get('BEAMER_MAP160_EVIDENCE'):
            self.skipTest('Job evidence directory required for the recording plan')
        root = Path(__file__).resolve().parents[2]
        path = root / 'win_app/tap-plans/map160_qt.py'
        spec = importlib.util.spec_from_file_location('map160_qt_driver', path)
        driver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(driver)
        output = Path(os.environ['BEAMER_MAP160_EVIDENCE']) / 'tap-plan'
        plan = root / 'win_app/tap-plans/MAP160Qt.json'
        source = os.environ.get('MAP160_SOURCE_SHA', '0' * 40)
        with patch.object(sys, 'argv', [str(path), '--output', str(output), '--plan', str(plan)]), \
             patch.dict(os.environ, {'TGDESK_SOURCE_SHA': source}):
            self.assertEqual(driver.main(), 0)
        report = json.loads((output / 'driver-result.json').read_text())
        expected = json.loads(plan.read_text())['expectedSteps']
        self.assertEqual([step['id'] for step in report['steps']], expected)
        self.assertTrue(report['cleanup']['passed'])
        self.assertTrue(all(step['status'] == 'PASS' for step in report['steps']))
        self.assertGreater(len(report['timeline']), 20)
        self.assertTrue(all((output / step['frame']).is_file() for step in report['steps']))
        timeline = report['timeline']
        def positions(note):
            return [index for index, frame in enumerate(timeline) if frame['note'].startswith(note + ': ')]
        for count in (0, 1, 2, 5):
            note = 'Overview synthetic peer count ' + str(count)
            matches = positions(note)
            self.assertEqual(len(matches), 1, note)
            self.assertTrue((output / timeline[matches[0]]['file']).is_file(), note)
            self.assertEqual(timeline[matches[0]]['note'].split(': ', 1)[1], 'Synthetic workstation 0 · Offline' if count else 'No computer paired')
        for before, destination, after in (
                ('Design raw colour draft before App cue', 'Design draft App destination', 'Design raw colour draft after Back'),
                ('Action desktop draft before assignment cue', 'Action canonical assignment destination', 'Action desktop draft after Back'),
                ('Action SSH draft before assignment cue', 'Action SSH canonical assignment destination', 'Action SSH draft after Back')):
            for note in (before, destination, after):
                self.assertTrue(positions(note), note)
            self.assertLess(max(positions(before)), min(positions(destination)))
            self.assertLess(max(positions(destination)), min(positions(after)))
            for note in (before, after):
                values = [timeline[index]['note'].removeprefix(note + ': ') for index in positions(note)]
                expected = ('#12', 'bad colour') if note.startswith('Design') else ('unfinished-user',) if 'SSH' in note else ('F9',)
                for value in expected:
                    self.assertTrue(any(value in text for text in values), (note, value, values))
        validator = os.environ.get('BEAMER_MAP160_GATE_VALIDATOR')
        if validator:
            sys.path.insert(0, str(Path(validator).parent))
            spec = importlib.util.spec_from_file_location('map160_gate_validator', validator)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.validate_result(report, json.loads(plan.read_text()), output, source)
