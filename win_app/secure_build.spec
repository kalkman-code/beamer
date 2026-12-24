from pathlib import Path
import runpy

source = Path(SPECPATH)
# Loaded by path, so tools/ never joins the analysis search path. workpath is PyInstaller's.
write_version_file = runpy.run_path(str(source.parent / "tools" / "windows_version_resource.py"))["write_version_file"]
refuse_strays = runpy.run_path(str(source.parent / "tools" / "packed_libraries.py"))["refuse_strays"]
analysis = Analysis(
    [str(source / "secure_worker.py")],
    pathex=[str(source), str(source.parent)],
    binaries=[], datas=[(str(source.parent / "VERSION"), ".")]
        + [(str(path), "locales") for path in (source.parent / "locales").glob("*.po")], hiddenimports=["nacl", "_cffi_backend"],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["PySide6", "PIL", "tkinter", "numpy"], noarchive=False,
)
refuse_strays(analysis.binaries, source.parent, "BeamerSecure.exe")
archive = PYZ(analysis.pure)
executable = EXE(
    archive, analysis.scripts, [], exclude_binaries=True,
    name="BeamerSecure", debug=False, strip=False, upx=False, console=True,
    uac_admin=False,
    version=write_version_file(source.parent, workpath, "BeamerSecure", "Beamer secure desktop worker"),
)
bundle = COLLECT(executable, analysis.binaries, analysis.datas,
                 strip=False, upx=False, name="BeamerSecure")
