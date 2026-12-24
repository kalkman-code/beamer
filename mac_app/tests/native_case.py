"""Fresh AppKit ownership for a native case, with its real unittest outcomes retained."""
import hashlib
import inspect
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def birth(pid):
    return subprocess.check_output(
        ['/bin/ps', '-p', str(pid), '-o', 'ppid=', '-o', 'lstart='],
        text=True, timeout=15).strip()


def reports():
    folder = Path(pwd.getpwuid(os.getuid()).pw_dir) / 'Library/Logs/DiagnosticReports'
    return {str(p) for p in folder.iterdir() if p.is_file()} if folder.exists() else set()


def newest(files):
    times = []
    for file in files:
        try:
            times.append((Path(file).stat().st_mtime, file))
        except FileNotFoundError:
            continue
    return max(times, default=(None, None))[1]


def report_owner(filename):
    file = Path(filename)
    candidates = [file, file.with_name(file.name.lstrip('.'))]
    for _attempt in range(20):
        for candidate in candidates:
            try:
                text = candidate.read_text()
                owner = json.loads(text.split('\n', 1)[1])
                return {'file': str(candidate), 'sha256': hashlib.sha256(text.encode()).hexdigest(),
                        **{key: owner.get(key) for key in ('pid', 'parentPid', 'procName', 'procPath',
                           'procLaunch', 'coalitionName', 'codeSigningID', 'responsibleProc')}}
            except (OSError, ValueError, IndexError):
                continue
        time.sleep(0.1)
    raise RuntimeError(f'DiagnosticReport did not finish its atomic write: {filename}')


class RemoteSubTest:
    failureException = AssertionError

    def __init__(self, name):
        self.name = name

    def id(self):
        return self.name

    def __str__(self):
        return self.name

    def shortDescription(self):
        return None


def remote_error(text, failure):
    kind = AssertionError if failure else RuntimeError
    return kind, kind(text), None


def replay(case, result, data):
    for kind, failure in (('failures', True), ('errors', False)):
        for name, detail in data[kind]:
            error = remote_error(detail, failure)
            if name.startswith(case.id() + ' '):
                result.addSubTest(case, RemoteSubTest(name), error)
            else:
                (result.addFailure if failure else result.addError)(case, error)
    for name, reason in data['skipped']:
        result.addSkip(case if name == case.id() else RemoteSubTest(name), reason)
    for _name, detail in data['expectedFailures']:
        result.addExpectedFailure(case, remote_error(detail, True))
    for _name in data['unexpectedSuccesses']:
        result.addUnexpectedSuccess(case)
    if not any(data[key] for key in ('failures', 'errors', 'skipped', 'expectedFailures', 'unexpectedSuccesses')):
        result.addSuccess(case)


def stop_owned(child, identity):
    if child.poll() is not None:
        return
    live = birth(child.pid)
    if live != identity or int(live.split()[0]) != os.getpid():
        raise RuntimeError('Worker ownership changed; left running')
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if birth(child.pid) != identity:
            raise RuntimeError('Worker birth changed; left running')
        child.kill()
        child.wait(timeout=10)


def ended(child):
    from tools.startup_probe import instructions_retired
    retired = 0
    while True:
        try:
            return child.wait(timeout=180)
        except subprocess.TimeoutExpired:
            previous, retired = retired, instructions_retired(child.pid)
            if retired - previous < 100_000_000:
                raise


def run_isolated(case, result=None):
    result = result if result is not None else case.defaultTestResult()
    result.startTest(case)
    parent = os.environ.get('RC3_CASE_EVIDENCE')
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=case.id().replace('.', '-') + '-', dir=parent))
    home, tmp = folder / 'home', folder / 'tmp'
    home.mkdir()
    tmp.mkdir()
    output, log = folder / 'result.json', folder / 'worker.log'
    before = reports()
    env = {**os.environ, 'BEAMER_NATIVE_CASE_WORKER': '1', 'HOME': str(home),
           'CFFIXED_USER_HOME': str(home), 'XDG_CONFIG_HOME': str(home / 'config'),
           'TMPDIR': str(tmp) + '/', 'TMP': str(tmp), 'TEMP': str(tmp)}
    env['PYTHONPATH'] = os.pathsep.join(entry for entry in sys.path if entry)
    command = [sys.executable, '-B', str(Path(__file__).resolve()), '--worker', case.id(), str(output)]
    child = None
    identity = None
    started = time.time()
    receipt = {'id': case.id(), 'parent': os.getpid(), 'started': started,
               'command': command, 'helperSha256': digest(__file__), 'log': str(log)}
    receipt['beforeNewest'] = newest(before)
    previous_handler = signal.getsignal(signal.SIGTERM)

    def interrupted(_signal, _frame):
        raise KeyboardInterrupt('Native case dispatcher interrupted')

    signal.signal(signal.SIGTERM, interrupted)
    try:
        with log.open('w') as stream:
            child = subprocess.Popen(command, env=env, stdout=stream, stderr=subprocess.STDOUT)
            identity = birth(child.pid)
            receipt.update(pid=child.pid, birth=identity)
            (folder / 'launch.json').write_text(json.dumps(receipt, indent=2))
            code = ended(child)
        receipt['code'] = code
        time.sleep(0.1)
        receipt['addedReports'] = sorted(reports() - before)
        if code < 0:
            result.stop()
            print('NATIVE_CASE_FATAL ' + json.dumps({'id': case.id(), 'pid': child.pid, 'signal': -code}), flush=True)
            raise RuntimeError(f'Native worker terminated by signal {-code}; receipt {folder}')
        if code != 0 or not output.exists():
            raise RuntimeError(f'Native worker infrastructure failed: exit {code}; log {log}')
        data = json.loads(output.read_text())
        receipt['resultSha256'] = digest(output)
        if (data['id'] != case.id() or data['actualId'] != case.id() or data['selected'] != 1
                or data['testsRun'] != 1 or data['pid'] != child.pid
                or data['parent'] != os.getpid() or data['birth'] != identity
                or data['helperSha256'] != digest(__file__) or not data['complete']
                or data['testSourcePath'] != inspect.getfile(type(case))
                or data['testSourceSha256'] != digest(inspect.getfile(type(case)))):
            raise RuntimeError('Native worker result identity or completion differs')
        names = [name for key in ('failures', 'errors', 'skipped', 'expectedFailures')
                 for name, _detail in data[key]] + data['unexpectedSuccesses']
        if any(name != case.id() and not (name.startswith(case.id() + ' (') and name.endswith(')'))
               for name in names):
            raise RuntimeError('Native worker returned an outcome for another test')
        receipt['reportOwners'] = [report_owner(filename) for filename in receipt['addedReports']]
        own_report = any(owner['pid'] in (os.getpid(), child.pid) for owner in receipt['reportOwners'])
        if own_report:
            result.stop()
            print('NATIVE_CASE_FATAL ' + json.dumps({'id': case.id(), 'reports': receipt['addedReports']}), flush=True)
            raise RuntimeError('Worker added an attributable or unreadable DiagnosticReport')
        replay(case, result, data)
    except (Exception, KeyboardInterrupt) as error:
        receipt['infrastructureError'] = str(error)
        result.addError(case, sys.exc_info())
        result.stop()
        if isinstance(error, KeyboardInterrupt):
            raise
    finally:
        try:
            if child is not None:
                stop_owned(child, identity)
                receipt['code'] = child.returncode
        except BaseException as error:
            receipt['cleanupError'] = str(error)
            result.stop()
            print('NATIVE_CASE_FATAL ' + json.dumps({'id': case.id(), 'cleanupError': str(error)}), flush=True)
            raise
        finally:
            try:
                try:
                    after = reports()
                    receipt['addedReports'] = sorted(after - before)
                    receipt['reportOwners'] = [report_owner(filename) for filename in receipt['addedReports']]
                    if any(owner['pid'] in (os.getpid(), child.pid if child is not None else None)
                           for owner in receipt['reportOwners']):
                        raise RuntimeError('Attributable DiagnosticReport after worker shutdown')
                    receipt['afterNewest'] = newest(after)
                except BaseException as error:
                    receipt['reportAuditError'] = str(error)
                    result.stop()
                    print('NATIVE_CASE_FATAL ' + json.dumps({'id': case.id(), 'reportAuditError': str(error)}), flush=True)
                    raise
                finally:
                    receipt.update(finished=time.time(), logSha256=digest(log) if log.exists() else None)
                    (folder / 'receipt.json').write_text(json.dumps(receipt, indent=2))
                    result.stopTest(case)
            finally:
                signal.signal(signal.SIGTERM, previous_handler)
    return result


class WorkerResult(unittest.TestResult):
    def stopTest(self, test):
        workers = [thread.name for thread in threading.enumerate()
                   if thread.is_alive() and thread.name.startswith('audio-')]
        self.audio_workers = workers
        if len(workers) > int(os.environ.get('RC3_MAX_AUDIO_WORKERS', '0')):
            try:
                raise AssertionError(f'Fixture retained audio workers after cleanup: {len(workers)}')
            except AssertionError:
                self.addFailure(test, sys.exc_info())
        super().stopTest(test)


def worker(name, output):
    suite = unittest.defaultTestLoader.loadTestsFromName(name)
    selected = suite.countTestCases()
    if selected != 1:
        raise RuntimeError(f'Native case selected {selected}, expected one')
    target = suite
    while isinstance(target, unittest.TestSuite):
        target = next(iter(target))
    if target.id() != name:
        raise RuntimeError('Native worker loaded a different test ID')
    source = inspect.getfile(type(target))
    result = WorkerResult()
    suite.run(result)
    data = {'id': name, 'actualId': target.id(), 'selected': selected, 'testsRun': result.testsRun,
            'pid': os.getpid(), 'parent': os.getppid(), 'birth': birth(os.getpid()),
            'helperSha256': digest(__file__), 'complete': not result.shouldStop,
            'testSourcePath': source, 'testSourceSha256': digest(source),
            'audioWorkers': getattr(result, 'audio_workers', []),
            'failures': [(test.id(), detail) for test, detail in result.failures],
            'errors': [(test.id(), detail) for test, detail in result.errors],
            'skipped': [(test.id(), reason) for test, reason in result.skipped],
            'expectedFailures': [(test.id(), detail) for test, detail in result.expectedFailures],
            'unexpectedSuccesses': [test.id() for test in result.unexpectedSuccesses]}
    Path(output).write_text(json.dumps(data, indent=2))


if __name__ == '__main__':
    if len(sys.argv) != 4 or sys.argv[1] != '--worker':
        raise SystemExit('Use --worker TEST_ID RESULT_PATH')
    worker(sys.argv[2], sys.argv[3])
