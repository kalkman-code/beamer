from pathlib import Path
import os
import runpy


source_dir = Path(SPECPATH)
# Loaded by path, so tools/ never joins the analysis search path. workpath is PyInstaller's.
write_version_file = runpy.run_path(str(source_dir.parent / "tools" / "windows_version_resource.py"))["write_version_file"]
refuse_strays = runpy.run_path(str(source_dir.parent / "tools" / "packed_libraries.py"))["refuse_strays"]
app_modules = sorted(path.stem for path in source_dir.glob("*.py") if path.stem != "kvm_bridge_win")
core_modules = sorted(f"core.{path.stem}" for path in (source_dir.parent / "core").glob("*.py") if path.stem != "__init__")

audio_binaries = []
audio_licences = []
audio_enabled = (source_dir.parent / 'core' / 'feature_flags.py').read_text().find('AUDIO_FOLLOW_ENABLED = True') >= 0
for key, names in (('BEAMER_AUDIO_WINDOWS_HELPER', ('windows_audio.exe',)),
                   ('BEAMER_AUDIO_OPUS_LIBRARY', ('opus.dll', 'libopus.dll', 'libopus-0.dll'))):
    value = os.environ.get(key)
    if value:
        path = Path(value)
        if not path.is_file() or path.name.lower() not in names:
            raise ValueError(f'{key} must name a built audio binary with a supported filename')
        audio_binaries.append((str(path), '.'))
    elif audio_enabled:
        raise ValueError(f'Audio forwarding is enabled: set {key} before building')
if audio_binaries:
    audio_licences.append((str(source_dir.parent / 'tools' / 'audio_follow' / 'opus-COPYING.txt'), 'Licences'))

headless_binaries = []
headless_licences = []
headless_runtime_value = os.environ.get('BEAMER_HEADLESS_RUNTIME_DIR')
if not headless_runtime_value:
    raise ValueError('The native headless viewer runtime must be built before packaging')
headless_runtime = Path(headless_runtime_value)
if not (headless_runtime / 'headless-viewer.dll').is_file():
    raise ValueError('The native headless viewer library is missing from its staged runtime')
for path in headless_runtime.rglob('*'):
    if path.is_file() and path.suffix.lower() in {'.dll', '.exe'}:
        headless_binaries.append((str(path), str(path.parent.relative_to(headless_runtime))))
headless_licence_root = headless_runtime / 'Licences' / 'GStreamer'
if not headless_licence_root.is_dir() or not any(path.is_file() for path in headless_licence_root.rglob('*')):
    raise ValueError('GStreamer licence files are missing from the staged runtime')
headless_licences.extend((str(path), str(Path('Licences') / 'GStreamer' / path.parent.relative_to(headless_licence_root)))
                         for path in headless_licence_root.rglob('*') if path.is_file())
source_receipt = os.environ.get('BEAMER_SOURCE_RECEIPT')
source_data = [(source_receipt, '.')] if source_receipt else []

analysis = Analysis(
    [str(source_dir / "portable_entry.py")],
    pathex=[str(source_dir), str(source_dir.parent)],
    binaries=audio_binaries + headless_binaries,
    datas=[(str(source_dir / "Beamer.ico"), "."), (str(source_dir / "assets"), "assets"),
           (str(source_dir.parent / "VERSION"), "."),
           (str(source_dir.parent / "core" / "design_preset.schema.json"), "core"),
           (str(source_dir / "identify_layer_shell.py"), ".")]
          + [(str(path), "locales") for path in (source_dir.parent / "locales").glob("*.po")]
          + audio_licences + headless_licences + source_data,
    hiddenimports=["kvm_bridge_win", "nacl", "_cffi_backend", "segno", "win32com.client", "pythoncom", "pywintypes"] + app_modules + core_modules,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(source_dir / "hooks" / "portable_storage.py")],
    excludes=["sitecustomize", "PIL", "pystray", "tkinter", "numpy", "cryptography", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.Qt3DCore", "PySide6.QtMultimedia"],
    noarchive=False,
)

# Keep the installed build's UCRT policy: Windows supplies these, while Qt's ICU DLLs stay.
filtered_binaries = [
    binary for binary in analysis.binaries
    if binary[0].lower() != "ucrtbase.dll"
    and not binary[0].lower().startswith("api-ms-win-")
]

refuse_strays(filtered_binaries, source_dir.parent, "Beamer.exe", named=audio_binaries + headless_binaries)
python_archive = PYZ(analysis.pure)
executable = EXE(
    python_archive,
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
    icon=str(source_dir / "Beamer.ico"),
    version=write_version_file(source_dir.parent, workpath, "Beamer", "Beamer"),
    # The one-folder bootloader needs no temporary extraction or elevation.
    uac_admin=False,
    uac_uiaccess=False,
    contents_directory="_internal",
)

# The Medium-integrity file drag helper, built as build.spec builds it for the Setup. Beamer starts
# it from beside Beamer.exe (drop_helper_ipc); build_portable.ps1 moves it into the payload. Without
# it the portable logged "source drag disabled" and files could not be dragged out (rc-win-private #36).
drop_analysis = Analysis(
    [str(source_dir / "drop_helper_main.py")],
    pathex=[str(source_dir), str(source_dir.parent)],
    binaries=[], datas=[(str(source_dir / "Beamer.ico"), "."), (str(source_dir.parent / "VERSION"), ".")],
    hiddenimports=["win32timezone"],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["tkinter", "numpy", "cryptography", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtMultimedia"],
    noarchive=False,
)
drop_binaries = [binary for binary in drop_analysis.binaries if binary[0].lower() != "ucrtbase.dll"
                 and not binary[0].lower().startswith("api-ms-win-")]
refuse_strays(drop_binaries, source_dir.parent, "BeamerDropHelper.exe")
drop_executable = EXE(
    PYZ(drop_analysis.pure), drop_analysis.scripts,
    drop_binaries,
    drop_analysis.datas, [], name="BeamerDropHelper", console=False,
    upx=False, uac_admin=False, icon=str(source_dir / "Beamer.ico"),
    version=write_version_file(source_dir.parent, workpath, "BeamerDropHelper", "Beamer drop helper"),
)

portable = COLLECT(
    executable,
    filtered_binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="Beamer-portable",
)
