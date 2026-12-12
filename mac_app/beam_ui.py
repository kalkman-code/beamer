"""Native, keyboard-accessible Beam library and disabled flow draft editor."""

import copy
import datetime
import os
import uuid

import AppKit
import Foundation
from PyObjCTools import AppHelper

import theme
import widgets
import feature_details
from core import beam, beam_editor, beam_flow, beam_review, beam_source, feature_flags
from core.i18n import N_, tr, trn
from core.beam_consent import receiver_local_review, audit_report

TRIGGERS = [('button:3', N_('Mouse button 4')), ('button:4', N_('Mouse button 5')),
            ('key:105', 'F13'), ('key:107', 'F14'), ('key:113', 'F15')]


class Editor:
    def __init__(self, window, runtime=None):
        for _ in self._build(window, runtime):
            pass

    @classmethod
    def prepare(cls, window):
        editor = cls.__new__(cls)
        yield from editor._build(window, None)
        return editor

    def _build(self, window, runtime):
        self.window = window
        self.controller = window.controller
        endpoint = getattr(self.controller, 'beam_endpoint', None)
        self.store = endpoint.store if endpoint is not None else None
        self.runtime = runtime or getattr(endpoint, 'runtime', None)
        self.library_available = self.store is not None
        self._run_review = None
        self.model = beam_editor.FlowEditor()
        self.selected = None
        self.record = None
        self.bindings = {}
        self._baseline = None
        self._property_baseline = None
        self._last_set = ''
        self._last_identity = ''
        self.revision = 0
        self.collection_revision = 0
        self.controls = []
        self.on_feedback = None
        self.slots = {'app': {'app'}, 'machine': {'computer'}, 'file': {'file'}, 'display': {'display'}}
        self.view = widgets.stack(spacing=20)
        self.status = widgets.Label(tr("Turn on Beam capture in Labs to draw gestures.")
                                    if self.runtime is None else
                                    tr("Turn on Beam capture in Labs to draw gestures. You can run reviewed actions on this computer."),
                                    wrap=True)
        # One feedback line per panel, under its help text: writing every result into every panel
        # repeated it three times and replaced the help lines until restart.
        recognition_feedback = widgets.Label('', wrap=True)
        recognition_feedback.view.setAccessibilityLabel_(tr('Beam feedback'))
        recognition_feedback.view.setHidden_(True)
        self.feedback_labels = [recognition_feedback]
        self.module = widgets.Module()
        self._section(N_('On this computer'))
        self.module.add(self.status.view)
        self.module.add(recognition_feedback.view)
        self.module.add(widgets.note(tr("Actions stay on this computer. Drafts cannot run. Older computers and offline menus can only view actions.")).view)
        self.set_picker = self._choice(N_('Action set'), [('', tr('Choose or create a set'))], self.select_set)
        self.module.add(widgets.note(tr('A set groups Beam gestures and actions. Personal sets stay on this computer.')).view)
        self.set_name = self._field(N_('New set name'), tr('Personal actions'))
        self.private = widgets.Switch(tr('Keep this set private'))
        self.module.add(self.private.view)
        self._button(N_('Create action set'), self.create_set).set_enabled(self.store is not None)
        self.library = self._choice(N_('Actions and drafts'), [('', tr('New action'))], self.load_action)
        self.set_picker.popup.setEnabled_(self.store is not None)
        self.library.popup.setEnabled_(self.store is not None)
        yield
        self._button(N_('Refresh action list'), self.refresh_library)
        self.import_flow_button = self._button(N_('Import Beam flow…'), self.import_flow)
        self.import_flow_button.view.setToolTip_(tr('Choose a .beamerflow file. Review it before saving it as a disabled draft.'))
        self.import_flow_button.set_enabled(self.store is not None)
        self.export_flow_button = self._button(N_('Export selected action…'), self.export_flow)
        self.export_flow_button.set_enabled(False)
        self.flow_file_status = widgets.Label(tr("Imported flows cannot run until you review and enable them on this computer."), wrap=True)
        self.flow_file_status.view.setAccessibilityLabel_(tr('Flow import and export status'))
        self.module.add(self.flow_file_status.view)
        self._section(N_("Run and stop actions"))
        self.run_button = self._button(N_('Run reviewed action'), self.run_reviewed)
        self.run_button.set_enabled(False)
        self.stop_button = self._button(N_('Stop all Beam actions'), self.stop_all)
        self.stop_button.set_enabled(self.runtime is not None)
        self.run_status = widgets.Label(tr('No flow is running.'), wrap=True)
        yield
        self.module.add(self.run_status.view)
        self._button(N_('Review local run history'), self.show_audit).set_enabled(self.runtime is not None)
        if self.runtime is None:
            self.module.add(widgets.note(tr("Running actions is unavailable in this version. Saved edits remain disabled drafts.")).view)
        self._button(N_("Manage Beam permissions for this set"), self.manage_peer_grants).set_enabled(self.store is not None)
        self.review_button = self._button(N_('Review and enable selected draft'), self.review_selected_draft)
        self.review_button.set_enabled(False)
        widgets.add(self.view, self.module.view)
        self.recognition_module = self.module
        yield

        self.module = widgets.Module()
        self._section(N_('Activation on this Mac'))
        self.enabled = widgets.Switch(tr('Recognise Beam gestures on this computer'), on_change=lambda _: self.save_source())
        self.module.add(self.enabled.view)
        self.module.add(widgets.note(tr('Hold the Beam trigger, draw a gesture, then release it.')).view)
        self.trigger = self._choice(N_('Beam trigger button or key'), [(key, tr(title)) for key, title in TRIGGERS], lambda _: self.save_source())
        self.trigger.popup.setToolTip_(tr('Hold it while you draw a Beam gesture.'))
        self.announce = widgets.Switch(tr('Announce Beam feedback'), on_change=lambda _: self.save_source())
        self.sound = widgets.Switch(tr('Sound after recognition'), on_change=lambda _: self.save_source())
        self.module.add(self.announce.view)
        self.module.add(self.sound.view)
        yield
        self.module.add(widgets.note(tr("Hold the chosen button or key, draw, then release. Escape or Cancel stops capture. Reduced motion keeps text feedback. Other apps may reserve the button. This setting applies to this Mac, separately from Crossing.")).view)
        self._button(N_('Cancel current gesture'), self.cancel)
        activation_status = widgets.Label('', wrap=True)
        activation_status.view.setHidden_(True)
        self.feedback_labels.append(activation_status)
        self.module.add(activation_status.view)
        source = beam_source.preferences(window.settings_store.current().get('beam_source'))
        self.enabled.value = source['enabled']
        self.announce.value = source['announce']
        self.sound.value = source['sound']
        selected = f"{source['trigger_kind']}:{source['trigger_id']}"
        if selected not in dict(TRIGGERS):
            self.trigger.set_choices([(key, tr(title)) for key, title in TRIGGERS] + [(selected, tr('Previously configured trigger'))])
        self.trigger.value = selected
        self._saved_source = source
        widgets.add(self.view, self.module.view)
        self.activation_module = self.module
        yield

        self.module = widgets.Module()
        self._section(N_('Action draft'))
        self.draft_destination = widgets.Label('', wrap=True)
        self.module.add(widgets.field_row(tr('Save draft in action set'), self.draft_destination.view)[0])
        self.name = self._field(N_('Action name'), tr('New action'))
        self.shape = self._choice(N_('Gesture'), [(s, tr(beam_editor.SHAPE_NAMES[s])) for s in beam.SHAPES])
        self.outline = widgets.Label(tr('Add a step to begin. Every branch will appear here.'), wrap=True)
        self.module.add(self.outline.view)
        self.step_picker = self._choice(N_('Selected step'), [('', tr('No steps'))], self.select_step)
        draft_module = self.module
        self.module = widgets.Module()
        step_module = self.module
        self.parent = self._choice(N_('Insert new step into'), [((), tr('Main sequence'))], self._update_add_step_title)
        self.kind = self._choice(N_('New step type'), [(k, tr(beam_editor.STEP_NAMES[k])) for k in beam_editor.STEP_KINDS])
        self.add_step_button = self._button(N_('Add step'), self.add_step)
        yield
        for title, callback in [(N_('Move step up'), lambda: self.reorder(-1)), (N_('Move step down'), lambda: self.reorder(1)),
                                (N_('Duplicate step'), self.duplicate), (N_('Delete step'), self.remove)]:
            self._button(title, callback)
        self.properties = widgets.stack(spacing=12)
        self.module.add(self.properties)
        self.property_controls = []
        self._button(N_('Apply step changes'), self.apply_step)
        self.slot_name = self._field(N_("New binding name"), '')
        self.slot_kind = self._choice(N_('Binding type'), [(k, tr(beam_editor.BINDING_NAMES[k])) for k in ('app', 'machine', 'file', 'display')])
        self._button(N_('Add binding placeholder'), self.add_slot).view.setToolTip_(
            tr('Choose its local app, file, computer or screen separately.'))
        self.module = draft_module
        self.module.add(feature_details.disclosure(N_('Draft step editor'), step_module.view))
        yield
        self.binding_picker = self._choice(N_('Required local slot'), [('', tr('No required slots'))])
        self._button(N_('Set local value for selected binding'), self.bind_selected_slot)
        self.binding_summary = widgets.Label('', wrap=True)
        self.module.add(self.binding_summary.view)
        self.module.add(widgets.note(tr('Computer and app values are local bindings. Switch computer and Return home must be last. Unknown conditions stop a run; they never choose Otherwise.')).view)
        self._button(N_('Check without running'), self.dry_run).view.setToolTip_(
            tr('Shows the steps, branches and missing bindings.'))
        self.preview = widgets.Label('', wrap=True)
        self.module.add(self.preview.view)
        self._button(N_('Save disabled draft'), self.save).set_enabled(self.store is not None)
        self._button(N_('Discard unsaved changes'), self.discard_changes).view.setToolTip_(
            tr('If you have unsaved changes, you’ll be asked before they are discarded.'))
        self.module.add(widgets.Label(tr('Saved edits remain disabled drafts.'), wrap=True).view)
        draft_feedback = widgets.Label('', wrap=True)
        draft_feedback.view.setHidden_(True)
        self.feedback_labels.append(draft_feedback)
        self.module.add(draft_feedback.view)
        widgets.add(self.view, self.module.view)
        self.draft_module = self.module
        self.controller.on_beam_capture_result = lambda result: AppHelper.callAfter(self.capture_feedback, result)
        self.controller.on_beam_status = lambda status: AppHelper.callAfter(self.message, tr(beam_source.run_feedback(status)), 'recognition')
        self.mark_clean()
        yield
        self.refresh_library()

    def capability_modules(self):
        available = bool(feature_flags.BEAM_ENABLED and self.runtime is not None and self.library_available)
        modules = {"beam": self.activation_module.view}
        if available:
            modules.update({"beam-library": self.recognition_module.view,
                            "beam-draft": self.draft_module.view})
        return modules

    def property_values(self):
        return {key: control.value if isinstance(control, widgets.MenuChoice) else control.stringValue()
                for key, control in getattr(self, 'fields', {}).items()}

    def mark_clean(self):
        self._baseline = copy.deepcopy(self.model.action)
        self._baseline_name = self.name.stringValue()
        self._baseline_shape = self.shape.value
        self._baseline_bindings = copy.deepcopy(getattr(self, 'bindings', {}))

    def properties_dirty(self):
        return self._property_baseline is not None and self.property_values() != self._property_baseline

    def dirty(self):
        return self._baseline is not None and (self.model.action != self._baseline
            or self.name.stringValue() != self._baseline_name or self.shape.value != self._baseline_shape
            or self.properties_dirty() or self.bindings != self._baseline_bindings)

    def confirm_discard(self):
        if not self.dirty():
            return True
        if not self.ask_discard():
            return False
        self.mark_clean()
        self._property_baseline = self.property_values()
        return True

    def ask_discard(self):
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr('Discard unsaved Beam changes?'))
        alert.setInformativeText_(tr('Save a disabled draft to keep your steps and branches.'))
        alert.addButtonWithTitle_(tr('Keep editing'))
        alert.addButtonWithTitle_(tr('Discard changes'))
        return alert.runModal() == AppKit.NSAlertSecondButtonReturn

    def discard_changes(self):
        if self.confirm_discard():
            self.load_action(self._last_identity)

    def _section(self, title):
        self.module.add(widgets.Label(tr(title), theme.TYPE['body'], 600).view)

    def _choice(self, label, choices, callback=None):
        control = widgets.MenuChoice(choices, on_change=callback)
        control.popup.setAccessibilityLabel_(tr(label))
        self.module.add(widgets.field_row(tr(label), control.view, label_max=None)[0])
        self.controls.append(control)
        return control

    def _field(self, label, value):
        box, control = widgets.field(mono=False)
        control.setStringValue_(value)
        control.setAccessibilityLabel_(tr(label))
        self.module.add(widgets.field_row(tr(label), box)[0])
        return control

    def _button(self, title, callback):
        control = widgets.action_button(tr(title), lambda: self.attempt(callback))
        self.controls.append(control)
        self.module.add(control.view)
        return control

    def attempt(self, operation):
        try:
            return operation()
        except (ValueError, OSError, IndexError, KeyError, TypeError) as error:
            self.message(tr('Could not apply Beam changes: {reason}').format(reason=str(error)))

    PANELS = ('recognition', 'activation', 'draft')

    def message(self, text, panel='activation'):
        """Shows `text` once, in the panel the action belongs to; a panel the ledger does not list
        hands it to the activation panel, which is always listed."""
        owners = tuple(getattr(self, name + '_module', None) for name in self.PANELS)
        index = self.PANELS.index(panel)
        owner = owners[index]
        if owner is None or owner.view.window() is None or owner.view.isHiddenOrHasHiddenAncestor():
            index = 1
        label = self.feedback_labels[index]
        label.set(text=text)
        label.view.setHidden_(False)
        if getattr(self, 'announce', None) is not None and self.announce.value:
            AppKit.NSAccessibilityPostNotificationWithUserInfo(
                label.view, AppKit.NSAccessibilityAnnouncementRequestedNotification,
                {AppKit.NSAccessibilityAnnouncementKey: text,
                 AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityMedium})

    def save_source(self):
        def save():
            kind, identifier = self.trigger.value.split(':')
            source = beam_source.preferences({'enabled': self.enabled.value, 'trigger_kind': kind,
                'trigger_id': int(identifier), 'announce': self.announce.value, 'sound': self.sound.value})
            # Validate a trigger without changing a running capture before persistence succeeds.
            from beam_capture import BeamMacCapture
            probe = BeamMacCapture(clock=self.controller.clock)
            probe.configure(kind, int(identifier), enabled=source['enabled'],
                            switch_keycode=getattr(self.controller, 'trigger_code', None))
            with self.window.settings_store.lock:
                settings = copy.deepcopy(self.window.settings_store.current())
                settings['beam_source'] = source
                self.window.settings_store.save_settings(settings)
            self.controller.configure_beam_capture(kind, int(identifier), enabled=source['enabled'])
            self._saved_source = source
            self.message(tr('Beam capture enabled on this Mac.') if source['enabled'] else tr('Beam capture off on this Mac.'))
        try:
            save()
        except (ValueError, OSError) as error:
            source = self._saved_source
            self.enabled.value = source['enabled']
            self.trigger.value = f"{source['trigger_kind']}:{source['trigger_id']}"
            self.announce.value = source['announce']
            self.sound.value = source['sound']
            self.message(tr('Beam preferences were not changed: {reason}').format(reason=str(error)))

    def capture_feedback(self, result):
        if result.event.value in ('ignored', 'drawing'):
            return
        target = getattr(result, 'context', None)
        destination = tr('On this computer')
        if target is not None:
            own_id = self.store.owner_id if self.store else None
            if target.destination_id != own_id:
                destination = next((p.get('name') or tr('Current remote computer') for p in self.window.settings_store.current()['peers']
                                    if p.get('id') == target.destination_id), tr('Current remote computer'))
        text = tr(beam_source.feedback(result))
        if result.event.value == 'recognised' and self.runtime is not None:
            text = tr('Gesture: {shape}.').format(shape=result.shape)
            if (target is not None and self.store is not None and target.destination_id == self.store.owner_id
                    and not self.runtime.local_set_id):
                text += ' ' + tr('Choose a set in Settings → Beam to use local gestures.')
        if result.shape and target is not None:
            rows = []
            if self.store is not None and target.destination_id == self.store.owner_id:
                rows = [dict(a, label=a['action']['name']) for a in self.store.owner_snapshot()['actions']
                        if a['enabled'] and a['reviewed']
                        and (self.runtime is None or a['set_id'] == self.runtime.local_set_id)]
            else:
                link = self.controller._link_of(target.destination_id)
                client = getattr(link, 'beam_client', None)
                menu = client.menu if client is not None else None
                rows = menu['entries'] if menu is not None else []
            label = next((row['label'] for row in rows if row['shape'] == result.shape), None)
            if label:
                text = tr('Gesture: {shape}. Action: {name}.').format(
                    shape=tr(beam_editor.SHAPE_NAMES[result.shape]), name=label)
                if self.runtime is None:
                    text += ' ' + tr("Running actions is unavailable in this version.")
        text = destination + ': ' + text
        self.message(text)
        selected = ((self.window.feature_ledger.selected or '').startswith('beam')
                    and self.window.feature_ledger.drawer_open
                    if self.window.page == 'features' else False)
        if self.on_feedback is not None and (not self.window.window.isVisible() or not selected):
            self.on_feedback(text)
        if result.event.value == 'recognised' and self.sound.value:
            AppKit.NSBeep()

    def cancel(self):
        self.controller.cancel_beam_capture('escape')
        self.message(tr('Beam cancelled. No action ran.'))

    def refresh_library(self):
        if not self.confirm_discard():
            return
        if self.store is None:
            self.library_available = False
            # The library's state, not feedback: said once, in the library section, rather than
            # in all three Beam sections on the same page.
            self.status.set(text=tr("Beam library unavailable. Actions can only be viewed. Check the library error, then restart Beamer."))
            return
        try:
            self.snapshot = self.store.owner_snapshot()
        except Exception:
            self.library_available = False
            self.status.set(text=tr("Beam library unavailable. Actions can only be viewed. Check the library error, then restart Beamer."))
            return
        self.library_available = True
        self.set_picker.set_choices([('', tr('Choose a set'))] + [
            (s['set_id'], s['name'] + (tr(' (private)') if s['private'] else '')) for s in self.snapshot['sets']])
        self.select_set(self.set_picker.value)

    def create_set(self):
        if self.store is None:
            raise ValueError('The local library is unavailable')
        set_id = str(uuid.uuid4())
        self.store.create_set(set_id, self.set_name.stringValue(), private=self.private.value)
        self.refresh_library()
        self.set_picker.value = set_id
        self.select_set(set_id)

    def select_set(self, set_id):
        if self.store is None:
            return
        if not self.confirm_discard():
            self.set_picker.value = self._last_set
            return
        self._last_set = set_id
        self.draft_destination.set(text=dict(self.set_picker.choices).get(set_id, ''))
        if self.runtime is not None and self.runtime.local_set_id != (set_id or ''):
            self.runtime.stop_all()
            self.runtime.local_set_id = set_id or ''
        self.snapshot = self.store.owner_snapshot()
        records = [(a['action_id'], tr(beam_editor.SHAPE_NAMES[a['shape']]) + ' · ' + a['action']['name']
                    + (tr(" · cannot run") if self.runtime is None else '')
                    + trn(' · {count} authorised source', ' · {count} authorised sources', len(a['sources'])).format(count=len(a['sources']))
                    + (tr(' · Unbound: {slots}').format(slots=', '.join(a['missing_bindings'])) if a['missing_bindings'] else ''))
                   for a in self.snapshot['actions'] if a['set_id'] == set_id]
        records += [('draft:' + a['draft_id'], a['action']['name'] + tr(' (disabled draft: {state})').format(
            state=tr('Needs review') if a['status'] == 'pending' else tr('Conflict')))
                    for a in self.snapshot['drafts'] if a['set_id'] == set_id and a['kind'] == 'put']
        self.library.set_choices([('', tr('New action'))] + records)
        self.library.value = ''
        self.load_action('')

    def load_action(self, identity):
        if not self.confirm_discard():
            self.library.value = self._last_identity
            return
        self._last_identity = identity
        self.invalidate_run_review()
        self.record = None
        self.revision = 0
        self.collection_revision = self.snapshot['collection_revision'] if self.store else 0
        if identity:
            draft = identity.startswith('draft:')
            values = self.snapshot['drafts'] if draft else self.snapshot['actions']
            self.record = next(a for a in values if a['draft_id' if draft else 'action_id'] == identity.removeprefix('draft:'))
            self.revision = self.record.get('base_revision', self.record.get('revision', 0))
            self.collection_revision = self.record.get('base_collection_revision', self.collection_revision)
        self.bindings = copy.deepcopy((self.record or {}).get('bindings', {}))
        if hasattr(self, 'review_button'):
            self.review_button.set_enabled(bool(identity.startswith('draft:') and self.record
                                                and self.record.get('status') == 'pending'
                                                and self.record.get('kind') == 'put'))
        if hasattr(self, 'export_flow_button'):
            self.export_flow_button.set_enabled(bool(identity and not identity.startswith('draft:')
                                                     and self.record and self.store is not None))
        self.model = beam_editor.FlowEditor(self.record['action'] if self.record else None)
        self.name.setStringValue_(self.model.action['name'])
        self.shape.value = self.record['shape'] if self.record else 'circle'
        self.selected = None
        self._property_baseline = None
        self.refresh_outline()
        self.mark_clean()

    def refresh_outline(self):
        rows = self.model.rows()
        self.outline.set(text='\n'.join('    ' * depth + label for _, depth, label in rows) or tr('Add a step to begin.'))
        choices = [(path, '    ' * depth + label) for path, depth, label in rows if len(path) % 2]
        self.step_picker.set_choices(choices or [('', tr('No steps'))])
        self.parent.set_choices([((), tr('Main sequence'))] + [(path, '    ' * depth + label) for path, depth, label in rows if not len(path) % 2])
        self._update_add_step_title(self.parent.value)
        if self.selected is not None:
            self.step_picker.value = self.selected
        self.select_step(self.step_picker.value)
        self.refresh_binding_summary()
        self.invalidate_run_review()
        self.preview.set(text='')

    def select_step(self, path):
        if path != self.selected and self.properties_dirty():
            if not self.ask_discard():
                self.step_picker.value = self.selected
                return
        self.selected = path if isinstance(path, tuple) else None
        for view in list(self.properties.arrangedSubviews()):
            self.properties.removeArrangedSubview_(view)
            view.removeFromSuperview()
        self.property_controls = []
        self.fields = {}
        self._property_baseline = None
        if self.selected is None:
            return
        step = self.model.step(path)
        if step['kind'] == 'if':
            self.property_choice('condition_kind', N_('Condition'), [(k, tr(beam_editor.PREDICATE_NAMES[k])) for k in beam_editor.PREDICATES],
                                 step['condition']['kind'], self.change_condition)
            condition = step['condition']
            if condition['kind'] in ('machine', 'frontmost_app'):
                self.slot_choice('condition_is', N_('Computer binding') if condition['kind'] == 'machine' else N_('App binding'), condition['is'],
                                 'machine' if condition['kind'] == 'machine' else 'app')
            elif condition['kind'] == 'last_result':
                self.property_choice('condition_is', N_('Previous step result'),
                                     [(key, tr(title)) for key, title in beam_editor.RESULT_NAMES.items()], condition['is'])
            else:
                for key, title, value in [('condition_is', N_('From (local time)'), condition['is']), ('condition_end', N_('Until (local time)'), condition['end'])]:
                    self.property_choice(key, title, [(n, f'{n // 60:02}:{n % 60:02}') for n in range(1440)], value)
                widgets.add(self.properties, widgets.note(tr("Time zone: {zone}. The outline shows time ranges that cross midnight.").format(
                    zone=str(datetime.datetime.now().astimezone().tzinfo))).view)
            self._property_baseline = self.property_values()
            return
        if step['kind'] == 'wait':
            self.property_choice('wait_mode', N_('Wait'), [('duration', tr('For a duration')), ('condition', tr('Until a condition'))],
                                 'duration' if 'milliseconds' in step else 'condition', self.change_wait_mode)
            if 'until' in step:
                condition = step['until']
                self.property_choice('wait_condition_kind', N_('Condition'), [(k, tr(beam_editor.PREDICATE_NAMES[k])) for k in beam_editor.PREDICATES if k != 'last_result'],
                                     condition['kind'], self.change_wait_condition)
                if condition['kind'] == 'local_time':
                    for key, title, value in [('wait_is', N_('From (local time)'), condition['is']), ('wait_end', N_('Until (local time)'), condition['end'])]:
                        self.property_choice(key, title, [(n, f'{n // 60:02}:{n % 60:02}') for n in range(1440)], value)
                else:
                    self.slot_choice('wait_is', N_('Computer binding') if condition['kind'] == 'machine' else N_('App binding'),
                                     condition['is'], 'machine' if condition['kind'] == 'machine' else 'app')
                self.property_field('timeout_ms', N_('Condition timeout (ms)'), str(step['timeout_ms']))
                self._property_baseline = self.property_values()
                return
        if step['kind'] in ('key', 'chord') and 'app' not in step:
            self.slot_choice('app', N_('Active app to require (optional)'), '', 'app', optional=True)
        if step['kind'] == 'click':
            self.property_choice('placement', N_('Click position'), [('anchor', tr('Use saved pointer position')), ('display', tr("Screen coordinates"))],
                                 'anchor' if step.get('at') == 'anchor' else 'display', self.change_click_placement)
        for key, value in step.items():
            if key == 'kind':
                continue
            if key in ('app', 'binding', 'display', 'machine'):
                kind = 'app' if key == 'app' or (key == 'binding' and step['kind'] == 'open_app') else 'file' if key == 'binding' else key
                self.slot_choice(key, {'app': N_('App binding'), 'machine': N_('Computer binding'),
                                       'file': N_('File binding'), 'display': N_('Target screen binding')}[kind], value, kind)
            elif key == 'button':
                self.property_choice(key, N_('Mouse button'), [(k, tr(k.capitalize())) for k in ('left', 'right', 'middle')], value)
            elif key == 'action':
                self.property_choice(key, N_('Beamer command'),
                                     [(key, tr(beam_editor.BEAMER_ACTION_NAMES[key])) for key in beam.BEAMER_ACTIONS], value)
            elif key == 'at':
                widgets.add(self.properties, widgets.note(tr('Click at the destination’s saved pointer anchor.')).view)
            elif key == 'modifiers':
                self.property_choice(key, N_('Modifiers'),
                    [(modifiers, beam_editor.modifier_title(modifiers)) for modifiers in
                     dict.fromkeys(((), ('primary',), ('primary', 'shift'), ('ctrl',), ('alt',),
                                    ('shift',), ('cmd',), tuple(value)))],
                    tuple(value))
            else:
                title = {
                    'key': N_('Key to send'), 'url': N_('HTTPS address'),
                    'milliseconds': N_('Wait duration (ms)'),
                    'x': N_('Horizontal position (px)'), 'y': N_('Vertical position (px)'),
                }.get(key, key.replace('_', ' ').capitalize())
                self.property_field(key, title, str(value))
        self._property_baseline = self.property_values()

    def slot_choice(self, key, title, value, kind, optional=False):
        bindings = self.bindings
        choices = [(slot, entry['label']) for slot, entry in bindings.items() if entry['kind'] == kind]
        choices += [(slot, slot + tr(' (unbound)')) for slot in sorted(self.slots[kind]) if slot not in dict(choices)]
        if optional:
            choices.insert(0, ('', tr('No app precondition')))
        if value not in dict(choices):
            choices.append((value, value + tr(' (unbound)')))
        self.property_choice(key, title, choices, value)

    def add_slot(self):
        value = self.slot_name.stringValue().strip()
        beam.slot(value)
        self.apply_step()
        self.slots[self.slot_kind.value].add(value)
        self.select_step(self.selected)
        self.message(tr("Slot added to choices. Bind it locally and review it before use."), panel='draft')

    def refresh_binding_summary(self):
        try:
            required = beam_review.required_bindings(self.model.action)
        except beam.BeamError:
            required = {}
        self.binding_picker.set_choices([(slot, f"{slot} · {tr(beam_editor.BINDING_NAMES[kind])} · " +
            (self.bindings[slot]['label'] if slot in self.bindings and self.bindings[slot]['kind'] == kind else tr('Unbound')))
            for slot, kind in required.items()] or [('', tr('No required slots'))])
        self.binding_summary.set(text='\n'.join(
            f"{slot} · {tr(beam_editor.BINDING_NAMES[kind])}: {self.bindings[slot]['label'] if slot in self.bindings and self.bindings[slot]['kind'] == kind else tr('Unbound')}"
            for slot, kind in required.items()))

    def _choose_binding_value(self, title, choices, help_text=None):
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr(title))
        if help_text:
            alert.setInformativeText_(tr(help_text))
        popup = widgets.choice_state()
        values = list(choices)
        for label, _identity in values:
            popup.addItemWithTitle_(label)
        choices_view = widgets.themed_popup(popup)
        alert.setAccessoryView_(choices_view.accessory(420))
        alert.addButtonWithTitle_(tr('Cancel'))
        alert.addButtonWithTitle_(tr('Set binding'))
        if alert.runModal() != AppKit.NSAlertSecondButtonReturn:
            return None
        return values[popup.indexOfSelectedItem()][1]

    def bind_selected_slot(self):
        slot = self.binding_picker.value
        if not slot:
            return
        try:
            kind = beam_review.required_bindings(self.model.action)[slot]
            identity = label = None
            if kind in ('app', 'file'):
                panel = AppKit.NSOpenPanel.openPanel()
                panel.setCanChooseFiles_(kind == 'file')
                panel.setCanChooseDirectories_(kind == 'app')
                panel.setAllowsMultipleSelection_(False)
                panel.setPrompt_(tr('Choose'))
                if panel.runModal() != AppKit.NSModalResponseOK or panel.URL() is None:
                    return
                path = str(panel.URL().path())
                if kind == 'app':
                    bundle = AppKit.NSBundle.bundleWithPath_(path)
                    identity = str(bundle.bundleIdentifier()) if bundle and bundle.bundleIdentifier() else ''
                    label = str(bundle.objectForInfoDictionaryKey_('CFBundleName') or os.path.basename(path)) if bundle else ''
                else:
                    identity, label = path, os.path.basename(path)
            elif kind == 'machine':
                choices = [(tr('This computer') + f" ({self.store.owner_id})", self.store.owner_id)]
                choices += [(peer['peer_id'], peer['peer_id']) for peer in beam_review.owner_grants(self.store)]
                chosen = self._choose_binding_value(N_('Choose a computer for this binding'), choices)
                if chosen is None: return
                identity = next(value for title, value in choices if title == chosen or value == chosen)
                label = next(title for title, value in choices if value == identity)
            else:
                import desktop_mac
                displays = desktop_mac.stable_display_map()
                choices = [(key, key) for key in sorted(displays)]
                if not choices:
                    raise beam.BeamError(tr("No stable local screens are available."))
                identity = self._choose_binding_value(N_("Choose a screen for this binding"), choices,
                                                      N_("The list includes screens Beamer can identify again."))
                if identity is None: return
                label = identity
            self.bindings[slot] = {'kind': kind, 'identity': identity, 'label': label}
            self.refresh_binding_summary()
            self.invalidate_run_review()
        except Exception as error:
            self.message(tr('Could not bind this local slot: {reason}').format(reason=str(error)), panel='draft')

    @receiver_local_review
    def review_selected_draft(self):
        selected = self.library.value
        if not selected.startswith('draft:') or self.store is None:
            return
        draft_id = selected.removeprefix('draft:')
        draft = self.store.get_draft(draft_id)
        if draft is None or draft['status'] != 'pending' or draft['kind'] != 'put' or not draft['action']:
            self.message(tr('This draft conflicts with the current action. Refresh it before review.'), panel='draft')
            return
        try:
            expected_draft = copy.deepcopy(draft)
            expected_hash = beam.content_hash(expected_draft['action'], expected_draft['bindings'])
            details = tr('Gesture: {shape}\n{summary}').format(shape=expected_draft['shape'],
                summary=beam_review.review_report(expected_draft['action'], expected_draft['bindings'],
                                                   content_hash=expected_hash))
            alert = AppKit.NSAlert.alloc().init()
            alert.setMessageText_(tr('Review and enable this action?'))
            alert.setInformativeText_(details)
            alert.addButtonWithTitle_(tr('Cancel'))
            alert.addButtonWithTitle_(tr('Approve and enable'))
            if alert.runModal() != AppKit.NSAlertSecondButtonReturn:
                return
            if not self.runtime.local_approval(self._authority_serial):
                return
            result = self.store.approve_draft(draft_id,
                bindings=copy.deepcopy(expected_draft['bindings']), expected_draft=expected_draft,
                expected_hash=expected_hash)
            if result['status'] != 'applied':
                raise beam.BeamError(tr('The draft changed during review. Refresh and review it again.'))
            self.refresh_library()
        except Exception as error:
            self.message(tr('Could not approve this draft: {reason}').format(reason=str(error)), panel='draft')

    @staticmethod
    def _flow_review_accessory(text, *, shape_choices=None, include_sensitive=False):
        width, height = 640, 408
        accessory = AppKit.NSView.alloc().initWithFrame_(((0, 0), (width, height)))
        scroll_height = height - 56
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((8, 48), (width - 16, scroll_height)))
        scroll.setHasVerticalScroller_(True)
        scroll.setHasHorizontalScroller_(False)
        scroll.setAutohidesScrollers_(True)
        estimated_lines = max(text.count('\n') + 1, (len(text) + 79) // 80)
        document = AppKit.NSTextView.alloc().initWithFrame_(((0, 0), (width - 36, max(scroll_height, estimated_lines * 15))))
        document.setEditable_(False)
        document.setRichText_(False)
        document.setFont_(AppKit.NSFont.monospacedSystemFontOfSize_weight_(11, AppKit.NSFontWeightRegular))
        document.setHorizontallyResizable_(False)
        document.textContainer().setWidthTracksTextView_(True)
        document.setAccessibilityLabel_(tr('Complete portable flow preview'))
        document.setString_(text)
        scroll.setDocumentView_(document)
        accessory.addSubview_(scroll)
        picker = None
        checkbox = None
        if shape_choices:
            label = AppKit.NSTextField.labelWithString_(tr('Gesture for the disabled draft'))
            label.setFrame_(((8, 10), (200, 24)))
            accessory.addSubview_(label)
            picker = widgets.choice_state()
            for title, _value in shape_choices:
                picker.addItemWithTitle_(title)
            picker.setAccessibilityLabel_(tr('Gesture shape for imported draft'))
            choices_view = widgets.themed_popup(picker)
            choices_view.accessory(420)
            choice_height = choices_view.frame().size.height
            extra = max(0, choice_height - 32)
            accessory.setFrameSize_((width, height + extra))
            scroll.setFrameOrigin_((8, 48 + extra))
            label.setFrameOrigin_((8, max(10, choice_height - 24)))
            choices_view.setFrame_(((212, 8), (420, choice_height)))
            accessory.addSubview_(choices_view)
        if include_sensitive:
            checkbox = AppKit.NSButton.checkboxWithTitle_target_action_(
                tr('Include the exact sensitive text and URLs shown above'), None, None)
            checkbox.setAccessibilityLabel_(tr('Explicitly include reviewed text and URLs in this export'))
            checkbox.setState_(AppKit.NSControlStateValueOff)
            checkbox.setFrame_(((8, 10), (width - 16, 26)))
            accessory.addSubview_(checkbox)
        return accessory, picker, checkbox

    def import_flow(self):
        set_id = self.set_picker.value
        if self.store is None or not set_id:
            self.flow_file_status.set(text=tr('Choose a destination set before importing a flow.'))
            return
        panel = AppKit.NSOpenPanel.openPanel()
        panel.setAllowedFileTypes_(['beamerflow'])
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(False)
        panel.setPrompt_(tr('Review flow'))
        if panel.runModal() != AppKit.NSModalResponseOK or panel.URL() is None:
            return
        try:
            with open(str(panel.URL().path()), 'rb') as source:
                raw = source.read(beam_flow.MAX_FLOW_BYTES + 1)
            preview = beam_flow.preview_flow(raw, store=self.store)
            duplicates = (tr('Matching local action IDs: {ids}. The hash match does not skip import or approve this content.')
                          .format(ids=', '.join(preview.duplicate_action_ids))
                          if preview.duplicate_action_ids else tr('No matching local action or draft was found.'))
            metadata = tr("Creator: {creator}\nLicence: {licence}\nCreator and licence details are unverified. {duplicates}\nApply creates a disabled draft without local bindings.")
            metadata = metadata.format(creator=preview.creator or tr('Not supplied'),
                                      licence=preview.licence or tr('Not supplied'), duplicates=duplicates)
            details = beam_review.review_report(preview.action, {}, content_hash=preview.content_hash)
        except Exception as error:
            self.flow_file_status.set(text=tr('The flow could not be imported: {reason}').format(reason=str(error)))
            return
        choices = [(tr({'arrowLeft': 'Arrow left', 'arrowRight': 'Arrow right', 'arrowUp': 'Arrow up',
                        'arrowDown': 'Arrow down'}.get(shape, shape.capitalize())), shape) for shape in beam.SHAPES]
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr('Review imported flow'))
        alert.setInformativeText_(metadata)
        accessory, picker, _checkbox = self._flow_review_accessory(details, shape_choices=choices)
        alert.setAccessoryView_(accessory)
        alert.addButtonWithTitle_(tr('Cancel'))
        alert.addButtonWithTitle_(tr('Apply as disabled draft'))
        if alert.runModal() != AppKit.NSAlertSecondButtonReturn:
            return
        if self.dirty() and not self.ask_discard():
            return
        try:
            shape = choices[picker.indexOfSelectedItem()][1]
            beam_flow.apply_import(self.store, set_id, shape, preview)
            self.mark_clean()
            self._property_baseline = self.property_values()
            self.refresh_library()
            self.flow_file_status.set(text=tr('Imported {name} as a new disabled draft. Bind local slots and review it before enabling.')
                                      .format(name=preview.action['name']))
        except Exception as error:
            self.flow_file_status.set(text=tr('The flow was not applied: {reason}').format(reason=str(error)))

    @staticmethod
    def _flow_metadata_accessory():
        accessory = AppKit.NSView.alloc().initWithFrame_(((0, 0), (560, 84)))
        creator_label = AppKit.NSTextField.labelWithString_(tr('Creator (optional)'))
        creator_label.setFrame_(((8, 52), (130, 22)))
        creator = AppKit.NSTextField.alloc().initWithFrame_(((148, 50), (400, 24)))
        creator.setAccessibilityLabel_(tr("Creator details, optional and unverified"))
        creator.setPlaceholderString_(tr('Name shown in the portable file'))
        licence_label = AppKit.NSTextField.labelWithString_(tr('Licence or sharing terms (required)'))
        licence_label.setFrame_(((8, 12), (190, 22)))
        licence = AppKit.NSTextField.alloc().initWithFrame_(((204, 10), (344, 24)))
        licence.setAccessibilityLabel_(tr('Licence or sharing terms, required and unverified'))
        licence.setPlaceholderString_(tr('Terms to attach to this shared flow'))
        accessory.addSubview_(creator_label)
        accessory.addSubview_(creator)
        accessory.addSubview_(licence_label)
        accessory.addSubview_(licence)
        return accessory, creator, licence

    def export_flow(self):
        identity = self.library.value
        set_id = self.set_picker.value
        if self.store is None or not identity or identity.startswith('draft:') or not set_id:
            self.flow_file_status.set(text=tr('Select a saved action in a destination set to export it.'))
            return
        record = self.store.get_action(set_id, identity)
        if record is None:
            self.flow_file_status.set(text=tr('The saved action changed. Refresh the list before exporting.'))
            return
        metadata_alert = AppKit.NSAlert.alloc().init()
        metadata_alert.setMessageText_(tr('Choose sharing terms'))
        metadata_alert.setInformativeText_(tr("Creator and licence details are unverified. Review the complete file on the next screen before saving."))
        accessory, creator_field, licence_field = self._flow_metadata_accessory()
        metadata_alert.setAccessoryView_(accessory)
        metadata_alert.addButtonWithTitle_(tr('Cancel'))
        metadata_alert.addButtonWithTitle_(tr('Review file contents'))
        if metadata_alert.runModal() != AppKit.NSAlertSecondButtonReturn:
            return
        creator = str(creator_field.stringValue()).strip() or None
        licence = str(licence_field.stringValue()).strip()
        if not licence:
            self.flow_file_status.set(text=tr('Enter sharing or licence terms before exporting.'))
            return
        try:
            sensitive = beam_flow.sensitive_review(record['action'])
            full_preview = beam_flow.export_flow(record['action'], creator=creator, licence=licence,
                                                 include_sensitive=True)
            digest = beam_flow.preview_flow(full_preview).content_hash
        except Exception as error:
            self.flow_file_status.set(text=tr('The flow could not be exported: {reason}').format(reason=str(error)))
            return
        warning = (tr('Sensitive text and URLs will leave this computer exactly as shown below. Export is blocked until you explicitly include them.')
                   if sensitive else tr("No text values or URLs are included. This file cannot enable or approve actions."))
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr('Review portable flow contents'))
        alert.setInformativeText_(warning + '\n' + tr('Content SHA-256: {digest}').format(digest=digest))
        accessory, _picker, checkbox = self._flow_review_accessory(
            full_preview.decode('utf-8'), include_sensitive=bool(sensitive))
        alert.setAccessoryView_(accessory)
        alert.addButtonWithTitle_(tr('Cancel'))
        alert.addButtonWithTitle_(tr('Save .beamerflow…'))
        if alert.runModal() != AppKit.NSAlertSecondButtonReturn:
            return
        include_sensitive = bool(checkbox and checkbox.state() == AppKit.NSControlStateValueOn)
        if sensitive and not include_sensitive:
            self.flow_file_status.set(text=tr('No file was exported. Sensitive content requires explicit inclusion.'))
            return
        try:
            data = beam_flow.export_flow(record['action'], creator=creator, licence=licence,
                                         include_sensitive=include_sensitive)
            if data is None:
                self.flow_file_status.set(text=tr('No file was exported. The complete sensitive flow remains omitted.'))
                return
        except Exception as error:
            self.flow_file_status.set(text=tr('The flow could not be exported: {reason}').format(reason=str(error)))
            return
        panel = AppKit.NSSavePanel.savePanel()
        panel.setAllowedFileTypes_(['beamerflow'])
        panel.setNameFieldStringValue_(record['action']['name'] + '.beamerflow')
        panel.setTitle_(tr('Save Beamer Flow'))
        if panel.runModal() != AppKit.NSModalResponseOK or panel.URL() is None:
            return
        try:
            path = str(panel.URL().path())
            payload = Foundation.NSData.dataWithBytes_length_(data, len(data))
            success, _error = payload.writeToFile_options_error_(path, Foundation.NSDataWritingAtomic, None)
            if not success:
                raise OSError('The selected file could not be written')
            self.flow_file_status.set(text=tr("Flow saved without local bindings, permissions or approvals."))
        except Exception as error:
            self.flow_file_status.set(text=tr('The flow file could not be saved: {reason}').format(reason=str(error)))

    def invalidate_run_review(self):
        self._run_review = None
        if hasattr(self, 'run_button'):
            self.run_button.set_enabled(False)

    def run_reviewed(self):
        review = self._run_review
        if (self.runtime is None or review is None or self.dirty()
                or not beam_review.matches_run_review(self.store, review)):
            self.invalidate_run_review()
            self.message(tr('The reviewed action changed. Preview the current saved action again.'), panel='recognition')
            return
        self.run_button.set_enabled(False)
        self.run_status.set(text=tr('Submitting reviewed action…'))
        def complete(result):
            AppHelper.callAfter(self.run_finished, getattr(result, 'status', 'unknown'))
        status = self.runtime.invoke_local(review['set_id'], review['action_id'],
                                           expected_review=review, complete=complete)
        self.run_status.set(text=tr('Run request: {status}.').format(status=status))
        if status != 'accepted':
            self.run_button.set_enabled(beam_review.matches_run_review(self.store, review))

    def run_finished(self, status):
        self.run_status.set(text=tr('Flow finished: {status}.').format(status=status))
        if self._run_review and beam_review.matches_run_review(self.store, self._run_review):
            self.run_button.set_enabled(self.runtime is not None)

    def stop_all(self):
        stopped = bool(self.runtime and self.runtime.stop_all())
        self.run_status.set(text=tr('Stop requested.') if stopped else tr('No active flow to stop.'))

    def show_audit(self):
        if self.runtime is None:
            return
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr('Local Beam run history'))
        alert.setInformativeText_(tr('The last 200 runs or seven days. Action contents and local paths are excluded.'))
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((0, 0), (600, 360)))
        scroll.setHasVerticalScroller_(True)
        text = AppKit.NSTextView.alloc().initWithFrame_(((0, 0), (580, 360)))
        text.setEditable_(False)
        text.setString_(audit_report(self.runtime.audit_snapshot()))
        text.setAccessibilityLabel_(tr('Local Beam run history'))
        scroll.setDocumentView_(text)
        alert.setAccessoryView_(scroll)
        alert.addButtonWithTitle_(tr('Close'))
        alert.runModal()

    @receiver_local_review
    def manage_peer_grants(self):
        if self.store is None or not self.set_picker.value:
            return
        set_id = self.set_picker.value
        review_revision = self.store.collection_revision
        peers = beam_review.owner_grants(self.store)
        if not peers:
            self.message(tr("No paired computers have Beam permissions yet."), panel='recognition')
            return
        peer_choices = [(peer['peer_id'], peer['peer_id']) for peer in peers]
        peer_id = self._choose_binding_value(N_('Choose the paired computer to review'), peer_choices)
        if peer_id is None:
            return
        peer = next(row for row in peers if row['peer_id'] == peer_id)
        current = peer['sets'].get(set_id, {})
        actions = [row for row in self.store.owner_snapshot()['actions']
                   if row['set_id'] == set_id and row['enabled'] and row['reviewed']]
        accessory = AppKit.NSView.alloc().initWithFrame_(((0, 0), (640, 298)))
        read = AppKit.NSButton.checkboxWithTitle_target_action_(tr('Allow this computer to read this set'), None, None)
        run = AppKit.NSButton.checkboxWithTitle_target_action_(tr('Allow running selected reviewed actions'), None, None)
        edit = AppKit.NSButton.checkboxWithTitle_target_action_(tr('Allow submitting disabled drafts'), None, None)
        menu_default = AppKit.NSButton.checkboxWithTitle_target_action_(tr('Use this set as this computer’s gesture menu'), None, None)
        for idx, (control, key) in enumerate(((read, 'read'), (run, 'run'), (edit, 'edit'))):
            control.setFrame_(((8, 264 - 28 * idx), (620, 24)))
            control.setState_(AppKit.NSControlStateValueOn if current.get(key, False) else AppKit.NSControlStateValueOff)
            accessory.addSubview_(control)
        menu_default.setFrame_(((8, 180), (620, 24)))
        menu_default.setState_(AppKit.NSControlStateValueOn if peer['menu_default'] == set_id else AppKit.NSControlStateValueOff)
        accessory.addSubview_(menu_default)
        selected = set(current.get('hashes', []))
        checkboxes = []
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((8, 0), (624, 146)))
        content = AppKit.NSView.alloc().initWithFrame_(((0, 0), (610, max(146, 28 * len(actions)))))
        for index, row in enumerate(actions):
            label = tr('{name} · {gesture}').format(name=row['action']['name'], gesture=row['shape'])
            check = AppKit.NSButton.checkboxWithTitle_target_action_(label, None, None)
            check.setAccessibilityLabel_(label)
            details = tr('Reviewed version SHA-256: {digest}').format(digest=row['content_hash'])
            check.setToolTip_(details)
            check.setAccessibilityHelp_(details)
            check.setFrame_(((4, max(0, 28 * (len(actions) - index - 1))), (600, 24)))
            check.setState_(AppKit.NSControlStateValueOn if row['content_hash'] in selected else AppKit.NSControlStateValueOff)
            content.addSubview_(check)
            checkboxes.append((check, row['content_hash']))
        scroll.setDocumentView_(content)
        scroll.setHasVerticalScroller_(True)
        accessory.addSubview_(scroll)
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr('Permissions for {peer}').format(peer=peer_id))
        alert.setInformativeText_(tr("Run permission covers only the reviewed action. Reading and editing need separate permissions. These permissions do not restrict remote input control."))
        alert.setAccessoryView_(accessory)
        alert.addButtonWithTitle_(tr('Cancel'))
        alert.addButtonWithTitle_(tr('Save Beam permissions'))
        if alert.runModal() != AppKit.NSAlertSecondButtonReturn:
            return
        if not self.runtime.local_approval(self._authority_serial):
            return
        can_read = read.state() == AppKit.NSControlStateValueOn
        can_run = run.state() == AppKit.NSControlStateValueOn and can_read
        can_edit = edit.state() == AppKit.NSControlStateValueOn and can_read
        hashes = [digest for control, digest in checkboxes
                  if can_run and control.state() == AppKit.NSControlStateValueOn]
        self.store.set_peer_grants(peer_id, set_id, read=can_read, run=can_run, edit=can_edit,
            run_hashes=hashes,
            menu_default=can_read and menu_default.state() == AppKit.NSControlStateValueOn,
            expected_collection_revision=review_revision)
        self.refresh_library()

    def change_wait_mode(self, mode):
        def change():
            value = {'kind': 'wait', 'milliseconds': 250} if mode == 'duration' else {
                'kind': 'wait', 'until': beam_editor.default_condition('machine'), 'timeout_ms': 2000}
            self.model.update(self.selected, value)
        self.attempt(change)
        self.refresh_outline()

    def change_wait_condition(self, kind):
        step = self.model.step(self.selected)
        step['until'] = beam_editor.default_condition(kind)
        self.attempt(lambda: self.model.update(self.selected, step))
        self.refresh_outline()

    def change_click_placement(self, placement):
        step = self.model.step(self.selected)
        if placement == 'anchor':
            step = {key: value for key, value in step.items() if key not in ('display', 'x', 'y')}
            step['at'] = 'anchor'
        else:
            step.pop('at', None)
            step.update(display='display', x=0, y=0)
        self.attempt(lambda: self.model.update(self.selected, step))
        self.refresh_outline()

    def property_choice(self, key, title, choices, value, callback=None):
        control = widgets.MenuChoice(choices, on_change=callback)
        control.value = value
        control.popup.setAccessibilityLabel_(tr(title))
        widgets.add(self.properties, widgets.field_row(tr(title), control.view)[0])
        self.fields[key] = control
        self.property_controls.append(control)

    def property_field(self, key, title, value):
        box, control = widgets.field(mono=False)
        control.setStringValue_(value)
        control.setAccessibilityLabel_(tr(title))
        widgets.add(self.properties, widgets.field_row(tr(title), box)[0])
        self.fields[key] = control
        if key == 'key':
            control.setToolTip_(tr('Enter a key name, such as Enter or F6.'))

    def change_condition(self, kind):
        def change():
            step = self.model.step(self.selected)
            step['condition'] = beam_editor.default_condition(kind)
            self.model.update(self.selected, step)
        self.attempt(change)
        self.refresh_outline()

    def apply_step(self):
        if self.selected is None:
            return
        step = self.model.step(self.selected)
        values = {key: control.value if isinstance(control, widgets.MenuChoice) else control.stringValue()
                  for key, control in self.fields.items()}
        if step['kind'] == 'if':
            condition = {'kind': values['condition_kind'], 'is': values['condition_is']}
            if condition['kind'] == 'local_time':
                condition.update(end=values['condition_end'], spans_midnight=values['condition_is'] > values['condition_end'])
            step['condition'] = condition
        elif step['kind'] == 'wait' and 'until' in step:
            condition = {'kind': values['wait_condition_kind'], 'is': values['wait_is']}
            if condition['kind'] == 'local_time':
                condition.update(end=values['wait_end'], spans_midnight=values['wait_is'] > values['wait_end'])
            step['until'] = condition
            step['timeout_ms'] = int(values['timeout_ms'])
        else:
            for key, value in values.items():
                if key in ('wait_mode', 'placement'):
                    continue
                if key == 'app' and not value:
                    step.pop('app', None)
                    continue
                step[key] = int(value) if key == 'milliseconds' else float(value) if key in ('x', 'y') else list(value) if key == 'modifiers' else value
        self.model.update(self.selected, step)
        self._property_baseline = None
        self.refresh_outline()
        self.message(tr('Step updated. Save the disabled draft to keep these changes.'), panel='draft')

    def _update_add_step_title(self, path):
        if not hasattr(self, 'add_step_button'):
            return
        branch = dict(self.parent.choices).get(path, '').strip()
        title = tr('Add step to {branch}').format(branch=branch) if path and branch else tr('Add step')
        self.add_step_button.set_title(title)

    def add_step(self):
        self.apply_step()
        self.selected = self.model.insert(self.parent.value, self.kind.value)
        self.refresh_outline()

    def reorder(self, delta):
        if self.selected is not None:
            self.apply_step()
            self.selected = self.model.move(self.selected, delta)
            self.refresh_outline()

    def duplicate(self):
        if self.selected is not None:
            self.apply_step()
            self.selected = self.model.duplicate(self.selected)
            self.refresh_outline()

    def remove(self):
        if self.selected is not None:
            self.model.remove(self.selected)
            self._property_baseline = None
            self.selected = None
            self.refresh_outline()

    def dry_run(self):
        self.apply_step()
        self.model.set_name(self.name.stringValue())
        report = beam_review.review_report(self.model.action, self.bindings)
        self.invalidate_run_review()
        if self.record and self.record.get('action_id') and not self.dirty():
            try:
                review = beam_review.capture_run_review(self.store, self.record['set_id'], self.record['action_id'])
                if beam_review.matches_run_review(self.store, review):
                    self._run_review = review
                    report += tr('\nReviewed stored action · revision {revision} · SHA-256 {digest}').format(
                        revision=review['revision'], digest=review['content_hash'])
                    self.run_button.set_enabled(self.runtime is not None)
            except beam.BeamError as error:
                report += '\n' + tr('This action is not ready to run: {reason}').format(reason=str(error))
        self.preview.set(text=report)
        self.message(tr('Dry-run summary ready. No action ran.'), panel='draft')

    def save(self):
        if self.store is None or not self.set_picker.value:
            raise ValueError('Create or choose an action set first')
        self.apply_step()
        self.model.set_name(self.name.stringValue())
        draft_id = self.model.save(self.store, self.set_picker.value, self.shape.value,
            action_id=self.record['action_id'] if self.record else None, base_revision=self.revision,
            base_collection_revision=self.collection_revision, bindings=self.bindings,
            draft_id=self.record.get('draft_id') if self.record and self.record.get('source') == 'local' else None,
            expected_draft={key: value for key, value in self.record.items() if key != 'draft_id'} if self.record else None)
        self.mark_clean()
        self.refresh_library()
        self.library.value = 'draft:' + draft_id
        self.load_action('draft:' + draft_id)
        self.message(tr('Disabled draft saved. No approval or run permission was granted.'), panel='draft')
