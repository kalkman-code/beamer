"""Every settings row, opened by a real click, on a paired two-computer synthetic fixture.

For each row on each ledger page: its controls are present, visible and still visible after a second;
each control takes a click; closing and reopening the row keeps them; a value set survives the
reopening; and leaving the page and coming back keeps them. Offscreen only.
"""
import os
import sys
import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle
from mac_app.tests.test_click_focus import mouse
from core.tests.phone_features import phone_features

widgets = kvm_bridge_app.widgets
motion = kvm_bridge_app.motion

ROW_COUNT = {}
# Rows whose controls write through settings the fixture's hollow SettingsStore (built without
# __init__) cannot serve: their clicks are counted but not carried out.
CLICK_ONLY = {"desktop-shortcuts"}


def _takes_mouse(view):
    """Whether the view's own class, short of NSView, handles a click: the custom controls."""
    for cls in type(view).__mro__:
        if cls is AppKit.NSView:
            return False
        if "mouseDown_" in cls.__dict__:
            return True
    return False


def _is_control(view):
    if isinstance(view, (widgets.Pressable, widgets._RulerView)) or _takes_mouse(view):
        return True
    if isinstance(view, AppKit.NSTextField):
        return bool(view.isEditable())
    return isinstance(view, AppKit.NSControl) and not isinstance(view, AppKit.NSTextField)


def _shown(view):
    node = view
    while node is not None:
        if node.isHidden():
            return False
        node = node.superview()
    size = view.frame().size
    return size.width >= 1 and size.height >= 1 and view.window() is not None


def _name(view):
    for getter in ("accessibilityLabel", "accessibilityIdentifier", "title"):
        text = getattr(view, getter, lambda: None)()
        if text:
            return str(text)
    return type(view).__name__


def _controls(root):
    """(name, occurrence) -> view for every control under `root`, hidden or not."""
    found, seen = {}, {}
    stack = [root]
    while stack:
        view = stack.pop(0)
        if _is_control(view):
            name = _name(view)
            seen[name] = seen.get(name, 0) + 1
            found[(name, seen[name])] = view
        stack.extend(view.subviews())
    return found


class RowInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        kvm_bridge_app.theme.init_fonts()
        cls.features = phone_features()
        cls.features.__enter__()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window
        store = cls.control.settings_store
        store.legacy_path = store.path.with_name("legacy.json")
        cls.window.setFrame_display_(((100000, 100000), (1100, 900)), False)

    @classmethod
    def tearDownClass(cls):
        cls.window.close()
        cls.features.__exit__(None, None, None)

    def click(self, view):
        window = self.window
        window.keyboard_navigation = True
        view.scrollRectToVisible_(view.bounds())
        ancestor = view.superview()
        while ancestor is not None:
            if isinstance(ancestor, AppKit.NSScrollView):
                document = ancestor.documentView()
                document.scrollRectToVisible_(view.convertRect_toView_(view.bounds(), document))
            ancestor = ancestor.superview()
        settle(window)
        down = mouse(window, view, AppKit.NSEventTypeLeftMouseDown)
        up = mouse(window, view, AppKit.NSEventTypeLeftMouseUp)
        hit = window.contentView().superview().hitTest_(down.locationInWindow())
        button = hit
        while button is not None and not isinstance(button, AppKit.NSButton):
            button = button.superview()
        if button is not None:
            # NSButton.mouseDown_ tracks the mouse until a button-up that never arrives offscreen.
            button.performClick_(None)
            settle(window)
            return hit
        window.sendEvent_(down)
        if hit is not None and hit.acceptsFirstResponder():
            window.makeFirstResponder_(hit)
        if hit is not None:
            hit.mouseDown_(down)
        window.sendEvent_(up)
        if hit is not None:
            hit.mouseUp_(up)
        settle(window)
        return hit

    @staticmethod
    def owner_of(hit, control):
        while hit is not None:
            if hit is control:
                return True
            hit = hit.superview()
        return False

    def wait(self, seconds):
        from Foundation import NSDate, NSRunLoop
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))
        self.window.contentView().layoutSubtreeIfNeeded()

    def grouped(self, ledger):
        # The grouped Features page mounts its rows in the page body and leaves the ledger's own
        # rows detached and unlaid, so the rows the user sees are the mounted groups.
        return ledger.view is self.control.page_bodies.get("features") and ledger is self.control.feature_ledger

    def disclosure(self, ledger, key):
        return self.control.input_disclosures.get(key) if self.grouped(ledger) else None

    def is_open(self, ledger, key, section):
        if self.grouped(ledger):
            row = self.disclosure(ledger, key)
            return True if row is None else row.is_open
        return section.is_open

    def toggles(self, ledger, key, section):
        if self.grouped(ledger):
            return self.disclosure(ledger, key) is not None
        return section.inline_control is None and not section.always_open

    def toggle_view(self, ledger, key, section):
        row = self.disclosure(ledger, key)
        return row.button.view if row is not None else section.row.view

    def visible_controls(self, section, grouped=False):
        if grouped:
            return {key: view for key, view in _controls(section.content).items() if _shown(view)}
        found = {key: view for key, view in _controls(section.body).items() if _shown(view)}
        if section.inline_control is not None:
            found.update({key: view for key, view in _controls(section.inline_control).items() if _shown(view)})
        toggle = section.row.toggle
        if toggle is not None and _shown(toggle.view):
            found[("card switch", 1)] = toggle.view
        return found

    def open_row(self, ledger, key):
        section = ledger.sections[key]
        if self.grouped(ledger):
            row = self.disclosure(ledger, key)
            if row is not None:
                if row.is_open:
                    self.click(row.button.view)
                    self.wait(0.5)
                    self.assertFalse(row.is_open, f"{key}: a click on the open row did not close it")
                self.click(row.button.view)
                self.assertTrue(row.is_open, f"{key}: a click on the row did not open it")
            self.wait(0.5)
            return section
        if section.inline_control is not None:
            self.assertFalse(section.row.view.accessibilityPerformPress())
            self.assertTrue(_shown(section.inline_control))
            return section
        if section.always_open:
            self.assertFalse(section.row.view.accessibilityPerformPress())
            self.assertTrue(section.is_open)
            return section
        if section.is_open:
            self.click(section.row.view)
            self.assertFalse(section.is_open, f"{key}: a click on the open row did not close it")
        self.click(section.row.view)
        self.assertTrue(section.is_open, f"{key}: a click on the row did not open it")
        settle(self.window)
        return section

    def test_every_row_keeps_its_controls(self):
        failures = []
        passes = [(page, ledger, extras) for page, ledger in self.control.capability_ledgers.items()
                  for extras in ((False, True) if ledger.extra_keys else (False,))]
        for page, ledger, extras in passes:
            self.control._select_page(page)
            ledger.show_extras(extras)
            settle(self.window)
            for key in ledger.sections:
                if ledger.sections[key].view.isHidden():
                    continue
                if os.environ.get("ROW_ONLY") and os.environ["ROW_ONLY"] != f"{page}/{key}":
                    continue
                ROW_COUNT[(page, key)] = 0
                if os.environ.get("ROW_TRACE"):
                    import faulthandler
                    faulthandler.dump_traceback_later(60, exit=True)
                    print("row", page, key, "extras" if extras else "", file=sys.stderr, flush=True)
                try:
                    problems = self.exercise(page, ledger, key)
                except Exception as error:
                    import traceback
                    where = traceback.extract_tb(error.__traceback__)[-1]
                    problems = [f"raised {type(error).__name__}: {error} ({where.filename.rsplit('/', 1)[-1]}:{where.lineno})"]
                ROW_COUNT[(page, key)] = len(problems)
                failures.extend(f"{page}/{key}: {problem}" for problem in problems)
        print(f"\nrows covered: {len(ROW_COUNT)}; rows with failures: {sum(1 for n in ROW_COUNT.values() if n)}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_pair_a_machine_opens_in_view_under_the_machines_heading(self):
        control = self.control
        control._select_page("computers")
        settle(self.window)
        panel = control.panel
        if panel.open:
            self.click(panel.pair_button.view)
        self.click(panel.pair_button.view)
        self.assertTrue(panel.open)
        sheet = panel.sheet.view
        stack = panel.machines_module.body
        self.assertIs(sheet.superview(), panel.pairing_host)
        self.assertEqual(list(stack.arrangedSubviews()).index(panel.pairing_host), 1)
        self.assertTrue(_shown(sheet))
        scroll = sheet.enclosingScrollView()
        visible = scroll.contentView().bounds()
        top = sheet.convertRect_toView_(sheet.bounds(), scroll.documentView())
        self.assertGreaterEqual(top.origin.y + top.size.height, visible.origin.y)
        self.assertLessEqual(top.origin.y, visible.origin.y + visible.size.height)
        self.click(panel.pair_button.view)

    def exercise(self, page, ledger, key):
        problems = []
        section = self.open_row(ledger, key)
        grouped = self.grouped(ledger)
        first = self.visible_controls(section, grouped)
        if not first:
            problems.append("no visible control after opening")
        self.wait(1.0)
        late = self.visible_controls(section, grouped)
        lost = sorted(f"{n}#{i}" for (n, i) in first if (n, i) not in late)
        if lost:
            problems.append(f"controls gone after one second: {lost}")
        if not self.is_open(ledger, key, section) and (grouped or section.inline_control is None):
            problems.append("row closed itself within one second")

        for (name, index), view in list(late.items()):
            if not isinstance(view, widgets.Pressable) or not view.enabled or not _shown(view):
                continue
            real = key not in CLICK_ONLY and view.accessibilityRole() in (
                AppKit.NSAccessibilityCheckBoxRole, AppKit.NSAccessibilityRadioButtonRole)
            calls = []
            original = view.callback

            def spy(original=original, calls=calls, real=real):
                calls.append(1)
                if real:
                    original()
            view.callback = spy
            try:
                hit = self.click(view)
            finally:
                view.callback = original
            if not self.owner_of(hit, view):
                problems.append(f"{name}#{index}: a click lands on {type(hit).__name__ if hit else 'nothing'}, not the control")
            elif not calls:
                problems.append(f"{name}#{index}: a click did not reach the control")
            if not self.is_open(ledger, key, section) and (grouped or section.inline_control is None) \
                    and motion.heading(section.content):
                # The click turned off the way this row's module belongs to, so its owner hid the
                # module and the row closed rather than stay open and empty. Turn it back on.
                original()
                settle(self.window)
                section = self.open_row(ledger, key)
                continue
            if not self.is_open(ledger, key, section) and (grouped or section.inline_control is None):
                problems.append(f"{name}#{index}: clicking it closed the row")
                section = self.open_row(ledger, key)
            elif not _shown(view) and (name, index) in first and not self.visible_controls(section, grouped):
                problems.append(f"{name}#{index}: clicking it left the row with no visible control")

        values = {k: v.accessibilityValue() for k, v in self.visible_controls(section, grouped).items()
                  if isinstance(v, widgets.Pressable)}
        for _ in range(2 if self.toggles(ledger, key, section) else 0):
            self.click(self.toggle_view(ledger, key, section))
            self.wait(0.5)
            if self.is_open(ledger, key, section):
                problems.append("a click on the open row did not close it")
            self.click(self.toggle_view(ledger, key, section))
            self.wait(0.5)
            if not self.is_open(ledger, key, section):
                problems.append("a click on the closed row did not reopen it")
                break
        again = self.visible_controls(section, grouped)
        missing = sorted(f"{n}#{i}" for (n, i) in first if (n, i) not in again)
        if missing:
            problems.append(f"controls gone after closing and reopening: {missing}")
        for (name, index), value in values.items():
            view = again.get((name, index))
            if view is not None and view.accessibilityValue() != value:
                problems.append(f"{name}#{index}: value {value!r} became {view.accessibilityValue()!r} after reopening")

        other = next((p for p in self.control.capability_ledgers if p != page), None)
        if other is not None:
            self.control._select_page(other)
            settle(self.window)
            self.control._select_page(page)
            settle(self.window)
            if not self.is_open(ledger, key, section):
                self.open_row(ledger, key)
            back = self.visible_controls(section, grouped)
            gone = sorted(f"{n}#{i}" for (n, i) in first if (n, i) not in back)
            if gone:
                problems.append(f"controls gone after switching page and back: {gone}")
        return problems


if __name__ == "__main__":
    unittest.main()
