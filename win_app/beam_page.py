"""Destination-owned Beam library and local activation preferences."""

from __future__ import annotations

import copy
import uuid
import weakref

from PySide6.QtCore import QIODevice, QObject, QSaveFile, QTimer, Qt, QTime, Signal
from PySide6.QtWidgets import (
    QBoxLayout, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
    QPlainTextEdit, QPushButton, QSpinBox, QTimeEdit, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core import beam, beam_editor, beam_flow, beam_review
from core.beam_editor import FlowEditor, PREDICATES, STEP_KINDS, STEP_NAMES, default_condition
from core.i18n import N_, tr
from core.beam_consent import receiver_local_review, audit_report
from beam_conditions import time_values
import widgets
from feature_details import details, fold_notes
import theme

QPushButton = widgets.ActionButton


class _ButtonRow(QBoxLayout):
    """A row of buttons that stacks when the card is narrow.

    Stacked, Qt reports the row no wider than one of its buttons, and a card measures the row at
    that width: a wider button wraps in the measurement and not on screen, the card comes out
    short, and its tallest row is squeezed onto the line below (French and Russian at 480 points).
    The row takes the card's width, so that is the width it is measured at."""

    def __init__(self):
        super().__init__(QBoxLayout.Direction.TopToBottom)

    @theme.qt_override
    def maximumSize(self):
        size = super().maximumSize()
        size.setWidth(16777215)
        return size


class _RuntimeCompletion(QObject):
    finished = Signal(str)


TRIGGERS = tuple((f"key:f{number}", f"F{number}") for number in range(13, 25)) + (
    ("button:middle", N_("Middle button")), ("button:back", N_("Back button")),
    ("button:forward", N_("Forward button")),
)


class _ConditionFields(QWidget):
    def __init__(self, condition, parent=None):
        super().__init__(parent)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        self.kind = QComboBox()
        for kind in PREDICATES:
            self.kind.addItem(tr({
                "machine": N_("Computer slot"), "frontmost_app": N_("App slot"),
                "local_time": N_("Local time window"), "last_result": N_("Previous result"),
            }[kind]), kind)
        self.kind.setCurrentIndex(max(0, self.kind.findData(condition["kind"])))
        form.addRow(tr("Check"), self.kind)
        self.value = QLineEdit()
        self.value.setMaxLength(48)
        self.value.setText(str(condition.get("is", "")))
        form.addRow(tr("Computer binding"), self.value)
        self.result = QComboBox()
        self.result.addItem(tr("Success"), "success")
        self.result.addItem(tr("Failure"), "failure")
        self.result.setCurrentIndex(max(0, self.result.findData(condition.get("is", "success"))))
        form.addRow(tr("Result"), self.result)
        self.start = QTimeEdit()
        self.start.setAccessibleName(tr("Time window start"))
        self.start.setDisplayFormat("HH:mm")
        start_minute, end_minute = time_values(condition)
        self.start.setTime(QTime(start_minute // 60, start_minute % 60))
        self.end = QTimeEdit()
        self.end.setAccessibleName(tr("Time window end"))
        self.end.setDisplayFormat("HH:mm")
        self.end.setTime(QTime(end_minute // 60, end_minute % 60))
        time_row = QHBoxLayout()
        time_row.addWidget(self.start)
        time_row.addWidget(widgets.label(tr("to"), "note"))
        time_row.addWidget(self.end)
        self.time_row = time_row
        form.addRow(tr("Time"), time_row)
        self._set_fields()
        self.kind.currentIndexChanged.connect(self._kind_changed)

    def _kind_changed(self, *_):
        kind = self.kind.currentData()
        default = default_condition(kind)
        if kind in ("machine", "frontmost_app"):
            self.value.setText(default["is"])
        elif kind == "last_result":
            self.result.setCurrentIndex(max(0, self.result.findData(default["is"])))
        elif kind == "local_time":
            self.start.setTime(QTime(default["is"] // 60, default["is"] % 60))
            self.end.setTime(QTime(default["end"] // 60, default["end"] % 60))
        self._set_fields()

    def _set_fields(self, *_):
        kind = self.kind.currentData()
        form = self.layout()
        form.labelForField(self.value).setText(
            tr('App binding') if kind == 'frontmost_app' else tr('Computer binding'))
        form.setRowVisible(self.value, kind in ("machine", "frontmost_app"))
        self.layout().setRowVisible(self.result, kind == "last_result")
        self.layout().setRowVisible(self.time_row, kind == "local_time")

    def value_for_save(self):
        kind = self.kind.currentData()
        if kind == "local_time":
            start = self.start.time().hour() * 60 + self.start.time().minute()
            end = self.end.time().hour() * 60 + self.end.time().minute()
            return {"kind": kind, "is": start, "end": end, "spans_midnight": start > end}
        if kind == "last_result":
            return {"kind": kind, "is": self.result.currentData()}
        value = self.value.text().strip()
        return {"kind": kind, "is": value}


class _StepDialog(QDialog):
    def __init__(self, step, parent=None):
        super().__init__(parent)
        self.step = dict(step)
        self.setWindowTitle(tr("Edit step"))
        self.setModal(True)
        outer = QVBoxLayout(self)
        self.form = form = QFormLayout()
        outer.addLayout(form)
        self.controls = {}
        kind = step["kind"]

        def text_field(key, label, value=None, max_length=4096):
            widget = QLineEdit(str(step.get(key, "") if value is None else value))
            widget.setMaxLength(max_length)
            self.controls[key] = widget
            form.addRow(tr(label), widget)

        def combo(key, label, values, current=None):
            widget = QComboBox()
            for value, title in values:
                widget.addItem(tr(title), value)
            chosen = step.get(key, current)
            widget.setCurrentIndex(max(0, widget.findData(chosen)))
            self.controls[key] = widget
            form.addRow(tr(label), widget)

        def number(key, label, minimum, maximum, value):
            widget = QSpinBox()
            widget.setRange(minimum, maximum)
            widget.setValue(int(step.get(key, value)))
            self.controls[key] = widget
            form.addRow(tr(label), widget)

        if kind in ("key", "chord"):
            text_field("key", N_("Key to send"), max_length=64)
            self.controls["key"].setToolTip(tr("Enter a key name, such as Enter or F6."))
            text_field("app", N_("Active app to require (optional)"), max_length=48)
        if kind == "chord":
            modifiers = QWidget()
            row = QHBoxLayout(modifiers)
            row.setContentsMargins(0, 0, 0, 0)
            self.controls["modifiers"] = []
            for value in beam.MODIFIERS:
                check = QCheckBox(tr(value.capitalize()))
                check.setChecked(value in step.get("modifiers", []))
                self.controls["modifiers"].append((value, check))
                row.addWidget(check)
            form.addRow(tr("Modifiers"), modifiers)
        if kind == "text":
            widget = QPlainTextEdit(step.get("text", ""))
            widget.setMaximumHeight(100)
            self.controls["text"] = widget
            form.addRow(tr("Literal text"), widget)
            text_field("app", N_("Active app to require (optional)"), max_length=48)
        if kind in ("open_app", "open_file", "switch_machine"):
            key = "machine" if kind == "switch_machine" else "binding"
            text_field(key, {"switch_machine": N_("Computer binding"), "open_app": N_("App binding"),
                             "open_file": N_("File binding")}[kind], max_length=48)
        if kind == "open_url":
            text_field("url", N_("HTTPS address"))
        if kind == "wait":
            mode = QComboBox()
            mode.addItem(tr("For a duration"), "duration")
            mode.addItem(tr("Until a condition"), "condition")
            mode.setCurrentIndex(0 if "milliseconds" in step else 1)
            self.controls["wait_mode"] = mode
            form.addRow(tr("Wait"), mode)
            number("milliseconds", N_("Wait duration (ms)"), 0, 5000, step.get("milliseconds", 250))
            number("timeout_ms", N_("Condition timeout (ms)"), 1, 5000, step.get("timeout_ms", 1000))
            self.controls["condition"] = _ConditionFields(step.get("until", default_condition("machine")))
            form.addRow(tr("Condition"), self.controls["condition"])
            mode.currentIndexChanged.connect(self._sync_wait_fields)
            self._sync_wait_fields()
        if kind == "if":
            self.controls["condition"] = _ConditionFields(step.get("condition", default_condition("machine")))
            form.addRow(tr("If"), self.controls["condition"])
        if kind in ("move", "click"):
            text_field("display", N_('Target screen binding'), max_length=48)
            for key, title in (("x", N_("Horizontal position (px)")), ("y", N_("Vertical position (px)"))):
                number(key, title, -1000000, 1000000, step.get(key, 0))
        if kind in ("move", "click"):
            text_field("app", N_("Required active app"), max_length=48)
        if kind == "click":
            combo("button", N_("Button"), (("left", N_("Left")), ("right", N_("Right")), ("middle", N_("Middle"))), "left")
            anchor = QCheckBox(tr("Use saved pointer position"))
            anchor.setToolTip(tr('Turn this off to choose a screen and enter coordinates.'))
            anchor.setChecked(step.get("at") == "anchor")
            self.controls["anchor"] = anchor
            form.addRow(anchor)
            position_fields = [self.controls[key] for key in ("display", "x", "y")]
            position_labels = [form.labelForField(widget) for widget in position_fields]
            def show_position_fields(anchored):
                for widget in position_fields:
                    widget.setVisible(not anchored)
                for label in position_labels:
                    if label is not None:
                        label.setVisible(not anchored)
            show_position_fields(anchor.isChecked())
            anchor.toggled.connect(show_position_fields)
        if kind == "beamer":
            combo("action", N_("Beamer command"), tuple((value, beam_editor.BEAMER_ACTION_NAMES[value])
                                               for value in beam.BEAMER_ACTIONS), "show_action_list")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr('Save step'))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _sync_wait_fields(self, *_):
        by_duration = self.controls["wait_mode"].currentData() == "duration"
        self.form.setRowVisible(self.controls["milliseconds"], by_duration)
        self.form.setRowVisible(self.controls["timeout_ms"], not by_duration)
        self.form.setRowVisible(self.controls["condition"], not by_duration)

    def value_for_save(self):
        result = {"kind": self.step["kind"]}
        kind = result["kind"]
        if kind in ("key", "chord"):
            result["key"] = self.controls["key"].text().strip()
            app_slot = self.controls["app"].text().strip()
            if app_slot:
                result["app"] = app_slot
        if kind == "chord":
            result["modifiers"] = [value for value, check in self.controls["modifiers"] if check.isChecked()]
        if kind == "text":
            result["text"] = self.controls["text"].toPlainText()
            app_slot = self.controls["app"].text().strip()
            if app_slot:
                result["app"] = app_slot
        if kind in ("open_app", "open_file"):
            result["binding"] = self.controls["binding"].text().strip()
        if kind == "switch_machine":
            result["machine"] = self.controls["machine"].text().strip()
        if kind == "open_url":
            result["url"] = self.controls["url"].text().strip()
        if kind == "wait":
            if self.controls["wait_mode"].currentData() == "duration":
                result["milliseconds"] = self.controls["milliseconds"].value()
            else:
                result["until"] = self.controls["condition"].value_for_save()
                result["timeout_ms"] = self.controls["timeout_ms"].value()
        if kind == "if":
            result.update(condition=self.controls["condition"].value_for_save(),
                          then=self.step["then"], **{"else": self.step["else"]})
        if kind in ("move", "click"):
            if kind == "click" and self.controls["anchor"].isChecked():
                result.update(at="anchor", button=self.controls["button"].currentData(),
                              app=self.controls["app"].text().strip())
            else:
                result.update(display=self.controls["display"].text().strip(),
                              x=self.controls["x"].value(), y=self.controls["y"].value(),
                              app=self.controls["app"].text().strip())
                if kind == "click":
                    result["button"] = self.controls["button"].currentData()
        if kind == "beamer":
            result["action"] = self.controls["action"].currentData()
        return result


class BeamSettingsPage(QWidget):
    """A local library editor; every Save creates an unapproved draft."""

    def __init__(self, store, *, capture_available, capture_reason, preferences, on_preferences,
                 on_cancel_capture=None, runtime=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.library_available = store is not None
        self.capture_available = capture_available
        self.capture_reason = capture_reason
        self.on_preferences = on_preferences
        self.on_cancel_capture = on_cancel_capture
        self._capture_owner = getattr(on_cancel_capture, "__self__", None)
        self.runtime = runtime
        self._runtime_completion = _RuntimeCompletion(self)
        self._runtime_completion.finished.connect(self._run_finished, Qt.ConnectionType.QueuedConnection)
        self._run_review = None
        self._run_active = False
        self.preferences = dict(preferences)
        self.editor = None
        self.action_id = None
        self.base_revision = 0
        self.base_collection_revision = 0
        self.bindings = {}
        self.editor_set_id = None
        self.draft_id = None
        self.expected_draft = None
        self.baseline_action = None
        self.baseline_name = ""
        self.baseline_shape = None
        self.selected_path = None
        self._building = False
        self._button_rows = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        runtime_module = widgets.Module(tr("Execution"))
        self.runtime_module = runtime_module
        runtime_module.adapt_to_width = self.adapt_to_width
        runtime_module.body.addWidget(widgets.label(
            tr("Run is available only after a local review of a saved action. Dry-run never opens apps or sends input."),
            "note-quiet", wrap=True))
        self.run_button = QPushButton(tr("Run reviewed action"))
        self.run_button.setEnabled(False)
        self.run_button.clicked.connect(self._run_reviewed)
        runtime_module.body.addWidget(self.run_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.stop_button = QPushButton(tr("Stop all Beam actions"))
        self.stop_button.setEnabled(runtime is not None)
        self.stop_button.clicked.connect(self._stop_all)
        runtime_module.body.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.run_status = widgets.label(tr("No flow is running."), "note-quiet", wrap=True)
        runtime_module.body.addWidget(self.run_status)
        history = QPushButton(tr('Review local run history'))
        history.setEnabled(runtime is not None)
        history.clicked.connect(self._show_audit)
        runtime_module.body.addWidget(history, 0, Qt.AlignmentFlag.AlignLeft)
        if self.runtime is None:
            runtime_module.body.addWidget(widgets.label(
                tr('Flows cannot run here. Saved edits remain disabled drafts.'),
                "note-amber", wrap=True))
        root.addWidget(runtime_module)

        source = widgets.Module(tr("Activation on this computer"))
        self.source_module = source
        source.adapt_to_width = self.adapt_to_width
        self.capture_toggle = widgets.Switch(tr("Recognise Beam gestures on this computer"))
        self.capture_toggle.setChecked(bool(preferences.get("beam_capture_enabled", False)))
        self.capture_toggle.setEnabled(capture_available)
        self.capture_toggle.toggled.connect(lambda value: self._save_preferences(beam_capture_enabled=value))
        source.body.addWidget(self.capture_toggle)
        if capture_available:
            source.body.addWidget(widgets.label(
                tr('Hold the Beam trigger, draw a gesture, then release it.'), 'note', wrap=True))
        self.trigger = QComboBox()
        self.trigger.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.trigger.setAccessibleName(tr("Beam trigger button or key"))
        self.trigger.setMaximumWidth(320)
        self.trigger.setToolTip(tr('Hold it while you draw a Beam gesture.'))
        for value, title in TRIGGERS:
            self.trigger.addItem(tr(title), value)
        widgets.cap_choice_to_contents(self.trigger, 120)
        index = self.trigger.findData(preferences.get("beam_trigger", "button:back"))
        self.trigger.setCurrentIndex(max(0, index))
        self.trigger.setEnabled(capture_available)
        self.trigger.currentIndexChanged.connect(lambda _index: self._save_preferences(beam_trigger=self.trigger.currentData()))
        # The same shape as the switch rows around it: words at the leading edge, control at the trailing one.
        trigger_row = QWidget()
        trigger_row.setProperty("vernier", "plain")
        trigger_line = QHBoxLayout(trigger_row)
        trigger_line.setContentsMargins(0, 0, 0, 0)
        trigger_line.setSpacing(12)
        trigger_caption = widgets.label(tr("Beam trigger button or key"), "heading")
        trigger_caption.setBuddy(self.trigger)
        self.trigger.setProperty("setting_caption", trigger_caption.text())
        trigger_line.addWidget(trigger_caption, 1)
        trigger_line.addWidget(self.trigger, 1)
        source.body.addWidget(trigger_row)
        self.feedback = widgets.Switch(tr("Show visual recognition feedback"))
        self.feedback.setChecked(bool(preferences.get("beam_show_feedback", True)))
        self.feedback.toggled.connect(lambda value: self._save_preferences(beam_show_feedback=value))
        source.body.addWidget(self.feedback)
        self.capture_note = widgets.label(
            tr(capture_reason) if not capture_available else
            tr("The trigger is separate from Crossing. Drawing never changes the selected crossing key."),
            "note-quiet" if capture_available else "note-amber", wrap=True,
        )
        source.body.addWidget(self.capture_note)
        self.cancel_capture = QPushButton(tr("Cancel current gesture"))
        self.cancel_capture.setEnabled(capture_available and on_cancel_capture is not None)
        self.cancel_capture.setVisible(False)
        self.cancel_capture.clicked.connect(on_cancel_capture or (lambda: None))
        source.body.addWidget(self.cancel_capture, 0, Qt.AlignmentFlag.AlignLeft)
        self._capture_timer = QTimer(self)
        self._capture_timer.setInterval(100)
        self._capture_timer.timeout.connect(self._refresh_cancel_capture)
        self.feedback_status = widgets.label(tr("No Beam gesture recognised yet."), "note-quiet", wrap=True)
        source.body.addWidget(self.feedback_status)
        root.addWidget(source)

        library = widgets.Module(tr("Actions on this computer"))
        self.library_module = library
        library.adapt_to_width = self.adapt_to_width
        library.body.addWidget(widgets.label(
            tr("A set groups Beam gestures and actions. Personal sets stay on this computer."),
            "note", wrap=True))
        self.sets = QComboBox()
        self.sets.setAccessibleName(tr("Action set"))
        self.sets.setMaximumWidth(320)
        self.sets.currentIndexChanged.connect(self._set_changed)
        library.body.addWidget(widgets.FormRow(widgets.label(tr('Action set'), 'key'), self.sets))
        set_buttons = _ButtonRow()
        self._button_rows.append(set_buttons)
        add_published = QPushButton(tr("New published set"))
        add_published.setEnabled(store is not None)
        add_published.clicked.connect(lambda: self._create_set(False))
        set_buttons.addWidget(add_published)
        add_personal = QPushButton(tr("New personal set"))
        add_personal.setEnabled(store is not None)
        add_personal.clicked.connect(lambda: self._create_set(True))
        set_buttons.addWidget(add_personal)
        self.manage_grants = QPushButton(tr('Beam permissions for this set'))
        self.manage_grants.setToolTip(tr('Manage Beam permissions for this set'))
        self.manage_grants.setEnabled(store is not None)
        self.manage_grants.clicked.connect(self._manage_peer_grants)
        set_buttons.addWidget(self.manage_grants)
        library.body.addLayout(set_buttons)
        self.actions = QListWidget()
        self.actions.setWordWrap(True)
        self.actions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.actions.setAccessibleName(tr("Actions in the selected destination set"))
        self.actions.currentItemChanged.connect(self._select_action)
        library.body.addWidget(self.actions)
        # An empty list takes no room; with no sets these words stand where the list would be.
        self.empty_note = widgets.label(tr("No sets yet. Create a published set or a personal set to begin."), "note-quiet", wrap=True)
        library.body.addWidget(self.empty_note)
        action_row = _ButtonRow()
        self._button_rows.append(action_row)
        self.new_action = QPushButton(tr("New action"))
        self.new_action.clicked.connect(self._new_action)
        action_row.addWidget(self.new_action)
        self.edit_action = QPushButton(tr("Edit selected action"))
        self.edit_action.setToolTip(tr('Changes are saved as a disabled draft.'))
        self.edit_action.clicked.connect(self._edit_selected)
        action_row.addWidget(self.edit_action)
        self.delete_action = QPushButton(tr("Delete selected action…"))
        self.delete_action.clicked.connect(self._delete_selected)
        action_row.addWidget(self.delete_action)
        library.body.addLayout(action_row)
        self.drafts = QListWidget()
        self.drafts.setWordWrap(True)
        self.drafts.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.drafts.setAccessibleName(tr("Disabled Beam drafts"))
        self.drafts_caption = widgets.label(tr("Disabled drafts"), "body")
        library.body.addWidget(self.drafts_caption)
        library.body.addWidget(self.drafts)
        draft_row = _ButtonRow()
        self._button_rows.append(draft_row)
        self.edit_draft = QPushButton(tr("Reopen selected draft"))
        self.edit_draft.setEnabled(False)
        self.edit_draft.clicked.connect(self._edit_selected_draft)
        self.drafts.currentItemChanged.connect(lambda *_: self.edit_draft.setEnabled(self.drafts.currentItem() is not None))
        draft_row.addWidget(self.edit_draft)
        self.approve_draft = QPushButton(tr("Review and enable selected draft"))
        self.approve_draft.setEnabled(False)
        self.approve_draft.clicked.connect(self._approve_selected_draft)
        self.drafts.currentItemChanged.connect(lambda *_: self.approve_draft.setEnabled(self.drafts.currentItem() is not None))
        draft_row.addWidget(self.approve_draft)
        library.body.addLayout(draft_row)
        file_row = _ButtonRow()
        self._button_rows.append(file_row)
        self.import_flow_button = QPushButton(tr('Import Beam flow…'))
        self.import_flow_button.setToolTip(tr('Choose a .beamerflow file. Review it before saving it as a disabled draft.'))
        self.import_flow_button.setEnabled(store is not None)
        self.import_flow_button.clicked.connect(self._import_flow)
        file_row.addWidget(self.import_flow_button)
        self.export_flow_button = QPushButton(tr('Export selected action…'))
        self.export_flow_button.setEnabled(False)
        self.export_flow_button.clicked.connect(self._export_flow)
        file_row.addWidget(self.export_flow_button)
        library.body.addLayout(file_row)
        self.flow_file_status = widgets.label(tr('Portable flows are data only. Imports stay disabled until local review.'),
                                              'note-quiet', wrap=True)
        self.flow_file_status.setAccessibleName(tr('Flow import and export status'))
        library.body.addWidget(self.flow_file_status)
        self.store_note = widgets.label(tr("The Beam library could not be opened. Editing is unavailable until the local store is repaired."), "note-amber", wrap=True)
        library.body.addWidget(self.store_note)
        self.store_note.setVisible(store is None)
        root.addWidget(library)

        self.editor_module = widgets.Module(tr("Action editor"))
        self.editor_module.adapt_to_width = self.adapt_to_width
        self.editor_module.setVisible(False)
        self.name = QLineEdit()
        self.name.setMaxLength(64)
        self.name.textChanged.connect(self._name_changed)
        self.shape = QComboBox()
        self.shape.setMaximumWidth(320)
        for shape in beam.SHAPES:
            self.shape.addItem(tr(beam_editor.SHAPE_NAMES[shape]), shape)
        self.shape.currentIndexChanged.connect(self._invalidate_run_review)
        top = QFormLayout()
        self.destination = widgets.label("", "note-quiet", wrap=True)
        top.addRow(tr("Save draft in action set"), self.destination)
        top.addRow(tr("Action name"), self.name)
        top.addRow(tr("Gesture shape"), self.shape)
        self.editor_module.body.addLayout(top)
        self.binding_rows = QListWidget()
        self.binding_rows.setWordWrap(True)
        self.binding_rows.setAccessibleName(tr("Required local bindings"))
        self.editor_module.body.addWidget(widgets.label(tr("Local bindings"), "body"))
        self.editor_module.body.addWidget(self.binding_rows)
        self.bind_slot = QPushButton(tr("Set local value for selected binding"))
        self.bind_slot.clicked.connect(self._bind_selected_slot)
        self.editor_module.body.addWidget(self.bind_slot, 0, Qt.AlignmentFlag.AlignLeft)
        self.step_tree = QTreeWidget()
        self.step_tree.setHeaderHidden(True)
        self.step_tree.setWordWrap(True)
        self.step_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.step_tree.setAccessibleName(tr("Ordered action steps and branches"))
        self.step_tree.currentItemChanged.connect(self._select_path)
        self.editor_module.body.addWidget(self.step_tree)
        controls = QGridLayout()
        self.step_controls = controls
        self.add_step = QPushButton(tr("Add step"))
        self.add_step.clicked.connect(self._add_step_menu)
        controls.addWidget(self.add_step, 0, 0)
        self.add_then = QPushButton(tr("Add to Then"))
        self.add_then.clicked.connect(lambda: self._add_branch("then"))
        controls.addWidget(self.add_then, 0, 1)
        self.add_else = QPushButton(tr("Add to Otherwise"))
        self.add_else.clicked.connect(lambda: self._add_branch("else"))
        controls.addWidget(self.add_else, 1, 0)
        self.edit_step = QPushButton(tr("Edit step"))
        self.edit_step.clicked.connect(self._edit_step)
        controls.addWidget(self.edit_step, 1, 1)
        self.move_up = QPushButton(tr("Move up"))
        self.move_up.clicked.connect(lambda: self._move_step(-1))
        controls.addWidget(self.move_up, 2, 0)
        self.move_down = QPushButton(tr("Move down"))
        self.move_down.clicked.connect(lambda: self._move_step(1))
        controls.addWidget(self.move_down, 2, 1)
        self.duplicate_step = QPushButton(tr("Duplicate"))
        self.duplicate_step.clicked.connect(self._duplicate_step)
        controls.addWidget(self.duplicate_step, 3, 0)
        self.delete_step = QPushButton(tr("Delete step"))
        self.delete_step.clicked.connect(self._delete_step)
        controls.addWidget(self.delete_step, 3, 1)
        step_details, step_body = details(tr("Draft step editor"))
        step_body.addLayout(controls)
        self.editor_module.body.addWidget(step_details)
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setMaximumHeight(170)
        self.summary.setPlaceholderText(tr('Check the branches, bindings and limits before saving.'))
        step_body.addWidget(self.summary)
        footer = _ButtonRow()
        self._button_rows.append(footer)
        self.preview_button = QPushButton(tr('Check without running'))
        self.preview_button.setToolTip(tr('Shows the steps, branches and missing bindings.'))
        self.preview_button.clicked.connect(self._preview)
        footer.addWidget(self.preview_button)
        self.save_draft = QPushButton(tr("Save disabled draft"))
        self.save_draft.clicked.connect(self._save_draft)
        footer.addWidget(self.save_draft)
        self.cancel_editor = QPushButton(tr('Close draft editor'))
        self.cancel_editor.setToolTip(tr('If you have unsaved changes, you’ll be asked before they are discarded.'))
        self.cancel_editor.clicked.connect(self._close_editor)
        footer.addWidget(self.cancel_editor)
        self.editor_module.body.addLayout(footer)
        root.addWidget(self.editor_module)
        root.addStretch(1)
        self.refresh()

    def split_features(self, show_draft, show_library):
        self._show_feature_draft = show_draft
        self.library_feature = QWidget()
        library_layout = QVBoxLayout(self.library_feature)
        library_layout.setContentsMargins(0, 0, 0, 0)
        self.layout().removeWidget(self.library_module)
        library_layout.addWidget(self.library_module)
        self.draft_feature = QWidget()
        for feature in (self.library_feature, self.draft_feature):
            feature.setProperty("vernier", "plain")
        draft_layout = QVBoxLayout(self.draft_feature)
        draft_layout.setContentsMargins(0, 0, 0, 0)
        library = QPushButton(tr("Open Beam library"))
        library.setAccessibleName(tr("Choose an action from the Beam library"))
        library.clicked.connect(show_library)
        draft_layout.addWidget(library, 0, Qt.AlignmentFlag.AlignLeft)
        self.layout().removeWidget(self.editor_module)
        draft_layout.addWidget(self.editor_module)
        self.actions.setMaximumHeight(130)
        self.drafts.setMaximumHeight(100)
        self.step_tree.setMaximumHeight(160)
        self.layout().removeWidget(self.runtime_module)
        view, body = details(tr("Run and stop actions"))
        body.addWidget(self.runtime_module)
        self.execution_view = view
        self.layout().addWidget(view)
        view.setVisible(self.actions_available)
        for module in (self.source_module, self.library_module):
            fold_notes(module, vars(self).values())
            # The row that holds each of these already carries its name.
            module.eyebrow.hide()
        self.action_features = (self.library_feature, self.draft_feature)

    @property
    def actions_available(self):
        return self.runtime is not None and self.library_available

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adapt_to_width(event.size().width())

    def adapt_to_width(self, width):
        def room(layout):
            owner = layout.parentWidget()
            margins = owner.layout().contentsMargins()
            return max(0, owner.width() - margins.left() - margins.right())

        for row in getattr(self, "_button_rows", ()):
            buttons = [row.itemAt(index).widget() for index in range(row.count())]
            needed = sum(button.sizeHint().width() for button in buttons) + max(0, row.spacing()) * (len(buttons) - 1)
            side_by_side = room(row) >= needed
            row.setDirection(QBoxLayout.Direction.LeftToRight if side_by_side else QBoxLayout.Direction.TopToBottom)
            # Side by side the buttons sit together at the leading edge (unaligned, a wide card spread
            # them in uneven gaps); stacked they keep the column's full width.
            row.setAlignment(Qt.AlignmentFlag.AlignLeft if side_by_side else Qt.AlignmentFlag(0))
        controls = getattr(self, "step_controls", None)
        if controls is not None:
            buttons = (self.add_step, self.add_then, self.add_else, self.edit_step,
                       self.move_up, self.move_down, self.duplicate_step, self.delete_step)
            needed = 2 * max(button.sizeHint().width() for button in buttons) + max(0, controls.horizontalSpacing())
            columns = 2 if room(controls) >= needed else 1
            if columns != getattr(self, "_step_columns", 2):
                for button in buttons:
                    controls.removeWidget(button)
                for index, button in enumerate(buttons):
                    controls.addWidget(button, index // columns, index % columns)
                self._step_columns = columns

    def _save_preferences(self, **changes):
        if self._building:
            return
        if self.on_preferences(changes):
            self.preferences.update(changes)
            return
        self._building = True
        if "beam_capture_enabled" in changes:
            self.capture_toggle.setChecked(bool(self.preferences.get("beam_capture_enabled", False)))
        if "beam_show_feedback" in changes:
            self.feedback.setChecked(bool(self.preferences.get("beam_show_feedback", True)))
        if "beam_trigger" in changes:
            self.trigger.setCurrentIndex(max(0, self.trigger.findData(self.preferences.get("beam_trigger", "button:back"))))
        self._building = False
        QMessageBox.warning(self, tr("Beam settings"), tr("Beamer could not save these settings."))

    def refresh(self):
        selected = self.sets.currentData()
        self._building = True
        self.sets.clear()
        self.sets.addItem(tr('Choose a set'), '')
        try:
            snapshot = self.store.owner_snapshot() if self.store is not None else {"sets": [], "actions": [], "drafts": []}
            self.library_available = self.store is not None
            self.store_note.setText(tr("The Beam library could not be opened. Editing is unavailable until the local store is repaired."))
            self.store_note.setVisible(self.store is None)
        except Exception as exc:
            self.library_available = False
            snapshot = {"sets": [], "actions": [], "drafts": []}
            self.store_note.setText(tr("The Beam library changed or could not be read: {reason}").format(reason=exc))
            self.store_note.setVisible(True)
        for record in snapshot["sets"]:
            label = record["name"] + (tr(" · Personal") if record["private"] else tr(" · Published"))
            self.sets.addItem(label, record["set_id"])
        index = self.sets.findData(selected)
        if index >= 0:
            self.sets.setCurrentIndex(index)
        self._building = False
        self.empty_note.setVisible(not snapshot["sets"] and self.store is not None)
        self._snapshot = snapshot
        if self.runtime is not None and self.runtime.local_set_id != (self.sets.currentData() or ''):
            self.runtime.stop_all()
            self.runtime.local_set_id = self.sets.currentData() or ''
        self._refresh_actions()
        self._refresh_drafts()
        self._drop_stale_editor()
        if hasattr(self, "execution_view"):
            self.execution_view.setVisible(self.actions_available)
        for feature in getattr(self, "action_features", ()):
            from feature_ledger import set_available
            set_available(feature, self.actions_available)

    def _create_set(self, private):
        if self.store is None:
            return
        with widgets.transient(QInputDialog(self)) as dialog:
            dialog.setWindowTitle(tr('Create Beam set'))
            dialog.setLabelText(tr('Set name'))
            dialog.setOkButtonText(tr('Create set'))
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            name = dialog.textValue()
        if not accepted:
            return
        name = name.strip()
        if not name:
            return
        try:
            set_id = str(uuid.uuid4())
            self.store.create_set(set_id, name, private=private)
            self.refresh()
            self.sets.setCurrentIndex(self.sets.findData(set_id))
        except Exception as exc:
            QMessageBox.warning(self, tr("Beam set"), tr("The set could not be created: {reason}").format(reason=exc))

    def _refresh_actions(self, *_):
        if not hasattr(self, "actions"):
            return
        set_id = self.sets.currentData()
        self.actions.clear()
        current = [] if not hasattr(self, "_snapshot") else [item for item in self._snapshot["actions"] if item["set_id"] == set_id]
        for action in current:
            state = tr("Published") if action["enabled"] and action["reviewed"] else tr("Disabled")
            details = tr('{count} authorised sources').format(count=len(action.get('sources', [])))
            if action.get('missing_bindings'):
                details += tr(' · Unbound: {slots}').format(slots=', '.join(action['missing_bindings']))
            item = QListWidgetItem(f"{tr(beam_editor.SHAPE_NAMES[action['shape']])} · {action['action']['name']} · {state} · {details}")
            item.setData(Qt.ItemDataRole.UserRole, action["action_id"])
            item.setToolTip(tr("This destination computer owns this mapping."))
            self.actions.addItem(item)
        self.actions.setVisible(self.actions.count() > 0)
        self.new_action.setEnabled(bool(set_id) and self.store is not None)
        self.edit_action.setEnabled(self.actions.currentItem() is not None)
        self.delete_action.setEnabled(self.actions.currentItem() is not None)

    def _set_changed(self, *_):
        if self._building:
            self._refresh_actions()
            return
        if self.editor is not None:
            if not self._confirm_discard():
                self._building = True
                previous = self.sets.findData(self.editor_set_id)
                if previous >= 0:
                    self.sets.setCurrentIndex(previous)
                self._building = False
                return
            self._close_editor(discard=True)
        if self.runtime is not None and self.runtime.local_set_id != (self.sets.currentData() or ''):
            self.runtime.stop_all()
            self.runtime.local_set_id = self.sets.currentData() or ''
        self._refresh_actions()

    def _refresh_drafts(self):
        self.drafts.clear()
        drafts = self._snapshot["drafts"] if hasattr(self, "_snapshot") else ()
        set_names = {item["set_id"]: item["name"] for item in self._snapshot["sets"]} if drafts else {}
        for draft in drafts:
            action = draft.get("action") or {}
            title = action.get("name", tr("Deleted action"))
            status = tr("Needs review") if draft["status"] == "pending" else tr("Conflict")
            item = QListWidgetItem(f"{title} · {set_names.get(draft['set_id'], tr('Unknown set'))} · {status}")
            item.setData(Qt.ItemDataRole.UserRole, draft["draft_id"])
            self.drafts.addItem(item)
        # With no draft there is nothing to list, reopen or review.
        for view in (self.drafts_caption, self.drafts, self.edit_draft, self.approve_draft):
            view.setVisible(bool(drafts))

    def _select_action(self, *_):
        enabled = self.actions.currentItem() is not None
        self.edit_action.setEnabled(enabled)
        self.delete_action.setEnabled(enabled)
        if hasattr(self, 'export_flow_button'):
            self.export_flow_button.setEnabled(enabled and self.store is not None)

    def _new_action(self):
        self._open_editor(FlowEditor(), None, 0, set_id=self.sets.currentData(), bindings={},
                          collection_revision=self._snapshot.get("collection_revision", 0))

    def _edit_selected(self):
        item = self.actions.currentItem()
        if item is None:
            return
        record = next((row for row in self._snapshot["actions"] if row["action_id"] == item.data(Qt.ItemDataRole.UserRole)), None)
        if record:
            self._open_editor(FlowEditor(record["action"]), record["action_id"], record["revision"],
                              record["shape"], set_id=record["set_id"], bindings=record.get("bindings", {}),
                              collection_revision=self._snapshot.get("collection_revision", 0))

    def _edit_selected_draft(self):
        item = self.drafts.currentItem()
        if item is None:
            return
        draft = next((row for row in self._snapshot["drafts"]
                      if row["draft_id"] == item.data(Qt.ItemDataRole.UserRole)), None)
        if draft is None or not draft.get("action"):
            return
        expected_draft = dict(draft)
        expected_draft.pop("draft_id", None)
        self._open_editor(FlowEditor(draft["action"]), draft["action_id"],
                          draft["requested_base_revision"], draft["shape"], set_id=draft["set_id"],
                          bindings=draft.get("bindings", {}),
                          collection_revision=draft["requested_base_collection_revision"],
                          draft_id=draft["draft_id"] if draft["source"] == "local" else None,
                          expected_draft=expected_draft if draft["source"] == "local" else None)

    def _open_editor(self, editor, action_id, revision, shape=None, *, set_id=None, bindings=None,
                     collection_revision=None, draft_id=None, expected_draft=None):
        if self.editor is not None:
            if not self._confirm_discard():
                return False
            self._close_editor(discard=True)
        self.editor, self.action_id, self.base_revision = editor, action_id, revision
        self.bindings = dict(bindings or {})
        self._run_review = None
        self.run_button.setEnabled(False)
        self.editor_set_id = self.sets.currentData() if set_id is None else set_id
        self.draft_id = draft_id
        self.expected_draft = copy.deepcopy(expected_draft)
        self.base_collection_revision = (self._snapshot.get("collection_revision", 0)
                                         if collection_revision is None else collection_revision)
        self.name.setText(editor.action.get("name", "New action"))
        if shape:
            self.shape.setCurrentIndex(max(0, self.shape.findData(shape)))
        destination_name = next((item["name"] for item in self._snapshot["sets"]
                                 if item["set_id"] == self.editor_set_id), tr("Unknown set"))
        self.destination.setText(destination_name)
        self.summary.clear()
        self.editor_module.setVisible(True)
        self._render_steps()
        self._refresh_binding_rows()
        self._mark_clean()
        if hasattr(self, "_show_feature_draft"):
            self._show_feature_draft()
        self.name.setFocus()
        return True

    def _is_dirty(self):
        return self.editor is not None and (
            self.editor.action != self.baseline_action
            or self.name.text() != self.baseline_name
            or self.shape.currentData() != self.baseline_shape
            or self.bindings != self.baseline_bindings
        )

    def _mark_clean(self):
        if self.editor is None:
            return
        self.editor.set_name(self.name.text())
        self.baseline_action = copy.deepcopy(self.editor.action)
        self.baseline_name = self.name.text()
        self.baseline_shape = self.shape.currentData()
        self.baseline_bindings = copy.deepcopy(self.bindings)

    def _confirm_discard(self):
        if not self._is_dirty():
            return True
        return self._confirm_destructive(tr("Discard unsaved changes?"),
            tr("Discard the unsaved Beam action changes?"), tr("Discard changes"), tr("Keep editing"))

    def _confirm_destructive(self, title, message, action, cancel):
        dialog = QMessageBox(QMessageBox.Icon.Question, title, message, parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        accept = dialog.addButton(action, QMessageBox.ButtonRole.DestructiveRole)
        back = dialog.addButton(cancel, QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(back)
        dialog.setEscapeButton(back)
        dialog.exec()
        return dialog.clickedButton() is accept

    def _name_changed(self, text):
        self._invalidate_run_review()
        if self.editor is not None:
            try:
                self.editor.set_name(text)
            except Exception:
                pass

    def _invalidate_run_review(self, *_):
        self._run_review = None
        if hasattr(self, 'run_button'):
            self.run_button.setEnabled(False)

    def _render_steps(self, selected=None):
        if self.editor is None:
            return
        self._invalidate_run_review()
        self.step_tree.clear()
        selected_item = None
        items_by_path = {}
        for path, depth, label in self.editor.rows():
            parent = items_by_path.get(path[:-1], self.step_tree.invisibleRootItem())
            item = QTreeWidgetItem([tr(label)])
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            parent.addChild(item)
            items_by_path[path] = item
            if path == selected:
                selected_item = item
        self.step_tree.expandAll()
        if selected_item is not None:
            self.step_tree.setCurrentItem(selected_item)
        self._select_path()
        self._refresh_binding_rows()

    def _refresh_binding_rows(self):
        self.binding_rows.clear()
        if self.editor is None:
            return
        try:
            required = beam_review.required_bindings(self.editor.action)
        except beam.BeamError as exc:
            self._show_editor_error(exc)
            return
        for slot, kind in required.items():
            binding = self.bindings.get(slot)
            state = binding['label'] if binding and binding['kind'] == kind else tr('Unbound')
            item = QListWidgetItem(f"{slot} · {tr(beam_editor.BINDING_NAMES[kind])} · {state}")
            item.setData(Qt.ItemDataRole.UserRole, (slot, kind))
            self.binding_rows.addItem(item)
        self.bind_slot.setEnabled(self.binding_rows.count() > 0)

    def _bind_selected_slot(self):
        item = self.binding_rows.currentItem()
        if item is None or self.editor is None:
            return
        slot, kind = item.data(Qt.ItemDataRole.UserRole)
        identity = label = None
        if kind in ('app', 'file'):
            title = tr('Choose local application') if kind == 'app' else tr('Choose local file')
            patterns = 'Applications (*.exe)' if kind == 'app' and __import__('sys').platform == 'win32' else 'Applications (*)'
            filter_value = patterns if kind == 'app' else tr('Documents (*)')
            identity, _ = QFileDialog.getOpenFileName(self, title, '', filter_value)
            if not identity:
                return
            from pathlib import Path
            try:
                identity = str(Path(identity).resolve(strict=True))
            except OSError as exc:
                self._show_editor_error(exc)
                return
            label = Path(identity).stem if kind == 'app' else Path(identity).name
        elif kind == 'machine':
            labels = {self.store.owner_id: tr('This computer')}
            labels.update({peer['peer_id']: peer['peer_id'] for peer in beam_review.owner_grants(self.store)})
            choices = [(key, value) for key, value in labels.items()]
            chosen, accepted = self._choose_binding_value(tr('Choose a computer for this binding'),
                                                         [f'{value} ({key})' for key, value in choices])
            if not accepted:
                return
            index = [f'{value} ({key})' for key, value in choices].index(chosen)
            identity, label = choices[index][0], choices[index][1]
        else:
            try:
                if __import__('sys').platform == 'win32':
                    from desktop_win import local_display_map
                else:
                    from desktop_x11 import local_display_map
                displays = local_display_map()
            except Exception as exc:
                self._show_editor_error(exc)
                return
            if not displays:
                self._show_editor_error(beam.BeamError(tr('No stable local screens are available.')))
                return
            choices = sorted(displays)
            chosen, accepted = self._choose_binding_value(tr('Choose a screen for this binding'), choices,
                                                          tr('The list includes screens Beamer can identify again.'))
            if not accepted:
                return
            identity = label = chosen
        try:
            self.bindings[slot] = {'kind': kind, 'identity': identity, 'label': label}
            self._refresh_binding_rows()
            self.summary.clear()
            self._run_review = None
            self.run_button.setEnabled(False)
        except Exception as exc:
            self._show_editor_error(exc)

    def _choose_binding_value(self, title, choices, help_text=None):
        with widgets.transient(QInputDialog(self)) as dialog:
            dialog.setWindowTitle(title)
            dialog.setLabelText(help_text or title)
            dialog.setComboBoxItems(choices)
            dialog.setComboBoxEditable(False)
            dialog.setOkButtonText(tr('Set binding'))
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            return dialog.textValue(), accepted

    def _select_path(self, *_):
        item = self.step_tree.currentItem()
        self.selected_path = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        path = self.selected_path
        step_selected = bool(path) and len(path) % 2 == 1
        branch_selected = bool(path) and len(path) % 2 == 0
        is_if = False
        if step_selected and self.editor is not None:
            try:
                is_if = self.editor.step(path)["kind"] == "if"
            except Exception:
                pass
        self.edit_step.setEnabled(step_selected)
        self.move_up.setEnabled(step_selected)
        self.move_down.setEnabled(step_selected)
        self.duplicate_step.setEnabled(step_selected)
        self.delete_step.setEnabled(step_selected)
        self.add_then.setEnabled(is_if)
        self.add_else.setEnabled(is_if)
        if branch_selected:
            self.add_step.setText(tr('Add step to {branch}').format(branch=item.text(0).strip()))
        elif step_selected:
            self.add_step.setText(tr('Add step after {step}').format(step=item.text(0).strip()))
        else:
            self.add_step.setText(tr('Add step'))
        if branch_selected:
            self.add_step.setToolTip(tr("Adds a step inside the selected branch."))
        else:
            self.add_step.setToolTip(tr("Adds a step after the selected step."))

    def _add_step_menu(self):
        if self.editor is None:
            return
        with widgets.transient(QMenu(self)) as menu:
            for kind in STEP_KINDS:
                action = menu.addAction(tr(STEP_NAMES[kind]))
                action.triggered.connect(lambda _checked=False, value=kind: self._insert_step(value))
            menu.exec(self.add_step.mapToGlobal(self.add_step.rect().bottomLeft()))

    def _insert_step(self, kind, parent=None, index=None):
        if self.editor is None:
            return
        if parent is None:
            path = self.selected_path
            if path and len(path) % 2 == 0:
                parent, index = path, None
            elif path:
                parent, index = path[:-1], path[-1] + 1
            else:
                parent, index = (), None
        predicate = "machine"
        if kind == "if":
            predicate = self._choose_predicate()
            if not predicate:
                return
        try:
            inserted = self.editor.insert(parent, kind, index=index, predicate=predicate)
            self._render_steps(inserted)
        except Exception as exc:
            self._show_editor_error(exc)

    def _choose_predicate(self):
        value, accepted = QInputDialog.getItem(self, tr("Condition"), tr("Condition type"),
                                               [tr({"machine": "Computer", "frontmost_app": "Frontmost app",
                                                    "local_time": "Local time", "last_result": N_("Previous result")}[item])
                                                for item in PREDICATES], 0, False)
        if not accepted:
            return None
        labels = {tr({"machine": "Computer", "frontmost_app": "Frontmost app",
                      "local_time": "Local time", "last_result": N_("Previous result")}[item]): item for item in PREDICATES}
        return labels[value]

    def _add_branch(self, branch):
        if self.selected_path is None or len(self.selected_path) % 2 != 1:
            return
        try:
            self._insert_step("key", parent=tuple(self.selected_path) + (branch,))
        except Exception as exc:
            self._show_editor_error(exc)

    def _edit_step(self):
        if self.editor is None or not self.selected_path or len(self.selected_path) % 2 == 0:
            return
        try:
            original = self.editor.step(self.selected_path)
            with widgets.transient(_StepDialog(original, self)) as dialog:
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    candidate = dialog.value_for_save()
                    self.editor.update(self.selected_path, candidate)
                    self._render_steps(self.selected_path)
        except Exception as exc:
            self._show_editor_error(exc)

    def _move_step(self, delta):
        try:
            self.selected_path = self.editor.move(self.selected_path, delta)
            self._render_steps(self.selected_path)
        except Exception as exc:
            self._show_editor_error(exc)

    def _duplicate_step(self):
        try:
            self.selected_path = self.editor.duplicate(self.selected_path)
            self._render_steps(self.selected_path)
        except Exception as exc:
            self._show_editor_error(exc)

    def _delete_step(self):
        try:
            path = self.selected_path
            self.editor.remove(path)
            self._render_steps(tuple(path[:-1] + (max(0, path[-1] - 1),)))
        except Exception as exc:
            self._show_editor_error(exc)

    def _preview(self):
        try:
            self.editor.set_name(self.name.text())
            report = beam_review.review_report(self.editor.action, self.bindings)
            self._run_review = None
            self.run_button.setEnabled(False)
            if self.action_id and not self._is_dirty():
                review = beam_review.capture_run_review(self.store, self.editor_set_id, self.action_id)
                if beam_review.matches_run_review(self.store, review):
                    self._run_review = review
                    report += tr('\nReviewed stored action · revision {revision} · SHA-256 {digest}').format(
                        revision=review['revision'], digest=review['content_hash'])
                    self.run_button.setEnabled(self.runtime is not None)
            self.summary.setPlainText(report)
        except Exception as exc:
            self._show_editor_error(exc)

    def _run_reviewed(self):
        review = self._run_review
        if (self.runtime is None or review is None or self.editor is None or self._is_dirty()
                or not beam_review.matches_run_review(self.store, review)):
            self._run_review = None
            self.run_button.setEnabled(False)
            self.run_status.setText(tr('The reviewed action changed. Preview the current saved action again.'))
            return
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.run_status.setText(tr('Submitting reviewed action…'))
        completion_signal = weakref.ref(self._runtime_completion)
        def complete(result):
            signal = completion_signal()
            if signal is None:
                return
            try:
                signal.finished.emit(getattr(result, 'status', 'unknown'))
            except RuntimeError:
                return
        status = self.runtime.invoke_local(review['set_id'], review['action_id'],
                                           expected_review=review, complete=complete)
        self.run_status.setText(tr('Run request: {status}.').format(status=status))
        if status != 'accepted':
            self.run_button.setEnabled(beam_review.matches_run_review(self.store, review))

    def _run_finished(self, status):
        self.run_status.setText(tr('Flow finished: {status}.').format(status=status))
        self.run_button.setEnabled(self.runtime is not None and self._run_review is not None
                                   and beam_review.matches_run_review(self.store, self._run_review))

    def _stop_all(self):
        stopped = bool(self.runtime and self.runtime.stop_all())
        self.run_status.setText(tr('Stop requested.') if stopped else tr('No active flow to stop.'))

    def _show_audit(self):
        if self.runtime is None:
            return
        with widgets.transient(QDialog(self)) as dialog:
            dialog.setWindowTitle(tr('Local Beam run history'))
            layout = QVBoxLayout(dialog)
            layout.addWidget(widgets.label(tr('The last 200 runs or seven days. Action contents and local paths are excluded.'), 'note', wrap=True))
            text = QPlainTextEdit()
            text.setReadOnly(True)
            text.setAccessibleName(tr('Local Beam run history'))
            text.setPlainText(audit_report(self.runtime.audit_snapshot()))
            layout.addWidget(text)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            dialog.resize(640, 500)
            dialog.exec()

    def review_unavailable(self, abort):
        """receiver_local_review refused before any review opened (lock state unknown, or input held)."""
        QMessageBox.information(self, tr('Review draft'), tr(
            'Beamer could not confirm that this screen is unlocked and in use here, so the review did not '
            'open. Release any keys or buttons held by another computer, unlock the screen, then try again. '
            'On Linux this needs an X11 desktop that runs a screen saver service.'))

    @receiver_local_review
    def _approve_selected_draft(self):
        item = self.drafts.currentItem()
        if item is None or self.store is None:
            return
        draft_id = item.data(Qt.ItemDataRole.UserRole)
        draft = self.store.get_draft(draft_id)
        if draft is None or draft['status'] != 'pending' or draft['kind'] != 'put' or not draft['action']:
            QMessageBox.warning(self, tr('Review draft'), tr('This draft conflicts with the current action. Refresh or resolve the conflict before approval.'))
            return
        try:
            expected_draft = copy.deepcopy(draft)
            expected_hash = beam.content_hash(expected_draft['action'], expected_draft['bindings'])
            summary = beam_review.review_report(expected_draft['action'], expected_draft['bindings'],
                                                content_hash=expected_hash)
            summary = tr('Gesture: {shape}\n{summary}').format(shape=expected_draft['shape'], summary=summary)
        except Exception as exc:
            self._show_editor_error(exc)
            return
        with widgets.transient(QDialog(self)) as dialog:
            dialog.setWindowTitle(tr('Review and enable action'))
            dialog.setAccessibleName(tr('Review every step, branch and local binding before enabling'))
            layout = QVBoxLayout(dialog)
            layout.addWidget(widgets.label(tr('Review every step, branch and local binding before enabling this action.'), 'note', wrap=True))
            body = QPlainTextEdit()
            body.setReadOnly(True)
            body.setAccessibleName(tr('Full action review with exact values and content hash'))
            body.setPlainText(summary)
            body.setMinimumSize(560, 260)
            layout.addWidget(body)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
            approve = buttons.button(QDialogButtonBox.StandardButton.Save)
            approve.setText(tr('Approve and enable'))
            approve.setAutoDefault(False)
            approve.setDefault(False)
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
            buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            if not self.runtime.local_approval(self._authority_serial):
                return
            try:
                result = self.store.approve_draft(draft_id,
                    bindings=copy.deepcopy(expected_draft['bindings']), expected_draft=expected_draft,
                    expected_hash=expected_hash)
                if result['status'] != 'applied':
                    raise beam.BeamError(tr('The draft changed during review. Refresh and review it again.'))
                self.refresh()
            except Exception as exc:
                self._show_store_error(exc)

    def _import_flow(self):
        set_id = self.sets.currentData()
        if self.store is None or not set_id:
            self.flow_file_status.setText(tr('Choose a destination set before importing a flow.'))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, tr('Import Beamer Flow'), '', tr('Beamer Flow (*.beamerflow)'))
        if not path:
            return
        try:
            from pathlib import Path
            with Path(path).open('rb') as source:
                raw = source.read(beam_flow.MAX_FLOW_BYTES + 1)
            preview = beam_flow.preview_flow(raw, store=self.store)
            details = beam_review.review_report(preview.action, {}, content_hash=preview.content_hash)
            metadata = tr('Creator: {creator}\nLicence: {licence}\nCreator and licence details are unverified.').format(
                creator=preview.creator or tr('Not supplied'), licence=preview.licence or tr('Not supplied'))
            duplicates = (tr('Matching local content hash; existing action IDs: {ids}. This does not skip import or approve it.')
                          .format(ids=', '.join(preview.duplicate_action_ids))
                          if preview.duplicate_action_ids else tr('No matching local action or draft was found.'))
        except Exception as exc:
            self.flow_file_status.setText(tr('The flow could not be imported: {reason}').format(reason=exc))
            return

        with widgets.transient(QDialog(self)) as dialog:
            dialog.setWindowTitle(tr('Review imported flow'))
            dialog.setAccessibleName(tr('Review every imported branch and exact value before adding a disabled draft'))
            layout = QVBoxLayout(dialog)
            layout.addWidget(widgets.label(metadata + '\n' + duplicates + '\n' +
                tr('The import will be a new disabled draft with no local bindings.'), 'note', wrap=True))
            body = QPlainTextEdit()
            body.setReadOnly(True)
            body.setAccessibleName(tr('Full imported flow, every branch and exact value'))
            body.setPlainText(details)
            body.setMinimumSize(560, 300)
            layout.addWidget(body)
            shape = QComboBox()
            for value in beam.SHAPES:
                shape.addItem(tr({'arrowLeft': 'Arrow left', 'arrowRight': 'Arrow right',
                                  'arrowUp': 'Arrow up', 'arrowDown': 'Arrow down'}.get(value, value.capitalize())), value)
            layout.addWidget(widgets.FormRow(widgets.label(tr('Gesture for this draft'), 'key'), shape))
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
            buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr('Apply as disabled draft'))
            buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            try:
                beam_flow.apply_import(self.store, set_id, shape.currentData(), preview)
                self.refresh()
                self.flow_file_status.setText(tr('Imported {name} as a new disabled draft. Bind local slots and review it before enabling.')
                                              .format(name=preview.action['name']))
            except Exception as exc:
                self.flow_file_status.setText(tr('The flow was not applied: {reason}').format(reason=exc))

    def _export_flow(self):
        item = self.actions.currentItem()
        set_id = self.sets.currentData()
        if self.store is None or item is None or not set_id:
            self.flow_file_status.setText(tr('Select a saved action in a destination set to export it.'))
            return
        try:
            action_id = item.data(Qt.ItemDataRole.UserRole)
            record = self.store.get_action(set_id, action_id)
            if record is None:
                raise beam_flow.FlowFormatError(tr('The saved action changed; refresh the list first.'))
            action = record['action']
        except Exception as exc:
            self.flow_file_status.setText(tr('The flow could not be exported: {reason}').format(reason=exc))
            return

        with widgets.transient(QDialog(self)) as metadata_dialog:
            metadata_dialog.setWindowTitle(tr('Sharing terms'))
            metadata_dialog.setAccessibleName(tr('Choose creator and licence details for this flow file'))
            metadata_layout = QVBoxLayout(metadata_dialog)
            metadata_layout.addWidget(widgets.label(
                tr('A flow file can be shared outside this computer. Add the terms you want to attach. '
                   'Creator and licence details are unverified. They do not prove this flow is safe.'), 'note', wrap=True))
            creator = QLineEdit()
            creator.setObjectName('flow-creator')
            creator.setMaxLength(64)
            metadata_layout.addWidget(widgets.FormRow(widgets.label(tr('Creator (optional)'), 'key'), creator))
            licence = QLineEdit()
            licence.setObjectName('flow-licence')
            licence.setMaxLength(128)
            metadata_layout.addWidget(widgets.FormRow(widgets.label(tr('Licence or sharing terms (required)'), 'key'), licence))
            metadata_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
            metadata_buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr('Review exact file contents'))
            metadata_buttons.accepted.connect(metadata_dialog.accept); metadata_buttons.rejected.connect(metadata_dialog.reject)
            metadata_layout.addWidget(metadata_buttons)
            if metadata_dialog.exec() != QDialog.DialogCode.Accepted:
                return
            if not licence.text().strip():
                self.flow_file_status.setText(tr('Enter sharing or licence terms before exporting.'))
                return

            creator_text = creator.text().strip() or None
            licence_text = licence.text().strip()
            try:
                sensitive = beam_flow.sensitive_review(action)
                full_preview = beam_flow.export_flow(action, creator=creator_text, licence=licence_text,
                                                     include_sensitive=True)
                digest = beam_flow.preview_flow(full_preview).content_hash
            except Exception as exc:
                self.flow_file_status.setText(tr('The flow could not be exported: {reason}').format(reason=exc))
                return

            with widgets.transient(QDialog(self)) as review_dialog:
                review_dialog.setWindowTitle(tr('Review portable flow contents'))
                review_dialog.setAccessibleName(tr('Review exact portable file bytes before saving'))
                review_layout = QVBoxLayout(review_dialog)
                warning = (tr('Sensitive literals will leave this computer exactly as shown below. Export remains blocked until you choose to include them.')
                           if sensitive else tr('No literal text or URLs are included. This file grants no activation or approval authority.'))
                review_layout.addWidget(widgets.label(warning + '\n' + tr('Content SHA-256: {digest}').format(digest=digest),
                                                      'note-amber' if sensitive else 'note', wrap=True))
                body = QPlainTextEdit()
                body.setReadOnly(True)
                body.setAccessibleName(tr('Exact Beamer Flow file contents'))
                body.setPlainText(full_preview.decode('utf-8'))
                body.setMinimumSize(560, 300)
                review_layout.addWidget(body)
                include = None
                if sensitive:
                    include = QCheckBox(tr('Include the exact sensitive text and URLs shown above'))
                    include.setObjectName('include-sensitive')
                    include.setAccessibleName(tr('Explicitly include reviewed literal text and URLs in the export'))
                    include.setChecked(False)
                    review_layout.addWidget(include)
                review_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
                review_buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr('Save .beamerflow…'))
                review_buttons.accepted.connect(review_dialog.accept); review_buttons.rejected.connect(review_dialog.reject)
                review_layout.addWidget(review_buttons)
                if review_dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                include_sensitive = bool(include and include.isChecked())
                if sensitive and not include_sensitive:
                    self.flow_file_status.setText(tr('No file was exported. Sensitive content requires explicit inclusion.'))
                    return
                try:
                    data = beam_flow.export_flow(action, creator=creator_text, licence=licence_text,
                                                 include_sensitive=include_sensitive)
                    if data is None:
                        self.flow_file_status.setText(tr('No file was exported. The complete sensitive flow remains omitted.'))
                        return
                except Exception as exc:
                    self.flow_file_status.setText(tr('The flow could not be exported: {reason}').format(reason=exc))
                    return
                path, _ = QFileDialog.getSaveFileName(
                    self, tr('Save Beamer Flow'), action['name'] + '.beamerflow', tr('Beamer Flow (*.beamerflow)'))
                if not path:
                    return
                from pathlib import Path
                if Path(path).suffix.lower() != '.beamerflow':
                    path += '.beamerflow'
                output = QSaveFile(path)
                if not output.open(QIODevice.OpenModeFlag.WriteOnly):
                    self.flow_file_status.setText(tr('The flow file could not be opened for writing.'))
                    return
                if output.write(data) != len(data) or not output.commit():
                    self.flow_file_status.setText(tr('The flow file could not be written completely.'))
                    return
                self.flow_file_status.setText(tr('Saved portable flow to {path}. No local binding, grant or approval was included.')
                                              .format(path=path))

    @receiver_local_review
    def _manage_peer_grants(self):
        set_id = self.sets.currentData()
        if self.store is None or not set_id:
            return
        review_revision = self.store.collection_revision
        peers = beam_review.owner_grants(self.store)
        if not peers:
            QMessageBox.information(self, tr('Computer permissions'), tr('No paired computers have Beam grants yet.'))
            return
        with widgets.transient(QDialog(self)) as dialog:
            dialog.setWindowTitle(tr('Computer permissions · {set}').format(set=self.sets.currentText()))
            dialog.setAccessibleName(tr('Review and remove Beam permissions for each computer'))
            layout = QVBoxLayout(dialog)
            peer_box = QComboBox()
            for peer in peers:
                peer_box.addItem(peer['peer_id'], peer['peer_id'])
            layout.addWidget(widgets.FormRow(widgets.label(tr('Paired computer'), 'key'), peer_box))
            read = QCheckBox(tr('Allow this computer to read this set'))
            run = QCheckBox(tr('Allow running selected reviewed actions'))
            edit = QCheckBox(tr('Allow submitting disabled drafts'))
            menu_default = QCheckBox(tr('Use this set as this computer’s gesture menu'))
            for control in (read, run, edit, menu_default):
                layout.addWidget(control)
            hashes = QListWidget()
            hashes.setAccessibleName(tr('Exact reviewed action hashes allowed to run'))
            set_actions = [row for row in self.store.owner_snapshot()['actions'] if row['set_id'] == set_id and row['enabled'] and row['reviewed']]
            for action in set_actions:
                title = tr('{name} · {gesture}').format(name=action['action']['name'], gesture=action['shape'])
                entry = QListWidgetItem(title)
                details = tr('Reviewed version SHA-256: {digest}').format(digest=action['content_hash'])
                entry.setToolTip(details)
                entry.setData(Qt.ItemDataRole.AccessibleDescriptionRole, details)
                entry.setData(Qt.ItemDataRole.UserRole, action['content_hash'])
                entry.setCheckState(Qt.CheckState.Unchecked)
                hashes.addItem(entry)
            layout.addWidget(hashes)
            def load_peer(*_):
                peer_id = peer_box.currentData()
                grants = next((peer['sets'].get(set_id, {}) for peer in peers if peer['peer_id'] == peer_id), {})
                read.setChecked(grants.get('read', False)); run.setChecked(grants.get('run', False)); edit.setChecked(grants.get('edit', False))
                menu_default.setChecked(next(peer['menu_default'] for peer in peers if peer['peer_id'] == peer_id) == set_id)
                approved = set(grants.get('hashes', []))
                for index in range(hashes.count()):
                    entry = hashes.item(index)
                    entry.setCheckState(Qt.CheckState.Checked if entry.data(Qt.ItemDataRole.UserRole) in approved else Qt.CheckState.Unchecked)
            peer_box.currentIndexChanged.connect(load_peer)
            load_peer()
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
            buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr('Save Beam permissions'))
            buttons.button(QDialogButtonBox.StandardButton.Save).setAutoDefault(False)
            buttons.button(QDialogButtonBox.StandardButton.Save).setDefault(False)
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
            buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            if not self.runtime.local_approval(self._authority_serial):
                return
            selected_hashes = [hashes.item(index).data(Qt.ItemDataRole.UserRole) for index in range(hashes.count())
                               if hashes.item(index).checkState() == Qt.CheckState.Checked]
            try:
                self.store.set_peer_grants(peer_box.currentData(), set_id,
                    read=read.isChecked(), run=run.isChecked() and read.isChecked(), edit=edit.isChecked() and read.isChecked(),
                    run_hashes=selected_hashes if run.isChecked() and read.isChecked() else [],
                    menu_default=read.isChecked() and menu_default.isChecked(),
                    expected_collection_revision=review_revision)
                self.refresh()
            except (ValueError, OSError) as error:
                self._show_store_error(error)

    def _save_draft(self):
        try:
            self.editor.set_name(self.name.text())
            action = self.editor.validate()
            if not action["steps"]:
                raise beam.BeamError(tr("Add at least one step before saving."))
            shape = self.shape.currentData()
            set_id = self.editor_set_id
            self.editor.save(self.store, set_id, shape, self.action_id,
                             self.base_revision, self.base_collection_revision, bindings=self.bindings,
                             draft_id=self.draft_id, expected_draft=self.expected_draft)
            self.summary.setPlainText(tr("Disabled draft saved for local review. It cannot run."))
            self._mark_clean()
            self._close_editor(discard=True)
            self.refresh()
        except beam.BeamError as exc:
            self._show_editor_error(exc)
        except Exception as exc:
            self._show_store_error(exc)

    def _delete_selected(self):
        item = self.actions.currentItem()
        set_id = self.sets.currentData()
        if item is None or self.store is None:
            return
        record = next((row for row in self._snapshot["actions"] if row["action_id"] == item.data(Qt.ItemDataRole.UserRole)), None)
        if record is None:
            return
        title = tr("Delete action")
        message = tr("Delete {name} from this computer's {set} set?").format(
            name=record["action"]["name"], set=self.sets.currentText())
        if not self._confirm_destructive(title, message, title, tr("Cancel")):
            return
        try:
            self.store.delete_local(set_id, record["action_id"],
                                    base_revision=record["revision"],
                                    base_collection_revision=self._snapshot["collection_revision"])
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, tr("Beam action"), tr("The action could not be deleted: {reason}").format(reason=exc))

    def _close_editor(self, *, discard=False):
        if self.editor is not None and not discard and not self._confirm_discard():
            return False
        self.editor = None
        self.editor_set_id = None
        self.draft_id = None
        self.expected_draft = None
        self.baseline_action = None
        self.baseline_name = ""
        self.baseline_shape = None
        self.baseline_bindings = {}
        self._run_review = None
        self.run_button.setEnabled(False)
        self.editor_module.setVisible(False)
        return True

    def set_feedback(self, message):
        self.feedback_status.setText(tr(message))
        self._refresh_cancel_capture()

    def capture_armed(self):
        self._refresh_cancel_capture()

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_cancel_capture()

    @theme.qt_override
    def hideEvent(self, event):
        self._capture_timer.stop()
        super().hideEvent(event)

    def _refresh_cancel_capture(self):
        capture = getattr(self._capture_owner, "_beam_capture", None)
        active = bool(capture and capture.active)
        self.cancel_capture.setVisible(active)
        # Poll only while there is an armed capture to watch end, and only on screen.
        if not (active and self.capture_available and self.isVisible()):
            self._capture_timer.stop()
        elif not self._capture_timer.isActive():
            self._capture_timer.start()

    def _show_store_error(self, error):
        """A library or store refusal (conflict, deleted, locked file): not a problem with a step."""
        QMessageBox.warning(self, tr("Beam action"), tr("The action could not be updated: {reason}").format(reason=error))

    def _drop_stale_editor(self):
        """Close an editor whose action, draft or set is gone from the library, so its next save cannot
        fail on a store conflict for something that no longer exists."""
        if self.editor is None or not self.library_available:
            return
        snapshot = self._snapshot
        if self.draft_id is not None:
            gone = all(row["draft_id"] != self.draft_id for row in snapshot["drafts"])
        elif self.action_id is not None and self.base_revision:
            gone = not any(row["action_id"] == self.action_id and row["set_id"] == self.editor_set_id
                           for row in snapshot["actions"])
        else:
            gone = False
        if self.editor_set_id and all(row["set_id"] != self.editor_set_id for row in snapshot["sets"]):
            gone = True
        if gone:
            self._close_editor(discard=True)
            self.summary.setPlainText(tr("The action being edited was deleted, approved or changed, so its editor was closed."))

    def _show_editor_error(self, error):
        QMessageBox.warning(self, tr("Beam action"), tr("This step is invalid: {reason}").format(reason=error))

