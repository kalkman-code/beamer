from pathlib import Path
import os
import runpy
import sys


source_dir = Path(SPECPATH)
# Loaded by path, so tools/ never joins the analysis search path. workpath is PyInstaller's.
write_version_file = runpy.run_path(str(source_dir.parent / "tools" / "windows_version_resource.py"))["write_version_file"]
refuse_strays = runpy.run_path(str(source_dir.parent / "tools" / "packed_libraries.py"))["refuse_strays"]
use_rig_pointer = runpy.run_path(str(source_dir.parent / "tools" / "rig_pointer_build.py"))["apply"]
# Every module of the app's folder and of core/, by name: the same set the import probe loads from
# the built exe, so a module the analysis misses fails the probe and is never left out by drift here.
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
if not headless_licence_root.is_dir() or not any(headless_licence_root.rglob('*')):
    raise ValueError('GStreamer licence files are missing from the staged runtime')
headless_licences.extend((str(path), str(Path('Licences') / 'GStreamer' / path.parent.relative_to(headless_licence_root)))
                         for path in headless_licence_root.rglob('*') if path.is_file())
source_receipt = os.environ.get('BEAMER_SOURCE_RECEIPT')
source_data = [(source_receipt, '.')] if source_receipt else []
screen_view_binaries = []
screen_view_library = os.environ.get('BEAMER_SCREEN_VIEW_WINDOWS_LIBRARY')
if screen_view_library:
    path = Path(screen_view_library)
    if not path.is_file() or path.name.lower() != 'screen_view_native.dll':
        raise ValueError('BEAMER_SCREEN_VIEW_WINDOWS_LIBRARY must name the built source helper')
    screen_view_binaries.append((str(path), '.'))

analysis = Analysis(
    [str(source_dir / "kvm_bridge_win.py")],
    # The repo root, for core/, which both apps share.
    pathex=[str(source_dir), str(source_dir.parent)],
    binaries=audio_binaries + headless_binaries + screen_view_binaries,
    datas=[(str(source_dir / "Beamer.ico"), "."), (str(source_dir / "assets"), "assets"),
           (str(source_dir.parent / "VERSION"), "."),
           (str(source_dir / "identify_layer_shell.py"), "."),
           (str(source_dir.parent / "LICENSE"), "."),
           (str(source_dir.parent / "THIRD-PARTY-NOTICES.md"), ".")]
          + [(str(source_dir.parent / "core" / "design_preset.schema.json"), "core")]
          + [(str(path), "locales") for path in (source_dir.parent / "locales").glob("*.po")]
          + audio_licences + headless_licences + source_data,
    # core/effects.py imports its fx_* modules by name, which PyInstaller's analysis cannot see; they are
    # among core_modules. segno is imported inside a try in qr_code.py, so it is named here as well.
    hiddenimports=["nacl", "_cffi_backend", "segno", "win32com.client", "pythoncom", "pywintypes"] + app_modules + core_modules,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Server ECDSA may be installed for tests, but desktop apps retain libsodium only.
    excludes=["sitecustomize", "PIL", "pystray", "tkinter", "numpy", "cryptography", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.Qt3DCore", "PySide6.QtMultimedia"],
    noarchive=False,
)

# Windows 10/11 provide the UCRT and ApiSet stubs in the OS. Do not bundle copies PyInstaller
# finds in third-party runtimes; keep Qt's versioned ICU DLLs if a future PySide build needs them.
excluded_binaries = {"ucrtbase.dll"}
filtered_binaries = [
    b for b in analysis.binaries
    if b[0].lower() not in excluded_binaries
    and not b[0].lower().startswith("api-ms-win-")
]

refuse_strays(filtered_binaries, source_dir.parent, "Beamer.exe",
              named=audio_binaries + headless_binaries + screen_view_binaries)
use_rig_pointer(sys.argv[1:], analysis.pure, workpath)
python_archive = PYZ(analysis.pure)

executable = EXE(
    python_archive,
    analysis.scripts,
    filtered_binaries,
    analysis.datas,
    [],
    name="Beamer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # The bootloader expands this per user before Python starts. Keep lazy-loaded DLLs
    # outside %TEMP%, where a sign-in cleanup can delete them during extraction.
    runtime_tmpdir=r"%LOCALAPPDATA%\Beamer\Runtime",
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(source_dir / "Beamer.ico"),
    version=write_version_file(source_dir.parent, workpath, "Beamer", "Beamer"),
    # Default launches stay ordinary; administrator control needs explicit per-PC consent.
    uac_admin=False,
)

# Separate asInvoker entry point: a requireAdministrator executable cannot be started with the
# shell's Medium token (CreateProcess returns 740), even with a different command-line flag.
drop_analysis = Analysis(
    [str(source_dir / 'drop_helper_main.py')],
    pathex=[str(source_dir), str(source_dir.parent)],
    binaries=[], datas=[(str(source_dir / "Beamer.ico"), "."), (str(source_dir.parent / "VERSION"), ".")],
    hiddenimports=['win32timezone'],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['tkinter', 'numpy', 'cryptography', 'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtMultimedia'],
    noarchive=False,
)
drop_binaries = [b for b in drop_analysis.binaries if b[0].lower() not in excluded_binaries
                 and not b[0].lower().startswith('api-ms-win-')]
refuse_strays(drop_binaries, source_dir.parent, 'BeamerDropHelper.exe')
drop_executable = EXE(
    PYZ(drop_analysis.pure), drop_analysis.scripts,
    drop_binaries,
    drop_analysis.datas, [], name='BeamerDropHelper', console=False,
    upx=False, uac_admin=False, runtime_tmpdir=r"%LOCALAPPDATA%\Beamer\Runtime", icon=str(source_dir / 'Beamer.ico'),
    version=write_version_file(source_dir.parent, workpath, 'BeamerDropHelper', 'Beamer drop helper'),
)
