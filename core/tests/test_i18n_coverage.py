"""Every user-visible string goes through core.i18n, and the catalogues are complete.

Read from the source, not imported, so it runs on every platform without AppKit or Qt. Any prose
literal handed to any call must be marked, tr("...") or N_("..."), so that the extractor finds it,
unless the call is one that never reaches a screen: a raise, a logger, an exception class, or a
name in NOT_SHOWN. A helper that calls tr() on its argument is not enough on its own, since the
extractor only sees literals inside tr()/N_(); its callers pass N_("...") or tr("..."). A tr()
evaluated at import time, before the language is installed, fails too.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import unittest
from collections import Counter
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
REVIEWED_FALLBACKS = frozenset(
    json.loads((ROOT / "core/tests/locale_reviewed_fallbacks.json").read_text(encoding="utf-8"))
)

from core import i18n

SOURCES = ("core", "mac_app", "win_app")
MARKERS = {"tr", "trn", "trc", "N_"}
WORD = re.compile(r"[A-Za-z]{2,}")
# One lowercase word with no space is an identifier (a palette ink, a style role, a selector
# "relaunch:", a unit "ms", a D-Bus method), never a sentence a person reads.
IDENTIFIER = re.compile(r"^[a-z_][A-Za-z0-9_.:/-]*$")
LOGGERS = re.compile(r"^(_?log|_?logger|LOG|LOGGER|logging|_LOG)$")
# Exceptions carry diagnostics for the log; where one is shown, its caller shows a translated
# sentence instead.
EXCEPTION = re.compile(r"(Error|Exception|Refused|Abandoned|Warning)$")
# Text that stays English in every language, wherever it appears.
ALLOWED = {
    "Beamer",  # the product's name
    "Built-in Glow",  # canonical saved-design name, kept as stable metadata
}
# Calls whose string arguments are never shown: system and library names, paths, registry keys,
# HTTP/WMI selectors, log diagnostics, style values and in-memory list/struct-building operations.
NOT_SHOWN = {
    "getattr", "hasattr", "setattr", "startswith", "endswith", "join", "split", "replace", "format", "encode",
    "Thread", "ArgumentParser", "add_argument", "setStyleSheet", "setObjectName", "setProperty",
    "OpenKey", "OpenService", "QueryValueEx", "SetValueEx", "DeleteValue", "ExecQuery", "Dispatch", "fromData", "save",
    "filterWithName_", "AXUIElementCopyAttributeValue", "ax_copy_attribute_value", "AXUIElementSetAttributeValue", "NSClassFromString",
    "has_extension", "get_extension_major", "request", "call", "get_dbus_method", "_signal", "dlopen", "LoadLibrary", "CDLL",
    "run", "Popen", "check_output", "check_call", "compile", "match", "search", "sub", "fullmatch",
    "get", "pop", "setdefault", "environ", "Path", "open", "write", "print", "CDLL",
    "_warn_once", "_fail", "drop", "_connection_failed", "set_redirecting", "carry",
    # Its arguments are templates matched against shown text, already in the catalogue from where
    # that text is made.
    "matches_translation",
    "pack", "warning", "append", "__init__", "find_library", "setValue_forHTTPHeaderField_",
    "loadBundle", "lookUpClass", "protocolNamed", "normalize", "lookup", "len",
    "dispatch", "ExecMethod_", "Methods_", "persistentDomainForName_",
    "beginActivityWithOptions_reason_", "asset_path", "CreateMutexW", "OpenMutexW", "QKeySequence",
    "_turn_off_clashes", "exception", "_force_local", "stringForKey_", "open_dbus_connection", "update",
    "signature", "_signature", "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    "create_unicode_buffer", "GetActiveObject", "intern_atom",
    "setData", "loadFromData", "objectForInfoDictionaryKey_", "read", "_fourcc",
    "convert", "mkdtemp", "rename", "_require", "_set_status", "RegisterClipboardFormat",
    # These are exclusively Windows security descriptor arguments and sibling-file path components.
    "ConvertStringSecurityDescriptorToSecurityDescriptor", "with_name",
    # These labels are emitted only as native Windows file-drag trace method names.
    "_trace",
    # Qt date/time display syntax is a format expression, not translated prose.
    "setDisplayFormat",
    # Native receipt operation names are diagnostic identifiers, never UI text.
    "_receipt",
    "require_version",
    "require_version", "_log_helper_failure", "_log_blocked",
    "report_input_problem",  # Operation names are log diagnostics; the blocker supplies translated UI text.
    # XML paths and scheduled-task run levels are Windows data, not translated prose.
    "find", "findall", "findtext", "SubElement", "task_xml",
    "get_header", "glob", "rglob",  # HTTP header names and filesystem selectors are protocol data.
    "_FlagAsMethod",  # COM method identifiers must retain their registered spelling.
    "sysconf",  # POSIX configuration names are platform identifiers, never UI text.
    "AvSetMmThreadCharacteristicsW",  # MMCSS task names must match the Windows registry.
}


def source_files():
    for folder in SOURCES:
        yield from sorted((ROOT / folder).glob("*.py"))


def _name(func) -> str:
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _owner(func) -> str:
    receiver = func.value if isinstance(func, ast.Attribute) else None
    if (isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Attribute)
            and isinstance(receiver.func.value, ast.Name)
            and receiver.func.value.id == "logging" and receiver.func.attr == "getLogger"):
        return "logging"
    return receiver.attr if isinstance(receiver, ast.Attribute) else receiver.id if isinstance(receiver, ast.Name) else ""


def _prose_text(text: str) -> bool:
    text = text.strip()
    return (bool(WORD.search(text)) and not IDENTIFIER.match(text) and text not in ALLOWED
            and (" " in text or text[:1].isupper()))


def _prose(node) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _prose_text(node.value)
    if isinstance(node, ast.JoinedStr):
        return _prose_text("".join(part.value for part in node.values if isinstance(part, ast.Constant)))
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return _prose(node.left) or _prose(node.right)
    if isinstance(node, ast.IfExp):
        return _prose(node.body) or _prose(node.orelse)
    return False


def _not_shown(node: ast.Call, parent, parents, exception_classes) -> bool:
    name = _name(node.func)
    if name in {"insert", "remove"} and _owner(node.func) == "environment":
        return bool(node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                    and re.fullmatch(r"[A-Z][A-Z0-9_]*", node.args[0].value))
    if name == "__init__" and name in NOT_SHOWN:
        ancestor = parent
        while ancestor is not None and not isinstance(ancestor, ast.ClassDef):
            ancestor = parents.get(ancestor)
        return ancestor is not None and ancestor.name in exception_classes
    return (name in MARKERS or name in NOT_SHOWN or isinstance(parent, ast.Raise)
            or bool(EXCEPTION.search(name)) or bool(LOGGERS.match(_owner(node.func))))


def hard_coded(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    bases = {node.name: {_name(base) for base in node.bases} for node in ast.walk(tree)
             if isinstance(node, ast.ClassDef)}
    exception_classes = {name for name, parent_names in bases.items()
                         if parent_names & {"Exception", "BaseException", "OSError"}}
    while True:
        children = {name for name, parent_names in bases.items() if parent_names & exception_classes}
        if children <= exception_classes:
            break
        exception_classes |= children
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _not_shown(node, parents.get(node), parents, exception_classes):
            continue
        for arg in list(node.args) + [keyword.value for keyword in node.keywords]:
            if (_name(node.func) == "ThreadPoolExecutor"
                    and any(keyword.arg == "thread_name_prefix" and arg is keyword.value for keyword in node.keywords)):
                continue
            if (_name(node.func) == "__init__"
                    and any(keyword.arg == "name" and arg is keyword.value for keyword in node.keywords)):
                ancestor = parents.get(node)
                while ancestor is not None and not isinstance(ancestor, ast.ClassDef):
                    ancestor = parents.get(ancestor)
                if ancestor is not None and "Thread" in bases.get(ancestor.name, set()):
                    continue
            # Accessibility keys and actions must retain their system spelling.
            if (path == ROOT / "mac_app/shell_windows_mac.py"
                    and _name(node.func) in {"_attribute", "AXUIElementPerformAction"}
                    and len(node.args) > 1 and arg is node.args[1]
                    and isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                    and re.fullmatch(r"AX[A-Za-z]+", arg.value)):
                continue
            # Only a database receiver's SQL argument is diagnostic; execute() can also show UI.
            if (_name(node.func) == "execute" and _owner(node.func) in {"db", "_database"}
                    and node.args and arg is node.args[0]):
                prefix = arg
                while isinstance(prefix, ast.BinOp) and isinstance(prefix.op, ast.Add):
                    prefix = prefix.left
                if (isinstance(prefix, ast.Constant) and isinstance(prefix.value, str)
                        and re.match(r"^(?:SELECT|INSERT|UPDATE|DELETE|CREATE|PRAGMA|BEGIN|COMMIT|ROLLBACK)\b",
                                     prefix.value)):
                    continue
            # Audit offsets use the standard UTC designator, followed by numeric offset parts.
            if (_name(node.func) == "dict"
                    and any(keyword.arg == "timezone" and arg is keyword.value for keyword in node.keywords)
                    and ast.unparse(arg) == "'UTC' + offset[:3] + ':' + offset[3:]"):
                continue
            # D-Bus signal, method and property names on the lock watch.
            if (path == ROOT / "win_app/lock_watch_linux.py" and _name(node.func) in {"rule", "ask", "_note"}
                    and isinstance(arg, ast.Constant) and re.fullmatch(r"[A-Z][A-Za-z]+", str(arg.value))):
                continue
            # The reason for leaving a session goes to the log only.
            if path == ROOT / "win_app/lock_watch_linux.py" and _name(node.func) == "_leave":
                continue
            # Win32's class name is a system identifier; the following title remains visible text.
            if _name(node.func) == "CreateWindowExW" and len(node.args) > 1 and arg is node.args[1]:
                continue
            # The operation keyword is a diagnostic label, not displayed prose.
            if (_name(node.func) == "report_input_problem"
                    and any(keyword.arg == "operation" and arg is keyword.value for keyword in node.keywords)):
                continue
            if _prose(arg):
                found.append(f"{path.relative_to(ROOT).as_posix()}:{arg.lineno}: {_name(node.func)}({ast.unparse(arg)[:70]})")
    return found


def unreadable_tr(path: Path) -> list[str]:
    """tr() over text built at runtime, f"..." or "..." + x, which the extractor cannot read, so
    it never reaches the catalogue: the template goes in tr() and the values in .format()."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name(node.func) in MARKERS and node.args:
            text = node.args[1] if _name(node.func) == "trc" and len(node.args) > 1 else node.args[0]
            if isinstance(text, (ast.JoinedStr, ast.BinOp)):
                found.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}: {ast.unparse(node)[:80]}")
    return found


def unmarked_choice_names(path: Path) -> list[str]:
    """("key", "Shown name") pairs, the shape of every choice table, whose name is not marked:
    the table is shown as it stands, so its names must reach the catalogue through N_() or tr()."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Tuple) and len(node.elts) == 2:
            key, name = node.elts
            if (isinstance(key, ast.Constant) and isinstance(key.value, str) and (key.value == "" or IDENTIFIER.match(key.value))
                    and isinstance(name, ast.Constant) and isinstance(name.value, str) and _prose_text(name.value)
                    and name.value[:1].isupper()):
                found.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}: {ast.unparse(node)[:80]}")
    return found


def import_time_tr(path: Path) -> list[str]:
    """tr() calls that run when the module is imported: at module level, in a class body, or in a
    default argument, all of which run before the language is installed."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    found = []

    def visit(node, in_function):
        if isinstance(node, ast.Call) and _name(node.func) in {"tr", "trn", "trc"} and not in_function:
            found.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for default in node.args.defaults + [d for d in node.args.kw_defaults if d is not None]:
                visit(default, in_function)
            for child in (node.body if isinstance(node.body, list) else [node.body]):
                visit(child, True)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, in_function)

    visit(tree, False)
    return found


class I18nCoverageTests(unittest.TestCase):
    def test_http_header_and_glob_selectors_do_not_hide_visible_text(self):
        path = ROOT / 'core/update_download.py'
        source = 'request.get_header("Accept")\nfolder.rglob("Beamer.app")\nlabel("Visible update text")'
        with mock.patch.object(Path, 'read_text', return_value=source):
            self.assertEqual(hard_coded(path), [
                "core/update_download.py:3: label('Visible update text')",
            ])

    def test_shell_accessibility_identifiers_do_not_hide_visible_text(self):
        path = ROOT / "mac_app/shell_windows_mac.py"
        source = (
            '_attribute(window, "AXTitle")\n'
            'AX.AXUIElementPerformAction(window, "AXRaise")\n'
            '_attribute(window, "Visible attribute")\n'
            'AX.AXUIElementPerformAction(window, "Visible action")\n'
            'label("Visible label")'
        )
        with mock.patch.object(Path, "read_text", return_value=source):
            self.assertEqual(hard_coded(path), [
                "mac_app/shell_windows_mac.py:3: _attribute('Visible attribute')",
                "mac_app/shell_windows_mac.py:4: AXUIElementPerformAction('Visible action')",
                "mac_app/shell_windows_mac.py:5: label('Visible label')",
            ])

    def test_every_supported_language_has_every_catalogue_key_and_matching_fields(self):
        template = i18n.parse_po((ROOT / "locales/beamer.pot").read_text(encoding="utf-8"))
        source_entries = [entry for entry in template if entry["msgid"]]
        source = {
            (entry.get("msgctxt"), entry["msgid"], entry.get("msgid_plural")): entry
            for entry in source_entries
        }
        languages = ("it", "es", "de", "fr", "pt_BR", "zh_Hans", "ru", "tr")
        plural_forms = {"it": 2, "es": 2, "de": 2, "fr": 2, "pt_BR": 2, "zh_Hans": 1, "ru": 3, "tr": 2}
        self.assertEqual(len(languages) + 1, 9)
        self.assertEqual(set(i18n.LANGUAGES), set(languages) | {"en"})
        self.assertEqual(len(source), len(source_entries), "beamer.pot contains duplicate keys")
        self.assertEqual(len(REVIEWED_FALLBACKS), 410, "reviewed fallback key list changed")
        self.assertTrue(REVIEWED_FALLBACKS <= {key[1] for key in source},
                        "reviewed fallback key list contains a key missing from beamer.pot")
        fields = re.compile(r"(?<!\{)\{([A-Za-z_][A-Za-z0-9_]*)")
        shared_terms = {("it", "File"), ("it", "computer")}

        for code in languages:
            with self.subTest(language=code):
                path = ROOT / "locales" / f"{code}.po"
                self.assertTrue(path.is_file(), f"missing {code} catalogue")
                entries = i18n.parse_po(path.read_text(encoding="utf-8"))
                translated_entries = [entry for entry in entries if entry["msgid"]]
                translated = {
                    (entry.get("msgctxt"), entry["msgid"], entry.get("msgid_plural")): entry
                    for entry in translated_entries
                }
                self.assertEqual(len(translated), len(translated_entries), f"{code} catalogue has duplicate keys")
                self.assertEqual(set(source), set(translated), f"{code} catalogue keys differ from beamer.pot")
                catalogue = i18n.load(code)._catalog
                for key, entry in translated.items():
                    runtime_key = (key[0] + "\x04" if key[0] is not None else "") + key[1]
                    expected_fields = Counter(fields.findall(entry["msgid"]))
                    if entry.get("msgid_plural"):
                        self.assertEqual(expected_fields, Counter(fields.findall(entry["msgid_plural"])),
                                         f"{code} source plural fields differ for {key[1]!r}")
                    expected_count = plural_forms[code] if entry.get("msgid_plural") else 1
                    self.assertEqual(len(entry["msgstr"]), expected_count,
                                     f"{code} has the wrong number of forms for {key[1]!r}")
                    for index, form in enumerate(entry["msgstr"]):
                        lookup = (runtime_key, index) if entry.get("msgid_plural") else runtime_key
                        self.assertTrue(form.strip(), f"{code} has an English fallback for {key[1]!r}")
                        if key[1] in REVIEWED_FALLBACKS and (code, key[1]) not in shared_terms:
                            self.assertNotIn(form, {entry["msgid"], entry.get("msgid_plural")},
                                             f"{code} has an English fallback for reviewed key {key[1]!r}")
                        self.assertIn(lookup, catalogue, f"{code} translation is missing for {key[1]!r}")
                        self.assertEqual(expected_fields, Counter(fields.findall(form)),
                                         f"{code} placeholder mismatch for {key[1]!r}")
                        try:
                            form.format(**{name: "x" for name in expected_fields})
                        except (IndexError, KeyError, ValueError) as error:
                            self.fail(f"{code} has invalid placeholders for {key[1]!r}: {error}")
                print(f"{code}: {len(translated)} strings, English fallback for untranslated entries")

    def test_win32_window_class_is_an_identifier_but_its_title_is_visible(self):
        path = ROOT / "win_app/clipboard_win.py"
        source = 'win32.CreateWindowExW(0, "STATIC", "Visible title", 0)'
        with mock.patch.object(Path, "read_text", return_value=source):
            found = hard_coded(path)
        self.assertEqual(found, ["win_app/clipboard_win.py:1: CreateWindowExW('Visible title')"])

    def test_input_problem_call_is_diagnostic_but_other_text_is_visible(self):
        path = ROOT / "win_app/input_injector.py"
        source = (
            'report_input_problem("Visible blocker", operation="SendInput", error="Visible error")\n'
            'other(operation="Visible operation")'
        )
        with mock.patch.object(Path, "read_text", return_value=source):
            found = hard_coded(path)
        self.assertEqual(found, [
            "win_app/input_injector.py:2: other('Visible operation')",
        ])

    def test_logger_factory_is_diagnostic_but_other_factories_stay_visible(self):
        path = ROOT / "core/protocol.py"
        source = ('logging.getLogger(__name__).info("Internal diagnostic")\n'
                  'dialog.getLogger(__name__).info("Visible message")')
        with mock.patch.object(Path, "read_text", return_value=source):
            self.assertEqual(hard_coded(path), ["core/protocol.py:2: info('Visible message')"])

    def test_thread_names_are_diagnostic_but_other_arguments_stay_visible(self):
        source = ('ThreadPoolExecutor(thread_name_prefix="Internal worker", label="Visible label")\n'
                  'class Worker(threading.Thread):\n'
                  '    def __init__(self):\n'
                  '        super().__init__(name="Internal thread", title="Visible title")\n'
                  'class Dialog(QWidget):\n'
                  '    def __init__(self):\n'
                  '        super().__init__(name="Visible name")\n')
        path = ROOT / "core/protocol.py"
        with mock.patch.object(Path, "read_text", return_value=source):
            self.assertEqual(hard_coded(path), [
                "core/protocol.py:1: ThreadPoolExecutor('Visible label')",
                "core/protocol.py:4: __init__('Visible title')",
                "core/protocol.py:7: __init__('Visible name')",
            ])

    def test_open_mutex_name_is_internal_but_message_box_text_is_visible(self):
        path = ROOT / "win_app/portable_entry.py"
        source = (
            'ctypes.windll.kernel32.OpenMutexW(0, False, "Local\\\\Beamer.Receiver")\n'
            'ctypes.windll.user32.MessageBoxW(None, "Visible body", "Visible title", 0x10)'
        )
        with mock.patch.object(Path, "read_text", return_value=source):
            found = hard_coded(path)
        self.assertEqual(found, [
            "win_app/portable_entry.py:2: MessageBoxW('Visible body')",
            "win_app/portable_entry.py:2: MessageBoxW('Visible title')",
        ])

    def test_mmcss_task_name_is_internal_but_dialog_text_is_visible(self):
        path = ROOT / "core/audio_windows.py"
        source = (
            'self.api.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(index))\n'
            'ctypes.windll.user32.MessageBoxW(None, "Pro Audio", "Audio settings", 0)'
        )
        with mock.patch.object(Path, "read_text", return_value=source):
            found = hard_coded(path)
        self.assertEqual(found, [
            "core/audio_windows.py:2: MessageBoxW('Pro Audio')",
            "core/audio_windows.py:2: MessageBoxW('Audio settings')",
        ])

    def test_sql_diagnostics_do_not_hide_other_execute_text(self):
        path = ROOT / "core/beam_execution.py"
        source = (
            'db.execute("SELECT * FROM receipts")\n'
            'self._database.execute("PRAGMA max_page_count=" + str(limit))\n'
            'db.execute("Visible database error")\n'
            'dialog.execute("SELECT an action")'
        )
        with mock.patch.object(Path, "read_text", return_value=source):
            found = hard_coded(path)
        self.assertEqual(found, [
            "core/beam_execution.py:3: execute('Visible database error')",
            "core/beam_execution.py:4: execute('SELECT an action')",
        ])

    def test_audit_timezone_offset_does_not_hide_other_dict_text(self):
        path = ROOT / "core/beam_execution.py"
        source = (
            'dict(timezone="UTC" + offset[:3] + ":" + offset[3:])\n'
            'dict(timezone="Choose a timezone", title="Visible title")'
        )
        with mock.patch.object(Path, "read_text", return_value=source):
            found = hard_coded(path)
        self.assertEqual(found, [
            "core/beam_execution.py:2: dict('Choose a timezone')",
            "core/beam_execution.py:2: dict('Visible title')",
        ])

    def test_no_hard_coded_user_visible_strings(self):
        found = [line for path in source_files() for line in hard_coded(path)]
        self.assertEqual(found, [], "mark these with tr() or N_() from core.i18n:\n" + "\n".join(found))

    def test_translated_text_is_a_literal_the_extractor_can_read(self):
        found = [line for path in source_files() for line in unreadable_tr(path)]
        self.assertEqual(found, [], "put the template in tr() and the values in .format():\n" + "\n".join(found))

    def test_choice_tables_mark_their_names(self):
        found = [line for path in source_files() for line in unmarked_choice_names(path)]
        self.assertEqual(found, [], "mark these names with N_() and show them through tr():\n" + "\n".join(found))

    def test_no_translation_at_import_time(self):
        found = [line for path in source_files() for line in import_time_tr(path)]
        self.assertEqual(found, [], "mark these with N_() and call tr() where the text is shown:\n" + "\n".join(found))

    def test_catalogues_are_current_and_complete(self):
        # Application paths in the test environment can shadow Python's locale module.
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8",
                                 str(ROOT / "tools" / "i18n_extract.py"), "--check"],
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
