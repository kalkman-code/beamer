"""Inventory actual native settings rows without ordering a window or sending input."""

from __future__ import annotations

import argparse
import collections
import importlib.abc
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "mac_app")]


class _BaselineSource(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, reference):
        self.reference = reference

    def find_spec(self, fullname, path, target=None):
        if fullname in {"settings_ledger", "feature_details", "inline_choice"}:
            return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        path = f"mac_app/{module.__name__}.py"
        source = subprocess.run(["git", "show", f"{self.reference}:{path}"], cwd=ROOT,
                                check=True, capture_output=True, text=True).stdout
        module.__file__ = str(ROOT / path)
        exec(compile(source, module.__file__, "exec"), module.__dict__)


if "--baseline-ref" in sys.argv:
    sys.meta_path.insert(0, _BaselineSource(sys.argv[sys.argv.index("--baseline-ref") + 1]))

from mac_app.tests.design_offscreen import AppKit, capture, offscreen_control_window, settle
from core.tests.phone_features import phone_features
import settings_ledger
import widgets
from feature_details import _DisclosureStack
from inline_choice import InlineChoice


def walk(root, include_hidden=False):
    yield root
    for child in root.subviews():
        if include_hidden or not child.isHidden():
            yield from walk(child, include_hidden)


def control_name(view):
    for name in ("accessibilityLabel", "title", "accessibilityIdentifier"):
        getter = getattr(view, name, None)
        value = getter() if getter else None
        if value:
            return str(value)
    return type(view).__name__


def controls(root):
    """Count one logical selector once, rather than each radio cell or switch track."""
    result = []

    def visit(view, root=False):
        if not root and view.isHidden():
            return
        grouped = isinstance(view, (widgets._ControlBox, InlineChoice, _DisclosureStack))
        if isinstance(view, widgets._ResponsiveView):
            grouped = isinstance(view.owner, (widgets.FieldRow, widgets.ChoiceGrid))
        if grouped:
            result.append(view)
            return
        editable = isinstance(view, AppKit.NSTextField) and view.isEditable()
        native = isinstance(view, AppKit.NSControl) and not isinstance(view, AppKit.NSTextField)
        custom = isinstance(view, (widgets.Pressable, widgets._RulerView))
        if editable or native or custom:
            result.append(view)
            return
        for cls in type(view).__mro__:
            if cls is AppKit.NSView:
                break
            if "mouseDown_" in cls.__dict__:
                result.append(view)
                return
        for child in view.subviews():
            visit(child)

    visit(root, True)
    return result


def sections(control, page):
    """Discover component owners from the page tree, not a maintained row-name list."""
    document = control.pages[page].documentView()

    def calibration_card():
        if (not hasattr(control, "_geometry_cell_adapters")
                or getattr(control, "_geometry_calibration_used", False)):
            return None
        for card in walk(document):
            if not widgets.is_card(card):
                continue
            label = next((view for view in walk(card)
                          if isinstance(view, AppKit.NSTextField) and not view.isEditable()
                          and str(view.stringValue()).strip()), None)
            if label is not None:
                control._geometry_calibration_used = True
                title = SimpleNamespace(text=str(label.stringValue()), view=label)
                row = SimpleNamespace(title=title, summary=None)
                return SimpleNamespace(key="geometry-calibration", view=card, row=row)
        return None

    calibration = calibration_card()

    def mounted(section):
        view = getattr(section, "view", None)
        return view is not None and view.isDescendantOf_(document)

    if hasattr(control, "_geometry_cell_adapters"):
        page_sections = getattr(control, "page_sections", {})
        if page == "design":
            owners = getattr(control, "design_sections", ())
        else:
            owners = page_sections.get(page, ())
        capability_sections = [section for section in owners
                               if isinstance(section, settings_ledger.CapabilitySection)
                               and mounted(section)]
        return ([calibration] if calibration is not None else []) + capability_sections

    if page == "design":
        panels = getattr(control, "grouped_design_panels", None)
        if panels:
            return ([calibration] if calibration is not None else []) + [panel for panel in panels.values() if mounted(panel)]
        if getattr(control, "design_sections", None):
            return ([calibration] if calibration is not None else []) + [section for section in control.design_sections if mounted(section)]
    page_sections = getattr(control, "page_sections", None)
    if page_sections and page_sections.get(page):
        return ([calibration] if calibration is not None else []) + [section for section in page_sections[page] if mounted(section)]
    result = []
    for view in walk(control.pages[page], include_hidden=True):
        owner = getattr(view, "owner", None) if isinstance(view, settings_ledger._CapabilitySectionStack) else None
        if isinstance(owner, settings_ledger.CapabilitySection) and owner not in result:
            result.append(owner)
    return ([calibration] if calibration is not None else []) + result


def grouped_rows(control, page, *, fixture, state, root=None, include_unowned=False):
    """Inventory rows from the Grouped page tree, including disclosure contents."""
    from grouped_settings import DisclosureRow, OptionRow, _OptionView

    root = root or control.pages[page]
    found = []
    seen = set()

    def visit(view):
        if not isinstance(view, _OptionView):
            return
        row = getattr(view, "list_row_owner", None)
        if (not isinstance(row, OptionRow) or id(row) in seen
                or view.isHiddenOrHasHiddenAncestor()):
            return
        seen.add(id(row))
        opened = isinstance(row, DisclosureRow) and row.is_open
        if isinstance(row, DisclosureRow):
            row.set_open(True)
            settle(control.window)
        items = controls(row.view)
        found.append(dict(fixture=fixture, state=state, page=page,
                          row=f"{page}/grouped/{row.__class__.__name__}/{len(found) + 1}",
                          title=(row.title.text if getattr(row, "title", None) else ""),
                          row_type=row.__class__.__name__, controls=len(items),
                          names=[control_name(item) for item in items],
                          control_types=[type(item).__name__ for item in items],
                          opens=opened, inline=not isinstance(row, DisclosureRow),
                          header_controls=0, duplicate_row_values={}, state_value="",
                          wide_choice=False))
        if isinstance(row, DisclosureRow):
            for child in walk(row.view, include_hidden=True):
                visit(child)
            row.set_open(opened)

    for view in walk(root, include_hidden=True):
        visit(view)
    if include_unowned:
        covered = collections.Counter(
            (control_type, name)
            for row in found for control_type, name in zip(row["control_types"], row["names"]))
        unowned = []
        for item in controls(root):
            key = (type(item).__name__, control_name(item))
            if covered[key]:
                covered[key] -= 1
            else:
                unowned.append((key[0], key[1]))
        if unowned:
            found.append(dict(fixture=fixture, state=state, page=page,
                              row=f"{page}/page-controls", title="", row_type="PageControls",
                              controls=len(unowned), names=[name for _kind, name in unowned],
                              control_types=[kind for kind, _name in unowned], opens=False,
                              inline=True, header_controls=0, duplicate_row_values={},
                              state_value="", wide_choice=False))
    return found


def subrows(root, *, fixture, state, page, prefix):
    result = []
    names = collections.Counter()
    for view in walk(root, include_hidden=True):
        button = view.feature_button if isinstance(view, _DisclosureStack) else None
        choice = view.choice_popup if isinstance(view, InlineChoice) else None
        if button is not None:
            body = getattr(view, "feature_body", None)
            if body is None:
                body = list(view.arrangedSubviews())[1]
            button.target.fire_(button.view)
            label = control_name(button.view)
            opened = not button.view.isHidden() and not body.isHidden()
            inline = button.view.isHidden()
        elif choice is not None and hasattr(view, "options"):
            body = view.options if choice.isHidden() else view
            label = str(choice.accessibilityLabel() or "Choice")
            opened = False
            inline = not body.isHidden()
        else:
            continue
        names[label] += 1
        items = controls(body)
        result.append(dict(fixture=fixture, state=state, page=page,
                           row=f"{prefix}/subrow/{label}/{names[label]}", title=label,
                           controls=len(items), names=[control_name(item) for item in items],
                           opens=opened, inline=inline, header_controls=0,
                           duplicate_row_values={}, state_value=""))
        if button is not None and opened:
            button.target.fire_(button.view)
    return result


def inventory(control, *, fixture, state, render_dir=None, pages=None):
    found = []
    for page in pages or control.pages:
        control._select_page(page)
        settle(control.window)
        found += grouped_rows(control, page, fixture=fixture, state=state, include_unowned=True)
        for section in sections(control, page):
            section.set_open(True)
            body_controls = controls(section.content)
            inline = getattr(section, "inline_control", None)
            if inline is not None and inline not in body_controls:
                body_controls.append(inline)
            # The grouped Design sections show no state line.
            row_state = section.row.state.text if hasattr(section.row, "state") else ""
            # A grouped section's heading names the card; repeats are judged among the row titles
            # and body labels inside the card, where a repeat would read as two values.
            source = section.panel if hasattr(section, "heading") and hasattr(section, "panel") else section.row.view
            words = [str(view.stringValue()) for view in walk(source)
                     if isinstance(view, AppKit.NSTextField) and str(view.stringValue())]
            # The Design studio card ("preview") hosts multiple independent controls (e.g. Shake
            # animation and Animation frame rate) that may legitimately share a value like "Standard".
            duplicates = ({} if getattr(section, "key", None) == "preview"
                          else {word: count for word, count in collections.Counter(words).items() if count > 1})
            identifier = str(section.row.view.identifier())
            field = getattr(body_controls[0], "owner", None) if len(body_controls) == 1 else None
            selector = getattr(getattr(field, "control", None), "segmented_owner", None)
            # CapabilitySection deliberately keeps multi-choice FieldRows at page width.
            wide_choice = isinstance(field, widgets.FieldRow) and len(getattr(selector, "choices", ())) > 1
            item = dict(fixture=fixture, state=state, page=page, row=identifier,
                        title=section.row.title.text, controls=len(body_controls),
                        header_controls=int(getattr(section.row, "toggle", None) is not None),
                        names=[control_name(view) for view in body_controls],
                        opens=bool(getattr(section, "is_open", False) and not getattr(section, "always_open", False)), inline=inline is not None,
                        duplicate_row_values=duplicates, state_value=row_state, wide_choice=wide_choice)
            found.append(item)
            found += subrows(section.view, fixture=fixture, state=state, page=page, prefix=identifier)
            if render_dir is not None and page == "design" and identifier.endswith(("shuffle", "live-portal", "on-screen")):
                for width in (640, 1100):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    settle(control.window)
                    output = render_dir / f"{fixture}-{state}-{identifier}-{width}.png"
                    output.write_bytes(capture(section.view))
            section.set_open(False)
        if page == "crossing":
            deck = control.crossing_page
            for extras in (False, True):
                deck.main.setHidden_(extras)
                deck.extras.setHidden_(not extras)
                if extras:
                    control.shortcut_customiser.refresh()
                settle(control.window)
                for key, section in deck.sections.items():
                    if section.view.isHiddenOrHasHiddenAncestor():
                        continue
                    group = f"crossing-{'extra' if extras else 'main'}-{key}"
                    section_rows = grouped_rows(
                        control, page, fixture=fixture, state=f"{state}/{group}",
                        root=section.view)
                    for row in section_rows:
                        row["row"] = f"{group}/{row['row']}"
                    found += section_rows
            deck.main.setHidden_(False)
            deck.extras.setHidden_(True)
    assert not control.window.isVisible()
    return found


def run(destination, *, strict=False, baseline_ref=None, renders=True, render_only=False, cleanup=None):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    rows = []
    visited_pages = set()
    AppKit.NSApplication.sharedApplication()
    with phone_features():
        for paired in (False, True):
            control = offscreen_control_window(paired=paired, cleanup=cleanup)
            fixture = "paired" if paired else "unpaired"
            try:
                control.window.setFrame_display_(((100000, 100000), (1100, 900)), False)
                rows += inventory(control, fixture=fixture, state="default",
                                  render_dir=destination if renders else None,
                                  pages=("design",) if render_only else None)
                visited_pages.update(("design",) if render_only else control.pages)
                if render_only:
                    continue
                for moment in control.style_for_select.keys:
                    control.style_for_select.value = moment
                    control._design_moment_changed(moment)
                    rows += inventory(control, fixture=fixture, state=f"design-{moment}", pages=("design",))
                for enabled in (False, True):
                    for value in vars(control).values():
                        if isinstance(value, widgets.Switch):
                            value.value = enabled
                    control._reflect()
                    rows += inventory(control, fixture=fixture, state=f"switches-{enabled}")
                for step in ("choose", "code", "address", "nearby"):
                    control.panel.open = True
                    control.panel.sheet.view.setHidden_(False)
                    control.panel.step = step
                    control.panel._apply_step()
                    rows += inventory(control, fixture=fixture, state=f"pairing-{step}", pages=("computers",))
                control.panel.open = False
                control.panel.sheet.view.setHidden_(True)
                control.panel._toggle_network_help()
                rows += inventory(control, fixture=fixture, state="network-help", pages=("computers",))
                control.earlier_host.setHidden_(False)
                rows += inventory(control, fixture=fixture, state="earlier-profiles", pages=("crossing",))
                control.settings_store.current()["mobile_ever_paired"] = True
                control.mobile_workbench.refresh()
                rows += inventory(control, fixture=fixture, state="mobile-unlocked", pages=("mobile",))
                for status in ("unavailable", "expired", "cancelled"):
                    control.mobile_workbench.pairing.opened = True
                    control.mobile_workbench.pairing.live = False
                    control.mobile_workbench.pairing.status = status
                    control.mobile_workbench.refresh()
                    rows += inventory(control, fixture=fixture, state=f"mobile-pairing-{status}", pages=("mobile",))
                control.panel.groups.runtime = SimpleNamespace(view=lambda: {
                    "enabled": True, "groups": [{"id": "synthetic-group", "name": "Synthetic group", "members": []}],
                    "peers": [{"id": "synthetic-desktop", "name": "Synthetic desktop", "available": True}],
                    "pending": [{"id": "synthetic-request", "kind": "request", "group": "Synthetic group",
                                 "name": "Synthetic desktop", "detail": "Synthetic approval"}]})
                control.panel.groups.refresh(force=True)
                rows += inventory(control, fixture=fixture, state="group-available", pages=("readiness",))
                if paired:
                    peer = control.settings_store.current()["peers"][0]
                    control.panel.directions_open.add(peer["token"])
                    control.panel._build_rows(control.panel.rows())
                    rows += inventory(control, fixture=fixture, state="computer-directions", pages=("computers",))
                    control.panel.removing = peer["token"]
                    control.panel._build_rows(control.panel.rows())
                    rows += inventory(control, fixture=fixture, state="computer-removal", pages=("computers",))
                    control.settings_store.current()["crossing_desk"]["on"]["value"] = True
                    control.viewed_machine = peer["id"]
                    for writable in (False, True):
                        control.controller._profiles_known_caps = {
                            peer["id"]: frozenset(("profiles", "layout")) if writable else frozenset()}
                        control._show_machines()
                        control._show_profiles()
                        rows += inventory(control, fixture=fixture,
                                          state="remote-editable" if writable else "remote-read-only",
                                          pages=("crossing",))
            finally:
                control.window.close()
    summary = dict(observations=len(rows), unique_rows=len({row["row"] for row in rows}),
                   opens_to_one=sum(row["opens"] and row["controls"] == 1 and not row.get("wide_choice") for row in rows),
                   opens_to_wide_choice=sum(row["opens"] and row.get("wide_choice", False) for row in rows),
                   opens_to_many=sum(row["opens"] and row["controls"] >= 2 for row in rows),
                   opens_to_zero=sum(row["opens"] and row["controls"] == 0 for row in rows),
                   inline_one=sum(row["inline"] and row["controls"] == 1 for row in rows),
                   duplicate_values=sum(bool(row["duplicate_row_values"]) for row in rows))
    report = dict(summary=summary, pages_visited=sorted(visited_pages), rows=rows)
    (destination / "inventory.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(summary, sort_keys=True))
    if strict:
        assert not summary["opens_to_one"], "A row still opens to exactly one control"
        assert not summary["duplicate_values"], "A row repeats the same text value"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--baseline-ref")
    parser.add_argument("--no-renders", action="store_true")
    parser.add_argument("--render-only", action="store_true")
    args = parser.parse_args()
    run(args.destination, strict=args.strict, baseline_ref=args.baseline_ref,
        renders=not args.no_renders, render_only=args.render_only)
