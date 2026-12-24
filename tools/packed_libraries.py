
import os
from pathlib import Path
import sys


class StrayLibraryError(SystemExit):
    pass


def allowed_roots(project):
    windows = os.environ.get('SystemRoot') or os.environ.get('windir')
    return [Path(root) for root in (sys.prefix, sys.base_prefix, project, windows) if root]


def _real(path):
    return os.path.normcase(os.path.realpath(path))


def _inside(path, roots):
    return any(_real(path).startswith(_real(root).rstrip('\\/') + os.sep) for root in roots)


def refuse_strays(binaries, project, executable, named=(), roots=None):
    roots = allowed_roots(project) if roots is None else roots
    named = {_real(source) for source, _folder in named}
    strays = sorted((name, source) for name, source, *_ in binaries if _real(source) not in named and not _inside(source, roots))
    if strays:
        raise StrayLibraryError(
            f'{executable} would pack {len(strays)} file(s) from outside the Python environment, the repo and Windows:\n'
            + ''.join(f'  {name} from {source}\n' for name, source in strays)
            + 'The build has stopped. Another program on PATH, such as Git Bash, supplied them. '
              'Start the build from PowerShell without that folder on PATH.')
