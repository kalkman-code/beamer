"""Native editor controls with synthetic libraries, without hooks or visible windows."""

from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace
import json
import tempfile
import unittest
import uuid
from unittest import mock

from mac_app.tests.design_offscreen import offscreen_control_window
from core.beam_editor import FlowEditor
from core.beam_store import BeamStore
from core import feature_flags
from core import beam_flow


class BeamEditorUITests(unittest.TestCase):
    def test_keyboard_mouse_capabilities_hide_action_rows_without_a_runtime(self):
        original_runtime = self.editor.runtime
        original_library = self.editor.library_available
        try:
            self.editor.runtime = None
            unavailable = self.editor.capability_modules()
            self.assertNotIn("beam-library", unavailable)
            self.assertNotIn("beam-draft", unavailable)
            self.editor.runtime = SimpleNamespace()
            self.editor.library_available = False
            unavailable = self.editor.capability_modules()
            self.assertNotIn("beam-library", unavailable)
            self.assertNotIn("beam-draft", unavailable)
            self.editor.library_available = True
            available = self.editor.capability_modules()
            self.assertIs(available["beam-library"], self.editor.recognition_module.view)
            self.assertIs(available["beam-draft"], self.editor.draft_module.view)
        finally:
            self.editor.runtime = original_runtime
            self.editor.library_available = original_library

    def test_selected_local_set_scopes_runtime_and_cancels_pending_work(self):
        class Runtime:
            local_set_id = None
            def __init__(self): self.stops = 0
            def stop_all(self): self.stops += 1
        runtime = Runtime()
        self.editor.runtime = runtime
        self.editor.select_set(self.set_id)
        self.assertEqual(runtime.local_set_id, self.set_id)
        self.assertEqual(runtime.stops, 1)
        self.editor.select_set('')
        self.assertEqual(runtime.local_set_id, '')
        self.assertEqual(runtime.stops, 2)

    def setUp(self):
        self.beam_enabled = mock.patch.object(feature_flags, "BEAM_ENABLED", True)
        self.beam_enabled.start()
        self.addCleanup(self.beam_enabled.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        self.editor = self.control.beam_workbench
        self.editor.store = BeamStore(Path(self.directory.name) / 'beam.json', 'AQEBAQEBAQEBAQEBAQEBAQ')
        self.editor.import_flow_button.set_enabled(True)
        self.set_id = str(uuid.uuid4())
        self.editor.store.create_set(self.set_id, 'Synthetic personal set', private=True)
        self.editor.refresh_library()
        self.editor.set_picker.value = self.set_id
        self.editor.select_set(self.set_id)

    def test_library_summaries_name_draft_states_and_count_authorised_sources(self):
        import copy
        snapshot = {'actions': [dict(action_id='action-' + str(count), set_id=self.set_id,
                        shape='circle', action={'name': 'Action ' + str(count)}, sources=['source'] * count,
                        missing_bindings=['my_unbound_slot']) for count in (0, 1, 2)],
                    'drafts': [dict(draft_id=state, set_id=self.set_id, action={'name': state + '_draft_name'},
                                   kind='put', status=state) for state in ('pending', 'conflict')]}
        before = copy.deepcopy(snapshot)
        with mock.patch.object(self.editor.store, 'owner_snapshot', return_value=snapshot), \
                mock.patch.object(self.editor, 'load_action'):
            self.editor.select_set(self.set_id)
        choices = dict(self.editor.library.choices)
        for count in (0, 1, 2):
            self.assertIn('cannot run · ' + f'{count} authorised source'
                          + ('' if count == 1 else 's'), choices['action-' + str(count)])
            self.assertIn('Unbound: my_unbound_slot', choices['action-' + str(count)])
        self.assertEqual(choices['draft:pending'], 'pending_draft_name (disabled draft: Needs review)')
        self.assertEqual(choices['draft:conflict'], 'conflict_draft_name (disabled draft: Conflict)')
        self.assertEqual(snapshot, before)

    def test_beamer_action_and_modifier_pickers_keep_wire_values_and_human_labels(self):
        from core import beam, beam_editor
        self.editor.kind.value = 'beamer'
        self.editor.add_step()
        self.assertEqual(self.editor.fields['action'].choices,
                         [(key, beam_editor.BEAMER_ACTION_NAMES[key]) for key in beam.BEAMER_ACTIONS])
        with mock.patch.object(self.editor, 'ask_discard', return_value=True):
            self.editor.discard_changes()
        self.editor.kind.value = 'chord'
        self.editor.add_step()
        choices = dict(self.editor.fields['modifiers'].choices)
        self.assertEqual(choices[('primary',)], 'Primary')
        self.assertEqual(choices[('primary', 'shift')], 'Primary + Shift')
        self.assertEqual(self.editor.model.step((0,))['modifiers'], ['primary'])

    def test_modifier_native_indices_match_wire_values_without_duplicate_titles(self):
        from core import beam_editor
        standard = [(), ('primary',), ('primary', 'shift'), ('ctrl',), ('alt',), ('shift',), ('cmd',)]
        for initial in (('primary',), ('ctrl', 'alt')):
            with self.subTest(modifiers=initial):
                self.editor.model = beam_editor.FlowEditor({'version': 1, 'name': 'Modifier mapping',
                    'steps': [{'kind': 'chord', 'key': 'p', 'modifiers': list(initial)}]})
                self.editor.selected = None
                self.editor._property_baseline = None
                self.editor.refresh_outline()
                picker = self.editor.fields['modifiers']
                expected = list(dict.fromkeys(standard + [initial]))
                self.assertEqual(picker.popup.numberOfItems(), len(expected))
                self.assertEqual(picker.popup.titleOfSelectedItem(), beam_editor.modifier_title(initial))
                self.assertEqual(picker.value, initial)
                for index, modifiers in enumerate(expected):
                    picker.popup.selectItemAtIndex_(index)
                    self.assertEqual(picker.popup.titleOfSelectedItem(), beam_editor.modifier_title(modifiers))
                    self.assertEqual(picker.value, modifiers)
                    self.assertEqual(self.editor.property_values()['modifiers'], modifiers)
                picker.value = initial
                self.editor.apply_step()
                self.assertEqual(self.editor.model.step((0,))['modifiers'], list(initial))

    def test_extras_feature_reaches_the_editor_without_pairing(self):
        self.control._select_page('features')
        self.control.feature_ledger.select('beam')
        self.assertEqual('features', self.control.page)
        self.assertEqual('beam', self.control.feature_ledger.selected)
        self.assertFalse(self.editor.enabled.value)
        self.assertEqual('Action set', self.editor.set_picker.popup.accessibilityLabel())

    def test_feedback_stays_visible_in_each_split_beam_panel_without_saving(self):
        import copy
        before = copy.deepcopy(self.control.settings_store.current())
        self.control._select_page('features')
        owners = (self.editor.recognition_module.view, self.editor.activation_module.view,
                  self.editor.draft_module.view)
        self.assertEqual(len(self.editor.feedback_labels), len(owners))
        # Without a runtime only the Beam row is listed (ask 87); its feedback must still show.
        shown = {item[0] for item in self.control.feature_ledger.capabilities}
        self.assertEqual({'beam'}, shown & {'beam', 'beam-library', 'beam-draft'})
        for key in ('beam',):
            self.control.feature_ledger.select(key)
            help_text = self.editor.status.text
            for panel in self.editor.PANELS:
                self.editor.message('Synthetic Beam feedback ' + panel, panel=panel)
            visible = [label for label in self.editor.feedback_labels
                       if label.view.window() is not None and not label.view.isHiddenOrHasHiddenAncestor()]
            self.assertTrue(visible)
            # Each result shows once, and the help text above it stays.
            shown = [label.text for label in visible]
            self.assertEqual(len(shown), len(set(shown)))
            self.assertEqual(self.editor.status.text, help_text)
            self.assertTrue(self.control.feature_ledger.sections[key].always_open)
            for label, owner in zip(self.editor.feedback_labels, owners):
                self.assertTrue(label.view.isDescendantOf_(owner))
        self.assertEqual(self.control.settings_store.current(), before)

    def test_missing_library_is_said_once_and_a_runtime_never_reads_unavailable(self):
        import beam_ui
        broken = beam_ui.Editor(self.control)
        said = [label for label in broken.feedback_labels if 'Beam library unavailable' in label.text]
        self.assertEqual(said, [])
        self.assertIn('Beam library unavailable', broken.status.text)
        runtime = SimpleNamespace(local_set_id='', stop_all=lambda: None)
        working = beam_ui.Editor(self.control, runtime=runtime)
        activation = working.feedback_labels[1]
        self.assertTrue(activation.view.isHidden())
        self.assertNotIn('unavailable', activation.text)
        working.message('Synthetic Beam feedback')
        said = [label for label in working.feedback_labels
                if not label.view.isHidden() and label.text == 'Synthetic Beam feedback']
        self.assertEqual(said, [activation])
        self.assertFalse(self.control.window.isVisible())

    def test_nested_draft_round_trip_and_dry_run_do_not_approve(self):
        self.editor.kind.value = 'if'
        self.editor.add_step()
        self.editor.parent.value = (0, 'then')
        self.editor.kind.value = 'key'
        self.editor.add_step()
        self.editor.dry_run()
        self.assertIn('Otherwise', self.editor.preview.text)
        self.assertIn('No apps opened', self.editor.preview.text)
        self.editor.save()
        snapshot = self.editor.store.owner_snapshot()
        self.assertEqual([], snapshot['actions'])
        self.assertEqual(1, len(snapshot['drafts']))
        self.assertFalse(snapshot['drafts'][0]['enabled'])
        self.assertEqual('if', self.editor.model.action['steps'][0]['kind'])
        identity = snapshot['drafts'][0]['draft_id']
        self.editor.name.setStringValue_('Edited again')
        self.editor.save()
        snapshot = self.editor.store.owner_snapshot()
        self.assertEqual(1, len(snapshot['drafts']))
        self.assertEqual(identity, snapshot['drafts'][0]['draft_id'])

    def test_selected_raw_draft_is_enabled_only_after_explicit_review(self):
        self.editor.runtime = SimpleNamespace(authority_review=nullcontext, physical_serial=lambda: 0,
            local_approval=lambda serial: serial == 0, local_set_id=self.set_id, stop_all=lambda: None)
        action_id = str(uuid.uuid4())
        draft_id = self.editor.store.local_put(self.set_id, action_id, 'circle',
            {'version': 1, 'name': 'Consent', 'steps': [{'kind': 'key', 'key': 'space'}]},
            base_revision=0, base_collection_revision=self.editor.store.collection_revision)
        self.assertNotIn('draft_id', self.editor.store.get_draft(draft_id))
        self.editor.refresh_library()
        self.editor.library.value = 'draft:' + draft_id
        from beam_ui import AppKit

        class Alert:
            @classmethod
            def alloc(cls): return cls()
            def init(self): return self
            def setMessageText_(self, _text): pass
            def setInformativeText_(self, _text): pass
            def addButtonWithTitle_(self, _title): pass
            def runModal(self): return AppKit.NSAlertSecondButtonReturn

        with mock.patch.object(AppKit, 'NSAlert', Alert):
            self.editor.review_selected_draft()
        approved = self.editor.store.get_action(self.set_id, action_id)
        self.assertTrue(approved['enabled'])
        self.assertTrue(approved['reviewed'])

    def test_flow_import_reviews_unverified_metadata_duplicates_and_applies_disabled_draft(self):
        action = {'version': 1, 'name': 'Portable workspace', 'steps': [
            {'kind': 'if', 'condition': {'kind': 'machine', 'is': 'workstation'},
             'then': [{'kind': 'text', 'text': 'Exact branch words'}],
             'else': [{'kind': 'open_url', 'url': 'https://example.test/private'}]}]}
        action_id = str(uuid.uuid4())
        existing = self.editor.store.local_put(self.set_id, action_id, 'circle', action,
            base_revision=0, base_collection_revision=self.editor.store.collection_revision)
        self.editor.store.approve_draft(existing)
        self.editor.refresh_library()
        portable = {'format': 'beamer-flow', 'version': 1, 'name': action['name'],
                    'creator': 'Unverified author', 'licence': 'Unverified terms', 'steps': action['steps']}

        class URL:
            def __init__(self, path): self._path = path
            def path(self): return self._path
        class Panel:
            def __init__(self, path): self.url = URL(path)
            def setAllowedFileTypes_(self, _value): pass
            def setCanChooseFiles_(self, _value): pass
            def setCanChooseDirectories_(self, _value): pass
            def setAllowsMultipleSelection_(self, _value): pass
            def setPrompt_(self, _value): pass
            def runModal(self): return self.response
            def URL(self): return self.url
        class OpenPanel:
            selected = None
            @classmethod
            def openPanel(cls):
                panel = Panel(cls.selected)
                from beam_ui import AppKit
                panel.response = AppKit.NSModalResponseOK
                return panel
        class Alert:
            instances = []
            @classmethod
            def alloc(cls): return cls()
            def init(self):
                self.__class__.instances.append(self)
                return self
            def setMessageText_(self, value): self.message = value
            def setInformativeText_(self, value): self.informative = value
            def setAccessoryView_(self, value): self.accessory = value
            def addButtonWithTitle_(self, _value): pass
            def runModal(self):
                from beam_ui import AppKit
                return AppKit.NSAlertSecondButtonReturn

        from beam_ui import AppKit
        with tempfile.NamedTemporaryFile(suffix='.beamerflow') as source:
            source.write(json.dumps(portable).encode('utf-8')); source.flush()
            OpenPanel.selected = source.name
            with mock.patch.object(AppKit, 'NSOpenPanel', OpenPanel):
                with mock.patch.object(AppKit, 'NSAlert', Alert):
                    self.editor.import_flow_button.view.performClick_(None)

        alert = Alert.instances[-1]
        self.assertIn('Unverified author', alert.informative)
        self.assertIn('Unverified terms', alert.informative)
        self.assertIn(action_id, alert.informative)
        scroll = next(view for view in alert.accessory.subviews()
                      if view.isKindOfClass_(AppKit.NSScrollView))
        self.assertIn('Exact branch words', scroll.documentView().string())
        self.assertIn('https://example.test/private', scroll.documentView().string())
        after = self.editor.store.owner_snapshot()
        self.assertEqual(action, self.editor.store.get_action(self.set_id, action_id)['action'])
        self.assertEqual(1, len(after['drafts']))
        imported = after['drafts'][0]
        self.assertNotEqual(action_id, imported['action_id'])
        self.assertFalse(imported['enabled'])
        self.assertEqual({}, imported['bindings'])
        self.assertEqual('local', imported['source'])

    def test_cancelled_import_picker_preserves_unsaved_editor_state(self):
        self.editor.kind.value = 'key'
        self.editor.add_step()
        self.editor.name.setStringValue_('Unsaved work')
        self.assertTrue(self.editor.dirty())
        from beam_ui import AppKit

        class Panel:
            @classmethod
            def openPanel(cls): return cls()
            def setAllowedFileTypes_(self, _value): pass
            def setCanChooseFiles_(self, _value): pass
            def setCanChooseDirectories_(self, _value): pass
            def setAllowsMultipleSelection_(self, _value): pass
            def setPrompt_(self, _value): pass
            def runModal(self): return AppKit.NSModalResponseCancel
            def URL(self): return None

        with mock.patch.object(self.editor, 'ask_discard', return_value=True) as discard_prompt:
            with mock.patch.object(AppKit, 'NSOpenPanel', Panel):
                self.editor.import_flow()
        discard_prompt.assert_not_called()
        self.assertTrue(self.editor.dirty())
        self.assertEqual('Unsaved work', self.editor.name.stringValue())

    def test_failed_import_apply_preserves_unsaved_editor_state(self):
        self.editor.kind.value = 'key'
        self.editor.add_step()
        self.editor.name.setStringValue_('Unsaved work')
        portable = {'format': 'beamer-flow', 'version': 1, 'name': 'Imported',
                    'steps': [{'kind': 'key', 'key': 'space'}]}
        from beam_ui import AppKit

        class URL:
            def __init__(self, path): self._path = path
            def path(self): return self._path
        class Panel:
            selected = None
            @classmethod
            def openPanel(cls): return cls()
            def setAllowedFileTypes_(self, _value): pass
            def setCanChooseFiles_(self, _value): pass
            def setCanChooseDirectories_(self, _value): pass
            def setAllowsMultipleSelection_(self, _value): pass
            def setPrompt_(self, _value): pass
            def runModal(self): return AppKit.NSModalResponseOK
            def URL(self): return URL(self.selected)
        class Alert:
            @classmethod
            def alloc(cls): return cls()
            def init(self): return self
            def setMessageText_(self, _value): pass
            def setInformativeText_(self, _value): pass
            def setAccessoryView_(self, _value): pass
            def addButtonWithTitle_(self, _value): pass
            def runModal(self): return AppKit.NSAlertSecondButtonReturn

        with tempfile.NamedTemporaryFile(suffix='.beamerflow') as source:
            source.write(json.dumps(portable).encode('utf-8')); source.flush()
            Panel.selected = source.name
            with mock.patch.object(AppKit, 'NSOpenPanel', Panel):
                with mock.patch.object(AppKit, 'NSAlert', Alert):
                    with mock.patch.object(self.editor, 'ask_discard', return_value=True):
                        with mock.patch.object(beam_flow, 'apply_import', side_effect=beam_flow.FlowFormatError('synthetic failure')):
                            self.editor.import_flow()
        self.assertTrue(self.editor.dirty())
        self.assertEqual('Unsaved work', self.editor.name.stringValue())

    def test_sensitive_export_without_explicit_inclusion_never_opens_save_panel(self):
        action = {'version': 1, 'name': 'Sensitive export', 'steps': [
            {'kind': 'text', 'text': 'Exact words leaving this computer'}]}
        action_id = str(uuid.uuid4())
        draft_id = self.editor.store.local_put(self.set_id, action_id, 'circle', action,
            base_revision=0, base_collection_revision=self.editor.store.collection_revision)
        self.editor.store.approve_draft(draft_id)
        self.editor.refresh_library()
        self.editor.library.value = action_id
        self.editor.load_action(action_id)

        class Alert:
            instances = []
            @classmethod
            def alloc(cls): return cls()
            def init(self):
                self.__class__.instances.append(self)
                return self
            def setMessageText_(self, value): self.message = value
            def setInformativeText_(self, value): self.informative = value
            def setAccessoryView_(self, value): self.accessory = value
            def addButtonWithTitle_(self, _value): pass
            def runModal(self):
                from beam_ui import AppKit
                def visit(view):
                    yield view
                    if hasattr(view, 'subviews'):
                        for child in view.subviews():
                            yield from visit(child)
                if self.message == 'Choose sharing terms':
                    for view in visit(self.accessory):
                        if (view.isKindOfClass_(AppKit.NSTextField)
                                and view.accessibilityLabel() == 'Licence or sharing terms, required and unverified'):
                            view.setStringValue_('CC0-1.0')
                return AppKit.NSAlertSecondButtonReturn
        class SavePanel:
            calls = 0
            @classmethod
            def savePanel(cls):
                cls.calls += 1
                raise AssertionError('Sensitive export must not reach the save panel without explicit inclusion')

        from beam_ui import AppKit
        with mock.patch.object(AppKit, 'NSAlert', Alert):
            with mock.patch.object(AppKit, 'NSSavePanel', SavePanel):
                self.editor.export_flow_button.view.performClick_(None)

        preview = Alert.instances[-1]
        scroll = next(view for view in preview.accessory.subviews()
                      if view.isKindOfClass_(AppKit.NSScrollView))
        self.assertIn('Exact words leaving this computer', scroll.documentView().string())
        self.assertFalse(SavePanel.calls)

    def test_each_condition_form_opens_without_execution(self):
        self.editor.kind.value = 'key'
        self.editor.add_step()
        self.editor.kind.value = 'if'
        self.editor.parent.value = ()
        self.editor.add_step()
        for kind in ('machine', 'frontmost_app', 'local_time', 'last_result'):
            self.editor.change_condition(kind)
            self.assertEqual(kind, self.editor.model.step((1,))['condition']['kind'])
            self.assertIn('condition_is', self.editor.fields)

    def test_source_preferences_survive_other_settings_saves(self):
        from core.beam_source import preferences
        from settings_store import SettingsStore, config_to_raw
        self.control.settings_store = SettingsStore(Path(self.directory.name) / 'settings.json')
        settings = dict(self.control.settings_store.current())
        settings['beam_source'] = dict(preferences(), enabled=True, trigger_kind='key', trigger_id=105, sound=True)
        self.control.settings_store.save_settings(settings)
        self.control.settings_store.save(config_to_raw(self.control.controller.cfg))
        self.assertEqual(settings['beam_source'], self.control.settings_store.current()['beam_source'])

    def test_refresh_and_selection_preserve_unsaved_changes_when_discard_declined(self):
        self.editor.kind.value = 'key'
        self.editor.add_step()
        self.editor.name.setStringValue_('Unsaved')
        with mock.patch.object(self.editor, 'ask_discard', return_value=False):
            self.editor.refresh_library()
            self.editor.load_action('')
            self.editor.select_set('')
        self.assertEqual('Unsaved', self.editor.name.stringValue())
        self.assertEqual(1, len(self.editor.model.action['steps']))
        self.assertEqual(self.set_id, self.editor.set_picker.value)

    def test_run_requires_current_reviewed_preview_and_stop_is_available(self):
        class Runtime:
            def __init__(self):
                self.calls = []
                self.stopped = False
                self.local_set_id = None
            def invoke_local(self, set_id, action_id, *, expected_review=None, complete=None, context=None, anchor=None):
                self.calls.append((set_id, action_id, expected_review))
                return 'accepted'
            def stop_all(self):
                self.stopped = True
                return True

        runtime = Runtime()
        self.editor.runtime = runtime
        self.editor.stop_button.set_enabled(True)
        action_id = str(uuid.uuid4())
        draft = self.editor.store.local_put(self.set_id, action_id, 'circle',
            {'version': 1, 'name': 'Reviewed', 'steps': [{'kind': 'key', 'key': 'space'}]},
            base_revision=0, base_collection_revision=self.editor.store.collection_revision)
        self.editor.store.approve_draft(draft)
        self.editor.refresh_library()
        self.editor.library.value = action_id
        self.editor.load_action(action_id)
        self.editor.dry_run()
        self.assertTrue(self.editor.run_button.enabled)
        self.editor.run_reviewed()
        self.assertEqual((self.set_id, action_id), runtime.calls[0][:2])
        self.assertEqual({'set_id': self.set_id, 'action_id': action_id, 'revision': 1,
                          'content_hash': self.editor.store.get_action(self.set_id, action_id)['content_hash'],
                          'collection_revision': self.editor.store.collection_revision}, runtime.calls[0][2])
        self.editor.stop_all()
        self.assertTrue(runtime.stopped)
        self.editor.store.local_put(self.set_id, action_id, 'circle',
            {'version': 1, 'name': 'Changed', 'steps': [{'kind': 'key', 'key': 'space'}]},
            base_revision=1, base_collection_revision=self.editor.store.collection_revision)
        self.editor.run_reviewed()
        self.assertEqual(1, len(runtime.calls))

    def test_native_file_picker_binds_only_the_selected_local_slot(self):
        class URL:
            def __init__(self, path): self._path = path
            def path(self): return self._path
        class Panel:
            def __init__(self, path): self.url = URL(path)
            def setCanChooseFiles_(self, _value): pass
            def setCanChooseDirectories_(self, _value): pass
            def setAllowsMultipleSelection_(self, _value): pass
            def setPrompt_(self, _value): pass
            def runModal(self): return self.response
            def URL(self): return self.url
        self.editor.model = FlowEditor({'version': 1, 'name': 'Open',
            'steps': [{'kind': 'open_file', 'binding': 'document'}]})
        self.editor.bindings = {}
        self.editor.refresh_binding_summary()
        self.editor.binding_picker.value = 'document'
        with tempfile.NamedTemporaryFile(suffix='.pdf') as document:
            panel = Panel(document.name)
            panel.response = self.editor_module_ok()
            from beam_ui import AppKit

            class OpenPanel:
                @staticmethod
                def openPanel(): return panel

            with mock.patch.object(AppKit, 'NSOpenPanel', OpenPanel):
                self.editor.bind_selected_slot()
            self.assertEqual(document.name, self.editor.bindings['document']['identity'])
            self.assertEqual('file', self.editor.bindings['document']['kind'])

    @staticmethod
    def editor_module_ok():
        from beam_ui import AppKit
        return AppKit.NSModalResponseOK
