"""Source reachability checks without importing either GUI framework."""

import ast
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from core import beam, beam_editor, beam_source
from core.beam_gestures import CaptureContext, CaptureResult, GateEvent


ROOT = Path(__file__).resolve().parents[2]


class EditorRoutesTests(unittest.TestCase):
    def test_legacy_beam_destination_opens_features(self):
        tree = ast.parse((ROOT / 'win_app/pages_win.py').read_text(encoding="utf-8"))
        destinations = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                            and any(isinstance(target, ast.Name) and target.id == '_DESTINATION_PAGES'
                                    for target in node.targets))
        mapping = {key.value: value.value for key, value in zip(destinations.keys, destinations.values)}
        self.assertEqual(mapping["beam"], "features")

    def label_namespace(self, relative):
        path = ROOT / relative
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom)
                   and node.module in ("core", "core.beam_editor")]
        namespace = {"tr": lambda text: "translated:" + text}
        exec(compile(ast.Module(body=imports, type_ignores=[]), str(path), "exec"), namespace)
        return tree, namespace

    def test_windows_gesture_picker_uses_translated_shape_labels_and_stable_ids(self):
        tree, namespace = self.label_namespace("win_app/beam_page.py")
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "BeamSettingsPage")
        constructor = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
        loop = next(node for node in ast.walk(constructor) if isinstance(node, ast.For)
                    and ast.unparse(node.iter) == "beam.SHAPES")
        choices = []
        namespace["self"] = SimpleNamespace(shape=SimpleNamespace(addItem=lambda label, value: choices.append((label, value))))
        exec(compile(ast.Module(body=[loop], type_ignores=[]), "<Windows Beam shape picker>", "exec"), namespace)
        self.assertEqual(choices, [("translated:" + beam_editor.SHAPE_NAMES[shape], shape) for shape in beam.SHAPES])

    def test_mac_gesture_picker_uses_the_same_labels_and_stable_ids(self):
        tree, namespace = self.label_namespace("mac_app/beam_ui.py")
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Editor")
        # 784a259fd moved control creation into the builder shared by prepare and __init__.
        builder = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "_build")
        assignment = next(node for node in builder.body if isinstance(node, ast.Assign)
                          and any(ast.unparse(target) == "self.shape" for target in node.targets))
        choices = eval(compile(ast.Expression(body=assignment.value.args[1]), "<Mac Beam shape picker>", "eval"), namespace)
        self.assertEqual(choices, [(shape, "translated:" + beam_editor.SHAPE_NAMES[shape]) for shape in beam.SHAPES])

    def test_windows_action_list_uses_translated_labels_without_changing_action_ids(self):
        tree, namespace = self.label_namespace("win_app/beam_page.py")
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "BeamSettingsPage")
        refresh = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "_refresh_actions")
        items = []

        def item(label):
            return SimpleNamespace(label=label, setData=mock.Mock(), setToolTip=mock.Mock())

        namespace.update(QListWidgetItem=item, Qt=SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole="action-id")))
        exec(compile(ast.Module(body=[refresh], type_ignores=[]), "<Windows Beam action list>", "exec"), namespace)
        records = [dict(set_id="set", shape=shape, action_id="action-" + shape,
                        action={"name": "Action " + shape}, enabled=True, reviewed=True, sources=["source"])
                   for shape in beam.SHAPES]
        target = SimpleNamespace(
            sets=SimpleNamespace(currentData=lambda: "set"), store=object(), _snapshot={"actions": records},
            actions=SimpleNamespace(clear=items.clear, addItem=items.append,
                                    count=lambda: len(items), setVisible=mock.Mock(),
                                    currentItem=lambda: items[0] if items else None),
            new_action=mock.Mock(), edit_action=mock.Mock(), delete_action=mock.Mock())
        namespace["_refresh_actions"](target)
        self.assertEqual(len(items), len(records))
        target.actions.setVisible.assert_called_once_with(True)
        for listed, record in zip(items, records):
            self.assertTrue(listed.label.startswith("translated:" + beam_editor.SHAPE_NAMES[record["shape"]] + "  ·  "))
            listed.setData.assert_called_once_with("action-id", record["action_id"])

    def test_beam_is_behind_the_features_extras_row_on_both_desktops(self):
        for pages, app, constructor in [
                ('mac_app/pages.py', 'mac_app/kvm_bridge_app.py', 'beam_ui.Editor.prepare'),
                ('win_app/pages_win.py', 'win_app/kvm_bridge_win.py', 'beam_page.BeamSettingsPage')]:
            with self.subTest(platform=pages):
                page_tree = ast.parse((ROOT / pages).read_text(encoding="utf-8"))
                sidebar = next(node for node in ast.walk(page_tree) if isinstance(node, ast.Assign)
                               and any(isinstance(target, ast.Name) and target.id == 'PAGES' for target in node.targets))
                keys = [item.elts[0].value for item in sidebar.value.elts]
                self.assertIn('features', keys)
                self.assertNotIn('beam', keys)
                self.assertNotIn('actions', keys)
                self.assertNotIn('action-library', keys)
                app_tree = ast.parse((ROOT / app).read_text(encoding="utf-8"))
                methods = {node.name: node for node in ast.walk(app_tree) if isinstance(node, ast.FunctionDef)}
                feature_builder = methods['_features_page']
                expected = 'self._beam_page' if pages.startswith('mac_app') else 'self._beam_capability'
                self.assertTrue(any(isinstance(node, ast.Call) and ast.unparse(node.func) == expected
                                    for node in ast.walk(feature_builder)))
                if expected == 'self._beam_capability':
                    self.assertTrue(any(isinstance(node, ast.Call) and ast.unparse(node.func) == 'self._beam_page'
                                        for node in ast.walk(methods['_beam_capability'])))
                self.assertTrue(any(isinstance(node, ast.Call) and ast.unparse(node.func) == constructor
                                    for node in ast.walk(methods['_beam_page'])))

    @staticmethod
    def source_method(source, name):
        tree = ast.parse((ROOT / source).read_text(encoding="utf-8"))
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
        module = ast.Module(body=[method], type_ignores=[])
        scope = {'tr': lambda value: value, 'beam_source': beam_source, 'LOGGER': logging.getLogger(__name__)}
        exec(compile(module, source, 'exec'), scope)
        return scope[name]

    def test_qt_refresh_keeps_empty_scope_until_an_explicit_set_choice(self):
        class Choices:
            def __init__(self): self.items = []; self.index = -1
            def currentData(self): return self.items[self.index] if self.index >= 0 else None
            def clear(self): self.items = []; self.index = -1
            def addItem(self, label, value):
                self.items.append(value)
                if self.index < 0: self.index = 0
            def findData(self, value): return self.items.index(value) if value in self.items else -1
            def setCurrentIndex(self, index): self.index = index
        quiet = SimpleNamespace(setText=lambda _: None, setVisible=lambda _: None)
        runtime = SimpleNamespace(local_set_id='', stop_all=lambda: None)
        snapshot = {'sets': [{'set_id': 'first', 'name': 'First', 'private': False},
                             {'set_id': 'second', 'name': 'Second', 'private': False}], 'actions': [], 'drafts': []}
        page = SimpleNamespace(sets=Choices(), store=SimpleNamespace(owner_snapshot=lambda: snapshot),
            store_note=quiet, empty_note=quiet, runtime=runtime,
            _refresh_actions=lambda: None, _refresh_drafts=lambda: None, _drop_stale_editor=lambda: None)
        self.source_method('win_app/beam_page.py', 'refresh')(page)
        self.assertEqual(page.sets.currentData(), '')
        self.assertEqual(runtime.local_set_id, '')

    def test_mac_feedback_does_not_claim_execution_unavailable_with_a_runtime(self):
        messages = []
        page = SimpleNamespace(runtime=object(), store=None, message=messages.append,
                               on_feedback=None, sound=SimpleNamespace(value=False),
                               window=SimpleNamespace(page='design'))
        self.source_method('mac_app/beam_ui.py', 'capture_feedback')(
            page, CaptureResult(GateEvent.RECOGNISED, 'circle'))
        self.assertNotIn('unavailable', messages[0])
        self.assertNotIn('success', messages[0])

    def test_mac_capture_feedback_explains_empty_local_set_scope(self):
        messages = []
        page = SimpleNamespace(runtime=SimpleNamespace(local_set_id=''),
            store=SimpleNamespace(owner_id='owner', owner_snapshot=lambda: {'actions': []}),
            message=messages.append, on_feedback=None, sound=SimpleNamespace(value=False),
            window=SimpleNamespace(page='design'))
        context = CaptureContext('owner', 'owner', 0, 1, (20, 30))
        self.source_method('mac_app/beam_ui.py', 'capture_feedback')(
            page, CaptureResult(GateEvent.RECOGNISED, 'circle', context))
        self.assertIn('Choose a set', messages[0])

    def test_qt_capture_feedback_explains_empty_local_set_scope(self):
        messages = []
        runtime = SimpleNamespace(local_set_id='', dispatch_capture=lambda *args, **kwargs: 'not_found')
        page = SimpleNamespace(beam_endpoint=SimpleNamespace(runtime=runtime, store=SimpleNamespace(owner_id='owner')),
            _config=SimpleNamespace(beam_show_feedback=True, machine_id='owner'),
            bridge=SimpleNamespace(beam_feedback=SimpleNamespace(emit=messages.append)),
            _beam_context=lambda: None, _send_beam_capture=lambda _: None)
        for name in ('_dispatch_beam_result', '_beam_execution_status'):
            method = self.source_method('win_app/kvm_bridge_win.py', name)
            setattr(page, name, lambda *args, _method=method: _method(page, *args))
        context = CaptureContext('owner', 'owner', 0, 1, (20, 30))
        self.source_method('win_app/kvm_bridge_win.py', '_beam_result')(
            page, CaptureResult(GateEvent.RECOGNISED, 'circle', context))
        self.assertIn('Choose a set', messages[0])
        self.assertNotIn('unavailable', messages[0])

    def test_selection_executes_scope_change_and_cancels_pending_capture_on_both_pages(self):
        for source, name in [('mac_app/beam_ui.py', 'select_set'), ('win_app/beam_page.py', '_set_changed')]:
            with self.subTest(source=source):
                stops = []
                destinations = []
                runtime = SimpleNamespace(local_set_id='old', stop_all=lambda: stops.append(True))
                page = SimpleNamespace(runtime=runtime, store=SimpleNamespace(owner_snapshot=lambda: {'actions': [], 'drafts': []}),
                    confirm_discard=lambda: True, _building=False, editor=None,
                    set_picker=SimpleNamespace(choices=[("new", "New set")]),
                    draft_destination=SimpleNamespace(set=lambda text: destinations.append(text)),
                    sets=SimpleNamespace(currentData=lambda: 'new'), library=SimpleNamespace(set_choices=lambda _: None),
                    load_action=lambda _: None, _refresh_actions=lambda: None)
                method = self.source_method(source, name)
                method(page, 'new') if name == 'select_set' else method(page)
                self.assertEqual(runtime.local_set_id, 'new')
                self.assertEqual(stops, [True])
                if name == "select_set":
                    self.assertEqual(destinations, ["New set"])

    def test_qt_app_passes_destination_runtime_to_the_real_page(self):
        tree = ast.parse((ROOT / 'win_app/kvm_bridge_win.py').read_text(encoding="utf-8"))
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == '_beam_page')
        call = next(node for node in ast.walk(method) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute) and node.func.attr == 'BeamSettingsPage')
        self.assertIn('runtime', {keyword.arg for keyword in call.keywords})

    def test_both_set_selection_paths_update_runtime_scope(self):
        for source, name in [('mac_app/beam_ui.py', 'select_set'), ('win_app/beam_page.py', '_set_changed')]:
            tree = ast.parse((ROOT / source).read_text(encoding="utf-8"))
            method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
            self.assertTrue(any(isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Attribute) and target.attr == 'local_set_id' for target in node.targets)
                for node in ast.walk(method)), source)

    def test_all_changed_native_sources_parse_without_loading_native_frameworks(self):
        for relative in ('mac_app/beam_ui.py', 'mac_app/bridge.py', 'mac_app/settings_store.py',
                         'win_app/beam_page.py', 'win_app/beam_conditions.py', 'win_app/kvm_bridge_win.py'):
            with self.subTest(file=relative):
                ast.parse((ROOT / relative).read_text(encoding="utf-8"), filename=relative)
