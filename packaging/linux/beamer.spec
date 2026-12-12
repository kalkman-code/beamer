from pathlib import Path
import sys


source_dir = Path(SPECPATH).resolve().parents[1]
sys.path.insert(0, str(Path(SPECPATH).resolve().parent))
from packages import native_assets_from_environment, private_test_enabled


app_dir = source_dir / "win_app"
app_modules = sorted(path.stem for path in app_dir.glob("*.py") if path.stem != "kvm_bridge_win")
core_modules = sorted(f"core.{path.stem}" for path in (source_dir / "core").glob("*.py")
                      if path.stem != "__init__")
native_assets = native_assets_from_environment()
native_binaries = [(str(path), ".") for path in native_assets.values()]
locales = sorted((source_dir / "locales").glob("*.po"))
datas = [
    (str(app_dir / "assets"), "assets"),
    (str(source_dir / "core" / "design_preset.schema.json"), "core"),
    (str(source_dir / "LICENSE"), "."),
    (str(source_dir / "THIRD-PARTY-NOTICES.md"), "."),
    (str(source_dir / "VERSION"), "."),
] + [(str(path), "locales") for path in locales]

analysis = Analysis(
    [str(app_dir / "kvm_bridge_win.py")],
    pathex=[str(app_dir), str(source_dir)],
    binaries=native_binaries,
    datas=datas,
    hiddenimports=["nacl", "_cffi_backend", "segno", "jeepney", "secretstorage"] + app_modules + core_modules,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(Path(SPECPATH) / "qualify.py")] if private_test_enabled() else [],
    excludes=["PIL", "pystray", "tkinter", "numpy", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.Qt3DCore", "PySide6.QtMultimedia", "win32com", "pythoncom", "pywintypes"],
    noarchive=False,
)

executable = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="Beamer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    contents_directory="_internal",
)

COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="Beamer",
)
