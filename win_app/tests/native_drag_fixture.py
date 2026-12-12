"""Load native-independent drag definitions without inventing Windows COM bindings."""

import ast
from functools import lru_cache
import importlib
from pathlib import Path
import sys
from types import ModuleType


@lru_cache
def _load(name, classes):
    if sys.platform == "win32":
        return importlib.import_module(name)
    path = Path(__file__).resolve().parent.parent / (name + ".py")
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    body = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module]
            if any(module.startswith(("win32", "pythoncom", "pywintypes", "drop_helper_ipc")) for module in modules):
                continue
        elif isinstance(node, ast.ClassDef):
            if node.name not in classes:
                continue
            # COM registration metadata is tested only with real pywin32 on Windows.
            node.body = [entry for entry in node.body if not (
                isinstance(entry, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "_com_interfaces_" for target in entry.targets))]
        elif isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id in {"DESCRIPTOR", "CONTENTS", "IN_DRAG_LOOP"}
                   for target in node.targets):
                continue
        elif not isinstance(node, ast.FunctionDef):
            continue
        body.append(node)
    module = ModuleType("portable_" + name)
    module.__file__ = str(path)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), vars(module))
    return module


def drag_module():
    return _load("file_drag_win", ("DropSource", "DragInjector", "EdgeTarget", "NativeFileDrag"))


def helper_module():
    return _load("drop_helper_main", ("Target", "Surfaces"))
