"""Card scope and property-row acceptance; native checks never order a window."""

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


def row_scope_controls(section):
    controls = []
    inline = section.inline_control
    if inline is not None and not inline.isHiddenOrHasHiddenAncestor():
        controls.append(inline)
    toggle = section.row.toggle
    if (toggle is not None and not toggle.view.isHiddenOrHasHiddenAncestor()
            and toggle.view not in controls):
        controls.append(toggle.view)
    return controls


def section_separates(view):
    """A field placed in a grouped section row hides its own rule (ebc2e0201, Design playback):
    the section draws the hairline between rows instead, so the row must be followed by that
    separator or be the section's last visible row."""
    from grouped_settings import _OptionView
    row = view.superview()
    while row is not None and not isinstance(row, _OptionView):
        row = row.superview()
    if row is None or row.superview() is None:
        return False
    following = list(row.superview().arrangedSubviews())
    following = [item for item in following[following.index(row) + 1:] if not item.isHidden()]
    return not following or not isinstance(following[0], _OptionView)


class CardSourceTests(unittest.TestCase):
    def test_page_scope_is_retained_without_a_second_paragraph(self):
        tree = ast.parse((ROOT / "mac_app/kvm_bridge_app.py").read_text())
        page = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_page")
        self.assertNotIn("widgets.add(body, scope_label", ast.unparse(page))
        mount = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                     and node.name == "_mount_sections")
        self.assertIn("always_open=True", ast.unparse(mount))
        for name in ("mac_app/settings_ledger.py", "mac_app/kvm_bridge_app.py"):
            self.assertNotIn('tr("Inspect")', (ROOT / name).read_text())


class CardsGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mac_app.tests import design_offscreen as fixture
        cls.fixture = fixture

    def test_every_page_keeps_scope_in_headers_and_controls_on_the_trailing_edge(self):
        fixture = self.fixture
        AppKit, widgets = fixture.AppKit, fixture.kvm_bridge_app.widgets
        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)

        def walk(view):
            yield view
            for child in view.subviews():
                yield from walk(child)

        measured = 0
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for width in (720, 1100):
                control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                for page in control.pages:
                    control._select_page(page)
                    fixture.settle(control.window)
                    document = control.pages[page].documentView()
                    views = [view for view in walk(document) if not view.isHiddenOrHasHiddenAncestor()]
                    with self.subTest(page=page, width=width, appearance=appearance):
                        self.assertFalse(any(isinstance(view, AppKit.NSTextField)
                                             and str(view.stringValue()) == "Inspect" for view in views))
                        scope = control.scope_labels.get(page)
                        self.assertTrue(scope is None or scope.view.superview() is None)
                    for view in views:
                        field = getattr(view, "field_owner", None)
                        if field is None or field.caption is None or field.words.view.isHidden():
                            continue
                        with self.subTest(page=page, caption=field.caption, width=width):
                            minimum = (widgets.SETTINGS_ROW_HEIGHT if hasattr(field, 'value_pill')
                                       and field.summary_editor is None else 24)
                            self.assertGreaterEqual(view.bounds().size.height, minimum)
                            intrinsic = field.control.intrinsicContentSize()
                            self.assertGreaterEqual(field.control.bounds().size.height + .5,
                                                    max(0, intrinsic.height))
                            alignment = field.control.alignmentRectForFrame_(field.control.bounds())
                            right = AppKit.NSMaxX(field.control.convertRect_toView_(alignment, view))
                            self.assertAlmostEqual(right, view.bounds().size.width, delta=1)
                            # The last row of a list leaves the card edge to close it.
                            parent = view.superview()
                            ends_list = (isinstance(parent, AppKit.NSStackView)
                                         and list(parent.arrangedSubviews())[-1] == view)
                            self.assertTrue(ends_list or not field.rule.isHidden()
                                            or section_separates(view))
                            self.assertEqual(field.rule.bounds().size.height, 1)
                            measured += 1
                    sections = list(control.page_sections.get(page, ()))
                    if page == "design":
                        sections.extend(control.design_sections)
                    ledger = control.capability_ledgers.get(page)
                    if ledger is not None:
                        sections.extend(ledger.sections.values())
                    for section in sections:
                        row = section.row
                        panel = getattr(section, "panel", section)
                        chip = getattr(panel, "scope_chip", None)
                        if chip is not None:
                            # A grouped section shows its scope as a chip beside the heading title.
                            if chip.isHiddenOrHasHiddenAncestor():
                                continue
                            with self.subTest(page=page, scope=section.key, width=width, part="chip"):
                                rect = chip.convertRect_toView_(chip.bounds(), panel.heading)
                                title = panel.title.view.convertRect_toView_(panel.title.view.bounds(),
                                                                             panel.heading)
                                self.assertGreaterEqual(rect.origin.x, AppKit.NSMaxX(title) - 1)
                                self.assertLessEqual(AppKit.NSMaxX(rect), panel.heading.bounds().size.width + 1)
                                self.assertAlmostEqual(AppKit.NSMidY(rect), AppKit.NSMidY(title), delta=4)
                                measured += 1
                            continue
                        scope_label = getattr(row, "scope_label", None)
                        # A legacy ledger section replaced by a grouped panel stays detached and unlaid.
                        if (scope_label is None or scope_label.isHiddenOrHasHiddenAncestor()
                                or scope_label.window() is None):
                            continue
                        with self.subTest(page=page, scope=section.key, width=width):
                            # NSTextField frames include two points beyond each text alignment edge.
                            alignment = row.scope_label.alignmentRectForFrame_(row.scope_label.bounds())
                            rect = row.scope_label.convertRect_toView_(alignment, row.view)
                            controls = row_scope_controls(section)
                            if controls:
                                for scoped in controls:
                                    control_rect = scoped.convertRect_toView_(scoped.bounds(), row.view)
                                    self.assertLessEqual(AppKit.NSMaxX(rect), control_rect.origin.x + .5)
                                    self.assertAlmostEqual(AppKit.NSMidY(rect), AppKit.NSMidY(control_rect), delta=2)
                            else:
                                # Trailing in the row's own reading line, whatever inset the
                                # card gives it (16 pt for ledger rows since 0698e8137).
                                reading = row.reading.convertRect_toView_(row.reading.bounds(), row.view)
                                self.assertAlmostEqual(AppKit.NSMaxX(rect), AppKit.NSMaxX(reading), delta=1)
        self.assertGreaterEqual(measured, 12)

    def test_value_sized_control_stays_right_when_a_property_row_stacks(self):
        AppKit, widgets = self.fixture.AppKit, self.fixture.kvm_bridge_app.widgets
        changes = []
        choice = widgets.MenuChoice([("first", "First"), ("second", "Second")],
                                    width=120, on_change=changes.append)
        row = widgets.FieldRow("A setting with a longer caption", choice.view)
        host = widgets.box()
        host.addSubview_(row.view)
        widgets.pin(row.view, host, (0, 0, 0, 0))
        for width in (640, 300, 640):
            with self.subTest(width=width):
                host.setFrame_(((0, 0), (width, 100)))
                row.arrange(width)
                host.layoutSubtreeIfNeeded()
                self.assertEqual(row.stacked, width < widgets.FIELD_ROW_STACK_BELOW)
                self.assertAlmostEqual(AppKit.NSMaxX(choice.view.frame()), width, delta=1)
                self.assertAlmostEqual(choice.view.frame().size.width, 120, delta=1)
                self.assertGreaterEqual(row.view.frame().size.height, 44)
                self.assertFalse(AppKit.NSIntersectsRect(row.words.view.frame(), choice.view.frame()))
                self.assertFalse(row.rule.isHidden())
                self.assertEqual(row.rule.bounds().size.height, 1)
        choice.popup.selectItemAtIndex_(1)
        self.assertTrue(AppKit.NSApplication.sharedApplication().sendAction_to_from_(
            choice.popup.action(), choice.popup.target(), choice.popup))
        self.assertEqual(choice.value, "second")
        self.assertEqual(changes, ["second"])

    def test_open_card_does_not_repeat_its_scope_in_the_body(self):
        widgets = self.fixture.kvm_bridge_app.widgets
        ledger = self.fixture.kvm_bridge_app.settings_ledger
        content = widgets.stack()
        heading = widgets.label("This computer.")
        control = widgets.MenuChoice([("first", "First")])
        widgets.add(content, heading)
        widgets.add(content, control.view)
        section = ledger.CapabilitySection("A setting", "Choose a value.", "synthetic",
                                           content, lambda: "Ready", scope="This computer",
                                           always_open=True)
        self.assertTrue(heading.isHidden())
        self.assertFalse(control.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(section.row.scope_label.isHidden())


if __name__ == "__main__":
    unittest.main()
