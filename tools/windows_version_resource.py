"""Windows version resources for Beamer's PyInstaller executables.

The version is the repo-root VERSION file and the build number is the commit count, as on the Mac
(mac_app/build_dmg.sh), so neither is set by hand. ProductVersion is VERSION exactly: the update
helper compares it as text with the installer's ProductVersion and with the running app's VERSION.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess


_VERSION = re.compile(r'(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-(?:alpha|beta|rc|preview)\.\d{1,4})?', re.ASCII)
_BUILD = re.compile(r'[0-9]{1,5}', re.ASCII)
# English (United Kingdom), Unicode.
_LANGUAGE, _CODEPAGE = 0x0809, 1200
_PRERELEASE = 0x2


def build_number(project: Path) -> int:
    value = os.environ.get('BEAMER_BUILD')
    if not value:
        value = subprocess.run(['git', '-C', str(project), 'rev-list', '--count', 'HEAD'],
                               capture_output=True, text=True, check=True).stdout.strip()
    # Each part of a Windows file version is 16 bits.
    if not _BUILD.fullmatch(value) or not 0 < int(value) <= 0xFFFF:
        raise ValueError(f'The build number must be a whole number from 1 to 65535, not {value!r}')
    return int(value)


def version_text(project: Path, name: str, description: str) -> str:
    """PyInstaller's version file for <name>.exe, which it parses with its own VSVersionInfo."""
    project = Path(project)
    version = (project / 'VERSION').read_text(encoding='utf-8').strip()
    match = _VERSION.fullmatch(version)
    if match is None:
        raise ValueError(f'VERSION is not a Beamer release version: {version!r}')
    numbers = (*(int(part) for part in match.groups()), build_number(project))
    flags = _PRERELEASE if '-' in version else 0
    strings = {
        'CompanyName': 'Kalkman Code',
        'FileDescription': description,
        'FileVersion': '.'.join(map(str, numbers)),
        'InternalName': name,
        'OriginalFilename': name + '.exe',
        'ProductName': 'Beamer',
        'ProductVersion': version,
    }
    table = ',\n'.join(f'          StringStruct({key!r}, {value!r})' for key, value in strings.items())
    return (
        'VSVersionInfo(\n'
        f'  ffi=FixedFileInfo(filevers={numbers!r}, prodvers={numbers!r}, mask=0x3f, flags={flags:#x},\n'
        '    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),\n'
        '  kids=[\n'
        f"    StringFileInfo([StringTable('{_LANGUAGE:04X}{_CODEPAGE:04X}', [\n{table}])]),\n"
        f"    VarFileInfo([VarStruct('Translation', [{_LANGUAGE}, {_CODEPAGE}])])\n"
        '  ]\n'
        ')\n'
    )


def write_version_file(project: Path, output: Path, name: str, description: str) -> str:
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    path = output / f'version-{name}.txt'
    path.write_text(version_text(project, name, description), encoding='utf-8')
    return str(path)
