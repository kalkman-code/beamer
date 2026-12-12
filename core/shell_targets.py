"""Local terminal-window identities. No process launch or shell command is accepted."""

import uuid
import hashlib
import json

SESSION = uuid.uuid4().hex
FIELDS = frozenset(('platform', 'app', 'pid', 'started', 'window', 'session', 'title'))


def normalise(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        return None
    if value['platform'] not in ('mac', 'windows', 'x11') or type(value['pid']) is not int or value['pid'] <= 0:
        return None
    if any(not isinstance(value[key], str) or not value[key] or len(value[key]) > 512
           or any(ord(char) < 32 for char in value[key]) for key in FIELDS - {'pid'}):
        return None
    return dict(value)


def matches(first, second):
    return normalise(first) is not None and normalise(second) is not None and all(
        first[key] == second[key] for key in FIELDS - {'title'})


def activate(target, windows, request, observed):
    found = [row for row in windows if matches(target, row)]
    if len(found) != 1:
        return 'failed_unknown'
    try:
        if not request(found[0]):
            return 'failed_unknown'
        return 'observed' if observed(found[0]) else 'queued'
    except Exception:
        return 'failed_unknown'


def option(target):
    identity = {key: target[key] for key in FIELDS - {'title'}}
    return 'shell:' + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def choices(windows, saved=()):
    targets = {option(row): row for row in windows if normalise(row)}
    result = [(key, row['title'], True) for key, row in targets.items()]
    for row in saved:
        target = row.get('shell')
        if row.get('action') == 'shell' and normalise(target) and option(target) not in targets:
            key = option(target)
            targets[key] = target
            result.append((key, target['title'], False))
    return targets, result
