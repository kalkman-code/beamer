"""Stateful control painters must route their backgrounds through the shared style."""

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
STATE = {"hovered", "pressed", "underMouse", "isDown", "hasFocus", "isChecked",
         "focus_ring_visible", "control_state", "State_MouseOver", "State_Sunken", "State_Selected"}
PAINT = {"setBrush", "setFill", "fill", "fillRect", "drawRoundedRect", "NSRectFill", "paint_box", "paint_rect"}
DRAW = PAINT - {"setBrush", "setFill"}
SHARED = {"highlight_style": {"paint_box", "paint_rect"}, "theme": {"paint_row_state"}}


def names_in(node):
    return ({child.attr for child in ast.walk(node) if isinstance(child, ast.Attribute)}
            | {child.id for child in ast.walk(node) if isinstance(child, ast.Name)})


def is_shared_paint(call):
    return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.attr in SHARED.get(call.func.value.id, ()))


def is_local_paint(call):
    return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr in PAINT and not is_shared_paint(call))


def state_names_in(painter):
    names = set(STATE)
    assignments = [node for node in ast.walk(painter) if isinstance(node, ast.Assign)]
    while True:
        aliases = {target.id for assignment in assignments if names_in(assignment.value) & names
                   for target in assignment.targets if isinstance(target, ast.Name)}
        if aliases <= names:
            return names
        names.update(aliases)


def unshared_state_painters(source, filename="<source>"):
    tree = ast.parse(source, filename=filename)
    findings = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name not in ("paintEvent", "drawRect_", "paint"):
            continue
        states = state_names_in(node)
        local_state_branch = any(
            isinstance(branch, ast.If) and names_in(branch.test) & states
            and any(is_local_paint(call) for body in (*branch.body, *branch.orelse) for call in ast.walk(body))
            for branch in ast.walk(node))
        stateful_paint_argument = any(
            is_local_paint(call) and call.func.attr in DRAW
            and any(names_in(argument) & states for argument in (*call.args, *call.keywords))
            for call in ast.walk(node) if isinstance(call, ast.Call))
        missing_shared_paint = (names_in(node) & STATE and any(map(is_local_paint, ast.walk(node)))
                                and not any(map(is_shared_paint, ast.walk(node))))
        if local_state_branch or stateful_paint_argument or missing_shared_paint:
            findings.append(f"{node.name}:{node.lineno}")
    return findings


def sweep_sources():
    for relative in ("mac_app/ledger.py", "win_app/crossing_ledger.py",
                     "win_app/effect_library.py", "win_app/feature_ledger.py"):
        path = ROOT / relative
        yield path, path.read_text(encoding="utf-8")


class InteractionStatePaintSweepTests(unittest.TestCase):
    def test_stateful_control_painters_use_the_shared_style(self):
        findings = [(str(path.relative_to(ROOT)), method)
                    for path, source in sweep_sources()
                    for method in unshared_state_painters(source, str(path))]
        self.assertEqual(findings, [])

    def test_a_control_painting_its_own_state_background_fails_the_sweep(self):
        rogue = '''
class NewControl:
    def paintEvent(self, event):
        if self.underMouse():
            self.paint_box("highlight")
            painter.setBrush("highlight")
            painter.drawRoundedRect(self.rect(), 4, 4)
        highlight_style.paint_rect(painter, self.rect(), "focus")
    def paint_box(self, fill):
        pass
'''
        self.assertEqual(unshared_state_painters(rogue), ["paintEvent:3"])

    def test_local_box_with_state_colours_fails_the_sweep(self):
        legacy = '''
class Chip:
    def drawRect_(self, rect):
        fill = None
        if self.hovered:
            fill = "well"
        self.paint_box(rect, fill)
'''
        self.assertEqual(unshared_state_painters(legacy), ["drawRect_:3"])

    def test_local_fill_under_a_hover_alias_fails_even_with_shared_paint(self):
        mixed = '''
class NewControl:
    def paintEvent(self, event):
        hot = self.underMouse()
        show_overlay = hot and self.isEnabled()
        highlight_style.paint_rect(painter, self.rect(), "hover" if hot else None)
        if show_overlay:
            painter.fillRect(self.rect(), "highlight")
'''
        self.assertEqual(unshared_state_painters(mixed), ["paintEvent:3"])

    def test_state_dependent_local_paint_fails_even_with_shared_paint(self):
        cases = {
            "if statement": '''
class NewControl:
    def paintEvent(self, event):
        hot = self.underMouse()
        highlight_style.paint_box(painter, self.rect(), "focus")
        if hot:
            painter.fillRect(self.rect(), "highlight")
        else:
            painter.fillRect(self.rect(), "plain")
''',
            "conditional argument": '''
class NewControl:
    def paintEvent(self, event):
        hot = self.underMouse()
        highlight_style.paint_box(painter, self.rect(), "focus")
        painter.fillRect(self.rect(), "highlight" if hot else "plain")
''',
            "boolean conditional argument": '''
class NewControl:
    def paintEvent(self, event):
        hot = self.underMouse()
        highlight_style.paint_box(painter, self.rect(), "focus")
        painter.fillRect(self.rect(), hot and "highlight" or "plain")
''',
            "draw operation sibling": '''
class NewControl:
    def paintEvent(self, event):
        hot = self.underMouse()
        highlight_style.paint_box(painter, self.rect(), "focus")
        painter.drawRoundedRect(self.rect(), "highlight" if hot else "plain")
''',
            "assigned conditional argument": '''
class NewControl:
    def paintEvent(self, event):
        hot = self.underMouse()
        fill = "highlight" if hot else "plain"
        highlight_style.paint_box(painter, self.rect(), "focus")
        painter.fillRect(self.rect(), fill)
''',
        }
        for label, source in cases.items():
            with self.subTest(form=label):
                self.assertEqual(unshared_state_painters(source), ["paintEvent:3"])


if __name__ == "__main__":
    unittest.main()
