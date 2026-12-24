"""Bundle architecture and deployment-target checks."""

import ast
import dis
import hashlib
import importlib.util
import os
import plistlib
from pathlib import Path
import re
import runpy
import sys
import subprocess
import shutil
import tempfile
from textwrap import dedent
from types import ModuleType
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dmg"))
import bundle_tools


FILE_SHIM = dedent('''\
    #!/bin/sh
    nul=0
    fail_on_error=0
    for option; do
        case "$option" in
            -0) nul=$((nul + 1)); shift;;
            -E) fail_on_error=1; shift;;
            -r) shift;;
            --) shift; break;;
            *) break;;
        esac
    done
    for path; do
        kind='Mach-O 64-bit executable'
        if [ "${FILE_ONLY_TEXT:-0}" = 1 ] || [ "${path##*/}" = Info.plist ]; then
            kind='XML document text'
        fi
        if [ "${path##*/}" = "${FILE_UNREADABLE_NAME:-}" ]; then
            [ "$fail_on_error" = 0 ] || exit 1
            kind='cannot open fixture file'
        fi
        if [ "$nul" -eq 2 ]; then
            printf '%s\\0%s\\0' "$path" "$kind"
        else
            printf '%s: %s\\n' "$path" "$kind"
        fi
    done
    ''')


class AudioSigningTests(unittest.TestCase):
    def test_entitlement_display_keeps_the_slice_when_falling_back_to_legacy_xml(self):
        binary = "/fixture/Beamer.app/Contents/MacOS/python"
        arguments = ["codesign", "-d", "--entitlements", "-", "--architecture", "x86_64"]
        xml = plistlib.dumps({"com.apple.security.cs.disable-library-validation": True})
        with patch.object(sys, "argv", ["bundle_tools.py", "entitlement-enabled", binary,
                                        "--architecture", "x86_64"]), patch.object(
            bundle_tools.subprocess, "run", side_effect=[
                subprocess.CalledProcessError(1, arguments),
                subprocess.CompletedProcess(arguments, 0, stdout=xml),
            ],
        ) as run:
            self.assertEqual(bundle_tools.main(), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [arguments + ["--xml", binary], arguments + [binary]])

    def test_signing_entitles_the_app_and_audio_executable_without_signing_anything(self):
        bash = (str(Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/bin/bash.exe')
                if sys.platform == 'win32' else shutil.which('bash'))
        if not bash or not Path(bash).is_file():
            self.skipTest('Bash is required for the production signing-plan fixture')
        mac = Path(__file__).resolve().parents[1]
        sign_source = (mac / 'sign_app.sh').read_text()
        source = (mac / 'build_dmg.sh').read_text()
        body = sign_source.split('sign_app() {', 1)[1].split('\n}', 1)[0]
        # External signing tools are replaced; only the production argument plan runs.
        function = 'sign_app() {' + body.replace('/usr/libexec/PlistBuddy', 'true') + '\n}\nsign_app "$SIGN_IDENTITY"\n'
        def shell_path(path):
            value = path.as_posix()
            return '/' + value[0].lower() + value[2:] if sys.platform == 'win32' else value
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, staging, commands = root / 'Beamer.app', root / 'stage', root / 'bin'
            staging.mkdir()
            commands.mkdir()
            (app / 'Contents/Frameworks/Python.framework/Versions/3.12').mkdir(parents=True)
            (app / 'Contents/Frameworks/libopus.0.dylib').touch()
            for name in ('python', 'beamer-audio'):
                path = app / 'Contents/MacOS' / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            trace = root / 'sign-arguments.txt'
            shims = {
                'file': FILE_SHIM,
                'codesign': '#!/bin/sh\nprintf "%s\\n" "$*" >> "$SIGN_TRACE"\n',
            }
            for name, text in shims.items():
                path = commands / name
                path.write_text(text)
                path.chmod(0o755)
            for identity, store in (('-', ''), ('Developer ID fixture', ''),
                                    ('Developer ID fixture', '/fixture/managed.keychain-db')):
                trace.write_text('')
                env = dict(os.environ, SIGN_TOOLS=shell_path(commands),
                    APP=shell_path(app), SCRIPT_DIR=shell_path(mac), STAGING_DIR=shell_path(staging),
                    STAGING=shell_path(staging),
                    SIGN_TRACE=shell_path(trace), SIGN_IDENTITY=identity, TIMESTAMP='--timestamp=none',
                    SIGNING_KEYCHAIN=store, BUNDLE_ID='uk.co.kalkman.beamer')
                subprocess.run([bash, '-c', 'export PATH="$SIGN_TOOLS:$PATH"\n' + function],
                    env=env, check=True, capture_output=True)
                signing_commands = trace.read_text().splitlines()
                audio = next(line for line in signing_commands
                             if line.endswith('/Contents/MacOS/beamer-audio'))
                for command in signing_commands:
                    self.assertEqual('--keychain' in command, bool(store))
                    if store:
                        self.assertIn('--keychain ' + store, command)
                # Local Network privacy finds the helper's grant by its signing identifier. Under any
                # other identifier its UDP sends fail with EHOSTUNREACH and macOS shows no prompt.
                self.assertIn('--identifier uk.co.kalkman.beamer ', audio,
                    'the audio helper must share the app identifier to use its Local Network grant')
                mic_key = 'com.apple.security.device.audio-input'
                self.assertIs(plistlib.loads((mac / 'entitlements.plist').read_bytes())[mic_key], True)
                for target in (app, app / 'Contents/MacOS/python', app / 'Contents/MacOS/beamer-audio'):
                    command = next(line for line in signing_commands if line.endswith(' ' + shell_path(target)))
                    self.assertIn('--entitlements ', command)
                    chosen = command.split('--entitlements ', 1)[1].split(' ', 1)[0]
                    if sys.platform == 'win32':
                        chosen = chosen[1] + ':' + chosen[2:]
                    grants = plistlib.loads(Path(chosen).read_bytes())
                    self.assertIs(grants.get(mic_key), True, target)
                    if target.name == 'beamer-audio':
                        expected = {mic_key: True}
                        if identity == '-':
                            expected['com.apple.security.cs.disable-library-validation'] = True
                        self.assertEqual(grants, expected)

            functions = ''
            for name in ('library_pair_loads', 'probe_loads'):
                marker = name + '() {'
                if marker in source:
                    functions += marker + source.split(marker, 1)[1].split('\n}', 1)[0] + '\n}\n'
            python = root / '.venv/bin/python3'
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\n'
                'case "$*" in *" --architecture x86_64") ;; *) exit 2;; esac\n'
                'for value in "$@"; do\n'
                'case "$value" in */MacOS/python) exit 0;;\n'
                '*/MacOS/beamer-audio) exit "$AUDIO_ENTITLEMENT_STATUS";; esac\ndone\nexit 1\n')
            python.chmod(0o755)
            (commands / 'codesign').write_text('#!/bin/sh\n'
                'if [ "$1" = --verify ]; then exit "$SIGN_VERIFY_STATUS"; fi\n'
                'case "$*" in *"--architecture x86_64 "*) ;; *) exit 2;; esac\n'
                'case "$*" in *libopus.0.dylib*) team="$LIBRARY_TEAM";; *) team="$SIGN_TEAM";; esac\n'
                'printf "TeamIdentifier=%s\\n" "$team" >&2\n')
            # The preflight now sits at the head of run_probe (e6f55fea2), where it uses
            # `return 1`; invoke the extracted guard inside a function so Bash 4+/5+ does not
            # fail with exit code 2 on a top-level `return`, and prove it returns early.
            marker = '\n    if ! probe_loads "$app" "$architecture"; then\n'
            preflight_guard = (
                marker
                + source.split(marker, 1)[1].split('\n    fi', 1)[0]
                + '\n    fi\n'
            )
            preflight = (
                'preflight() {\n'
                '    local app="$1" architecture="$2"\n'
                + preflight_guard
                + '    printf "probe-started\\n"\n'
                '}\n'
                'preflight "$APP" x86_64\n'
            )
            cases = (('1', 'not set', 'not set', '0', False, 1),
                     ('0', 'not set', 'not set', '0', False, 0),
                     ('1', 'TEAM', 'TEAM', '0', False, 0),
                     ('1', 'TEAM', 'OTHER', '0', False, 1),
                     ('0', 'not set', 'not set', '1', False, 1),
                     ('0', 'not set', 'not set', '0', True, 1))
            library = app / 'Contents/Frameworks/libopus.0.dylib'
            for audio_status, team, library_team, verified, missing, expected in cases:
                if missing:
                    library.unlink()
                else:
                    library.touch()
                env.update(AUDIO_ENTITLEMENT_STATUS=audio_status, SIGN_TEAM=team,
                    LIBRARY_TEAM=library_team, SIGN_VERIFY_STATUS=verified)
                checked = subprocess.run([bash, '-c', 'export PATH="$SIGN_TOOLS:$PATH"\n'
                    + functions + preflight], cwd=root, env=env, capture_output=True, text=True)
                self.assertEqual(checked.returncode, expected,
                    'unsafe audio must fail the preflight before any runtime probe runs')
                self.assertNotIn('return: can only', checked.stderr)
                if expected:
                    self.assertEqual(checked.stdout, '',
                        'unsafe audio must return before any runtime probe runs')
                    self.assertIn('The runtime probe was not run:', checked.stderr)
                else:
                    self.assertEqual(checked.stdout, 'probe-started\n')

            # A missing release probe stops the build before any probe could be skipped.
            guard = next(line for line in source.splitlines() if 'Required Mac release probes missing' in line)
            assignments = ''.join(line + '\n' for line in source.splitlines()
                                  if line.startswith(('PROBE="$PROJECT_DIR/', 'IMPORT_PROBE="$PROJECT_DIR/',
                                                      'LINK_PROBE="$PROJECT_DIR/')))
            project = root / 'project'
            (project / 'tools').mkdir(parents=True)
            probes = [project / 'tools' / line.split('/tools/', 1)[1].rstrip('"')
                      for line in assignments.splitlines()]
            self.assertEqual(len(probes), 3)
            for present, expected in (((), 1), (probes[:1], 1), (probes[1:], 1), (probes[:2], 1), (probes, 0)):
                for probe in probes:
                    if probe in present:
                        probe.touch()
                    elif probe.exists():
                        probe.unlink()
                checked = subprocess.run([bash, '-c', assignments + guard + '\nexit 0\n'], cwd=root,
                    env=dict(env, PROJECT_DIR=shell_path(project)), capture_output=True, text=True)
                self.assertEqual(checked.returncode, expected, [probe.name for probe in present])
                if expected:
                    self.assertIn('Required Mac release probes missing', checked.stderr)


class SignExistingTests(unittest.TestCase):
    identity = "Developer ID Application: Signing Fixture (FIXTURE123)"
    certificate = "Original Developer ID leaf fixture"
    bundle_id = "uk.co.kalkman.beamer"
    probe_id = "uk.co.kalkman.beamer.rosetta-probe"

    @property
    def fingerprint(self):
        return hashlib.sha1(self.certificate.encode()).hexdigest().upper()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mac = self.root / "mac_app"
        self.mac.mkdir()
        source = Path(__file__).resolve().parents[1]
        shutil.copy2(source / "build_dmg.sh", self.mac / "build_dmg.sh")
        shutil.copy2(source / "plist_check.py", self.mac / "plist_check.py")
        (self.root / "tools").mkdir()
        shutil.copy2(source.parent / "tools/run_folder.sh", self.root / "tools/run_folder.sh")
        self.runs = self.root / "run folders"
        self.runs.mkdir()
        signer = self.mac / "sign_app.sh"
        signer.write_text((source / "sign_app.sh").read_text().replace("/usr/libexec/PlistBuddy", "PlistBuddy"))
        signer.chmod(0o755)
        with (self.mac / "entitlements.plist").open("wb") as plist_file:
            plistlib.dump({}, plist_file)
        (self.mac / "dmg").mkdir()
        with (self.mac / "dmg/audio-adhoc.entitlements.plist").open("wb") as plist_file:
            plistlib.dump({}, plist_file)
        (self.root / "VERSION").write_text("1.6.0-test\n")
        self.app = self.root / "Beamer.app"
        contents = self.app / "Contents"
        (contents / "Frameworks/Python.framework/Versions/3.12").mkdir(parents=True)
        (contents / "MacOS/BeamerFinder.app/Contents/MacOS").mkdir(parents=True)
        with (contents / "Info.plist").open("wb") as plist_file:
            plistlib.dump({"CFBundleIdentifier": self.bundle_id}, plist_file)
        for relative in (
            "MacOS/Beamer", "MacOS/python", "MacOS/beamer-audio",
            "MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder",
            "Frameworks/Python.framework/Versions/3.12/Python", "Resources/ext.so",
        ):
            path = contents / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture")
            if relative != "Resources/ext.so":
                path.chmod(0o755)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.trace = self.root / "codesign.log"
        self.build_trace = self.root / "build.log"
        (self.root / "managed.keychain-db").write_text("fixture")
        tools = {
            "git": '#!/bin/sh\nprintf "git %s\\n" "$*" >> "$BUILD_TRACE"\ncase "$*" in *rev-list*) echo 42;; esac\n',
            "xcrun": '#!/bin/sh\nprintf "xcrun %s\\n" "$*" >> "$BUILD_TRACE"\n[ "$1" = stapler ]\n',
            "spctl": '#!/bin/sh\nprintf "spctl %s\\n" "$*" >> "$BUILD_TRACE"\n',
            # Use the same system interpreter as the other plist fixtures. The
            # isolated signing shell drops DYLD_FRAMEWORK_PATH, so relaunching
            # a relocated framework's sys.executable here can abort in dyld.
            "python3": '#!/bin/sh\nprintf "python3 %s\\n" "$*" >> "$BUILD_TRACE"\n'
                       'if [ "${2:-}" = "${PLIST_CHECK_SCRIPT:-}" ]; then '
                       'exec /usr/bin/python3 "$@"; fi\n'
                       'if [ -n "${PREFLIGHT_REWRITE_BUNDLE_ID:-}" ]; then '
                       '/usr/bin/python3 -c \'import os,plistlib; p=os.environ["APP"]+"/Contents/Info.plist"; d=plistlib.load(open(p,"rb")); d["CFBundleIdentifier"]=os.environ["PREFLIGHT_REWRITE_BUNDLE_ID"]; plistlib.dump(d,open(p,"wb"))\'; fi\n',
            "ditto": '#!/bin/sh\nexec cp -R "$1" "$2"\n',
            "PlistBuddy": dedent('''\
                #!/usr/bin/python3
                import plistlib
                import sys
                operation, path = sys.argv[2], sys.argv[3]
                with open(path, "rb") as source:
                    value = plistlib.load(source)
                if operation == "Print :CFBundleIdentifier":
                    identifier = value["CFBundleIdentifier"]
                    print(identifier.split("\\0", 1)[0] if isinstance(identifier, str) else identifier)
                elif operation.startswith("Set :CFBundleIdentifier "):
                    value["CFBundleIdentifier"] = operation.rsplit(" ", 1)[1]
                    with open(path, "wb") as destination:
                        plistlib.dump(value, destination)
                elif operation.endswith(" bool true"):
                    value[operation.split()[1][1:]] = True
                    with open(path, "wb") as destination:
                        plistlib.dump(value, destination)
                '''),
            "lipo": '#!/bin/sh\n[ "$1" = -archs ] || exit 9\n'
                    'printf "%s\\n" "${LAUNCHER_ARCHITECTURES:-arm64 x86_64}"\n',
            "security": '#!/bin/sh\nprintf "security %s\\n" "$*" >> "$BUILD_TRACE"\n'
                        'if [ -n "$SECURITY_STDERR" ]; then printf "%s\\n" "$SECURITY_STDERR" >&2; fi\n'
                        'if [ "${SECURITY_LOOKUP_FAIL:-0}" = 1 ]; then exit 1; fi\n'
                        'available="$IDENTITY_AVAILABLE"\n'
                        'certificate="$SIGN_CERTIFICATE"\n'
                        'if [ -f "$MAIN_APP.fixture-signature" ]; then\n'
                        '  certificate="${ROSETTA_CERTIFICATE:-$certificate}"\n'
                        'fi\n'
                        'if [ "${SECURITY_OUTPUT+x}" = x ]; then printf "%s\\n" "$SECURITY_OUTPUT"; '
                        'elif [ "$available" = 1 ]; then\n'
                        '  fingerprint=$(printf %s "$certificate" | shasum -a 1 | cut -d " " -f 1 | tr a-f A-F)\n'
                        '  printf \'  1) %s "%s"\\n     1 valid identities found\\n\' "$fingerprint" "$SIGN_IDENTITY"\n'
                        'else printf "     0 valid identities found\\n"; fi\n',
            "codesign": dedent('''\
                #!/bin/sh
                printf 'codesign %s\\n' "$*" >> "$BUILD_TRACE"
                sign_args="$*"
                for target; do :; done
                case "$target" in
                    */'Beamer Rosetta Probe.app'*) pass=probe;;
                    *) pass=main;;
                esac
                signature_file="$target.fixture-signature"
                certificate_file="$target.fixture-certificate"
                identifier_file="$target.fixture-identifier"
                command="$1"
                while [ "$#" -gt 1 ]; do
                    case "$1" in
                        --architecture) architecture="$2"; shift;;
                        --identifier) identifier="$2"; shift;;
                        --sign) selector="$2"; shift;;
                        --extract-certificates=*) prefix="${1#*=}";;
                        --dump-cms=*) cms="${1#*=}";;
                    esac
                    shift
                done
                if [ "$command" = -dv ] || { [ "$command" = -dvv ] && [ ! -f "$signature_file" ]; }; then
                    existing="$SIGNATURE_STATE"
                    certificate="$SIGN_CERTIFICATE"
                    if [ "$architecture" = x86_64 ]; then
                        existing="${INTEL_SIGNATURE_STATE:-$existing}"
                        certificate="${EXISTING_INTEL_CERTIFICATE:-$certificate}"
                    fi
                    case "$existing" in
                        adhoc) echo 'Signature=adhoc' >&2; exit 0;;
                        foreign) echo 'Authority=Different identity' >&2; exit 0;;
                        authority-suffix) echo "Authority=$SIGN_IDENTITY extra" >&2; exit 0;;
                        same-name)
                            echo "Authority=$SIGN_IDENTITY" >&2
                            if [ -n "$prefix" ] && [ "${EXISTING_LEAF_MISSING:-0}" != 1 ]; then
                                printf %s "$certificate" > "${prefix}0"
                            fi
                            exit 0;;
                        unsigned) echo 'code object is not signed at all' >&2; exit 1;;
                    esac
                fi
                case "$command" in
                    -dvv)
                        IFS= read -r signed_with < "$signature_file" || exit 8
                        IFS= read -r identifier < "$identifier_file" || exit 8
                        team=FIXTURE123
                        chain='Developer ID intermediate fixture'
                        if [ "$pass" = probe ]; then
                            team="${ROSETTA_TEAM:-$team}"
                            chain="${ROSETTA_CHAIN:-$chain}"
                            identifier="${ROSETTA_SIGNED_ID:-$identifier}"
                        elif [ -n "${FINAL_SIGNED_ID:-}" ]; then
                            identifier="$FINAL_SIGNED_ID"
                        fi
                        [ "$architecture" = x86_64 ] && team="${INTEL_TEAM:-$team}"
                        printf 'Identifier=%s\\n' "$identifier" >&2
                        if [ "$signed_with" = - ]; then
                            printf 'CodeDirectory v=20500 size=100 flags=0x10002(adhoc,runtime) hashes=1+1\\n' >&2
                            printf 'Signature=adhoc\\nTeamIdentifier=%s\\n' "${ADHOC_TEAM:-not set}" >&2
                            [ "${ADHOC_AUTHORITY:-0}" = 1 ] && printf 'Authority=Unexpected\\n' >&2
                            exit 0
                        fi
                        printf 'CodeDirectory v=20500 size=100 flags=0x10000(runtime) hashes=1+1\\n' >&2
                        [ "${FINAL_AUTHORITY_SUFFIX:-0}" = 1 ] && signed_with="$signed_with extra"
                        printf 'Signature size=100\\nAuthority=%s\\nAuthority=Fixture issuing authority\\nTeamIdentifier=%s\\n' \
                            "$signed_with" "$team" >&2
                        if [ -n "$prefix" ]; then
                            [ "${MISSING_LEAF:-}" = "$pass" ] && exit 0
                            [ "${FAILED_EXTRACTION:-}" = "$pass" ] && exit 9
                            if [ "$pass" = probe ] && [ -n "$ROSETTA_EMBEDDED_CERTIFICATE" ]; then
                                printf %s "$ROSETTA_EMBEDDED_CERTIFICATE" > "${prefix}0"
                            else
                                cp "$certificate_file" "${prefix}0" || exit 9
                            fi
                            [ "${MISSING_CHAIN:-}" = "$pass" ] || printf %s "$chain" > "${prefix}1"
                        fi
                        if [ -n "$cms" ] && [ "${MISSING_CMS:-}" != "$pass" ]; then
                            embedded_chain="$chain"
                            if [ "$pass" = probe ]; then embedded_chain="${ROSETTA_CMS_CHAIN:-$chain}"; fi
                            printf '%s\\n' "$(cat "$certificate_file")" "$embedded_chain" > "$cms"
                        fi
                        exit 0;;
                    --verify)
                        if [ "${target##*.}" = dmg ] && [ "$INVALID_DMG" = 1 ]; then exit 9; fi
                        exit 0;;
                esac
                [ -n "$selector" ] || exit 9
                if [ "${SIGN_DMG_FAIL:-0}" = 1 ] && [ "${target##*.}" = dmg ]; then
                    echo 'fixture DMG signing failed' >&2
                    exit 9
                fi
                if [ "$selector" != - ]; then
                    certificate="$SIGN_CERTIFICATE"
                    if [ "$pass" = probe ]; then
                        [ "${SIGN_ROSETTA_DEVELOPER_ID_FAIL:-0}" = 1 ] && exit 9
                        certificate="${ROSETTA_CERTIFICATE:-$certificate}"
                    fi
                    fingerprint=$(printf %s "$certificate" | shasum -a 1 | cut -d ' ' -f 1 | tr a-f A-F)
                    [ "$selector" = "$SIGN_IDENTITY" ] || [ "$selector" = "$fingerprint" ] || exit 9
                    if [ "${SIGN_DEVELOPER_ID_FAIL:-0}" = 1 ]; then
                        echo 'fixture Developer ID signing rejected by keychain' >&2
                        exit 9
                    fi
                fi
                printf '%s\\n' "$sign_args" >> "$SIGN_TRACE"
                case "$target" in
                    "$APP"|*/'Beamer Rosetta Probe.app')
                        printf '%s\\n' "$identifier" > "$identifier_file"
                        if [ "$selector" = - ]; then
                            printf '%s\\n' - > "$signature_file"
                        else
                            printf '%s\\n' "$SIGN_IDENTITY" > "$signature_file"
                            printf %s "$certificate" > "$certificate_file"
                        fi
                        if [ "$target" = "$APP" ] && [ -n "${SIGN_REWRITE_BUNDLE_ID:-}" ]; then
                            /usr/bin/python3 -c 'import os,plistlib; p=os.environ["APP"]+"/Contents/Info.plist"; d=plistlib.load(open(p,"rb")); d["CFBundleIdentifier"]=os.environ["SIGN_REWRITE_BUNDLE_ID"]; plistlib.dump(d,open(p,"wb"))'
                        fi;;
                esac
                '''),
            "openssl": dedent('''\
                #!/bin/sh
                [ "$1 $2 $3 $4 $6" = 'pkcs7 -inform DER -in -print_certs' ] || exit 9
                while IFS= read -r certificate; do
                    printf '%s\\n' '-----BEGIN CERTIFICATE-----'
                    printf %s "$certificate" | base64
                    printf '%s\\n' '-----END CERTIFICATE-----'
                done < "$5"
                '''),
            "file": FILE_SHIM,
        }
        for name, content in tools.items():
            path = self.bin / name
            path.write_text(content)
            path.chmod(0o755)

    def sign_env(self, *, signature="adhoc", identity_available=True, keychain=True, **extra_env):
        env = dict(PATH=f"{self.bin}:/usr/bin:/bin", APP=str(self.app), MAIN_APP=str(self.app),
                   HOME=str(self.home),
                   SIGN_TRACE=str(self.trace), BUILD_TRACE=str(self.build_trace),
                   SIGNATURE_STATE=signature, SIGN_IDENTITY=self.identity, SIGN_CERTIFICATE=self.certificate,
                   IDENTITY_AVAILABLE="1" if identity_available else "0",
                   BEAMER_SIGN_KEYCHAIN=str(self.root / "managed.keychain-db") if keychain else "",
                   BEAMER_SIGN_KEYCHAIN_IDENTITY=self.identity if keychain else "",
                   PLIST_CHECK_SCRIPT=str(self.mac / "plist_check.py"),
                   TMPDIR=str(self.root), BEAMER_RUN_ROOT=str(self.runs))
        env.update(extra_env)
        return env

    def run_sign(self, *arguments, preflight=False, **options):
        env = self.sign_env(**options)
        if preflight:
            preflight_script = self.root / "managed-preflight.py"
            preflight_script.write_text("fixture")
            env["BEAMER_SIGN_PREFLIGHT"] = str(preflight_script)
        return subprocess.run(["/bin/bash", str(self.mac / "sign_app.sh"), *arguments],
                              env=env, capture_output=True, text=True)

    def test_existing_adhoc_bundle_is_force_resigned_inside_out_without_building(self):
        result = self.run_sign(str(self.app), preflight=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.trace.read_text().splitlines()
        signed = [line for line in calls if "--sign" in line]
        self.assertEqual(len(signed), 8, (calls, self.build_trace.read_text()))
        self.assertTrue(all(f"--sign {self.fingerprint} " in line for line in signed))
        self.assertTrue(all("--force" in line and "--options runtime" in line for line in signed))
        self.assertTrue(all(f"--keychain {self.root / 'managed.keychain-db'}" in line for line in signed))
        self.assertEqual(sum(any(name in line for name in ("/MacOS/python", "/MacOS/beamer-audio",
            "/Contents/MacOS/BeamerFinder", "/Versions/3.12/Python", "/Resources/ext.so"))
            for line in signed[:5]), 5)
        self.assertIn("/Versions/3.12", signed[5])
        self.assertIn("BeamerFinder.app", signed[6])
        self.assertTrue(signed[7].endswith(str(self.app)))
        self.assertNotIn("xcrun", self.build_trace.read_text())
        self.assertIn("python3 -B", self.build_trace.read_text())

    def test_strict_signing_rejects_adhoc_identity_matching_a_hyphenated_certificate(self):
        result = self.run_sign(str(self.app), SIGN_IDENTITY="-",
            BEAMER_SIGN_KEYCHAIN_IDENTITY="-",
            SECURITY_OUTPUT='1) 0123456789ABCDEF "Developer-ID-Application: Fixture"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BEAMER_SIGN_KEYCHAIN_IDENTITY must name a Developer ID Application certificate", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_identity_lookup_requires_an_exact_certificate_name(self):
        result = self.run_sign(str(self.app), SECURITY_OUTPUT=
            f'1) {self.fingerprint} "{self.identity} Extra"\n     1 valid identities found')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("identity is unavailable", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_signing_refuses_an_ambiguous_or_malformed_exact_match(self):
        for identities in (f'1) {self.fingerprint} "{self.identity}"\n2) {"AB" * 20} "{self.identity}"',
                           f'1) invalid "{self.identity}"'):
            with self.subTest(identities=identities):
                result = self.run_sign(str(self.app), SECURITY_OUTPUT=identities,
                                       BEAMER_SIGN_EXISTING="0", BEAMER_SIGN_ALLOW_ADHOC="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ambiguous or unreadable certificate fingerprint", result.stderr)
                self.assertFalse(self.trace.exists())

    def test_unreadable_lookup_cannot_enable_adhoc_fallback(self):
        for lookup in ({"SECURITY_LOOKUP_FAIL": "1"}, {"SECURITY_OUTPUT": ""},
                       {"SECURITY_OUTPUT": "     1 valid identities found"}):
            with self.subTest(lookup=lookup):
                result = self.run_sign(str(self.app), BEAMER_SIGN_EXISTING="0",
                                       BEAMER_SIGN_ALLOW_ADHOC="1", **lookup)
                self.assertNotEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertIn("unable to read the signing identity lookup", result.stderr)
                self.assertFalse(self.trace.exists())

    def test_lookup_error_with_zero_identities_does_not_fall_back_to_adhoc(self):
        lookup_error = "security: fixture keychain lookup failed: errSecInternalComponent"
        result = self.run_sign(str(self.app), identity_available=False, SECURITY_STDERR=lookup_error,
                               BEAMER_SIGN_EXISTING="0", BEAMER_SIGN_ALLOW_ADHOC="1")
        self.assertFalse(self.trace.exists(), result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(lookup_error, result.stderr)

    def test_lookup_diagnostic_fails_even_when_an_identity_was_found(self):
        diagnostic = "security: fixture lookup warning"
        result = self.run_sign(str(self.app), SECURITY_STDERR=diagnostic, BEAMER_SIGN_EXISTING="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(diagnostic, result.stderr)
        self.assertFalse(self.trace.exists())

    def test_foreign_identity_is_refused_without_signing(self):
        result = self.run_sign(str(self.app), signature="foreign")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different identity", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_standalone_signer_checks_existing_intel_identity(self):
        result = self.run_sign(str(self.app), INTEL_SIGNATURE_STATE="foreign")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different identity (x86_64)", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_standalone_signer_accepts_a_thin_bundle_with_the_same_leaf(self):
        result = self.run_sign(str(self.app), signature="same-name", LAUNCHER_ARCHITECTURES="arm64")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_signer_verifies_the_signed_identifier_against_the_app_plist(self):
        result = self.run_sign(str(self.app), signature="unsigned",
                               BEAMER_SIGN_BUNDLE_ID="uk.co.kalkman.changed",
                               FINAL_SIGNED_ID="uk.co.kalkman.changed")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("wrong bundle identifier", result.stderr)
        signed_app = next(line for line in self.trace.read_text().splitlines()
                          if "--sign" in line and line.endswith(str(self.app)))
        self.assertIn(f"--identifier {self.bundle_id} ", signed_app)

    def test_final_verification_rejects_embedded_trailing_newline(self):
        result = self.run_sign(str(self.app), signature="unsigned",
                               SIGN_REWRITE_BUNDLE_ID=self.bundle_id + "\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bundle identifier", result.stderr)
        self.assertTrue(self.trace.exists(), "the final plist is checked after signing completes")

    def test_binary_plist_identifiers_reject_malformed_values_before_signing(self):
        malformed = (
            ("NUL", self.bundle_id + "\0suffix"),
            ("newline", self.bundle_id + "\nsuffix"),
            ("wrong type", 17),
            ("missing key", None),
        )
        for label, identifier in malformed:
            with self.subTest(label=label):
                self.trace.unlink(missing_ok=True)
                metadata = {} if label == "missing key" else {"CFBundleIdentifier": identifier}
                (self.app / "Contents/Info.plist").write_bytes(
                    plistlib.dumps(metadata, fmt=plistlib.FMT_BINARY))
                result = self.run_sign(str(self.app))
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("bundle identifier", result.stderr)
                self.assertFalse(self.trace.exists(), "malformed plist identifiers must fail before signing")

    def test_standalone_signer_cannot_select_the_rosetta_probe_identifier(self):
        with (self.app / "Contents/Info.plist").open("wb") as plist_file:
            plistlib.dump({"CFBundleIdentifier": self.probe_id}, plist_file)
        result = self.run_sign(str(self.app),
                               BEAMER_SIGN_EXPECTED_BUNDLE_ID=self.probe_id)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bundle identifier", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_managed_preflight_bundle_identifier_is_read_before_signing(self):
        result = self.run_sign(str(self.app), preflight=True,
                               PREFLIGHT_REWRITE_BUNDLE_ID="uk.co.kalkman.changed")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("bundle identifier", result.stderr)
        self.assertFalse(self.trace.exists(), "signing started after preflight changed the bundle identifier")

    def test_final_verification_reads_the_finished_bundle_plist(self):
        result = self.run_sign(str(self.app), signature="unsigned",
                               SIGN_REWRITE_BUNDLE_ID="uk.co.kalkman.changed")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("bundle identifier", result.stderr)

    def test_standalone_signer_refuses_same_name_but_different_intel_leaf(self):
        result = self.run_sign(str(self.app), signature="same-name",
                               EXISTING_INTEL_CERTIFICATE="Different leaf with the same authority")
        self.assertFalse(self.trace.exists(), result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("x86_64", result.stderr)
        self.assertIn("fingerprint", result.stderr)

    def test_standalone_signer_refuses_same_name_with_an_unreadable_leaf(self):
        result = self.run_sign(str(self.app), signature="same-name", EXISTING_LEAF_MISSING="1")
        self.assertFalse(self.trace.exists(), result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("fingerprint", result.stderr)

    def test_unsigned_bundle_is_signable_and_missing_identity_is_refused(self):
        result = self.run_sign(str(self.app), signature="unsigned")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.trace.unlink()
        result = self.run_sign(str(self.app), identity_available=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("identity is unavailable", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_managed_identity_requires_its_managed_keychain(self):
        result = self.run_sign(str(self.app), keychain=False, BEAMER_SIGN_EXISTING="0",
                               BEAMER_SIGN_KEYCHAIN_IDENTITY=self.identity)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("managed identity requires BEAMER_SIGN_KEYCHAIN", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_authority_must_match_the_complete_line(self):
        result = self.run_sign(str(self.app), signature="authority-suffix")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different identity", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_final_signature_authority_must_match_the_complete_line(self):
        result = self.run_sign(str(self.app), signature="unsigned", FINAL_AUTHORITY_SUFFIX="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("wrong identity", result.stderr)

    def test_missing_expected_binary_is_rejected_before_any_signing(self):
        for relative in (
            "MacOS/Beamer",
            "Frameworks/Python.framework/Versions/3.12/Python",
            "MacOS/python",
            "MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder",
            "MacOS/beamer-audio",
        ):
            with self.subTest(relative=relative):
                binary = self.app / "Contents" / relative
                self.trace.unlink(missing_ok=True)
                self.build_trace.unlink(missing_ok=True)
                binary.unlink()
                result = self.run_sign(str(self.app), BEAMER_SIGN_AUDIO_HELPER_REQUIRED="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("missing expected executable", result.stderr)
                self.assertFalse(self.trace.exists())
                binary.write_text("fixture")
                binary.chmod(0o755)

    def test_python_framework_library_need_not_be_executable(self):
        # py2app copies the framework's Python library without the executable bit.
        (self.app / "Contents/Frameworks/Python.framework/Versions/3.12/Python").chmod(0o644)
        result = self.run_sign(str(self.app), BEAMER_SIGN_EXISTING="0",
                               BEAMER_SIGN_AUDIO_HELPER_REQUIRED="0")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_audio_helper_is_optional_when_audio_follow_is_disabled(self):
        audio = self.app / "Contents/MacOS/beamer-audio"
        audio.unlink()
        result = self.run_sign(str(self.app), BEAMER_SIGN_EXISTING="0",
                               BEAMER_SIGN_AUDIO_HELPER_REQUIRED="0")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_strict_build_signing_failure_cannot_fall_back_to_adhoc(self):
        result = self.run_sign(str(self.app), signature="unsigned", BEAMER_SIGN_EXISTING="0",
                               SIGN_DEVELOPER_ID_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        calls = self.build_trace.read_text().splitlines()
        self.assertFalse(any("--sign -" in line for line in calls), calls)

    def test_local_build_signing_failure_cannot_fall_back_to_adhoc(self):
        result = self.run_sign(str(self.app), BEAMER_SIGN_EXISTING="0", BEAMER_SIGN_ALLOW_ADHOC="1",
                               SIGN_DEVELOPER_ID_FAIL="1")
        calls = self.build_trace.read_text().splitlines()
        self.assertTrue(any(f"--sign {self.fingerprint} " in line for line in calls), calls)
        self.assertFalse(any("--sign - " in line for line in calls), result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("fixture Developer ID signing rejected by keychain", result.stderr)

    def test_signing_passes_complete_nested_paths_when_parent_contains_a_colon(self):
        parent = self.root / "Builds: current [1]"
        parent.mkdir()
        self.app = self.app.rename(parent / self.app.name)
        result = self.run_sign(str(self.app), BEAMER_SIGN_AUDIO_HELPER_REQUIRED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.trace.read_text().splitlines()
        nested = ("MacOS/python", "MacOS/beamer-audio", "MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder",
                  "Frameworks/Python.framework/Versions/3.12/Python", "Resources/ext.so")
        missing = [path for path in nested if not any(line.endswith(f" {self.app / 'Contents' / path}")
                   for line in calls[:len(nested)])]
        self.assertEqual(missing, [], calls[:len(nested)])
        self.assertTrue(any("--entitlements" in line and line.endswith("/MacOS/python") for line in calls))
        self.assertTrue(any(f"--identifier {self.bundle_id}" in line and line.endswith("/MacOS/beamer-audio")
                            for line in calls))
        self.assertEqual(sum(line.endswith("/Contents/MacOS/Beamer") for line in calls), 0)

    def test_signer_requires_nested_mach_o_files(self):
        result = self.run_sign(str(self.app), FILE_ONLY_TEXT="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no nested Mach-O files to sign", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_unreadable_nested_file_stops_signing_before_mutation(self):
        result = self.run_sign(str(self.app), FILE_UNREADABLE_NAME="ext.so")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("unable to inspect nested files for signing", result.stderr)
        self.assertFalse(self.trace.exists())

    def run_rosetta_sign(self, *, release_dmg=False, app_only=False, **options):
        source = (self.mac / "build_dmg.sh").read_text()
        first = source[source.index("\n# Every build runs under the hardened runtime."):
                       source.index("\n# Imports and a real encrypted controller link")]
        probe = source[source.index('\nPROBE_APP="$STAGING_DIR/Beamer Rosetta Probe.app"'):
                       source.index("\nPROBE_FAILED=0")]
        # Exercise both signing calls without compiling or running either app bundle.
        script = "set -euo pipefail\nretire_probe_app() { :; }\n" + (first + ("" if app_only else probe)).replace(
            "/usr/libexec/PlistBuddy", "PlistBuddy")
        env = self.sign_env(SCRIPT_DIR=str(self.mac), STAGING_DIR=str(self.root),
                            RELEASE=str(int(release_dmg)), APP_ONLY=str(int(app_only)),
                            AUDIO_FOLLOW_BUILD="1", **options)
        if release_dmg:
            script += source[source.index("\n# The window a downloader sees:"):]
            (self.mac / "notarise.sh").write_text('#!/bin/sh\nprintf "notarise %s\\n" "$*" >> "$BUILD_TRACE"\n')
            dmgbuild = self.root / ".venv/bin/python3"
            dmgbuild.parent.mkdir(parents=True)
            dmgbuild.write_text('#!/bin/sh\n[ "$1 $2" = "-m dmgbuild" ] || exit 9\n'
                                'for output; do :; done\ntouch "$output"\n')
            dmgbuild.chmod(0o755)
            env.update(DMG=str(self.root / "Beamer.dmg"), VERSION="1.6.0-test", BEAMER_BUILD="42",
                       RELEASE_DIR=str(self.root / "release"), MAC_ZIP=str(self.root / "Beamer-mac.zip"))
            (self.root / "Beamer-mac.zip").write_text("fixture")
        return subprocess.run(["/bin/bash", "-c", script], cwd=self.root, env=env,
                              capture_output=True, text=True)

    def test_release_signs_the_dmg_with_the_verified_app_leaf(self):
        result = self.run_rosetta_sign(release_dmg=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = (self.root / "signed-with").read_text().splitlines()
        self.assertEqual(receipt[0], self.fingerprint)
        dmg_signs = [line for line in self.trace.read_text().splitlines() if line.endswith("/Beamer.dmg")]
        self.assertEqual(len(dmg_signs), 1, dmg_signs)
        self.assertIn(f"--sign {self.fingerprint} --timestamp ", dmg_signs[0])
        self.assertIn(f"--keychain {self.root / 'managed.keychain-db'} ", dmg_signs[0])
        trace = self.build_trace.read_text()
        checks = [line for line in trace.splitlines()
                  if line.startswith("codesign --verify") and line.endswith("/Beamer.dmg")]
        self.assertEqual(len(checks), 2)
        self.assertIn(f'certificate leaf = H"{self.fingerprint}"', checks[0])
        self.assertLess(trace.index(checks[0]), trace.index("notarise submit"))
        self.assertGreater(trace.rindex(checks[-1]), trace.index("notarise submit"))

    def test_invalid_image_signature_stops_before_notarisation(self):
        result = self.run_rosetta_sign(release_dmg=True, INVALID_DMG="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("notarise submit", self.build_trace.read_text())

    def test_release_dmg_sign_failure_stops_before_its_notary_submission(self):
        result = self.run_rosetta_sign(release_dmg=True, SIGN_DMG_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture DMG signing failed", result.stderr)
        self.assertIn(f"signing failed for {self.root / 'Beamer.dmg'}", result.stderr)
        calls = self.build_trace.read_text()
        self.assertIn(f"--sign {self.fingerprint} --timestamp {self.root / 'Beamer.dmg'}", calls)
        self.assertNotIn("notarise submit", calls)

    def test_local_gate_and_release_ignore_the_ordinary_adhoc_request(self):
        for mode in ({"app_only": True}, {"release_dmg": True}):
            with self.subTest(mode=mode):
                result = self.run_rosetta_sign(BEAMER_SIGN_IDENTITY="-", **mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((self.root / "signed-with").read_text().splitlines()[0], self.fingerprint)
                self.assertNotIn("--sign - ", self.trace.read_text())

    def test_local_gate_and_release_refuse_non_developer_id_managed_overrides(self):
        for mode in ({"app_only": True}, {"release_dmg": True}):
            with self.subTest(mode=mode):
                result = self.run_rosetta_sign(
                    SIGN_IDENTITY="Apple Development: Fixture", BEAMER_SIGN_KEYCHAIN_IDENTITY="Apple Development: Fixture",
                    **mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("signing requires a Developer ID Application certificate", result.stderr)
                self.assertFalse(self.trace.exists())

    def test_default_local_build_refuses_a_zero_identity_count(self):
        result = self.run_rosetta_sign(identity_available=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("signing identity is unavailable", result.stderr)
        self.assertFalse(self.trace.exists())
        self.assertFalse((self.root / "signed-with").exists())

    def test_rosetta_probe_cannot_fall_back_after_developer_id_signing(self):
        result = self.run_rosetta_sign(SIGN_ROSETTA_DEVELOPER_ID_FAIL="1")
        self.assertEqual((self.root / "signed-with").read_text().splitlines()[0], self.fingerprint)
        probe_calls = [line for line in self.build_trace.read_text().splitlines()
                       if "Beamer Rosetta Probe.app" in line and "--sign" in line]
        self.assertTrue(any(f"--sign {self.fingerprint} " in line for line in probe_calls), probe_calls)
        self.assertFalse(any("--sign - " in line for line in probe_calls),
                         "Rosetta probe attempted ad hoc signing after Developer ID failed")
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_rosetta_probe_rejects_a_renewed_certificate_with_the_same_name(self):
        result = self.run_rosetta_sign(ROSETTA_CERTIFICATE="Renewed Developer ID leaf fixture")
        main_certificate = self.root / "Beamer.app.fixture-certificate"
        self.assertEqual(main_certificate.read_text(), self.certificate)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse((self.root / "Beamer Rosetta Probe.app.fixture-certificate").exists())

    def test_both_passes_use_one_fingerprint_and_verify_both_slices(self):
        result = self.run_rosetta_sign()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = (self.root / "signed-with").read_text().splitlines()
        self.assertEqual(receipt[0], self.fingerprint)
        self.assertEqual(receipt[-2], hashlib.sha256(self.certificate.encode()).hexdigest())
        self.assertEqual((self.root / "Beamer Rosetta Probe.app.fixture-identifier").read_text().strip(), self.probe_id)
        self.assertEqual((self.root / "Beamer.app.fixture-identifier").read_text().strip(), self.bundle_id)
        signed = self.trace.read_text().splitlines()
        self.assertEqual(len(signed), 16)
        self.assertTrue(all(f"--sign {self.fingerprint} " in line for line in signed))
        calls = self.build_trace.read_text().splitlines()
        self.assertEqual(sum(line.startswith("security find-identity") for line in calls), 1)
        for app in ("Beamer.app", "Beamer Rosetta Probe.app"):
            self.assertTrue(any("--verify --deep --strict --all-architectures" in line and line.endswith(app)
                                for line in calls))
            for architecture in ("arm64", "x86_64"):
                self.assertTrue(any(f"-dvv --architecture {architecture} --extract-certificates=" in line
                                    and line.endswith(app) for line in calls))

    def test_probe_checks_the_embedded_leaf_even_when_signing_took_the_right_selector(self):
        result = self.run_rosetta_sign(ROSETTA_EMBEDDED_CERTIFICATE="Wrong certificate with the same common name")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("signing certificate fingerprint changed", result.stderr)

    def test_pinned_signer_rejects_absent_or_incomplete_original_evidence(self):
        receipt = self.root / "unverified-receipt"
        missing = self.run_sign("--sign-like", str(receipt), str(self.app), BEAMER_SIGN_EXISTING="0")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("unable to read the original signing result", missing.stderr)
        self.assertFalse(self.trace.exists())
        receipt.write_text(self.fingerprint + "\n")
        with (self.app / "Contents/Info.plist").open("wb") as plist_file:
            plistlib.dump({"CFBundleIdentifier": self.probe_id}, plist_file)
        incomplete = self.run_sign("--sign-like", str(receipt), str(self.app), BEAMER_SIGN_EXISTING="0")
        self.assertNotEqual(incomplete.returncode, 0)
        self.assertIn("signing identity differs", incomplete.stderr)

    def test_pinned_adhoc_signature_requires_an_explicit_adhoc_request(self):
        receipt = self.root / "adhoc-receipt"
        receipt.write_text("-\nnot set\n0x10002(adhoc,runtime)\n")
        with (self.app / "Contents/Info.plist").open("wb") as plist_file:
            plistlib.dump({"CFBundleIdentifier": self.probe_id}, plist_file)
        result = self.run_sign("--sign-like", str(receipt), str(self.app), BEAMER_SIGN_EXISTING="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match the requested signing mode", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_unreadable_leaf_fails_in_each_pass_without_fallback(self):
        for option in ("MISSING_LEAF", "FAILED_EXTRACTION"):
            for signing_pass in ("main", "probe"):
                with self.subTest(option=option, signing_pass=signing_pass):
                    result = self.run_rosetta_sign(**{option: signing_pass})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("unable to read the sign", result.stderr)
                    self.assertNotIn("--sign - ", self.trace.read_text())
                    self.assertEqual((self.root / "signed-with").exists(), signing_pass == "probe")
                    (self.root / "signed-with").unlink(missing_ok=True)
                    shutil.rmtree(self.root / "Beamer Rosetta Probe.app", ignore_errors=True)

    def test_probe_rejects_a_different_team_chain_or_identifier(self):
        for options, error in (
            ({"ROSETTA_TEAM": "OTHERTEAM1"}, "signing identity differs"),
            ({"ROSETTA_CHAIN": "Same issuing authority name with new certificate"}, "signing identity differs"),
            ({"ROSETTA_CMS_CHAIN": "A different embedded intermediate"}, "signing identity differs"),
            ({"MISSING_CHAIN": "probe"}, "unable to read the complete signing certificate chain"),
            ({"MISSING_CMS": "probe"}, "unable to read the certificates embedded in the signature"),
            ({"ROSETTA_SIGNED_ID": self.bundle_id}, "wrong bundle identifier"),
        ):
            with self.subTest(options=options):
                result = self.run_rosetta_sign(**options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                shutil.rmtree(self.root / "Beamer Rosetta Probe.app", ignore_errors=True)

    def test_build_checks_the_intel_signature_and_requires_both_slices(self):
        missing = self.run_rosetta_sign(LAUNCHER_ARCHITECTURES="arm64")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("requires an arm64 and x86_64 launcher", missing.stderr)
        self.assertFalse(self.trace.exists())
        wrong_team = self.run_rosetta_sign(INTEL_TEAM="OTHERTEAM1")
        self.assertNotEqual(wrong_team.returncode, 0)
        self.assertIn("signing identity differs", wrong_team.stderr)
        self.assertIn("x86_64", wrong_team.stderr)

    def test_build_ignores_the_legacy_bundle_identifier_override(self):
        result = self.run_rosetta_sign(BEAMER_SIGN_BUNDLE_ID=self.probe_id)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "Beamer.app.fixture-identifier").read_text().strip(), self.bundle_id)

    def test_build_rejects_malformed_binary_bundle_identifiers_before_signing(self):
        malformed = (
            self.bundle_id + "\0suffix",
            self.bundle_id + "\nsuffix",
            17,
            None,
        )
        for identifier in malformed:
            with self.subTest(identifier=repr(identifier)):
                self.trace.unlink(missing_ok=True)
                metadata = {} if identifier is None else {"CFBundleIdentifier": identifier}
                (self.app / "Contents/Info.plist").write_bytes(
                    plistlib.dumps(metadata, fmt=plistlib.FMT_BINARY))
                result = self.run_rosetta_sign(app_only=True)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("bundle identifier", result.stderr)
                self.assertFalse(self.trace.exists())

    def _set_dev_bundle_plist(self):
        with (self.app / "Contents/Info.plist").open("wb") as plist_file:
            plistlib.dump({
                "CFBundleIdentifier": "uk.co.kalkman.beamer.dev",
                "CFBundleName": "Beamer Dev",
                "CFBundleDisplayName": "Beamer Dev",
            }, plist_file)

    def test_explicit_adhoc_build_and_rosetta_probe_skip_identity_lookup(self):
        self._set_dev_bundle_plist()
        result = self.run_rosetta_sign(BEAMER_SIGN_IDENTITY="-")
        self.assertEqual((self.root / "signed-with").read_text().splitlines()[0], "-")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "Beamer.app.fixture-identifier").read_text().strip(),
                         "uk.co.kalkman.beamer.dev")
        signature = self.root / "Beamer Rosetta Probe.app.fixture-signature"
        self.assertEqual(signature.read_text().strip(), "-")
        probe_calls = [line for line in self.trace.read_text().splitlines()
                       if "Beamer Rosetta Probe.app" in line]
        self.assertTrue(probe_calls and all("--sign - " in line for line in probe_calls), probe_calls)
        self.assertNotIn("--extract-certificates", self.build_trace.read_text())
        self.assertNotIn("security find-identity", self.build_trace.read_text())
        self.assertNotIn("--keychain", self.trace.read_text())

    def test_adhoc_and_self_signed_builds_refuse_release_bundle_id(self):
        for identity in ("-", "Beamer Self Signed"):
            with self.subTest(identity=identity):
                self.trace.unlink(missing_ok=True)
                result = self.run_rosetta_sign(BEAMER_SIGN_IDENTITY=identity)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("uk.co.kalkman.beamer.dev", result.stderr)
                self.assertFalse(self.trace.exists())

    def test_adhoc_signature_must_have_no_team_or_authority(self):
        self._set_dev_bundle_plist()
        for options in ({"ADHOC_TEAM": "OTHERTEAM1"}, {"ADHOC_AUTHORITY": "1"}):
            with self.subTest(options=options):
                result = self.run_rosetta_sign(BEAMER_SIGN_IDENTITY="-", **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("expected ad hoc", result.stderr)
                self.assertFalse((self.root / "signed-with").exists())

    def test_argument_bundle_and_store_refusals(self):
        self.assertNotEqual(self.run_sign().returncode, 0)
        self.assertNotEqual(self.run_sign(str(self.app), "extra").returncode, 0)
        invalid = self.run_sign(str(self.root / "not-an-app"), preflight=True)
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("not a Beamer.app bundle", invalid.stderr)
        self.assertFalse(self.build_trace.exists())
        no_store = self.run_sign(str(self.app), keychain=False)
        self.assertNotEqual(no_store.returncode, 0)
        self.assertIn("BEAMER_SIGN_KEYCHAIN is required", no_store.stderr)
        self.assertFalse(self.trace.exists())

    def test_invalid_existing_mode_is_refused_without_signing(self):
        result = self.run_sign(str(self.app), signature="foreign", BEAMER_SIGN_EXISTING="typo")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BEAMER_SIGN_EXISTING must be 0 or 1", result.stderr)
        self.assertFalse(self.trace.exists())

    def test_mac_build_and_signing_scripts_delete_nothing(self):
        mac = Path(__file__).resolve().parents[1]
        tools = mac.parent / "tools"
        scripts = [*mac.glob("*.sh"), mac / "Install-Beamer-Mac.command", tools / "run_folder.sh",
                   tools / "replace_mac_app.sh", tools / "rc_install_mac.sh", tools / "rc_rollback_mac.sh",
                   tools / "mac_probe_signed.sh", tools / "sign_windows_from_mac.sh"]
        for script in scripts:
            for line in script.read_text().splitlines():
                if not line.lstrip().startswith("#"):
                    self.assertIsNone(re.search(r"(?<![\w-])(?:rm|rmdir|unlink)\s|\s-delete\b", line),
                                      f"{script.name}: {line}")

    def test_each_signing_run_keeps_its_own_finished_folder(self):
        for expected in (1, 2):
            result = self.run_sign(str(self.app))
            self.assertEqual(result.returncode, 0, result.stderr)
            folders = sorted(self.runs.glob("*-beamer-sign-*"))
            self.assertEqual(len(folders), expected)
        self.assertEqual({(folder / "job-status.md").read_text() for folder in folders}, {"DONE\n"})


class BundleAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = Path(self.temp.name) / "Beamer.app"
        contents = self.app / "Contents"
        binary = contents / "MacOS" / "beamer-audio"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"\xcf\xfa\xed\xfe")
        with (contents / "Info.plist").open("wb") as target:
            plistlib.dump({"LSMinimumSystemVersion": "13.0",
                           "LSMinimumSystemVersionByArchitecture": {
                               "arm64": "13.0", "x86_64": "13.0"}}, target)

    def audit(self, minimum):
        def output(command):
            if command[0] == "lipo":
                return "arm64 x86_64"
            return ("Load command 0\n cmd LC_BUILD_VERSION\n platform MACOS\n"
                    f" minos {minimum}\n sdk 27.0\n")

        with patch.object(bundle_tools, "command_output", side_effect=output):
            return bundle_tools.audit_bundle(self.app)

    def test_audio_helper_target_is_bounded_by_its_runtime_gate(self):
        count, errors = self.audit("14.2")
        self.assertEqual(count, 1)
        self.assertEqual(errors, [])

    def test_other_or_newer_native_targets_still_fail(self):
        _, errors = self.audit("14.3")
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("above target 13.0" in error for error in errors))


class BundledBytecodeTests(unittest.TestCase):
    """beta.30 shipped four modules compiled by Python 3.9 inside a 3.12 bundle: zipimport refuses
    them only when first imported, which was inside the settings window's construction."""

    def make_bundle(self, members):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = Path(temp.name) / "Beamer.app"
        archive = app / "Contents" / "Resources" / "lib" / "python312.zip"
        archive.parent.mkdir(parents=True)
        with zipfile.ZipFile(archive, "w") as out:
            for name, magic in members.items():
                out.writestr(name, magic + b"\0" * 12)
        return app

    @unittest.skipUnless(sys.platform == "darwin", "Mac packaging uses BSD sed")
    def test_build_omits_dependency_test_data_and_keeps_runtime_modules(self):
        app = self.make_bundle({"test/certdata/sample.pem": b"fixture",
                                "setuptools/tests/main.c": b"fixture",
                                "setuptools/_distutils/tests/extension.c": b"fixture",
                                "core/pairing.pyc": importlib.util.MAGIC_NUMBER})
        lib = app / "Contents/Resources/lib"
        package = lib / "python3.12/setuptools"
        for tests in (package / "tests", package / "_distutils/tests"):
            tests.mkdir(parents=True)
            (tests / "fixture.py").write_text("pass")
        installer = package / "_distutils/command/install.py"
        installer.parent.mkdir()
        installer.write_text("# set base categor(y|ies)\nvalue = 1\n")
        (app.parent / "removed").mkdir()
        script = (Path(__file__).resolve().parents[1] / "build_dmg.sh").read_text()
        start = script.index('REMOVED_COUNT=0\nset_aside() {')
        stop = script.index('.venv/bin/python3', start)
        subprocess.run(["/bin/bash", "-eu", "-c", script[start:stop]], check=True,
                       env=dict(os.environ, APP=str(app), REMOVED_DIR=str(app.parent / "removed")))
        self.assertEqual(len(list((app.parent / "removed").glob("*-tests"))), 2)
        self.assertFalse((package / "tests").exists())
        self.assertFalse((package / "_distutils/tests").exists())
        self.assertEqual(installer.read_text(), "# set base categories\nvalue = 1\n")
        with zipfile.ZipFile(lib / "python312.zip") as archive:
            self.assertEqual(archive.namelist(), ["core/pairing.pyc"])

    def test_a_module_compiled_by_another_python_is_named(self):
        # Xcode runs these fixtures on 3.9, the bundle builder on 3.12.
        # Use the other interpreter's header so the mixed archive stays mixed.
        python39, python312 = b"a\r\r\n", b"\xcb\r\r\n"
        foreign = python312 if importlib.util.MAGIC_NUMBER == python39 else python39
        app = self.make_bundle({"widgets.pyc": importlib.util.MAGIC_NUMBER,
                                "grouped_input_pages.pyc": foreign})
        self.assertEqual(bundle_tools.foreign_bytecode(app),
                         ["Contents/Resources/lib/python312.zip:grouped_input_pages.pyc"])

    def test_a_bundle_compiled_by_one_python_passes(self):
        app = self.make_bundle({"widgets.pyc": importlib.util.MAGIC_NUMBER})
        self.assertEqual(bundle_tools.foreign_bytecode(app), [])

    def test_the_build_runs_the_check_on_the_whole_bundle(self):
        script = (Path(__file__).resolve().parents[1] / "build_dmg.sh").read_text()
        self.assertIn('bundle_tools.py" bytecode-magic "$APP"', script)


class DeclaredModulesTests(unittest.TestCase):
    def test_every_declared_module_is_also_forced_into_the_bundle(self):
        # py2app ignores py_modules; only `includes` puts a module it cannot see being imported
        # (grouped_settings loads the grouped pages by name) into the zip.
        tree = ast.parse((Path(__file__).resolve().parents[1] / "setup.py").read_text())
        setup_call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                          and getattr(node.func, "id", "") == "setup")
        py_modules = next(keyword.value for keyword in setup_call.keywords if keyword.arg == "py_modules")
        self.assertEqual(ast.unparse(py_modules), "MODULES")
        includes = next(node for node in ast.walk(setup_call) if isinstance(node, ast.Constant)
                        and node.value == "includes")
        options = next(node for node in ast.walk(setup_call) if isinstance(node, ast.Dict)
                       and includes in node.keys)
        value = options.values[options.keys.index(includes)]
        self.assertIn("MODULES", {node.id for node in ast.walk(value) if isinstance(node, ast.Name)})


class DeclaredLocalizationsTests(unittest.TestCase):
    def _run_setup(self):
        captured = {}
        setuptools_mod = ModuleType("setuptools")
        setuptools_mod.setup = lambda **kwargs: captured.update(kwargs)
        py2app_mod = ModuleType("py2app")
        py2app_build_mod = ModuleType("py2app.build_app")
        py2app_build_mod.py2app = type("py2app", (), {})
        py2app_mod.build_app = py2app_build_mod

        setup_path = Path(__file__).resolve().parents[1] / "setup.py"
        original_sys_path = list(sys.path)
        try:
            with patch.dict(sys.modules, {
                "setuptools": setuptools_mod,
                "py2app": py2app_mod,
                "py2app.build_app": py2app_build_mod,
            }):
                namespace = runpy.run_path(str(setup_path))
        finally:
            sys.path[:] = original_sys_path
        return namespace, captured

    def test_cfbundle_localizations_matches_shipped_catalogues(self):
        _, captured = self._run_setup()
        repo_root = Path(__file__).resolve().parents[2]
        locales_dir = repo_root / "locales"
        expected = ["en", *sorted({path.stem.replace("_", "-") for path in locales_dir.glob("*.po")} - {"en"})]

        declared = captured["options"]["py2app"]["plist"]["CFBundleLocalizations"]
        self.assertEqual(declared, expected)
        self.assertEqual(len(declared), len(set(declared)))
        self.assertTrue({"ru", "es", "pt-BR", "zh-Hans", "tr"} <= set(declared))
        self.assertTrue(all("_" not in code for code in declared))

        from core.i18n import LANGUAGES
        written = plistlib.loads(plistlib.dumps({"CFBundleLocalizations": declared}))
        self.assertEqual(set(written["CFBundleLocalizations"]), {code.replace("_", "-") for code in LANGUAGES})

    def test_bundle_localizations_derives_from_catalogue_directory(self):
        namespace, _ = self._run_setup()
        bundle_localizations = namespace["bundle_localizations"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in (
                "fr.po", "pt_BR.po", "pt-BR.po", "zh_Hans.po", "en.po",
                "beamer.pot", "GLOSSARY-fr.md",
            ):
                (root / name).write_text("", encoding="utf-8")
            self.assertEqual(bundle_localizations(root), ["en", "fr", "pt-BR", "zh-Hans"])
            self.assertEqual(bundle_localizations(root).count("pt-BR"), 1)

    def test_dev_sign_identity_uses_dev_bundle_id_and_name(self):
        cases = (
            ("", "uk.co.kalkman.beamer", "Beamer"),
            ("Developer ID Application: Toby Kalkman (YNL35YT683)", "uk.co.kalkman.beamer", "Beamer"),
            ("-", "uk.co.kalkman.beamer.dev", "Beamer Dev"),
            ("Beamer Self Signed", "uk.co.kalkman.beamer.dev", "Beamer Dev"),
            ("Apple Development: Toby Kalkman", "uk.co.kalkman.beamer.dev", "Beamer Dev"),
        )
        for identity, expected_id, expected_name in cases:
            with self.subTest(identity=identity):
                with patch.dict(os.environ, {"BEAMER_SIGN_IDENTITY": identity, "BEAMER_DEV_BUILD": "0"}):
                    _, captured = self._run_setup()
                plist = captured["options"]["py2app"]["plist"]
                self.assertEqual(plist["CFBundleIdentifier"], expected_id)
                self.assertEqual(plist["CFBundleName"], expected_name)
                self.assertEqual(plist["CFBundleDisplayName"], expected_name)


class ToolchainJobCountTests(unittest.TestCase):
    def _run_jobs_fallback(self, getconf_body):
        script = (Path(__file__).resolve().parents[1] / "toolchain.sh").read_text()
        lines = script.splitlines()
        start = next(index for index, line in enumerate(lines) if line.startswith("JOBS="))
        case_index = next(
            index for index in range(start + 1, len(lines))
            if lines[index].startswith('case "$JOBS" in')
        )
        end = next(
            index for index in range(case_index, len(lines))
            if lines[index].rstrip().endswith("esac")
        )
        snippet = "\n".join(lines[start:end + 1])
        source = (
            "sysctl() { return 1; }\n"
            f"getconf() {{ {getconf_body}; }}\n"
            f"{snippet}\n"
            "printf '%s\\n' \"$JOBS\"\n"
        )
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("Bash is required for the toolchain fallback fixture")
        result = subprocess.run([bash, "-c", source], check=True, capture_output=True, text=True)
        return result.stdout.strip()

    def test_denied_sysctl_uses_getconf_then_defaults_to_eight(self):
        self.assertEqual(self._run_jobs_fallback("printf '12\\n'"), "12")
        self.assertEqual(self._run_jobs_fallback("return 127"), "8")


class BundledVersionTests(unittest.TestCase):
    def test_version_lookup_keeps_core_in_module_discovery(self):
        from core.app_version import read_app_version

        # py2app promotes any package with a global __file__ read to a whole-directory copy.
        loads = {instruction.argval for instruction in dis.get_instructions(read_app_version)
                 if instruction.opname in {"LOAD_NAME", "LOAD_GLOBAL"}}
        self.assertNotIn("__file__", loads)

    def test_version_is_read_from_bundle_resources(self):
        from core.app_version import read_app_version

        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "VERSION").write_text("1.6.0-test\n", encoding="utf-8")
            with (patch.object(sys, "frozen", "macosx_app", create=True),
                  patch.dict(os.environ, {"RESOURCEPATH": directory})):
                self.assertEqual(read_app_version(), "1.6.0-test")


if __name__ == "__main__":
    unittest.main()
