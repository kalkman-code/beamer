from pathlib import Path

source = Path(SPECPATH)
analysis = Analysis([str(source / 'node_entry.py')], pathex=[str(source), str(source.parent)],
    binaries=[], datas=[(str(source / 'Beamer.ico'), '.')],
    hiddenimports=['nacl', '_cffi_backend', 'core.node_qualification'],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['kvm_bridge_win', 'sender', 'capture_win', 'app_config', 'machines_win', 'design_studio',
              'tkinter', 'numpy', 'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtMultimedia'],
    noarchive=False)
archive = PYZ(analysis.pure)
executable = EXE(archive, analysis.scripts, analysis.binaries, analysis.datas, [], name='BeamerNode',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False, console=False,
    disable_windowed_traceback=False, argv_emulation=False, target_arch=None, codesign_identity=None,
    entitlements_file=None, icon=str(source / 'Beamer.ico'), uac_admin=False)
