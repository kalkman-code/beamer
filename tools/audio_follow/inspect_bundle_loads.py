"""Run the build's signature-only load preflight; never execute bundled code or sign it."""

import argparse
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    args = parser.parse_args()
    mac = Path(__file__).resolve().parents[2] / 'mac_app'
    source = (mac / 'build_dmg.sh').read_text()
    functions = []
    for name in ('library_pair_loads', 'probe_loads'):
        marker = name + '() {'
        body = source.split(marker, 1)[1].split('\n}', 1)[0]
        functions.append(marker + body + '\n}\n')
    script = ''.join(functions).replace('.venv/bin/python3', '"$AUDIT_PYTHON"')
    script += '\nprobe_loads "$AUDIT_APP"\n'
    result = subprocess.run(['/bin/bash', '-c', script], env=dict(os.environ,
        SCRIPT_DIR=str(mac), AUDIT_APP=str(args.bundle.resolve()), AUDIT_PYTHON=sys.executable))
    print(f'Bundle library preflight: {"PASS" if result.returncode == 0 else "FAIL"}; {args.bundle}')
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
