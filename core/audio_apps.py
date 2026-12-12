"""Stable picker identities, separate from generation-bound capture targets."""

from core.i18n import tr

ALL_APPS = 'all'


def capture_choice(raw, platform):
    raw = raw if isinstance(raw, dict) else {}
    return raw.get('capture_app', ALL_APPS if platform in ('macos', 'windows', 'linux') else '')


def capture_choices(sources, platform):
    choices = [(str(item['id']), str(item['name'])) for item in sources
               if isinstance(item, dict) and 'id' in item and 'name' in item
               and str(item['id']) not in ('', ALL_APPS)]
    first = ((ALL_APPS, tr('All apps')) if platform in ('macos', 'windows', 'linux') else
             ('', tr('Choose an app') if choices else tr('No apps available')))
    return [first] + choices


def app_sources(sources):
    groups = {}
    ordered = sorted(
        (source for source in sources if isinstance(source, dict)),
        key=lambda item: not bool(item.get('audio')),
    )
    for source in ordered:
        if not source.get('id') or not source.get('name'):
            continue
        identity = source.get('app_id')
        if not identity:
            # Older adapters and saved callers still use their original PID/node key.
            groups[str(source['id'])] = dict(source)
            continue
        if not (source.get('audio') or source.get('window')):
            continue
        if identity not in groups:
            groups[identity] = dict(id=identity, name=source['name'], available=True,
                                    targets=[], audio=False)
        group = groups[identity]
        target = str(source['id'])
        if source.get('capture', True) and target not in group['targets']:
            group['targets'].append(target)
        group['audio'] |= bool(source.get('audio'))
    return sorted(groups.values(), key=lambda row: (not row.get('audio', False),
                                                    row['name'].casefold(), row['id']))
