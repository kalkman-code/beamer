
import argparse
import dis
import sys
from pathlib import Path

MODULE = "rig_pointer"
REQUEST = "--rig-pointer"
MARK = 0x524D4B31
TEST_SOURCE = f'"""The mark of a private test build."""\n\nMARK = {MARK}\n'
PLAIN_OPCODES = {"RESUME", "NOP", "LOAD_CONST", "LOAD_SMALL_INT", "STORE_NAME", "RETURN_VALUE", "RETURN_CONST"}


def apply(arguments, pure, workpath, code_cache=None):
    if REQUEST not in arguments:
        return False
    found = [index for index, entry in enumerate(pure) if entry[0] == MODULE]
    if len(found) != 1:
        raise ValueError(f"Expected one {MODULE} module to swap, found {len(found)}")
    if code_cache is None:
        from PyInstaller.config import CONF
        code_cache = CONF["code_cache"]
    source = Path(workpath) / "rig_pointer_test" / f"{MODULE}.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(TEST_SOURCE, encoding="utf-8")
    pure[found[0]] = (MODULE, str(source), "PYMODULE")
    code_cache.get(id(pure), {}).pop(MODULE, None)
    return True


def literal_values(code):
    values = {}
    constant = missing = object()
    for step in dis.get_instructions(code):
        if step.opname not in PLAIN_OPCODES:
            return None
        if step.opname in ("LOAD_CONST", "LOAD_SMALL_INT"):
            constant = step.argval
        elif step.opname == "STORE_NAME":
            if constant is missing or step.argval in values:
                return None
            values[step.argval] = constant
    values.pop("__doc__", None)
    return values


def read(path):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(path))
    loose = [name for name in archive.toc
             if name.replace("\\", "/").rsplit("/", 1)[-1].split(".")[0].lower() == MODULE]
    folder = Path(path).parent / "_internal"
    if folder.is_dir():
        loose += [str(item) for item in folder.rglob(f"{MODULE}*")]
    names = [name for name in archive.toc if name.lower().startswith("pyz") and name.lower().endswith(".pyz")]
    if len(names) != 1:
        raise ValueError(f"Expected one module archive, found {len(names)}")
    modules = archive.open_embedded_archive(names[0])
    values = literal_values(modules.extract(MODULE)) if MODULE in modules.toc else {}
    return "capture_win" in modules.toc, values, loose


def main(arguments=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("--expect", choices=("off", "on"), required=True)
    options = parser.parse_args(arguments)
    captures, values, loose = read(options.app)
    if loose:
        problem = f"loose copies of {MODULE}: {', '.join(loose)}"
    elif options.expect == "on":
        problem = None if captures and values == {"MARK": MARK} else "not a pointer test build"
    elif captures or values != {}:
        problem = None if values == {"MARK": None} else "the packaged mark is not the public one"
    else:
        problem = None
    if problem:
        print(f"RIG_POINTER_REFUSED {options.app}: {problem}")
        return 1
    print(f"RIG_POINTER_{options.expect.upper()} {options.app}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
