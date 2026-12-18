"""Check Beamer's visible copy without importing either GUI. Run python3 tools/ui_lint.py."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from core.i18n import parse_po  # noqa: E402

MARKERS = {"tr": (0,), "N_": (0,), "trn": (0, 1), "trc": (1,)}
TEXT = {"Label", "QLabel", "QListWidgetItem", "setText", "setTitle_", "setToolTip", "setToolTip_",
        "setWindowTitle", "setAccessibleName", "setAccessibilityLabel_", "setInformativeText",
        "setMessageText_", "setInformativeText_", "setPlaceholderText", "setSuffix", "label", "note"}
BUTTONS = {"addButtonWithTitle_", "buttonWithTitle_target_action_", "setOkButtonText", "button_type", "set_title"}
US = re.compile(r"\b(?:colors?|behaviors?|centers?|canceled)\b", re.I)
BINARY = re.compile(r"(?<![a-zA-Z])[KMGT]iB\b")
# Named products, features and page destinations keep their spelling in a sentence.
NAMES = re.compile(r"\b(?:App Beam|Beam|Beamer|Node|This PC|Crossing|Mobile|Accessibility|"
                   r"Easy|Advanced|Then|Otherwise|Windows|Linux|Mac|Computers|App|This Mac|"
                   r"Login Items|Local Network|Handoff|Screen Recording|Readiness|"
                   r"System Settings)\b")


def problems(text, *, button=False, english=True):
    # Ignore HTML attributes (notably CSS color) and substitution field names.
    visible = re.sub(r"<[^>]+>", "", text)
    visible = re.sub(r"\{[^{}]*\}", "{}", visible)
    if BINARY.search(visible):
        yield "binary unit"
    if "  " in visible:
        yield "double space"
    if re.search(r"\S(?:\s*[·•|]|\s+[-–])\s*$", visible):
        yield "trailing separator"
    if english and US.search(visible):
        yield "US spelling"
    if button:
        words = NAMES.sub("name", visible).split()
        if any(re.fullmatch(r"[A-Z][a-z]+[.…!?]?", word) for word in words[1:]):
            yield "title-case button"


def name(node):
    return getattr(node, "id", getattr(node, "attr", ""))


def literals(node):
    """Follow conditional labels and formatting, skipping tests and interpolation code."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.lineno, node.value
    elif isinstance(node, ast.JoinedStr):
        yield node.lineno, "".join(part.value if isinstance(part, ast.Constant) else "{}"
                                   for part in node.values)
    elif isinstance(node, ast.IfExp):
        yield from literals(node.body)
        yield from literals(node.orelse)
    elif isinstance(node, ast.Call):
        if name(node.func) == "format" and isinstance(node.func, ast.Attribute):
            yield from literals(node.func.value)
        for index in MARKERS.get(name(node.func), ()):
            if index < len(node.args):
                yield from literals(node.args[index])


def lint_source(source, filename="<string>"):
    findings = set()

    def check(node, button=False):
        for line, text in literals(node):
            for rule in problems(text, button=button):
                findings.add(f"{filename}:{line}: {rule}: {text!r}")

    # A separator at the end of the left operand still has content after it.
    fragments = set()
    for node in ast.walk(ast.parse(source, filename)):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            fragments.add(node.left)
        elif isinstance(node, (ast.Tuple, ast.List)):
            # The formatter may choose a raw suffix from a unit table.
            for item in node.elts:
                if isinstance(item, ast.Constant) and isinstance(item.value, str) and BINARY.fullmatch(item.value):
                    check(item)
        elif isinstance(node, ast.Call):
            method = name(node.func)
            if method in MARKERS:
                check(node)
                continue
            button = method in BUTTONS or method.lower().endswith("button")
            if method in {"setText", "setTitle_"} and isinstance(node.func, ast.Attribute):
                receiver = node.func.value
                if isinstance(receiver, ast.Call):
                    receiver = receiver.func
                button = name(receiver).lower().endswith(("button", "btn"))
            if button or method in TEXT:
                for arg in node.args[:2 if method in {"_button", "_add_row_button"} else 1]:
                    check(arg, button)
                for kw in node.keywords:
                    if kw.arg in {"text", "title", "label"}:
                        check(kw.value, button)
            if method == "join" and isinstance(node.func, ast.Attribute):
                check(node.func.value)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                field = name(target)
                if field.endswith(("text", "label", "title", "caption")):
                    check(node.value, button="button" in field)
                if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    # Core returns action labels alongside the action to take.
                    fields = dict(zip(map(name, target.elts), node.value.elts))
                    if "label" in fields and "action" in fields:
                        check(fields["label"], button=True)
        elif isinstance(node, ast.JoinedStr) and node not in fragments:
            # Transfer sizes and secondary status lines may be composed before display.
            if any(isinstance(p, ast.Constant) and ("·" in p.value or BINARY.search(p.value)) for p in node.values):
                check(node)
    return sorted(findings)


def lint():
    for folder in ("core", "mac_app", "win_app"):
        for path in sorted((ROOT / folder).glob("*.py")):
            yield from lint_source(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)))
    for path in sorted((ROOT / "locales").glob("*.po")):
        for entry in parse_po(path.read_text(encoding="utf-8")):
            if entry["msgid"]:
                for text in entry["msgstr"]:
                    for rule in problems(text, english=False):
                        yield f"{path.relative_to(ROOT)}: {rule}: {text!r}"


if __name__ == "__main__":
    issues = list(lint())
    for issue in issues:
        print(issue)
    sys.exit(bool(issues))
