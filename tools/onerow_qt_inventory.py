"""Walk real Qt page rows with synthetic settings and no desktop input or services."""

from __future__ import annotations

import argparse
import ast
import collections
import dataclasses
import json
import os
import subprocess
import sys
import types
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT / "win_app/tests"), str(ROOT)]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QSignalBlocker, Qt
from PySide6.QtWidgets import (QApplication, QAbstractButton, QAbstractItemView,
                              QAbstractSpinBox, QComboBox, QLineEdit, QPlainTextEdit,
                              QSlider, QTextEdit, QWidget)
from PySide6.QtWidgets import QPushButton, QStackedWidget

import app_config
if "--baseline-ref" in sys.argv:
    ref = sys.argv[sys.argv.index("--baseline-ref") + 1]
    for name in ("feature_ledger", "feature_details"):
        source = subprocess.check_output(["git", "show", f"{ref}:win_app/{name}.py"], cwd=ROOT,
                                         text=True, encoding="utf-8")
        module = types.ModuleType(name)
        module.__file__ = str(ROOT / "win_app" / f"{name}.py")
        sys.modules[name] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)
import feature_ledger
import theme
import widgets
from phone_features_fixture import phone_features
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


def logical_controls(root):
    result = []
    types = (QAbstractButton, QComboBox, QAbstractSpinBox, QSlider, QLineEdit,
             QAbstractItemView, QPlainTextEdit, QTextEdit, widgets._SegmentedView)

    def visit(widget):
        if widget is not root and not widget.isVisibleTo(root):
            return
        if isinstance(widget, types) or is_details(widget):
            result.append(widget)
            return
        for child in widget.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            visit(child)

    visit(root)
    return result


def is_details(widget):
    if widget.property("ledger_control_group"):
        return True
    layout = widget.layout()
    if layout is None or layout.count() != 2:
        return False
    first, second = layout.itemAt(0).widget(), layout.itemAt(1).widget()
    return (type(first) is QPushButton and first.isCheckable() and
            second is not None and second.layout() is not None)


def details_in(root):
    return [widget for widget in (root, *root.findChildren(QWidget)) if is_details(widget)]


def details_parts(widget):
    from feature_details import _Details
    from grouped_settings import DisclosureRow

    if isinstance(widget, _Details):
        return widget.toggle, widget.content
    if isinstance(widget, DisclosureRow):
        return widget.button, widget.well.rows[0].content_only
    return widget.layout().itemAt(0).widget(), widget.layout().itemAt(1).widget()


def independent_controls(ledger, item, capability):
    roots = [capability.controls]
    header = ledger.register.itemWidget(item, 0)
    if header is not None:
        roots.append(header)
    controls = []
    for root in roots:
        for control in logical_controls(root):
            if control not in controls:
                controls.append(control)
    header_toggle = actual_header_toggle(ledger, item, capability)
    if header_toggle in controls:
        controls.remove(header_toggle)
    return controls


def actual_header_toggle(ledger, item, capability):
    toggle = capability.toggle
    if toggle is None:
        return None
    header = ledger.register.itemWidget(item, 0)
    if header is not None and (header is toggle or header.isAncestorOf(toggle)):
        return toggle
    if (toggle.parentWidget() is ledger.register.viewport()
            and ledger.register.visualItemRect(item).contains(toggle.geometry().center())):
        return toggle
    return None


def assert_inline_control(ledger, item, controls, entry):
    capability = item.data(0, Qt.ItemDataRole.UserRole)
    if len(controls) > 1 or not controls and actual_header_toggle(ledger, item, capability) is None:
        return
    if getattr(ledger, "always_open", False):
        assert not item.flags() & Qt.ItemFlag.ItemIsSelectable, entry
        header = ledger.register.itemWidget(item, 0)
        assert header is not None, entry
        detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
        owner = ledger.register.itemWidget(detail, 0) if detail is not None else header
        assert owner is not None, entry
        assert item.childCount() == (1 if detail is not None else 0), entry
        if detail is not None:
            assert item.child(0) is detail, entry
            assert capability.controls.parentWidget() is owner, entry
            assert item.isExpanded(), entry
        # Removing a flat row's former body can leave Qt's leaf expansion flag set.
        ledger.collapse_all()
        settle(QApplication.instance())
        assert ledger.register.itemWidget(item, 0) is header, entry
        assert item.data(0, Qt.ItemDataRole.UserRole + 3) is detail, entry
        assert item.childCount() == (1 if detail is not None else 0), entry
        if detail is not None:
            assert item.isExpanded(), entry
        for control in controls:
            assert owner is control or owner.isAncestorOf(control), entry
            assert control.isVisibleTo(ledger) == feature_ledger.is_available(capability.controls), entry
        return
    assert not item.isExpanded(), entry
    if not controls:
        return
    header = ledger.register.itemWidget(item, 0)
    assert header is not None, entry
    assert header is controls[0] or header.isAncestorOf(controls[0]), entry


def bound_switch_fields(window):
    bindings = {}
    source = ast.parse((ROOT / "win_app/kvm_bridge_win.py").read_text(encoding="utf-8"))
    for node in ast.walk(source):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "setChecked" and len(node.args) == 1
                and isinstance(node.args[0], ast.Attribute)
                and isinstance(node.args[0].value, ast.Name)
                and node.args[0].value.id in {"config", "current"}):
            continue
        path, target = [], node.func.value
        while isinstance(target, ast.Attribute):
            path.append(target.attr)
            target = target.value
        if not isinstance(target, ast.Name) or target.id != "self":
            continue
        control = window
        for part in reversed(path):
            control = getattr(control, part, None)
        field = node.args[0].attr
        if isinstance(control, widgets.Switch) and isinstance(getattr(window._config, field, None), bool):
            bindings[control] = field
    return bindings


def settle(app):
    for _ in range(5):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        app.processEvents()


def describe(control):
    text = getattr(control, "text", None)
    return {"type": type(control).__name__, "name": control.accessibleName() or
            (text() if callable(text) else "")}


def grouped_rows(root, page, app):
    """Return rendered Grouped rows and their controls, opening disclosures in turn."""
    from grouped_settings import DisclosureRow, OptionRow

    result = []
    seen = set()

    def visit(row):
        if id(row) in seen:
            return
        if row.isHidden() or not row.isVisibleTo(root):
            return
        seen.add(id(row))
        opened = isinstance(row, DisclosureRow) and row.is_open
        if isinstance(row, DisclosureRow):
            row.set_open(True)
            settle(app)
        controls = logical_controls(row)
        title = row.title.text() if hasattr(row.title, "text") else ""
        result.append({"page": page, "row": f"grouped/{type(row).__name__}/{len(result) + 1}",
                       "title": title, "row_type": type(row).__name__,
                       "count": len(controls), "controls": [describe(control) for control in controls],
                       "opens": opened, "inline": not isinstance(row, DisclosureRow)})
        if isinstance(row, DisclosureRow):
            for child in row.findChildren(OptionRow):
                visit(child)
        if isinstance(row, DisclosureRow):
            row.set_open(opened)
            settle(app)

    for row in root.findChildren(OptionRow):
        visit(row)
    return result


def assert_grouped_row(entry):
    # Same rule as onerow_mac_inventory's strict Grouped summary (9a4033f22): a row that opens
    # by default must not open to exactly one control, which would be its own disclosure button.
    assert not (entry["opens"] and entry["count"] == 1), entry


def unowned_controls(root, grouped):
    """Return visible page controls that do not belong to a Grouped option row."""
    covered = collections.Counter(
        (item["type"], item["name"])
        for row in grouped for item in row["controls"])
    result = []
    for control in logical_controls(root):
        item = describe(control)
        key = (item["type"], item["name"])
        if covered[key]:
            covered[key] -= 1
        else:
            result.append(item)
    return result


def close_fixture(window, app):
    window.design_picker.hide()
    if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
        window.beam_endpoint.runtime.close()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    settle(app)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--assert-inline", action="store_true")
    parser.add_argument("--baseline-ref")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--debug-timeout", type=int)
    parser.add_argument("--renders-only", action="store_true")
    parser.add_argument("--walk-choices", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.debug_timeout:
        import faulthandler
        faulthandler.dump_traceback_later(args.debug_timeout, exit=True)
    app = QApplication.instance() or QApplication([])
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE["body"]))
    rows, nested, switches, choices, plain_pages = [], [], [], [], []
    with ExitStack() as checks:
        checks.enter_context(phone_features())
        checks.enter_context(patch.object(theme, "watch_system"))
        if sys.platform == "win32":
            import file_drag_win
            checks.enter_context(patch.object(file_drag_win.NativeFileDrag, "_start_helper", lambda self: None))
            checks.enter_context(patch.object(file_drag_win.NativeFileDrag, "tick", lambda self: None))
        for peer_count in ((1,) if args.renders_only else (0, 1, 2)):
            folder = args.output / f"fixture-{peer_count}"
            folder.mkdir(exist_ok=True)
            path = write_synthetic_settings(folder)
            settings = app_config.load_settings(path)
            settings["peers"] = settings["peers"][:peer_count]
            app_config.write_settings(path, settings)
            window = SyntheticWindow(path)
            fixture = checks.enter_context(ExitStack())
            fixture.callback(close_fixture, window, app)
            window.full_screen_timer.stop()
            window.refresh_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            window.resize(1100, 900)
            window.show()
            settle(app)
            bindings = bound_switch_fields(window)
            config = window._config
            for page, ledger in window._page_ledgers.items():
                if not hasattr(ledger, "register"):
                    continue
                if args.renders_only and page != "design":
                    continue
                window._select_page(page)
                for moment in (("crossing",) if args.renders_only else
                               ("crossing", "switch", "shake") if page == "design" else (None,)):
                    if moment is not None:
                        window._design_moment_changed(moment)
                    ledger.set_visible_keys(None)
                    settle(app)
                    for item, capability in ledger._records:
                        if args.renders_only and capability.key not in {
                                "live-portal", "on-screen-rate", "effect-depth", "frame-rate"}:
                            continue
                        if args.progress:
                            print(f"row peers={peer_count} page={page} moment={moment} key={capability.key}", flush=True)
                        ledger.select(capability.key)
                        settle(app)
                        controls = independent_controls(ledger, item, capability)
                        count = len(controls)
                        entry = {"page": page, "peers": peer_count, "moment": moment,
                                 "key": capability.key, "title": capability.title,
                                 "available": feature_ledger.is_available(capability.controls),
                                 "count": count, "expanded": item.isExpanded(),
                                 "header_switch": actual_header_toggle(ledger, item, capability) is not None,
                                 "controls": [describe(control) for control in controls]}
                        rows.append(entry)
                        if args.assert_inline and count <= 1:
                            assert_inline_control(ledger, item, controls, entry)
                        roots = [capability.controls]
                        header = ledger.register.itemWidget(item, 0)
                        if header is not None:
                            roots.append(header)
                        details = list(dict.fromkeys(detail for root in roots for detail in details_in(root)))
                        for nested_index, detail in enumerate(details):
                            toggle, content = details_parts(detail)
                            toggle.setChecked(True)
                            settle(app)
                            children = logical_controls(content)
                            entry = {"page": page, "peers": peer_count, "moment": moment,
                                     "parent": capability.key, "index": nested_index,
                                     "title": toggle.accessibleName() or toggle.text(), "count": len(children),
                                     "disclosure": not toggle.isHidden(),
                                     "controls": [describe(control) for control in children]}
                            nested.append(entry)
                            if args.assert_inline and len(children) == 1:
                                assert toggle.isHidden(), entry
                            toggle.setChecked(False)
                            settle(app)
                        candidates = list(dict.fromkeys(control for root in roots
                            for control in (root, *root.findChildren(QWidget))
                            if isinstance(control, widgets.Switch)))
                        toggle = capability.toggle
                        if (isinstance(toggle, widgets.Switch) and toggle not in candidates
                                and toggle.parentWidget() is ledger.register.viewport()):
                            candidates.append(toggle)
                        if args.renders_only:
                            candidates = []
                        for control in candidates:
                            original = control.isChecked()
                            for checked in (False, True):
                                if args.progress:
                                    print(f"switch {describe(control)}={checked}", flush=True)
                                field = bindings.get(control)
                                if field is not None:
                                    window._config = dataclasses.replace(config, **{field: checked})
                                    window._reflect_config(window._config)
                                    if moment is not None:
                                        window._design_moment_changed(moment)
                                else:
                                    with QSignalBlocker(control):
                                        control.setChecked(checked)
                                ledger.refresh_states()
                                ledger.select(capability.key)
                                settle(app)
                                children = independent_controls(ledger, item, capability)
                                entry = {"page": page, "peers": peer_count, "moment": moment,
                                         "key": capability.key, "control": describe(control),
                                         "checked": checked, "config_field": field,
                                         "mode": "config-reflection" if field else "blocked-widget-reflection",
                                         "count": len(children), "expanded": item.isExpanded()}
                                switches.append(entry)
                                if args.assert_inline and len(children) <= 1:
                                    assert_inline_control(ledger, item, children, entry)
                            window._config = config
                            if control in bindings:
                                window._reflect_config(config)
                            else:
                                with QSignalBlocker(control):
                                    control.setChecked(original)
                            ledger.refresh_states()
                            settle(app)
                        if args.walk_choices and not args.renders_only:
                            roots = [capability.controls]
                            header = ledger.register.itemWidget(item, 0)
                            if header is not None:
                                roots.append(header)
                            selectors = list(dict.fromkeys(control for root in roots
                                for control in (root, *root.findChildren(QWidget))
                                if isinstance(control, (QComboBox, QStackedWidget))
                                and (control is root or control.isVisibleTo(root))))
                            for control in selectors:
                                original = control.currentIndex()
                                for index in range(control.count()):
                                    if isinstance(control, QComboBox) and not control.model().index(index, 0).flags() & Qt.ItemFlag.ItemIsEnabled:
                                        continue
                                    if args.progress:
                                        print(f"choice {describe(control)} index={index}", flush=True)
                                    with QSignalBlocker(control):
                                        control.setCurrentIndex(index)
                                    ledger.refresh_states()
                                    ledger.select(capability.key)
                                    settle(app)
                                    children = independent_controls(ledger, item, capability)
                                    entry = {"page": page, "peers": peer_count, "moment": moment,
                                             "key": capability.key, "control": describe(control),
                                             "kind": "combo" if isinstance(control, QComboBox) else "stack",
                                             "index": index, "mode": "blocked-widget-reflection",
                                             "limitation": "Selection signals are blocked; service and persistence handlers are not exercised.",
                                             "count": len(children), "expanded": item.isExpanded()}
                                    choices.append(entry)
                                    if args.assert_inline and len(children) <= 1:
                                        assert_inline_control(ledger, item, children, entry)
                                    for detail in list(dict.fromkeys(d for root in roots for d in details_in(root))):
                                        toggle, content = details_parts(detail)
                                        toggle.setChecked(True)
                                        settle(app)
                                        nested_controls = logical_controls(content)
                                        if args.assert_inline and len(nested_controls) == 1:
                                            assert toggle.isHidden(), {**entry, "nested": toggle.text()}
                                        toggle.setChecked(False)
                                        settle(app)
                                with QSignalBlocker(control):
                                    control.setCurrentIndex(original)
                                ledger.refresh_states()
                                settle(app)
                        if peer_count == 1 and page == "design" and moment == "crossing" and capability.key in {
                                "live-portal", "on-screen-rate", "effect-depth", "frame-rate"}:
                            for width in (640, 1100):
                                window.resize(width, 900)
                                settle(app)
                                rect = ledger.register.visualItemRect(item)
                                ledger.register.grab(rect).save(str(args.output / f"{capability.key}-{width}.png"))
                            header = ledger.register.itemWidget(item, 0)
                            if args.assert_inline:
                                assert header is not None
                                labels = [label.text() for label in header.findChildren(__import__("PySide6.QtWidgets", fromlist=["QLabel"]).QLabel)]
                                assert labels.count(capability.state()) <= 1, labels
                ledger.collapse_all()
            for key in window._page_indexes:
                window._select_page(key)
                settle(app)
                page_widget = window.stack.currentWidget()
                grouped = grouped_rows(page_widget, key, app)
                if args.assert_inline:
                    for entry in grouped:
                        assert_grouped_row(entry)
                plain_pages.append({"page": key, "peers": peer_count,
                                    "controls": [describe(control) for control in logical_controls(page_widget)],
                                    "grouped_rows": grouped,
                                    "unowned_controls": unowned_controls(page_widget, grouped)})
            fixture.close()
    report = {"platform": sys.platform, "baseline_ref": args.baseline_ref,
              "page_keys": list(window._page_indexes), "requested_page_absence": [
                  page for page in ("computers", "advanced") if page not in window._page_indexes],
              "rows": rows, "nested": nested, "switch_states": switches,
              "choice_states": choices, "plain_pages": plain_pages,
              "totals": {"rows": len(rows),
              "zero": sum(row["count"] == 0 for row in rows),
              "single": sum(row["count"] == 1 for row in rows),
              "multiple": sum(row["count"] >= 2 for row in rows),
              "single_expanded": sum(row["count"] == 1 and row["expanded"] for row in rows),
              "nested_rows": len(nested), "nested_single": sum(row["count"] == 1 for row in nested),
              "nested_single_disclosure": sum(row["count"] == 1 and row["disclosure"] for row in nested),
              "switch_states": len(switches),
              "switch_single_expanded": sum(row["count"] == 1 and row["expanded"] for row in switches),
              "choice_states": len(choices),
              "choice_single_expanded": sum(row["count"] == 1 and row["expanded"] for row in choices),
              "plain_pages": len(plain_pages)}}
    (args.output / "inventory.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                                 encoding="utf-8")
    print(json.dumps(report["totals"]))


if __name__ == "__main__":
    main()
