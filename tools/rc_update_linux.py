"""Update the one installed Beamer ref in its existing Flatpak installation.

Refuse ambiguous copies instead of deleting user choices or installing into another scope.
This command does not run Beamer and never falls back from update to install.
"""
import os
import subprocess

APP_ID = 'uk.co.kalkman.beamer'


def installed(run):
    answer = run(['flatpak', 'list', '--app', '--columns=application,arch,branch,installation'],
                 capture_output=True, text=True, check=True, env=dict(os.environ, LC_ALL='C'))
    matches = []
    for line in answer.stdout.splitlines():
        fields = line.split('\t')
        if fields[0] != APP_ID:
            continue
        if len(fields) != 4 or not all(fields):
            raise RuntimeError('Could not read the installed Beamer ref')
        matches.append(tuple(fields))
    return matches


def update_installed(*, run=subprocess.run):
    copies = installed(run)
    if len(copies) != 1:
        raise RuntimeError('Expected one installed Beamer ref; no applications were changed')
    app_id, arch, branch, scope = copies[0]
    option = {'user': '--user', 'system': '--system'}.get(scope, '--installation=' + scope)
    run(['flatpak', 'update', option, '--app', '--arch=' + arch, '--noninteractive',
         '--assumeyes', app_id + '//' + branch], check=True)
    if installed(run) != copies:
        raise RuntimeError('Installed Beamer refs changed during the update; inspect before retrying')


if __name__ == '__main__':
    update_installed()
