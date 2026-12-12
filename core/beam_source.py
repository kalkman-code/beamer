"""Local source preferences, deliberately excluded from shared settings groups."""

from .beam import BeamError, fields, integer

DEFAULTS = {'enabled': False, 'trigger_kind': 'button', 'trigger_id': 3,
            'announce': True, 'sound': False}


def preferences(value=None):
    if value is None:
        return dict(DEFAULTS)
    fields(value, tuple(DEFAULTS))
    for key in ('enabled', 'announce', 'sound'):
        if type(value[key]) is not bool:
            raise BeamError('Beam source switches must be on or off')
    if value['trigger_kind'] not in ('button', 'key'):
        raise BeamError('Choose a dedicated mouse button or key')
    integer(value['trigger_id'], 3 if value['trigger_kind'] == 'button' else 0, 127)
    return dict(value)


def feedback(result):
    event = result.event.value
    if event == 'armed':
        return 'Beam armed. Draw, then release. Cancel stops capture.'
    if event == 'recognised':
        return f'Gesture recognised: {result.shape}.'
    if event in ('rejected', 'no_match'):
        return 'No match. No action ran.'
    if event == 'cancelled':
        return 'Beam cancelled. No action ran.'
    return 'Beam ready. Actions are available in Settings → Features → Extras → Beam.'


def run_feedback(status):
    return {
        'accepted': 'Beam request sent.',
        'success': 'Beam finished.',
        'permission_denied': 'Not allowed on this computer.',
        'stale_action': 'The action changed. Wait for the updated menu, then try again.',
        'unsupported_context': 'The current app or destination is unavailable.',
        'not_found': 'This action is no longer available.',
        'busy': 'Another Beam action or local approval is pending.',
        'cancelled': 'Beam stopped. Earlier steps may already have run.',
        'indeterminate': 'Completion is unknown. The action will not be retried.',
        'failure': 'Beam could not finish.',
        'confirmation_required': 'This action needs approval on the receiving computer.',
    }.get(status, 'Beam could not finish.')
