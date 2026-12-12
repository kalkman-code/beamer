import copy
from pathlib import Path
import tempfile
import unittest
import uuid

from core import beam, beam_editor, beam_source
from core.beam_gestures import CaptureResult, GateEvent
from core.beam_store import BeamStore


class EditorTests(unittest.TestCase):
    def test_descriptions_name_enum_values_and_preserve_user_slots(self):
        for action, label in beam_editor.BEAMER_ACTION_NAMES.items():
            with self.subTest(action=action):
                editor = beam_editor.FlowEditor({'version': 1, 'name': 'my_action_name',
                    'steps': [{'kind': 'beamer', 'action': action}]})
                before = copy.deepcopy(editor.action)
                self.assertIn('Beamer action: ' + label, editor.summary('Europe/London'))
                self.assertEqual(editor.action, before)
                self.assertNotIn(action, editor.rows()[0][2])
        for result, label in beam_editor.RESULT_NAMES.items():
            self.assertEqual(beam_editor.describe({'kind': 'if',
                'condition': {'kind': 'last_result', 'is': result}}), 'If Previous step result: ' + label)
        for modifier, label in beam_editor.MODIFIER_NAMES.items():
            self.assertEqual(beam_editor.describe({'kind': 'chord', 'key': 'page_up',
                'modifiers': [modifier]}), 'Shortcut: ' + label + ' + Page up')
        self.assertEqual(beam_editor.describe({'kind': 'chord', 'key': 'p', 'modifiers': []}), 'Shortcut: P')
        self.assertEqual(beam_editor.describe({'kind': 'key', 'key': 'esc'}), 'Press key: Escape')
        self.assertEqual(beam_editor.describe({'kind': 'open_app', 'binding': 'my_app_slot'}),
                         'Open app: my_app_slot')
        self.assertEqual(beam_editor.describe({'kind': 'if',
            'condition': {'kind': 'machine', 'is': 'my_computer_slot'}}), 'If Computer: my_computer_slot')

    def test_literal_text_summary_counts_utf8_bytes_and_uses_singular_for_one(self):
        for text, expected in (('', '0 bytes'), ('x', '1 byte'), ('xy', '2 bytes'), ('é', '2 bytes')):
            with self.subTest(text=text):
                step = {'kind': 'text', 'text': text, 'app': 'my_app_slot'}
                self.assertEqual(beam_editor.describe(step), 'Type text: ' + expected + ' of literal text · app my_app_slot')

    def test_enum_descriptions_and_choices_use_the_current_translation(self):
        from unittest.mock import patch
        with patch.object(beam_editor, 'tr', side_effect=lambda text: 'translated:' + text):
            self.assertEqual(beam_editor.modifier_title(['primary', 'shift']),
                             'translated:Primary + translated:Shift')
            self.assertEqual(beam_editor.describe({'kind': 'beamer', 'action': 'return_home'}),
                             'translated:Beamer action: translated:Return home')
            self.assertEqual(beam_editor.describe({'kind': 'if',
                'condition': {'kind': 'last_result', 'is': 'failure'}}),
                'If translated:Previous step result: translated:Failure')

    def test_shape_names_translate_without_changing_wire_identifiers(self):
        from core import i18n
        from unittest.mock import patch
        try:
            with patch.dict('os.environ', {'BEAMER_LANGUAGE': 'qps'}):
                i18n.install('auto')
                choices = [(shape, i18n.tr(beam_editor.SHAPE_NAMES[shape])) for shape in beam.SHAPES]
                self.assertEqual(tuple(shape for shape, _title in choices), beam.SHAPES)
                self.assertTrue(all(title.startswith('⟦') and title.endswith('⟧') for _shape, title in choices))
                self.assertEqual(dict(choices)['arrowLeft'], i18n.tr('Arrow left'))
        finally:
            i18n.install('en')

    def test_switch_draft_explains_terminal_structure_and_native_unavailability(self):
        editor = beam_editor.FlowEditor()
        path = editor.insert(kind='switch_machine')
        label = beam_editor.describe(editor.step(path))
        self.assertIn('last step', label)
        self.assertIn('unavailable', label)
        summary = editor.summary('Europe/London')
        self.assertIn('continuation is unavailable', summary)
        self.assertIn('Native computer switching is unavailable', summary)

    def test_native_name_and_step_fields_support_dry_run_and_disabled_save(self):
        class NativeText(str):
            pass

        with tempfile.TemporaryDirectory() as directory:
            store = BeamStore(Path(directory) / 'library.json', 'AQEBAQEBAQEBAQEBAQEBAQ')
            set_id = str(uuid.uuid4())
            store.create_set(set_id, NativeText('Personal'), private=True)
            editor = beam_editor.FlowEditor()
            path = editor.insert(kind='text')
            editor.set_name(NativeText('Native action'))
            self.assertIs(type(editor.action['name']), str)
            editor.update(path, {'kind': 'text', 'text': NativeText('Hello'), 'app': NativeText('editor')})
            self.assertIn('Dry-run: Native action', editor.summary())
            draft = store.get_draft(editor.save(store, set_id, 'circle'))
            self.assertEqual(draft['action']['steps'], [{'kind': 'text', 'text': 'Hello', 'app': 'editor'}])
            self.assertFalse(draft['enabled'])
            self.assertEqual(store.owner_snapshot()['actions'], [])

    def test_all_step_templates_are_valid_in_context(self):
        for kind in beam_editor.STEP_KINDS:
            with self.subTest(kind=kind):
                editor = beam_editor.FlowEditor()
                editor.insert(kind=kind)
                editor.validate()
        for predicate in beam_editor.PREDICATES:
            editor = beam_editor.FlowEditor()
            editor.insert(kind='key')
            path = editor.insert(kind='if', predicate=predicate)
            editor.insert(path + ('then',), 'chord')
            editor.insert(path + ('else',), 'beamer')
            editor.validate()
            summary = editor.summary('Europe/London')
            self.assertIn('Otherwise', summary)
            self.assertIn('Europe/London', summary)
            self.assertIn(beam_editor.PREDICATE_NAMES[predicate], summary)

    def test_editing_operations_preserve_branches_and_order(self):
        editor = beam_editor.FlowEditor()
        root = editor.insert(kind='if')
        first = editor.insert(root + ('then',), 'key')
        second = editor.duplicate(first)
        changed = editor.step(second)
        changed['key'] = 'b'
        editor.update(second, changed)
        changed['key'] = 'c'
        self.assertEqual('b', editor.step(second)['key'])
        self.assertEqual(first, editor.move(second, -1))
        self.assertEqual('b', editor.step(first)['key'])
        editor.remove(first)
        self.assertEqual('space', editor.step(first)['key'])
        self.assertIn((root + ('else',), 1, 'Otherwise'), editor.rows())

    def test_invalid_edits_are_atomic_and_terminal_switch_stays_terminal(self):
        editor = beam_editor.FlowEditor()
        branch = editor.insert(kind='if')
        switch = editor.insert(branch + ('then',), 'switch_machine')
        before = copy.deepcopy(editor.action)
        with self.assertRaises(beam.BeamError):
            editor.insert(kind='text')
        self.assertEqual(before, editor.action)
        with self.assertRaises(beam.BeamError):
            editor.insert(branch + ('then',), 'key')
        self.assertEqual(before, editor.action)
        editor.remove(switch)
        editor.insert(kind='key')
        self.assertEqual(2, len(editor.action['steps']))

    def test_budget_applies_to_inactive_branch_and_duplicate(self):
        editor = beam_editor.FlowEditor()
        branch = editor.insert(kind='if')
        path = editor.insert(branch + ('else',), 'text')
        editor.update(path, {'kind': 'text', 'text': 'x' * 4096, 'app': 'app'})
        with self.assertRaises(beam.BeamError):
            editor.duplicate(path)
        self.assertEqual(4096, len(editor.step(path)['text']))
        for _ in range(30):
            editor.insert(branch + ('then',), 'key')
        with self.assertRaises(beam.BeamError):
            editor.insert(branch + ('then',), 'key')

    def test_last_result_needs_previous_step_and_depth_is_bounded(self):
        editor = beam_editor.FlowEditor()
        with self.assertRaises(beam.BeamError):
            editor.insert(kind='if', predicate='last_result')
        self.assertEqual([], editor.action['steps'])
        parent = ()
        for _ in range(4):
            parent = editor.insert(parent, 'if') + ('then',)
        with self.assertRaises(beam.BeamError):
            editor.insert(parent, 'if')

    def test_save_never_approves_and_snapshot_is_detached(self):
        with tempfile.TemporaryDirectory() as directory:
            store = BeamStore(Path(directory) / 'library.json', 'AQEBAQEBAQEBAQEBAQEBAQ')
            set_id = str(uuid.uuid4())
            store.create_set(set_id, 'Personal', private=True)
            editor = beam_editor.FlowEditor()
            editor.insert(kind='if')
            draft_id = editor.save(store, set_id, 'circle')
            draft = store.get_draft(draft_id)
            self.assertFalse(draft['enabled'])
            self.assertEqual([], store.owner_snapshot()['actions'])
            snapshot = store.owner_snapshot()
            snapshot['drafts'][0]['action']['name'] = 'Changed externally'
            snapshot['sets'][0]['private'] = False
            self.assertEqual('New action', store.get_draft(draft_id)['action']['name'])
            self.assertTrue(store.get_set(set_id)['private'])
            self.assertIn('Execution is unavailable', editor.summary())

    def test_dry_run_preserves_document_and_rejects_incomplete_document(self):
        editor = beam_editor.FlowEditor()
        with self.assertRaises(beam.BeamError):
            editor.summary()
        editor.insert(kind='open_url')
        before = copy.deepcopy(editor.action)
        editor.summary()
        self.assertEqual(before, editor.action)

    def test_resaving_local_draft_preserves_identity_and_detects_concurrent_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            store = BeamStore(Path(directory) / 'library.json', 'AQEBAQEBAQEBAQEBAQEBAQ')
            set_id = str(uuid.uuid4())
            store.create_set(set_id, 'Personal', private=True)
            editor = beam_editor.FlowEditor()
            editor.insert(kind='key')
            identity = editor.save(store, set_id, 'circle')
            original = store.get_draft(identity)
            editor.set_name('Edited draft')
            returned = editor.save(store, set_id, 'circle', draft_id=identity, expected_draft=original)
            self.assertEqual(identity, returned)
            self.assertEqual(1, len(store.owner_snapshot()['drafts']))
            self.assertEqual(original['action_id'], store.get_draft(identity)['action_id'])
            with self.assertRaises(ValueError):
                editor.save(store, set_id, 'circle', draft_id=identity, expected_draft=original)
            self.assertEqual('Edited draft', store.get_draft(identity)['action']['name'])
            self.assertFalse(store.get_draft(identity)['enabled'])

    def test_save_drops_bindings_no_step_uses(self):
        stale = {'kind': 'app', 'identity': '/Users/me/Old.app', 'label': 'Old'}
        live = {'kind': 'app', 'identity': '/Applications/New.app', 'label': 'New'}
        with tempfile.TemporaryDirectory() as directory:
            store = BeamStore(Path(directory) / 'library.json', 'AQEBAQEBAQEBAQEBAQEBAQ')
            set_id = str(uuid.uuid4())
            store.create_set(set_id, 'Personal', private=True)
            editor = beam_editor.FlowEditor({'version': 1, 'name': 'x',
                'steps': [{'kind': 'open_app', 'binding': 'new_app'}]})
            bindings = {'old_app': stale, 'new_app': live}
            identity = editor.save(store, set_id, 'circle', bindings=bindings)
            self.assertEqual({'new_app': live}, store.get_draft(identity)['bindings'])
            self.assertIn('old_app', bindings)
            draft = store.get_draft(identity)
            editor.save(store, set_id, 'circle', draft_id=identity, expected_draft=draft, bindings=bindings)
            self.assertEqual({'new_app': live}, store.get_draft(identity)['bindings'])

    def test_source_preferences_default_off_and_strict(self):
        self.assertFalse(beam_source.preferences()['enabled'])
        for changes in ({'enabled': 1}, {'sound': 'yes'}, {'trigger_id': 1}, {'unknown': True}):
            with self.assertRaises(beam.BeamError):
                beam_source.preferences(dict(beam_source.DEFAULTS, **changes))
        self.assertIn('No match', beam_source.feedback(CaptureResult(GateEvent.NO_MATCH)))
        self.assertIn('cancelled', beam_source.feedback(CaptureResult(GateEvent.CANCELLED)))
        recognised = beam_source.feedback(CaptureResult(GateEvent.RECOGNISED, shape='circle'))
        self.assertIn('circle', recognised)
        self.assertNotIn('unavailable', recognised)


if __name__ == '__main__':
    unittest.main()
