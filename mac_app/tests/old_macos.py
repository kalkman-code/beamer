import ast
import importlib.machinery
from pathlib import Path
import platform
import sys

import objc

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import macos_names  # noqa: E402
import macos_sdk_names  # noqa: E402

FLOOR = macos_names.oldest_supported()
NAMES = macos_names.load_names()
asked = set()


def missing(name):
    known = NAMES.symbols.get(name)
    if known:
        return known[1] > FLOOR
    owners = NAMES.selectors.get(macos_names.selector_of(name))
    return bool(owners) and min(owners.values()) > FLOOR


def _absent(name):
    asked.add(name)
    raise AttributeError(f"{name} is not on macOS {macos_sdk_names.version_text(FLOOR)}")


def _getattr(target, name, *default):
    if isinstance(name, str) and missing(name):
        asked.add(name)
        if default:
            return default[0]
        _absent(name)
    return getattr(target, name, *default)


def _hasattr(target, name):
    if missing(name):
        asked.add(name)
        return False
    return hasattr(target, name)


def _lookup(name):
    if missing(name):
        asked.add(name)
        raise objc.nosuchclass_error(name)
    return objc.lookUpClass(name)


HELPERS = {"_old_macos_absent": _absent, "_old_macos_getattr": _getattr, "_old_macos_hasattr": _hasattr,
           "_old_macos_lookup": _lookup}


class _Remove(ast.NodeTransformer):
    def __init__(self, lines):
        self.lines = lines

    def visit_Attribute(self, node):
        self.generic_visit(node)
        if isinstance(node.ctx, ast.Load) and (node.lineno, node.attr) in self.lines:
            return ast.copy_location(ast.Call(ast.Name("_old_macos_absent", ast.Load()),
                                              [ast.Constant(node.attr)], []), node)
        if node.attr == "lookUpClass" and isinstance(node.value, ast.Name) and node.value.id == "objc":
            return ast.copy_location(ast.Name("_old_macos_lookup", ast.Load()), node)
        return node

    def visit_Call(self, node):
        self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id in ("getattr", "hasattr"):
            node.func = ast.copy_location(ast.Name(f"_old_macos_{node.func.id}", ast.Load()), node.func)
        elif isinstance(node.func, ast.Attribute) and node.func.attr in macos_names.RESPONDS \
                and node.args and isinstance(node.args[0], ast.Constant):
            name = macos_names._text(node.args[0])
            owners = NAMES.selectors.get(name)
            if owners and min(owners.values()) > FLOOR:
                return ast.copy_location(ast.Constant(False), node)
        return node


def removed(path, own=frozenset()):
    shown = Path(path).relative_to(ROOT).as_posix()
    tree = ast.parse(Path(path).read_text(encoding="utf-8"), str(path))
    uses = macos_names.PythonFile(shown, tree, NAMES, FLOOR, own or macos_names.own_names([macos_names.flatten(tree)[0]])).scan()
    lines = {(use.line, spelled) for use in uses if use.version and use.version > FLOOR
             for spelled in (use.name, use.name.replace(":", "_"))}
    return ast.fix_missing_locations(_Remove(lines).visit(tree))


class _Loader(importlib.machinery.SourceFileLoader):
    def get_code(self, fullname):
        return compile(removed(self.path, _own()), self.path, "exec", dont_inherit=True)

    def exec_module(self, module):
        module.__dict__.update(HELPERS)
        super().exec_module(module)


_OWN = []


def _own():
    if not _OWN:
        _OWN.append(macos_names.own_names(
            macos_names.flatten(ast.parse(path.read_text(encoding="utf-8")))[0] for path in macos_names.python_sources()))
    return _OWN[0]


class _Finder:
    def __init__(self):
        self.sources = {path.resolve() for path in macos_names.python_sources()}

    def find_spec(self, fullname, path=None, target=None):
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or not spec.origin or Path(spec.origin).resolve() not in self.sources:
            return None
        spec.loader = _Loader(fullname, spec.origin)
        return spec


def install():
    loaded = sorted(name for name, module in sys.modules.items()
                    if getattr(module, "__file__", None) and Path(module.__file__).resolve() in _Finder().sources)
    if loaded:
        raise RuntimeError(f"Loaded before the names were removed: {loaded}")
    sys.meta_path.insert(0, _Finder())
    text = macos_sdk_names.version_text(FLOOR)
    platform.mac_ver = lambda release="", versioninfo=("", "", ""), machine="": (text, versioninfo, platform.machine())
