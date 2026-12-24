import argparse
import ast
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import macos_sdk_names as sdk_names  # noqa: E402

Use = namedtuple("Use", "path line kind name version state")
FRAMEWORKS = frozenset((
    "AppKit", "Foundation", "Quartz", "ApplicationServices", "ScreenCaptureKit", "UserNotifications", "CoreText",
    "CoreFoundation", "Cocoa", "ServiceManagement", "AVFoundation", "CoreMedia", "CoreVideo", "Metal", "Security",
    "LaunchServices", "CoreServices", "HIServices", "UniformTypeIdentifiers", "CoreAudio", "Vision", "CoreWLAN"))
LOWER_FRAMEWORKS = {name.lower(): name for name in FRAMEWORKS} | {"application_services": "ApplicationServices"}
SELECTOR_CALLS = re.compile(
    r"(?i)(performselector|respondstoselector|setaction_|_action_|action_|_selector_|selector|registername|"
    r"valueforkey|setvalue_forkey|forkeypath|registermetadata)")
RESPONDS = ("respondsToSelector_", "instancesRespondToSelector_")
VERSION_CALLS = ("macos_version", "mac_ver")
LOOKUPS = ("lookUpClass", "protocolNamed", "objc_getClass")
RECEIVERS = Path(__file__).with_name("macos_names_receivers.tsv")
HEADER_MACROS = frozenset((
    "CGEventMaskBit", "kCGNullWindowID", "kCGSessionLoginDoneKey", "kCGSessionOnConsoleKey", "kCGSessionUserIDKey"))
UNDECLARED_SELECTORS = frozenset(("constrainScrollPoint:",))
NATIVE_SUFFIXES = {".c", ".cpp", ".m", ".mm", ".swift"}
CATCHES_NAME = {"AttributeError", "Exception", "BaseException"}
CATCHES_LOOKUP = CATCHES_NAME | {"error", "nosuchclass_error", "ProtocolError"}


def oldest_supported(root=ROOT):
    flags = _constants(root / "core/feature_flags.py", {"HEADLESS_ENABLED"})
    minimum = _constants(root / "mac_app/setup.py", {"MACOS_MINIMUM"}, flags)["MACOS_MINIMUM"]
    return sdk_names.parse_version(minimum)


def _constants(path, wanted, given=None):
    found = dict(given or {})
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in wanted:
            expression = compile(ast.Expression(node.value), str(path), "eval")
            found[node.targets[0].id] = eval(expression, {"__builtins__": {}}, dict(found))
    missing = wanted - set(found)
    if missing:
        raise RuntimeError(f"{path} does not set {', '.join(sorted(missing))}")
    return found


def python_sources(root=ROOT):
    files = [root / "theme.py", root / "tokens.py"]
    for folder in ("mac_app", "core", "beamerd", "fx4"):
        files += sorted((root / folder).glob("*.py"))
    return [path for path in files if path.name not in ("setup.py", "setup_node.py")]


def selector_of(attribute):
    return attribute.replace("_", ":") if "_" in attribute.strip("_") or attribute.endswith("_") else attribute


def _text(node):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value
        if isinstance(node.value, bytes):
            return node.value.decode("latin-1")
    return None


def _called(node):
    if not isinstance(node, ast.Call):
        return ""
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def _exits(body):
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


def _tuple(node):
    if isinstance(node, ast.Tuple) and all(isinstance(item, ast.Constant) and isinstance(item.value, int)
                                           for item in node.elts):
        parts = tuple(item.value for item in node.elts[:2])
        return parts + (0,) * (2 - len(parts))
    return None


def flatten(tree):
    nodes, parents = [tree], {}
    for node in nodes:
        for child in ast.iter_child_nodes(node):
            parents[child] = node
            nodes.append(child)
    return nodes, parents


def own_names(node_lists):
    names = set()
    for nodes in node_lists:
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
                names.add(node.attr)
            elif isinstance(node, ast.ClassDef) or isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
            elif isinstance(node, ast.Call) and _called(node) in ("namedtuple", "SimpleNamespace"):
                names.update(word.arg for word in node.keywords if word.arg)
                for argument in node.args[1:]:
                    text = _text(argument)
                    if text:
                        names.update(text.replace(",", " ").split())
    return names


def receivers(path=RECEIVERS):
    rows = [row.split("\t") for row in path.read_text(encoding="utf-8").splitlines() if row]
    return {(file, expression, selector): owner for file, expression, selector, owner in rows}


def newest_possible(names, floor, selector):
    owners = names.selectors[selector]
    if min(owners.values()) > floor:
        return min(owners.values())
    newest = (0, 0)
    for owner, version in owners.items():
        if version <= floor or names.symbols.get(owner, ("", (0, 0)))[1] > floor:
            continue
        parent = names.supers.get(owner)
        while parent is not None and owners.get(parent, (99, 0)) > floor:
            parent = names.supers.get(parent)
        if parent is None:
            newest = max(newest, version)
    return newest


class PythonFile:
    def __init__(self, path, tree, names, floor, own, *, offset=0, known_receivers=None, flat=None):
        self.path, self.names, self.floor, self.own, self.offset = path, names, floor, own, offset
        self.known_receivers = receivers() if known_receivers is None else known_receivers
        self.tree = tree
        self.uses = []
        self.nodes, self.parents = flat or flatten(tree)
        self.modules, self.imported = {}, {}
        self.single = {}
        for node in self.nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in FRAMEWORKS:
                        self.modules[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.ImportFrom) and node.module in FRAMEWORKS:
                for alias in node.names:
                    self.imported[alias.asname or alias.name] = alias.name
                    self.symbol(node, alias.name)
            elif isinstance(node, ast.arg) and node.arg.lower() in LOWER_FRAMEWORKS:
                self.modules[node.arg] = LOWER_FRAMEWORKS[node.arg.lower()]
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                self.single.setdefault((self.scope(node), node.targets[0].id), []).append(node.value)

    def scope(self, node):
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return node
        return self.tree

    def scan(self):
        for node in self.nodes:
            if isinstance(node, ast.Attribute):
                self.attribute(node)
            elif isinstance(node, ast.Constant):
                self.constant(node)
        return self.uses

    def add(self, node, kind, name, version, state):
        self.uses.append(Use(self.path, node.lineno + self.offset, kind, name, version, state))

    def state(self, node, version, *names, lookup=False):
        if version <= self.floor:
            return "old"
        return "guarded" if self.guarded(node, version, set(names), lookup) else "unguarded"

    def symbol(self, node, name, *, lookup=False):
        known = self.names.symbols.get(name)
        if known is None:
            if self.names.complete and name not in self.own and name not in HEADER_MACROS:
                self.add(node, "name", name, None, "unknown")
            return
        kind, version = known
        self.add(node, kind, name, version, self.state(node, version, name, lookup=lookup))

    def attribute(self, node):
        name = node.attr
        base = node.value
        if isinstance(base, ast.Name) and base.id in self.modules:
            self.symbol(node, name)
            return
        known = self.names.symbols.get(name)
        if known and known[0] in ("function", "constant", "class") and name not in self.own:
            if known[0] == "function" or known[1] > self.floor:
                self.symbol(node, name)
                return
        if isinstance(node.ctx, ast.Store):
            return
        self.selector(node, selector_of(name), name, base)

    def reviewed(self, base, selector):
        expression = ast.unparse(base)
        return self.known_receivers.get((self.path, expression, selector)) \
            or self.known_receivers.get(("*", expression, selector))

    def receiver(self, node):
        while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attribute = node.func.attr
            if attribute in ("alloc", "init", "new") or attribute.startswith("initWith") or attribute.startswith("shared"):
                node = node.func.value
            else:
                return None
        if isinstance(node, ast.Name):
            values = self.single.get((self.scope(node), node.id), [])
            if len(values) == 1 and values[0] is not node and not self.contains(values[0], node):
                return self.receiver(values[0])
            name = self.imported.get(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in self.modules:
            name = node.attr
        else:
            return None
        return name if name in self.names.supers or name in ("NSObject",) else None

    @staticmethod
    def contains(tree, node):
        return any(child is node for child in ast.walk(tree))

    def selector(self, node, selector, spelled, base=None, *, text=False):
        if spelled in self.own or selector.replace(":", "_") in self.own:
            return
        owners = self.names.selectors.get(selector)
        if not owners:
            if self.names.complete and not text and ":" in selector and not spelled.startswith("_") \
                    and spelled.endswith("_") and selector not in UNDECLARED_SELECTORS:
                self.add(node, "selector", selector, None, "unknown")
            return
        version = None
        receiver = None
        if base is not None and max(owners.values()) > self.floor:
            receiver = self.receiver(base) or self.reviewed(base, selector)
        while receiver is not None and version is None:
            version = owners.get(receiver)
            receiver = self.names.supers.get(receiver)
        if version is None:
            version = newest_possible(self.names, self.floor, selector)
            if version <= self.floor:
                version = min(owners.values())
        self.add(node, "selector", selector, version, self.state(node, version, selector, spelled))

    def constant(self, node):
        text = _text(node)
        if not text:
            return
        if "\n" in text:
            self.embedded(node, text)
            return
        parent = self.parents.get(node)
        if isinstance(parent, ast.keyword):
            parent = self.parents.get(parent)
        call = parent
        while isinstance(call, (ast.List, ast.Tuple)):
            call = self.parents.get(call)
        called = _called(call)
        arguments = call.args if isinstance(call, ast.Call) else []
        glyph = self.names.glyphs.get(text)
        if glyph and ("." in text and glyph > self.floor or "symbol" in called.lower()):
            self.add(node, "system image", text, glyph, self.state(node, glyph, text))
        if called in ("hasattr", *RESPONDS):
            return
        if called == "getattr" and len(arguments) > 1 and arguments[1] is node:
            if len(arguments) > 2:
                return
            self.named(node, text, arguments[0])
            return
        if called in LOOKUPS:
            self.symbol(node, text, lookup=True)
            return
        if ":" in text or SELECTOR_CALLS.search(called):
            self.selector(node, text, text, text=True)
            return
        known = self.names.symbols.get(text)
        if known and known[0] != "value" and known[1] > self.floor and text not in self.own:
            self.symbol(node, text)

    def named(self, node, text, base):
        if isinstance(base, ast.Name) and base.id in self.modules:
            self.symbol(node, text)
        else:
            self.selector(node, selector_of(text), text, base)

    def embedded(self, node, text):
        if "import " not in text:
            return
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return
        inner = PythonFile(self.path, tree, self.names, self.floor, self.own, offset=self.offset + node.lineno - 1,
                           known_receivers=self.known_receivers)
        self.uses += inner.scan()

    def guarded(self, node, version, names, lookup):
        catches = CATCHES_LOOKUP if lookup else CATCHES_NAME
        crossed = False
        child, parent = node, self.parents.get(node)
        while parent is not None:
            if isinstance(parent, (ast.If, ast.IfExp, ast.While)) and child is not parent.test:
                body = parent.body if isinstance(parent.body, list) else [parent.body]
                if self.implies(parent.test, any(item is child for item in body), version, names):
                    return True
            elif isinstance(parent, ast.BoolOp):
                earlier = parent.values[:next(i for i, item in enumerate(parent.values) if item is child)]
                wanted = isinstance(parent.op, ast.And)
                if any(self.implies(item, wanted, version, names) for item in earlier):
                    return True
            elif isinstance(parent, ast.Try) and not crossed and any(item is child for item in parent.body):
                if any(self.catches(handler, catches) for handler in parent.handlers):
                    return True
            for block in ("body", "orelse", "finalbody"):
                items = getattr(parent, block, None)
                if isinstance(items, list) and any(item is child for item in items):
                    for item in items:
                        if item is child:
                            break
                        if isinstance(item, ast.If) and _exits(item.body) \
                                and self.implies(item.test, False, version, names):
                            return True
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                crossed = True
            child, parent = parent, self.parents.get(parent)
        return False

    @staticmethod
    def catches(handler, accepted):
        if handler.type is None:
            return True
        types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        return any((item.attr if isinstance(item, ast.Attribute) else getattr(item, "id", "")) in accepted
                   for item in types)

    def implies(self, test, truth, version, names, depth=0):
        if depth > 6:
            return False
        again = lambda item, wanted: self.implies(item, wanted, version, names, depth + 1)  # noqa: E731
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return again(test.operand, not truth)
        if isinstance(test, ast.BoolOp):
            if isinstance(test.op, ast.And) == truth:
                return any(again(item, truth) for item in test.values)
            return all(again(item, truth) for item in test.values)
        if isinstance(test, ast.Compare) and len(test.ops) == 1:
            left, operation, right = test.left, test.ops[0], test.comparators[0]
            if isinstance(right, ast.Constant) and right.value is None and isinstance(operation, (ast.Is, ast.IsNot)):
                return again(left, truth == isinstance(operation, ast.IsNot))
            limit = _tuple(right)
            if limit is not None and _called(left) in VERSION_CALLS:
                if isinstance(operation, (ast.GtE, ast.Gt)):
                    return truth and limit >= version
                if isinstance(operation, (ast.Lt, ast.LtE)):
                    return not truth and limit >= version
            return False
        if isinstance(test, ast.Name):
            for scope in (self.scope(test), self.tree):
                values = self.single.get((scope, test.id), [])
                if len(values) == 1:
                    return again(values[0], truth)
            return False
        if isinstance(test, ast.Call) and truth:
            called = _called(test)
            if called == "callable" and test.args:
                return again(test.args[0], True)
            position = {"hasattr": 1, "getattr": 1}.get(called, 0 if called in RESPONDS else None)
            if position is None or len(test.args) <= position:
                return False
            tested = _text(test.args[position])
            return tested in names or self.introduced(tested) >= version
        return False

    def introduced(self, name):
        if name is None:
            return (0, 0)
        known = self.names.symbols.get(name)
        if known:
            return known[1]
        owners = self.names.selectors.get(selector_of(name))
        return min(owners.values()) if owners else (0, 0)


def scan_python(paths, names, floor, root=ROOT):
    trees = {path: ast.parse(path.read_text(encoding="utf-8"), str(path)) for path in paths}
    flat = {path: flatten(tree) for path, tree in trees.items()}
    own = own_names(nodes for nodes, _parents in flat.values())
    uses = []
    for path, tree in trees.items():
        try:
            shown = path.relative_to(root).as_posix()
        except ValueError:
            shown = str(path)
        uses += PythonFile(shown, tree, names, floor, own, flat=flat[path]).scan()
    return uses


def load_names(root=ROOT):
    if sys.platform == "darwin" and shutil.which("xcrun"):
        return sdk_names.from_sdk()
    return sdk_names.from_table()


def native_sources(root=ROOT):
    script = (root / "mac_app/build_dmg.sh").read_text(encoding="utf-8")
    named = {root / name for name in re.findall(r"\$PROJECT_DIR/((?:native|tools)/[\w./-]+)", script)}
    found = {path for folder in root.glob("native/*_mac") for path in folder.iterdir()}
    return sorted(path for path in named | found
                  if path.suffix in NATIVE_SUFFIXES and not path.name.startswith(("test_", "spike")))


def scan_native_text(paths, names, floor, root=ROOT):
    uses, known_receivers = [], receivers()
    for path in paths:
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"/\*.*?\*/", lambda found: "\n" * found.group().count("\n"), text, flags=re.S)
        text = re.sub(r"(?m)(?<![:\"])//.*$", "", text)
        shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
        pattern = r"[@#]selector\(\s*(?P<selector>[^)\s]+)\s*\)|@?\"(?P<text>(?:[^\"\\\n]|\\.)*)\""
        for found in re.finditer(pattern, text):
            name = found.group("selector") or found.group("text")
            if not name:
                continue
            selector, symbol = names.selectors.get(name), names.symbols.get(name)
            before = text[max(0, found.start() - 40):found.start()]
            if selector and (found.group("selector") or ":" in name or re.search(r"(?i)selector\w*\(\s*$", before)):
                kind, version = "selector", newest_possible(names, floor, name) or min(selector.values())
            elif symbol and symbol[0] != "value":
                kind, version = symbol
            elif name in names.glyphs and "." in name:
                kind, version = "system image", names.glyphs[name]
            else:
                continue
            state = "old"
            if version > floor and (shown, "", name) not in known_receivers:
                block = text[text.rfind("\n}", 0, found.start()) + 1:found.start()]
                safe = (re.search(r"NSClassFromString\(\s*$", before)
                        or re.search(r"respondsToSelector:\s*(?:@selector\(|NSSelectorFromString\()?\s*$", before)
                        or re.search(r"(?:respondsToSelector|RespondToSelector):[^;{]*" + re.escape(name), block)
                        or any(sdk_names.parse_version(limit) >= version
                               for limit in re.findall(r"available\(\s*macOS\s+([\d.]+)", block)))
                state = "guarded" if safe else "unguarded"
            uses.append(Use(shown, text.count("\n", 0, found.start()) + 1, kind, name, version, state))
    return uses


def compile_native(paths, floor, root=ROOT):
    sdk = sdk_names.sdk_path()
    target = f"arm64-apple-macos{sdk_names.version_text(floor)}"
    swift = [str(path) for path in paths if path.suffix == ".swift"]
    commands = [["xcrun", "swiftc", "-typecheck", "-parse-as-library", "-suppress-warnings", "-D",
                 "BEAMER_AUDIO_SWITCH", "-sdk", sdk, "-target", target, *swift]] if swift else []
    for path in paths:
        if path.suffix == ".swift":
            continue
        language = {".c": ["clang"], ".m": ["clang", "-fobjc-arc", "-fblocks"],
                    ".cpp": ["clang++", "-std=c++17"], ".mm": ["clang++", "-std=c++17", "-fobjc-arc"]}[path.suffix]
        commands.append(["xcrun", *language, "-target", target, "-isysroot", sdk, "-fsyntax-only",
                         "-Wno-everything", "-Werror=unguarded-availability", "-I", str(root / "native/headless_mac"), str(path)])

    def run(command):
        result = subprocess.run(command, capture_output=True, text=True)
        if not result.returncode:
            return []
        lines = [line.replace(str(root) + "/", "") for line in result.stderr.splitlines()
                 if re.search(r":\d+:\d+: (?:fatal )?error:", line)]
        return lines or [result.stderr[:2000]]

    with ThreadPoolExecutor(4) as pool:
        return [line for lines in pool.map(run, commands) for line in lines]


def describe(use, floor):
    if use.state == "unknown":
        return f"{use.path}:{use.line}: {use.name} is not in this Mac's SDK headers"
    return (f"{use.path}:{use.line}: {use.name} needs macOS {sdk_names.version_text(use.version)}, "
            f"Beamer supports {sdk_names.version_text(floor)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="print every system name used, with its macOS version")
    args = parser.parse_args()
    floor = oldest_supported()
    names = load_names()
    if not names.complete and floor < sdk_names.TABLE_FLOOR:
        print("tools/macos_names.tsv starts above the oldest supported macOS; refresh it on a Mac", file=sys.stderr)
        return 1
    uses = scan_python(python_sources(), names, floor)
    uses += scan_native_text(native_sources(), names, floor)
    if args.list:
        for use in uses:
            print("\t".join((use.state, use.kind, use.name, sdk_names.version_text(use.version or (0, 0)),
                             f"{use.path}:{use.line}")))
        return 0
    problems = [describe(use, floor) for use in uses if use.state in ("unguarded", "unknown")]
    if names.complete:
        problems += compile_native(native_sources(), floor)
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(f"Every system name works on macOS {sdk_names.version_text(floor)} ({names.source}, {len(uses)} uses)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
