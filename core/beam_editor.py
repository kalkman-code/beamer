"""Typed local draft editing shared by native settings pages; never executes a step."""

import copy
import datetime
import uuid

from . import beam, key_routes
from .beam_store import _binding_slots
from .i18n import N_, tr, trn

STEP_KINDS = ('key', 'chord', 'text', 'open_app', 'open_file', 'open_url', 'wait',
              'move', 'click', 'switch_machine', 'beamer', 'if')
SHAPE_NAMES = {'circle': N_('Circle'), 'tick': N_('Tick'), 'z': N_('Z'), 'm': N_('M'),
               'w': N_('W'), 's': N_('S'), 'arrowLeft': N_('Arrow left'),
               'arrowRight': N_('Arrow right'), 'arrowUp': N_('Arrow up'), 'arrowDown': N_('Arrow down')}
PREDICATES = ('machine', 'frontmost_app', 'local_time', 'last_result')
PREDICATE_NAMES = {'machine': N_('Computer'), 'frontmost_app': N_('App'),
                   'local_time': N_('Local time'), 'last_result': N_('Previous step result')}
BINDING_NAMES = {'app': N_('App'), 'machine': N_('Computer'), 'file': N_('File'), 'display': N_('Screen')}
STEP_NAMES = {'key': N_('Press key'), 'chord': N_('Shortcut'), 'text': N_('Type text'),
              'open_app': N_('Open app'), 'open_file': N_('Open file'), 'open_url': N_('Open HTTPS URL'),
              'wait': N_('Wait'), 'move': N_('Move pointer'), 'click': N_('Click'),
              'switch_machine': N_('Switch computer (last step; unavailable)'), 'beamer': N_('Beamer action'), 'if': N_('If / Otherwise')}
BEAMER_ACTION_NAMES = {'return_home': N_('Return home'), 'show_action_list': N_('Show action list'),
                       'pause_crossing_feedback': N_('Pause crossing feedback'),
                       'resume_crossing_feedback': N_('Resume crossing feedback')}
RESULT_NAMES = {'success': N_('Success'), 'failure': N_('Failure')}
MODIFIER_NAMES = {'primary': N_('Primary'), 'ctrl': N_('Control'), 'alt': N_('Alt'),
                  'shift': N_('Shift'), 'cmd': N_('Command')}


def modifier_title(modifiers):
    return ' + '.join(tr(MODIFIER_NAMES[value]) for value in modifiers) or tr('None')


def key_title(value):
    return tr(dict(key_routes.KEY_CHOICES).get(value, value.replace('_', ' ').title()))


def default_condition(kind):
    if kind == 'local_time':
        return {'kind': kind, 'is': 540, 'end': 1020, 'spans_midnight': False}
    if kind == 'last_result':
        return {'kind': kind, 'is': 'success'}
    if kind in ('machine', 'frontmost_app'):
        return {'kind': kind, 'is': 'computer' if kind == 'machine' else 'app'}
    raise beam.BeamError('Unknown condition')


def default_step(kind, predicate='machine'):
    templates = {
        'key': {'key': 'space'}, 'chord': {'key': 'p', 'modifiers': ['primary']},
        'text': {'text': 'Text', 'app': 'app'}, 'open_app': {'binding': 'app'},
        'open_file': {'binding': 'file'}, 'open_url': {'url': 'https://example.com'},
        'wait': {'milliseconds': 250}, 'move': {'display': 'display', 'x': 0, 'y': 0, 'app': 'app'},
        'click': {'at': 'anchor', 'button': 'left', 'app': 'app'},
        'switch_machine': {'machine': 'computer'}, 'beamer': {'action': 'show_action_list'},
        'if': {'condition': default_condition(predicate), 'then': [], 'else': []},
    }
    if kind not in templates:
        raise beam.BeamError('Unknown step')
    return dict(kind=kind, **copy.deepcopy(templates[kind]))


def describe(step):
    kind = step['kind']
    if kind == 'if':
        condition = step['condition']
        value = condition['is']
        if condition['kind'] == 'local_time':
            value = f"{value // 60:02}:{value % 60:02}–{condition['end'] // 60:02}:{condition['end'] % 60:02}"
            if condition['spans_midnight']:
                value += ' (across midnight)'
        elif condition['kind'] == 'last_result':
            value = tr(RESULT_NAMES[value])
        return f"If {tr(PREDICATE_NAMES[condition['kind']])}: {value}"
    if kind == 'wait':
        return (f"Wait {step['milliseconds']} ms" if 'milliseconds' in step else
                f"Wait until {describe({'kind': 'if', 'condition': step['until']})[3:]} ({step['timeout_ms']} ms)")
    detail = step.get('binding', step.get('machine', step.get('key', step.get('action', ''))))
    if kind == 'text':
        count = len(step['text'].encode('utf-8'))
        detail = trn('{count} byte of literal text', '{count} bytes of literal text', count).format(count=count)
    elif kind == 'open_url':
        detail = step['url']
    elif kind == 'chord':
        detail = ' + '.join(([modifier_title(step['modifiers'])] if step['modifiers'] else [])
                            + [key_title(step['key'])])
    elif kind == 'key':
        detail = key_title(step['key'])
    elif kind == 'beamer':
        detail = tr(BEAMER_ACTION_NAMES[step['action']])
    elif kind in ('click', 'move'):
        detail = 'saved pointer anchor' if step.get('at') == 'anchor' else f"{step['display']} ({step['x']}, {step['y']})"
    return f"{tr(STEP_NAMES[kind])}: {detail}" + (f" · app {step['app']}" if 'app' in step else '')


class FlowEditor:
    def __init__(self, action=None):
        self.action = beam.validate_action(action) if action is not None else {'version': 1, 'name': 'New action', 'steps': []}

    def _list(self, parent):
        items = self.action['steps']
        if len(parent) % 2:
            raise beam.BeamError('Invalid branch path')
        for index in range(0, len(parent), 2):
            node, branch = parent[index:index + 2]
            if type(node) is not int or node < 0 or branch not in ('then', 'else'):
                raise beam.BeamError('Invalid branch path')
            step = items[node]
            if step['kind'] != 'if':
                raise beam.BeamError('Expected an If branch')
            items = step[branch]
        return items

    def step(self, path):
        return copy.deepcopy(self._list(path[:-1])[path[-1]])

    def _edit(self, operation):
        original = copy.deepcopy(self.action)
        try:
            result = operation()
            if self.action['steps']:
                beam.validate_action(self.action)
            else:
                beam.text(self.action['name'])
            return result
        except Exception:
            self.action = original
            raise

    def insert(self, parent=(), kind='key', index=None, predicate='machine'):
        def edit():
            items = self._list(parent)
            position = len(items) if index is None else index
            if type(position) is not int or not 0 <= position <= len(items):
                raise beam.BeamError('Invalid step position')
            items.insert(position, default_step(kind, predicate))
            return tuple(parent) + (position,)
        return self._edit(edit)

    def update(self, path, step):
        def edit():
            self._list(path[:-1])[path[-1]] = copy.deepcopy(step)
        self._edit(edit)

    def set_name(self, name):
        self.action['name'] = beam.text(name)

    def remove(self, path):
        self._edit(lambda: self._list(path[:-1]).pop(path[-1]))

    def move(self, path, delta):
        def edit():
            items = self._list(path[:-1])
            position = path[-1] + delta
            if not 0 <= position < len(items):
                raise beam.BeamError('This step cannot move further')
            items.insert(position, items.pop(path[-1]))
            return tuple(path[:-1]) + (position,)
        return self._edit(edit)

    def duplicate(self, path):
        def edit():
            items = self._list(path[:-1])
            items.insert(path[-1] + 1, copy.deepcopy(items[path[-1]]))
            return tuple(path[:-1]) + (path[-1] + 1,)
        return self._edit(edit)

    def rows(self):
        result = []
        def visit(items, parent, depth):
            for index, step in enumerate(items):
                path = parent + (index,)
                result.append((path, depth, describe(step)))
                if step['kind'] == 'if':
                    for branch, name in (('then', N_('Then')), ('else', N_('Otherwise'))):
                        result.append((path + (branch,), depth + 1, tr(name)))
                        visit(step[branch], path + (branch,), depth + 2)
        visit(self.action['steps'], (), 0)
        return result

    def validate(self):
        return beam.validate_action(self.action)

    def summary(self, timezone=None):
        self.validate()
        timezone = timezone or str(datetime.datetime.now().astimezone().tzinfo)
        lines = [f"Dry-run: {self.action['name']}", 'Target: On this computer',
                 f'Local-time conditions use the executing computer’s timezone ({timezone}).']
        lines += ['  ' * depth + label for _, depth, label in self.rows()]
        lines += ['App, file, display and computer slots require local binding and review.',
                  'Remote run grants and receiver confirmation are separate from this draft.',
                  'Remote text, app/file/URL opening and pointer actions require receiver-local confirmation by default.',
                  'Switch computer and Return home must be last; continuation is unavailable.',
                  'Native computer switching is unavailable; a terminal switch step cannot run.',
                  'Execution is unavailable in this Labs build. No apps opened, input sent or computers switched.']
        return '\n'.join(lines)

    def save(self, store, set_id, shape, action_id=None, base_revision=0,
             base_collection_revision=None, bindings=None, *, draft_id=None, expected_draft=None):
        action = self.validate()
        # A slot no step uses any more (step deleted, slot renamed) must not be stored with the action.
        used = _binding_slots(action)
        bindings = {slot: value for slot, value in (bindings or {}).items() if slot in used}
        if draft_id is not None:
            return store.replace_local_draft(draft_id, expected_draft, shape, action, bindings=bindings)
        return store.local_put(set_id, action_id or str(uuid.uuid4()), shape, action,
                               base_revision=base_revision,
                               base_collection_revision=store.collection_revision if base_collection_revision is None else base_collection_revision,
                               bindings=bindings)
